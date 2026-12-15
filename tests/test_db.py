"""Tests d'intégration : ils tournent seulement si DATABASE_URL pointe vers un PostgreSQL."""

import os

import pytest

from gazette.sources import lire_sources
from tests.conftest import RACINE

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL non définie"),
]


@pytest.fixture
def base_vide():
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS sources")
        conn.execute((RACINE / "db" / "init" / "001_schema.sql").read_text(encoding="utf-8"))
    return DATABASE_URL


def test_chargement_idempotent(base_vide):
    import psycopg

    from gazette import db

    sources = lire_sources(RACINE / "sources.csv")
    db.charger_sources(base_vide, sources)
    db.charger_sources(base_vide, sources)  # relancer ne doit rien dupliquer

    with psycopg.connect(base_vide) as conn:
        n = conn.execute("SELECT count(*) FROM sources").fetchone()[0]
    assert n == len(sources)
