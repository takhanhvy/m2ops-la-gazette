import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
DATABASE_URL = os.environ.get("DATABASE_URL")
MAINTENANT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)  # l'heure des tests des thèmes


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


@pytest.fixture
def base(base_vide):
    """Les 10 articles dans articles_propres, publiés il y a 2 h, plus un article trop ancien."""
    from gazette import db
    from gazette.modeles import ArticleBrut, Passage
    from gazette.sources import lire_sources
    from tests.outils_themes import articles_10

    url = base_vide
    db.charger_sources(url, lire_sources(RACINE / "sources.csv"))
    articles = articles_10(publie_le=MAINTENANT - timedelta(hours=2))
    vieux = articles_10(publie_le=MAINTENANT - timedelta(hours=30))[0]
    vieux = vieux.__class__(**{**vieux.__dict__, "id": "vieux", "lien": "https://exemple.fr/vieux"})
    tous = [*articles, vieux]
    for source in {a.source for a in tous}:
        bruts = [
            ArticleBrut(
                a.id, a.source, a.lien, a.titre, a.extrait, a.publie_le, MAINTENANT, None, {}
            )
            for a in tous
            if a.source == source
        ]
        db.enregistrer_passage(
            url, Passage(source=source, debut=MAINTENANT, fin=MAINTENANT, statut="ok"), bruts
        )
    db.enregistrer_nettoyage(url, MAINTENANT, MAINTENANT, "test", tous, [])
    return url


@pytest.fixture(autouse=True)
def suivi_partage():
    """Un seul faux MLflow par test pour outils_themes.passage : les run_id ne se répètent pas."""
    from tests import outils_themes

    outils_themes.SUIVI[:] = [outils_themes.FauxSuivi()]
