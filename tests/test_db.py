"""Tests d'intégration : ils tournent seulement si DATABASE_URL pointe vers un PostgreSQL."""

from datetime import UTC, datetime

import psycopg
import pytest

from gazette import db
from gazette.collecte import parser
from gazette.collecte_planifiee import ArticleBrut, Passage
from gazette.sources import lire_sources
from tests.conftest import RACINE

pytestmark = pytest.mark.integration

RSS = (RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes()
MAINTENANT = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)


def compter(url, table):
    with psycopg.connect(url) as conn:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608


def test_migrations_appliquees_une_seule_fois(base_vide):
    assert db.migrer(base_vide) == []  # déjà à jour
    with psycopg.connect(base_vide) as conn:
        versions = [v for (v,) in conn.execute("SELECT version FROM schema_migrations ORDER BY 1")]
    assert versions == [v for v, _, _ in db.lister_migrations()]


def test_migration_depuis_une_base_du_td2(base_vide):
    """Une base créée au TD 2 (table sources avec url, sans suivi) est mise à niveau."""
    import psycopg as pg

    with pg.connect(base_vide, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(db.lister_migrations()[0][2])  # état laissé par le TD 2
        conn.execute("INSERT INTO sources VALUES ('A', 'PQR', 'R', 'https://a.fr/rss', true)")
    db.migrer(base_vide)
    assert db.sources_a_collecter(base_vide)[0].url == "https://a.fr/rss"


def test_chargement_idempotent(base_vide):
    sources = lire_sources(RACINE / "sources.csv")
    db.charger_sources(base_vide, sources)
    db.charger_sources(base_vide, sources)  # relancer ne doit rien dupliquer
    assert compter(base_vide, "sources") == len(sources)
    assert len(db.sources_a_collecter(base_vide)) == 8  # seulement les actives


def test_passage_enregistre_sans_doublon_et_etat_de_la_source(base_vide):
    db.charger_sources(base_vide, lire_sources(RACINE / "sources.csv"))
    nom = db.sources_a_collecter(base_vide)[0].nom
    items = parser(RSS, nom)
    articles = [ArticleBrut.depuis_item(i, MAINTENANT) for i in items]
    passage = Passage(
        source=nom,
        debut=MAINTENANT,
        fin=MAINTENANT,
        statut="ok",
        code_http=200,
        recus=len(items),
        items=items,
        etag='"v1"',
    )

    assert len(db.enregistrer_passage(base_vide, passage, articles)) == 4
    assert db.enregistrer_passage(base_vide, passage, articles) == []  # aucun doublon
    assert compter(base_vide, "articles_bruts") == 4

    echec = Passage(
        source=nom,
        debut=MAINTENANT,
        fin=MAINTENANT,
        statut="erreur",
        erreur="HTTP 503",
        echecs_consecutifs=1,
        etag='"v1"',
    )
    db.enregistrer_passage(base_vide, echec, [])

    with psycopg.connect(base_vide) as conn:
        etat = conn.execute(
            "SELECT dernier_statut, echecs_consecutifs, derniere_reussite, etag, derniere_erreur"
            " FROM sources WHERE nom = %s",
            (nom,),
        ).fetchone()
        ecrits = conn.execute("SELECT ecrits FROM collectes ORDER BY id").fetchall()
    assert etat == ("erreur", 1, MAINTENANT, '"v1"', "HTTP 503")
    assert [e for (e,) in ecrits] == [4, 0, 0]


def test_sommeil_et_reveil(base_vide):
    db.charger_sources(base_vide, lire_sources(RACINE / "sources.csv"))
    nom = db.sources_a_collecter(base_vide)[0].nom
    endormie = Passage(
        source=nom,
        debut=MAINTENANT,
        fin=MAINTENANT,
        statut="erreur",
        echecs_consecutifs=3,
        mise_en_sommeil=True,
        en_sommeil_jusqu_a=datetime(2100, 1, 1, tzinfo=UTC),
    )
    db.enregistrer_passage(base_vide, endormie, [])
    assert nom not in [s.nom for s in db.sources_a_collecter(base_vide)]
    assert [n for n, _ in db.sources_en_sommeil(base_vide)] == [nom]

    assert db.reveiller(base_vide, nom)
    assert nom in [s.nom for s in db.sources_a_collecter(base_vide)]
    assert db.sources_en_sommeil(base_vide) == []
