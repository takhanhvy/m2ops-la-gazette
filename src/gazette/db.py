"""Accès à PostgreSQL : migrations, table sources, collecte, nettoyage."""

import logging
from datetime import datetime
from importlib import resources
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from gazette.modeles import Article, ArticleBrut, Passage, SourceACollecter, Verdict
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


# --- Nettoyage (TD 4) ----------------------------------------------------------------------

# Les items bruts qui ne sont encore ni dans articles_propres ni dans rejets.
BRUTS_A_NETTOYER = """
SELECT b.id, b.source, b.lien, b.titre, b.resume, b.publie_le, b.rubrique
FROM articles_bruts b
WHERE NOT EXISTS (SELECT 1 FROM articles_propres p WHERE p.id = b.id)
  AND NOT EXISTS (SELECT 1 FROM rejets r WHERE r.id = b.id)
ORDER BY b.recupere_le, b.publie_le NULLS LAST, b.id
"""


def bruts_a_nettoyer(database_url: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(BRUTS_A_NETTOYER).fetchall()


def propres_recents(database_url: str, depuis: datetime) -> list[Article]:
    """Les articles gardés depuis une date : base de comparaison pour les doublons."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            SELECT id, source, lien, titre, titre_cle, extrait, publie_le, rubrique
            FROM articles_propres WHERE nettoye_le >= %s ORDER BY nettoye_le, id
            """,
            (depuis,),
        ).fetchall()
    return [Article(*ligne) for ligne in lignes]


def enregistrer_nettoyage(
    database_url: str,
    debut: datetime,
    fin: datetime,
    version_regles: str,
    gardes: list[Article],
    rejetes: list[tuple[Article, Verdict]],
) -> int:
    """Écrit un passage du nettoyage, ses articles gardés et ses rejets (une transaction).
    Renvoie le numéro du passage."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        ligne = conn.execute(
            """
            INSERT INTO nettoyages (debut, fin, version_regles, entres, gardes, rejetes)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (debut, fin, version_regles, len(gardes) + len(rejetes), len(gardes), len(rejetes)),
        ).fetchone()
        if ligne is None:
            raise RuntimeError("INSERT ... RETURNING n'a renvoyé aucune ligne")
        nettoyage_id = ligne[0]
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO articles_propres (id, source, lien, titre, titre_cle, extrait,
                                              publie_le, rubrique, nettoye_le, nettoyage_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (
                        a.id,
                        a.source,
                        a.lien,
                        a.titre,
                        a.titre_cle,
                        a.extrait,
                        a.publie_le,
                        a.rubrique,
                        fin,
                        nettoyage_id,
                    )
                    for a in gardes
                ],
            )
            cur.executemany(
                """
                INSERT INTO rejets (id, source, regle, detail, doublon_de, rejete_le,
                                    nettoyage_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                [
                    (a.id, a.source, v.regle, v.detail, v.doublon_de, fin, nettoyage_id)
                    for a, v in rejetes
                ],
            )
    return int(nettoyage_id)


def purger_bruts(database_url: str, avant: datetime) -> int:
    """Rétention : supprime les items bruts récupérés avant une date (leurs lignes
    articles_propres et rejets partent avec, par ON DELETE CASCADE)."""
    with psycopg.connect(database_url) as conn:
        return conn.execute("DELETE FROM articles_bruts WHERE recupere_le < %s", (avant,)).rowcount


# --- Thèmes du jour (TD 5) -----------------------------------------------------------------


def articles_fenetre(database_url: str, debut: datetime, fin: datetime) -> list[Article]:
    """Les articles propres de la fenêtre : publiés entre debut et fin, ou, sans date de
    publication, nettoyés dans cet intervalle. Triés par id : même entrée, même ordre."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            SELECT id, source, lien, titre, titre_cle, extrait, publie_le, rubrique
            FROM articles_propres
            WHERE coalesce(publie_le, nettoye_le) >= %s AND coalesce(publie_le, nettoye_le) < %s
            ORDER BY id
            """,
            (debut, fin),
        ).fetchall()
    return [Article(*ligne) for ligne in lignes]


def lire_embeddings(
    database_url: str, ids: list[str], modele: str, revision: str
) -> dict[str, tuple[str, list[float]]]:
    """Le cache : {article_id: (texte_hash, vecteur)} pour ce modèle et cette révision."""
    if not ids:
        return {}
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            SELECT article_id, texte_hash, vecteur FROM embeddings
            WHERE modele = %s AND revision = %s AND article_id = ANY(%s)
            """,
            (modele, revision, ids),
        ).fetchall()
    return {i: (h, list(v)) for i, h, v in lignes}


def ecrire_embeddings(
    database_url: str, modele: str, revision: str, lignes: list[tuple[str, str, list[float]]]
) -> None:
    """Écrit (ou remplace, si le texte a changé) des vecteurs dans le cache."""
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO embeddings (article_id, modele, revision, texte_hash, dimension, vecteur)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (article_id, modele, revision) DO UPDATE
            SET texte_hash = EXCLUDED.texte_hash, dimension = EXCLUDED.dimension,
                vecteur = EXCLUDED.vecteur, calcule_le = now()
            """,
            [(i, modele, revision, h, len(v), v) for i, h, v in lignes],
        )


def debuter_run(database_url: str, run: dict[str, Any]) -> None:
    """Note le run en base (statut en_cours) dès son début : un run qui plante reste visible."""
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO runs_themes (run_id, debut, statut, fenetre_debut, fenetre_fin,
                                     nb_articles, hash_entree, modele, revision, version_config,
                                     hash_config, parametres, version, role)
            VALUES (%(run_id)s, %(debut)s, 'en_cours', %(fenetre_debut)s, %(fenetre_fin)s,
                    %(nb_articles)s, %(hash_entree)s, %(modele)s, %(revision)s,
                    %(version_config)s, %(hash_config)s, %(parametres)s, %(version)s, %(role)s)
            """,
            {
                "version": run["version_config"],
                "role": "production",
                **run,
                "parametres": Jsonb(run["parametres"]),
            },
        )


def terminer_run(
    database_url: str,
    run_id: str,
    fin: datetime,
    metriques: dict[str, float | None],
    themes: list[tuple[int, str, list[str], int]],
    affectations: list[tuple[str, int, float]],
    verdict: str | None = None,
    motifs: list[str] | None = None,
) -> dict[int, int]:
    """Écrit les thèmes (numero, nom, mots_cles, taille) et les affectations
    (article_id, numero ou -1 pour le bruit, probabilité), puis marque le run terminé avec le
    verdict de son évaluation (TD 6). Un run recalé est appelé sans thèmes ni affectations.
    Une seule transaction : les thèmes d'un run sont en base en entier ou pas du tout.
    Renvoie {numero: id du thème en base}."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        ids: dict[int, int] = {}
        for numero, nom, mots_cles, taille in themes:
            ligne = conn.execute(
                """
                INSERT INTO themes (run_id, numero, nom, mots_cles, taille)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
                """,
                (run_id, numero, nom, mots_cles, taille),
            ).fetchone()
            if ligne is None:
                raise RuntimeError("INSERT ... RETURNING n'a renvoyé aucune ligne")
            ids[numero] = int(ligne[0])
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO articles_themes (run_id, article_id, theme_id, probabilite)
                VALUES (%s, %s, %s, %s)
                """,
                [(run_id, a, ids.get(n), p) for a, n, p in affectations],
            )
        conn.execute(
            """
            UPDATE runs_themes
            SET statut = 'termine', fin = %s, metriques = %s, verdict = %s, motifs = %s
            WHERE run_id = %s
            """,
            (fin, Jsonb(metriques), verdict, Jsonb(motifs or []), run_id),
        )
    return ids


def echouer_run(database_url: str, run_id: str, fin: datetime, erreur: str) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            "UPDATE runs_themes SET statut = 'echec', fin = %s, erreur = %s WHERE run_id = %s",
            (fin, erreur[:2000], run_id),
        )


def themes_du_jour(database_url: str) -> tuple[dict[str, Any] | None, list[tuple[Any, ...]]]:
    """Le dernier run terminé et non recalé, et ses thèmes (nom, mots-clés, taille, titres)."""
    with psycopg.connect(database_url) as conn:
        cur = conn.execute(
            """
            SELECT run_id, fin, fenetre_debut, fenetre_fin, nb_articles, modele, revision,
                   version_config, metriques, verdict, motifs
            FROM runs_themes
            WHERE statut = 'termine' AND verdict IS DISTINCT FROM 'recale'
            ORDER BY fin DESC LIMIT 1
            """
        )
        ligne = cur.fetchone()
        if ligne is None:
            return None, []
        run = dict(zip([c.name for c in cur.description or []], ligne, strict=True))
        themes = conn.execute(
            """
            SELECT t.nom, t.mots_cles, t.taille,
                   (SELECT array_agg(p.titre ORDER BY at.probabilite DESC NULLS LAST, p.id)
                    FROM articles_themes at JOIN articles_propres p ON p.id = at.article_id
                    WHERE at.theme_id = t.id) AS titres
            FROM themes t WHERE t.run_id = %s
            ORDER BY t.taille DESC, t.numero
            """,
            (run["run_id"],),
        ).fetchall()
    return run, themes


# --- Évaluation (TD 6) -------------------------------------------------------------------------


def historique_production(
    database_url: str, avant: datetime, jours: int = 31
) -> list[tuple[Any, dict[str, Any]]]:
    """(jour UTC, métriques) des runs en service terminés des `jours` jours précédant le jour
    de `avant` (ce jour exclu) : la base de la règle de dérive."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            SELECT (fin AT TIME ZONE 'UTC')::date AS jour, metriques
            FROM runs_themes
            WHERE statut = 'termine' AND role = 'production' AND metriques IS NOT NULL
              AND fin < date_trunc('day', %(avant)s AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
              AND fin >= (date_trunc('day', %(avant)s AT TIME ZONE 'UTC')
                          - make_interval(days => %(jours)s)) AT TIME ZONE 'UTC'
            ORDER BY fin
            """,
            {"avant": avant, "jours": jours},
        ).fetchall()
    return [(jour, m) for jour, m in lignes]


def run_publie(database_url: str, run_id: str | None = None) -> dict[str, Any] | None:
    """Un run terminé et non recalé (le dernier si run_id est None)."""
    with psycopg.connect(database_url) as conn:
        cur = conn.execute(
            """
            SELECT run_id, fin, version, verdict, motifs FROM runs_themes
            WHERE statut = 'termine' AND verdict IS DISTINCT FROM 'recale'
              AND (%(run_id)s::text IS NULL OR run_id = %(run_id)s)
            ORDER BY fin DESC LIMIT 1
            """,
            {"run_id": run_id},
        )
        ligne = cur.fetchone()
        if ligne is None:
            return None
        return dict(zip([c.name for c in cur.description or []], ligne, strict=True))


def articles_classes(database_url: str, run_id: str) -> list[tuple[Any, ...]]:
    """(article_id, source, titre, nom du thème, mots-clés) des articles classés d'un run."""
    with psycopg.connect(database_url) as conn:
        return conn.execute(
            """
            SELECT p.id, p.source, p.titre, t.nom, t.mots_cles
            FROM articles_themes at
            JOIN themes t ON t.id = at.theme_id
            JOIN articles_propres p ON p.id = at.article_id
            WHERE at.run_id = %s
            ORDER BY p.id
            """,
            (run_id,),
        ).fetchall()


def enregistrer_relecture(
    database_url: str,
    run_id: str,
    lignes: list[tuple[str, str, bool, str | None]],
    relu_par: str,
    motif_revue: str | None,
) -> None:
    """Écrit les jugements (article_id, thème, bien placé, commentaire). Si la relecture est
    sous le seuil, le run passe en « revue » avec ce motif (un run recalé le reste)."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO relectures (run_id, article_id, theme, bien_place, commentaire,
                                        relu_par)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, article_id) DO UPDATE
                SET theme = EXCLUDED.theme, bien_place = EXCLUDED.bien_place,
                    commentaire = EXCLUDED.commentaire, relu_par = EXCLUDED.relu_par,
                    relu_le = now()
                """,
                [(run_id, a, t, b, c, relu_par) for a, t, b, c in lignes],
            )
        if motif_revue:
            conn.execute(
                """
                UPDATE runs_themes
                SET verdict = CASE WHEN verdict = 'recale' THEN verdict ELSE 'revue' END,
                    motifs = motifs || to_jsonb(%s::text)
                WHERE run_id = %s
                """,
                (motif_revue, run_id),
            )
