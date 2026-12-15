"""Accès à PostgreSQL : chargement idempotent de la table sources."""

import psycopg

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
