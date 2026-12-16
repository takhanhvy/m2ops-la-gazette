"""Accès à PostgreSQL : migrations, table sources, collecte."""

import logging
from datetime import datetime
from importlib import resources
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from gazette.collecte_planifiee import ArticleBrut, Passage, SourceACollecter
from gazette.sources import Source

log = logging.getLogger("gazette.db")

# --- Migrations versionnées ----------------------------------------------------------------
# Chaque fichier src/gazette/migrations/NNN_nom.sql est appliqué une seule fois, dans l'ordre,
# et noté dans la table schema_migrations. Pour faire évoluer le schéma : ajouter un fichier
# avec le numéro suivant, ne jamais modifier un fichier déjà appliqué.

CREATE_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    nom         TEXT NOT NULL,
    applique_le TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def lister_migrations() -> list[tuple[int, str, str]]:
    """(version, nom de fichier, SQL) de chaque migration, dans l'ordre."""
    dossier = resources.files("gazette") / "migrations"
    migrations = []
    for fichier in dossier.iterdir():
        if fichier.name.endswith(".sql"):
            version = int(fichier.name.split("_", 1)[0])
            migrations.append((version, fichier.name, fichier.read_text(encoding="utf-8")))
    return sorted(migrations)


def migrer(database_url: str) -> list[str]:
    """Applique les migrations manquantes ; renvoie les noms de celles appliquées."""
    appliquees = []
    with psycopg.connect(database_url) as conn:
        # Verrou : deux migrations lancées en même temps ne se marchent pas dessus.
        conn.execute("SELECT pg_advisory_xact_lock(20261214)")
        conn.execute(CREATE_SCHEMA_MIGRATIONS)
        faites = {v for (v,) in conn.execute("SELECT version FROM schema_migrations")}
        for version, nom, sql in lister_migrations():
            if version in faites:
                continue
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, nom) VALUES (%s, %s)", (version, nom)
            )
            appliquees.append(nom)
            log.info("migration appliquée : %s", nom)
    return appliquees


# --- Sources ---------------------------------------------------------------------------------

UPSERT_SOURCE = """
INSERT INTO sources (nom, type, region, url_flux, actif)
VALUES (%(nom)s, %(type)s, %(region)s, %(url)s, %(actif)s)
ON CONFLICT (nom) DO UPDATE
SET type = EXCLUDED.type,
    region = EXCLUDED.region,
    url_flux = EXCLUDED.url_flux,
    actif = EXCLUDED.actif,
    mis_a_jour_le = now()
"""


def charger_sources(database_url: str, sources: list[Source]) -> int:
    """Insère ou met à jour chaque source (sans toucher à son état). Relancer ne crée pas de
    doublon."""
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.executemany(
            UPSERT_SOURCE,
            [
                {"nom": s.nom, "type": s.type, "region": s.region, "url": s.url, "actif": s.actif}
                for s in sources
            ],
        )
    return len(sources)


def ping(database_url: str) -> str:
    """Renvoie la version du serveur PostgreSQL (sert de test de connexion)."""
    with psycopg.connect(database_url, connect_timeout=5) as conn:
        ligne = conn.execute("SHOW server_version").fetchone()
    if ligne is None:
        raise RuntimeError("PostgreSQL n'a pas renvoyé sa version")
    return str(ligne[0])


def sources_a_collecter(database_url: str) -> list[SourceACollecter]:
    """Les sources actives et éveillées, avec l'ETag et la date mémorisés."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            SELECT nom, url_flux, etag, last_modified, echecs_consecutifs
            FROM sources
            WHERE actif AND (en_sommeil_jusqu_a IS NULL OR en_sommeil_jusqu_a <= now())
            ORDER BY nom
            """
        ).fetchall()
    return [
        SourceACollecter(nom=n, url=u, etag=e, last_modified=lm, echecs_consecutifs=ec)
        for n, u, e, lm, ec in lignes
    ]


def sources_en_sommeil(database_url: str) -> list[tuple[str, datetime]]:
    """Les sources actives en sommeil, et jusqu'à quand."""
    with psycopg.connect(database_url) as conn:
        return conn.execute(
            """
            SELECT nom, en_sommeil_jusqu_a FROM sources
            WHERE actif AND en_sommeil_jusqu_a > now()
            ORDER BY nom
            """
        ).fetchall()


def reveiller(database_url: str, nom: str) -> bool:
    """Sort une source du sommeil tout de suite (après correction de son URL, par exemple)."""
    with psycopg.connect(database_url) as conn:
        cur = conn.execute(
            "UPDATE sources SET en_sommeil_jusqu_a = NULL, echecs_consecutifs = 0 WHERE nom = %s",
            (nom,),
        )
        return cur.rowcount == 1


ETAT_SOURCES = """
SELECT nom, actif, dernier_statut, derniere_reussite, echecs_consecutifs, en_sommeil_jusqu_a,
       (SELECT count(*) FROM articles_bruts a WHERE a.source = s.nom) AS articles
FROM sources s
ORDER BY actif DESC, nom
"""


def etat_sources(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(ETAT_SOURCES).fetchall()


# --- Collecte ----------------------------------------------------------------------------

INSERT_COLLECTE = """
INSERT INTO collectes (source, debut, fin, duree_ms, statut, code_http, tentatives, recus, erreur,
                       mise_en_sommeil)
VALUES (%(source)s, %(debut)s, %(fin)s, %(duree_ms)s, %(statut)s, %(code_http)s, %(tentatives)s,
        %(recus)s, %(erreur)s, %(mise_en_sommeil)s)
RETURNING id
"""

# ON CONFLICT DO NOTHING : un item déjà connu pour (source, lien) n'est pas réinséré.
INSERT_ARTICLE = """
INSERT INTO articles_bruts (id, source, lien, titre, resume, publie_le, recupere_le, rubrique,
                            payload, collecte_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT DO NOTHING
"""

UPDATE_ETAT = """
UPDATE sources SET
    derniere_collecte = %(fin)s,
    dernier_statut = %(statut)s,
    derniere_erreur = %(erreur)s,
    derniere_reussite = CASE WHEN %(succes)s THEN %(fin)s ELSE derniere_reussite END,
    echecs_consecutifs = %(echecs)s,
    en_sommeil_jusqu_a = %(sommeil)s,
    etag = %(etag)s,
    last_modified = %(last_modified)s
WHERE nom = %(source)s
"""


def enregistrer_passage(
    database_url: str, passage: Passage, articles: list[ArticleBrut]
) -> list[ArticleBrut]:
    """Écrit le passage, ses items et l'état de la source dans une seule transaction.

    Renvoie les items réellement nouveaux (ceux qui n'étaient pas déjà en base).
    """
    with psycopg.connect(database_url) as conn, conn.transaction():
        ligne = conn.execute(
            INSERT_COLLECTE,
            {
                "source": passage.source,
                "debut": passage.debut,
                "fin": passage.fin,
                "duree_ms": passage.duree_ms,
                "statut": passage.statut,
                "code_http": passage.code_http,
                "tentatives": max(passage.tentatives, 1),
                "recus": passage.recus,
                "erreur": passage.erreur,
                "mise_en_sommeil": passage.mise_en_sommeil,
            },
        ).fetchone()
        if ligne is None:
            raise RuntimeError("INSERT ... RETURNING n'a renvoyé aucune ligne")
        collecte_id = ligne[0]

        nouveaux = []
        with conn.cursor() as cur:
            for a in articles:
                cur.execute(
                    INSERT_ARTICLE,
                    (
                        a.id,
                        a.source,
                        a.lien,
                        a.titre,
                        a.resume,
                        a.publie_le,
                        a.recupere_le,
                        a.rubrique,
                        Jsonb(a.payload),
                        collecte_id,
                    ),
                )
                if cur.rowcount == 1:  # 0 si l'item était déjà connu
                    nouveaux.append(a)

        conn.execute(
            "UPDATE collectes SET ecrits = %s, ignores = %s WHERE id = %s",
            (len(nouveaux), passage.recus - len(nouveaux), collecte_id),
        )
        conn.execute(
            UPDATE_ETAT,
            {
                "source": passage.source,
                "fin": passage.fin,
                "statut": passage.statut,
                "erreur": passage.erreur,
                "succes": passage.succes,
                "echecs": passage.echecs_consecutifs,
                "sommeil": passage.en_sommeil_jusqu_a,
                "etag": passage.etag,
                "last_modified": passage.last_modified,
            },
        )
    return nouveaux
