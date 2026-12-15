import os
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
DATABASE_URL = os.environ.get("DATABASE_URL")


@pytest.fixture
def csv_sources(tmp_path):
    """Écrit un sources.csv de test et renvoie son chemin."""

    def _ecrire(lignes: list[str]) -> Path:
        chemin = tmp_path / "sources.csv"
        entete = "nom,type,region,acces,conditions,notes,actif"
        chemin.write_text("\n".join([entete, *lignes]) + "\n", encoding="utf-8")
        return chemin

    return _ecrire


@pytest.fixture
def base_vide():
    """Base PostgreSQL remise à zéro puis migrée (tests d'intégration seulement)."""
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL non définie")
    import psycopg

    from gazette import db

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    db.migrer(DATABASE_URL)
    return DATABASE_URL
