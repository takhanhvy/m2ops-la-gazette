"""Tests de la collecte d'une source, sans base de données."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from gazette.collecte import parser
from gazette.collecte_planifiee import (
    Reglages,
    Robots,
    appliquer_echecs,
    collecter_source,
    ecrire_fichiers,
    logfmt,
)
from gazette.modeles import ArticleBrut, Passage, SourceACollecter, identifiant
from tests.conftest import RACINE
from tests.serveur_http import ServeurDeFlux

RSS = (RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes()
MAINTENANT = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
REGLAGES = Reglages(attente_s=0.01)
SOURCE = SourceACollecter(nom="Exemple", url="https://www.journal-exemple.fr/rss")


def mock(gerer):
    return httpx.Client(transport=httpx.MockTransport(gerer))


def serveur(flux=RSS, robots=None, statuts=(200,), entetes=None):
    """Faux serveur (sans réseau) : robots.txt, puis le flux servi en text/plain."""
    vues = []
    restants = list(statuts)

    def gerer(requete: httpx.Request) -> httpx.Response:
        vues.append(requete)
        if requete.url.path == "/robots.txt":
            return httpx.Response(200, text=robots) if robots else httpx.Response(404)
        statut = restants.pop(0) if len(restants) > 1 else restants[0]
        contenu = flux if statut == 200 else b""
        return httpx.Response(
            statut, content=contenu, headers={"Content-Type": "text/plain", **(entetes or {})}
        )

    return gerer, vues


def collecter(gerer, source=SOURCE, reglages=REGLAGES, attentes=None):
    with mock(gerer) as c:
        dormir = attentes.append if attentes is not None else (lambda s: None)
        return collecter_source(c, Robots(c, "LaGazette"), source, MAINTENANT, reglages, dormir)


def test_flux_lu_et_filtre():
    gerer, _ = serveur(entetes={"ETag": '"v1"'})
    passage = collecter(gerer)
    assert passage.statut == "ok"
    assert passage.code_http == 200
    assert passage.recus == 4
    assert len(passage.items) == 3  # l'article de 2025 est écarté
    assert passage.etag == '"v1"'
    assert passage.tentatives == 1


def test_requete_conditionnelle_304():
    gerer, vues = serveur(statuts=(304,))
    source = SourceACollecter(nom="Exemple", url=SOURCE.url, etag='"v1"', last_modified="x")
    passage = collecter(gerer, source)
    assert passage.statut == "inchange"
    assert passage.etag == '"v1"'  # on garde l'ETag connu
    assert vues[-1].headers["If-None-Match"] == '"v1"'
    assert vues[-1].headers["If-Modified-Since"] == "x"


def test_erreur_transitoire_reessayee_avec_attente_croissante():
    gerer, vues = serveur(statuts=(503,))
    attentes: list[float] = []
    passage = collecter(gerer, reglages=Reglages(attente_s=2), attentes=attentes)
    assert passage.statut == "erreur"
    assert passage.erreur == "HTTP 503"
    assert passage.tentatives == 3
    assert attentes == [2, 4]  # backoff : l'attente double à chaque essai
    assert sum(v.url.path != "/robots.txt" for v in vues) == 3


def test_erreur_transitoire_puis_succes():
    gerer, _ = serveur(statuts=(503, 200))
    passage = collecter(gerer)
    assert passage.statut == "ok"
    assert passage.tentatives == 2
    assert passage.erreur is None


def test_erreur_permanente_pas_reessayee():
    gerer, vues = serveur(statuts=(404,))
    passage = collecter(gerer)
    assert passage.statut == "erreur"
    assert passage.erreur == "HTTP 404"
    assert passage.tentatives == 1


def test_erreur_reseau_reessayee():
    def gerer(requete):
        raise httpx.ConnectTimeout("trop long", request=requete)

    passage = collecter(gerer)
    assert passage.statut == "erreur"
    assert passage.tentatives == 3
    assert "ConnectTimeout" in passage.erreur


def test_page_html_au_lieu_du_flux():
    gerer, _ = serveur(flux=b"<html><body>Maintenance</body></html>")
    passage = collecter(gerer)
    assert passage.statut == "erreur"
    assert passage.tentatives == 1  # flux cassé : erreur permanente


def test_robots_txt_respecte():
    gerer, vues = serveur(robots="User-agent: *\nDisallow: /rss\n")
    passage = collecter(gerer)
    assert passage.statut == "interdit"
    assert all(v.url.path == "/robots.txt" for v in vues)  # le flux n'a pas été demandé


def test_robots_txt_lu_une_fois_par_site():
    gerer, vues = serveur(robots="User-agent: *\nAllow: /\n")
    with mock(gerer) as c:
        robots = Robots(c, "LaGazette")
        collecter_source(c, robots, SOURCE, MAINTENANT, REGLAGES)
        collecter_source(c, robots, SOURCE, MAINTENANT, REGLAGES)
    assert sum(v.url.path == "/robots.txt" for v in vues) == 1


@pytest.mark.parametrize(
    ("statut", "avant", "echecs", "sommeil"),
    [
        ("ok", 2, 0, False),
        ("inchange", 2, 0, False),
        ("erreur", 0, 1, False),
        ("erreur", 1, 2, False),
        ("erreur", 2, 3, True),
        ("interdit", 2, 3, True),
    ],
)
def test_mise_en_sommeil_au_troisieme_echec(statut, avant, echecs, sommeil):
    passage = Passage(source="X", debut=MAINTENANT, fin=MAINTENANT, statut=statut)
    appliquer_echecs(passage, avant, Reglages())
    assert passage.echecs_consecutifs == echecs
    assert passage.mise_en_sommeil is sommeil
    if sommeil:
        assert passage.en_sommeil_jusqu_a == MAINTENANT + timedelta(hours=6)


def test_source_en_panne_sur_un_vrai_serveur_http():
    """Un serveur HTTP local répond 503 : 3 essais, puis erreur, sans exception."""
    with ServeurDeFlux() as s, httpx.Client() as client:
        s.reponses["/rss"] = [(503, b"")]
        source = SourceACollecter(nom="En panne", url=f"{s.url}/rss")
        passage = collecter_source(
            client, Robots(client, "LaGazette"), source, MAINTENANT, REGLAGES
        )
    assert passage.statut == "erreur"
    assert passage.code_http == 503
    assert s.requetes["/rss"] == 3


def test_identifiant_vient_de_source_et_lien():
    assert identifiant("A", "https://a.fr/1") == identifiant("A", "https://a.fr/1")
    assert identifiant("A", "https://a.fr/1") != identifiant("B", "https://a.fr/1")
    assert len(identifiant("A", "https://a.fr/1")) == 16


def test_fichiers_json_ecrits_une_seule_fois(tmp_path):
    items = parser(RSS, "La Dépêche du Midi")
    articles = [ArticleBrut.depuis_item(i, MAINTENANT) for i in items]
    assert ecrire_fichiers(tmp_path, articles) == 4
    assert ecrire_fichiers(tmp_path, articles) == 0  # deuxième passage : rien de réécrit
    fichiers = sorted((tmp_path / "la-depeche-du-midi").glob("*.json"))
    assert len(fichiers) == 4
    document = json.loads(fichiers[0].read_text(encoding="utf-8"))
    assert set(document) == {
        "id",
        "source",
        "lien",
        "titre",
        "resume",
        "publie_le",
        "recupere_le",
        "rubrique",
        "payload",
    }


def test_logfmt():
    ligne = logfmt("source", source="Le Monde", statut="ok", recus=3, erreur=None)
    assert ligne == 'source source="Le Monde" statut=ok recus=3'


def test_commande_tester_flux(capsys):
    from gazette.cli import main

    with ServeurDeFlux() as s:
        s.reponses["/ok.xml"] = [(200, RSS)]
        s.reponses["/bloque.xml"] = [(403, b"")]
        assert main(["tester-flux", f"{s.url}/ok.xml", f"{s.url}/bloque.xml"]) == 0
    sortie = capsys.readouterr().out
    assert "ok" in sortie and "HTTP 403" in sortie
