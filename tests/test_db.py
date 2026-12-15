"""Tests d'intégration : ils tournent seulement si DATABASE_URL pointe vers un PostgreSQL."""

import os
from datetime import UTC, datetime

import pytest

from gazette.sources import lire_sources
from tests.conftest import RACINE

DATABASE_URL = os.environ.get("DATABASE_URL")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL non définie"),
]


# Fichiers de schéma rejoués avant chaque test (003_airflow.sql crée une base, pas une table).
SCHEMAS = ["001_schema.sql", "002_collecte.sql"]
TABLES = ["articles_bruts", "etat_sources", "collectes", "sources"]


@pytest.fixture
def base_vide():
    import psycopg

    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {', '.join(TABLES)} CASCADE")
        for nom in SCHEMAS:
            conn.execute((RACINE / "db" / "init" / nom).read_text(encoding="utf-8"))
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


def test_collecte_sans_doublon_et_etat_des_sources(base_vide):
    import psycopg

    from gazette import db
    from gazette.collecte import parser
    from gazette.collecte_planifiee import Passage

    db.charger_sources(base_vide, lire_sources(RACINE / "sources.csv"))
    actives = db.sources_a_collecter(base_vide)
    assert len(actives) == 8
    nom = actives[0].nom

    items = parser((RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes(), nom)
    debut = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    passage = Passage(
        source=nom,
        debut=debut,
        fin=debut,
        statut="ok",
        code_http=200,
        items_lus=len(items),
        items=items,
        etag='"v1"',
    )

    assert db.enregistrer_passage(base_vide, passage) == 4
    assert db.enregistrer_passage(base_vide, passage) == 0  # deuxième passage : aucun doublon

    echec = Passage(source=nom, debut=debut, fin=debut, statut="erreur", erreur="HTTP 503")
    db.enregistrer_passage(base_vide, echec)

    with psycopg.connect(base_vide) as conn:
        assert conn.execute("SELECT count(*) FROM articles_bruts").fetchone()[0] == 4
        assert conn.execute("SELECT count(*) FROM collectes").fetchone()[0] == 3
        etat = conn.execute(
            "SELECT dernier_statut, echecs_consecutifs, total_articles, dernier_succes, etag"
            " FROM etat_sources WHERE source = %s",
            (nom,),
        ).fetchone()
    assert etat == ("erreur", 1, 4, debut, None)

    # l'ETag mémorisé est relu au passage suivant
    db.enregistrer_passage(base_vide, passage)
    assert db.sources_a_collecter(base_vide)[0].etag == '"v1"'


def test_commande_collect_bout_en_bout(base_vide, monkeypatch):
    """`gazette collect` sur les 8 sources actives, avec de faux serveurs : une source en
    panne n'empêche pas les autres d'être collectées."""
    import httpx
    import psycopg

    from gazette import collecte_planifiee, db
    from gazette.cli import main

    db.charger_sources(base_vide, lire_sources(RACINE / "sources.csv"))
    rss = (RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes()

    def serveurs(requete: httpx.Request) -> httpx.Response:
        if requete.url.path == "/robots.txt":
            return httpx.Response(404)
        if requete.url.host == "www.lemonde.fr":
            return httpx.Response(503)
        # chaque site renvoie le même flux, avec des liens propres à son domaine
        return httpx.Response(
            200, content=rss.replace(b"journal-exemple.fr", requete.url.host.encode())
        )

    monkeypatch.setattr(
        collecte_planifiee,
        "creer_client",
        lambda *a, **k: httpx.Client(transport=httpx.MockTransport(serveurs)),
    )
    monkeypatch.setenv("DATABASE_URL", base_vide)
    monkeypatch.setenv("GAZETTE_FENETRE_HEURES", str(24 * 365 * 10))  # la fixture date de 2026

    assert main(["collect"]) == 0
    with psycopg.connect(base_vide) as conn:
        statuts = dict(conn.execute("SELECT source, dernier_statut FROM etat_sources").fetchall())
        n = conn.execute("SELECT count(*) FROM articles_bruts").fetchone()[0]
    assert statuts.pop("Le Monde") == "erreur"
    assert set(statuts.values()) == {"ok"} and len(statuts) == 7
    assert n == 7 * 4
