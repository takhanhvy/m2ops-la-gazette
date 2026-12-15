"""Accès à PostgreSQL : table sources (TD 2), puis collecte (TD 3)."""

import psycopg

from gazette.collecte_planifiee import Passage, SourceACollecter
from gazette.sources import Source

UPSERT_SOURCE = """
INSERT INTO sources (nom, type, region, url, actif)
VALUES (%(nom)s, %(type)s, %(region)s, %(url)s, %(actif)s)
ON CONFLICT (nom) DO UPDATE
SET type = EXCLUDED.type,
    region = EXCLUDED.region,
    url = EXCLUDED.url,
    actif = EXCLUDED.actif,
    mis_a_jour_le = now()
"""


def charger_sources(database_url: str, sources: list[Source]) -> int:
    """Insère ou met à jour chaque source. Relancer ne crée pas de doublon."""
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


# --- TD 3 : collecte -------------------------------------------------------------------

SOURCES_ACTIVES = """
SELECT s.nom, s.url, e.etag, e.last_modified
FROM sources s
LEFT JOIN etat_sources e ON e.source = s.nom
WHERE s.actif
ORDER BY s.nom
"""

INSERT_COLLECTE = """
INSERT INTO collectes (source, debut, fin, statut, code_http, items_lus, items_recents, erreur)
VALUES (%(source)s, %(debut)s, %(fin)s, %(statut)s, %(code_http)s, %(items_lus)s,
        %(items_recents)s, %(erreur)s)
RETURNING id
"""

# ON CONFLICT DO NOTHING : un lien déjà vu (même empreinte) n'est pas réinséré.
INSERT_ARTICLE = """
INSERT INTO articles_bruts (empreinte, source, titre, extrait, lien, publie_le, collecte_id)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (empreinte) DO NOTHING
RETURNING id
"""

UPSERT_ETAT = """
INSERT INTO etat_sources AS e (
    source, derniere_collecte, dernier_statut, dernier_code_http, derniere_erreur,
    dernier_succes, echecs_consecutifs, items_nouveaux, total_articles, etag, last_modified
)
VALUES (
    %(source)s, %(fin)s, %(statut)s, %(code_http)s, %(erreur)s,
    CASE WHEN %(succes)s THEN %(fin)s END, CASE WHEN %(succes)s THEN 0 ELSE 1 END,
    %(nouveaux)s, %(nouveaux)s, %(etag)s, %(last_modified)s
)
ON CONFLICT (source) DO UPDATE SET
    derniere_collecte = EXCLUDED.derniere_collecte,
    dernier_statut = EXCLUDED.dernier_statut,
    dernier_code_http = EXCLUDED.dernier_code_http,
    derniere_erreur = EXCLUDED.derniere_erreur,
    dernier_succes = COALESCE(EXCLUDED.dernier_succes, e.dernier_succes),
    echecs_consecutifs = CASE WHEN %(succes)s THEN 0 ELSE e.echecs_consecutifs + 1 END,
    items_nouveaux = EXCLUDED.items_nouveaux,
    total_articles = e.total_articles + EXCLUDED.items_nouveaux,
    etag = EXCLUDED.etag,
    last_modified = EXCLUDED.last_modified
"""


def sources_a_collecter(database_url: str) -> list[SourceACollecter]:
    """Les sources actives, avec l'ETag et la date mémorisés au passage précédent."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(SOURCES_ACTIVES).fetchall()
    return [SourceACollecter(nom=n, url=u, etag=e, last_modified=lm) for n, u, e, lm in lignes]


def enregistrer_passage(database_url: str, passage: Passage) -> int:
    """Écrit le passage, ses articles et l'état de la source dans une seule transaction.

    Renvoie le nombre d'articles réellement nouveaux.
    """
    succes = passage.statut in ("ok", "inchange")
    with psycopg.connect(database_url) as conn, conn.transaction():
        ligne = conn.execute(
            INSERT_COLLECTE,
            {
                "source": passage.source,
                "debut": passage.debut,
                "fin": passage.fin,
                "statut": passage.statut,
                "code_http": passage.code_http,
                "items_lus": passage.items_lus,
                "items_recents": len(passage.items),
                "erreur": passage.erreur,
            },
        ).fetchone()
        assert ligne is not None  # noqa: S101 (RETURNING renvoie toujours une ligne)
        collecte_id = ligne[0]

        nouveaux = 0
        with conn.cursor() as cur:
            for item in passage.items:
                cur.execute(
                    INSERT_ARTICLE,
                    (
                        item.empreinte,
                        passage.source,
                        item.titre,
                        item.extrait,
                        item.lien,
                        item.publie_le,
                        collecte_id,
                    ),
                )
                nouveaux += cur.rowcount  # 1 si inséré, 0 si doublon

        conn.execute(
            "UPDATE collectes SET items_nouveaux = %s WHERE id = %s", (nouveaux, collecte_id)
        )
        conn.execute(
            UPSERT_ETAT,
            {
                "source": passage.source,
                "fin": passage.fin,
                "statut": passage.statut,
                "code_http": passage.code_http,
                "erreur": passage.erreur,
                "succes": succes,
                "nouveaux": nouveaux,
                "etag": passage.etag,
                "last_modified": passage.last_modified,
            },
        )
    return nouveaux
