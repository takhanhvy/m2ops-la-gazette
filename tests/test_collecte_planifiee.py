"""Tests de la collecte sans réseau : httpx.MockTransport joue le rôle des serveurs de presse."""

from datetime import UTC, datetime, timedelta

import httpx

from gazette.collecte_planifiee import Robots, SourceACollecter, collecter_source
from tests.conftest import RACINE

RSS = (RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes()
MAINTENANT = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
FENETRE = timedelta(hours=48)
SOURCE = SourceACollecter(nom="Exemple", url="https://www.journal-exemple.fr/rss")


def client(gestionnaire):
    return httpx.Client(transport=httpx.MockTransport(gestionnaire))


def serveur(flux=RSS, robots=None, statut=200, entetes=None, type_="text/plain"):
    """Faux serveur : robots.txt, puis le flux (servi en text/plain exprès)."""
    vues = []

    def gerer(requete: httpx.Request) -> httpx.Response:
        vues.append(requete)
        if requete.url.path == "/robots.txt":
            if robots is None:
                return httpx.Response(404)
            return httpx.Response(200, text=robots)
        return httpx.Response(
            statut, content=flux, headers={"Content-Type": type_, **(entetes or {})}
        )

    return gerer, vues


def collecter(gerer, source=SOURCE):
    with client(gerer) as c:
        return collecter_source(c, Robots(c, "LaGazette"), source, MAINTENANT, FENETRE)


def test_flux_lu_et_filtre():
    gerer, _ = serveur(entetes={"ETag": '"v1"'})
    passage = collecter(gerer)
    assert passage.statut == "ok"
    assert passage.code_http == 200
    assert passage.items_lus == 4
    assert len(passage.items) == 3  # l'article de 2025 est écarté
    assert passage.etag == '"v1"'
    assert passage.fin is not None


def test_requete_conditionnelle_304():
    gerer, vues = serveur(flux=b"", statut=304)
    source = SourceACollecter(nom="Exemple", url=SOURCE.url, etag='"v1"', last_modified="x")
    passage = collecter(gerer, source)
    assert passage.statut == "inchange"
    assert passage.etag == '"v1"'  # on garde l'ETag connu
    requete_flux = vues[-1]
    assert requete_flux.headers["If-None-Match"] == '"v1"'
    assert requete_flux.headers["If-Modified-Since"] == "x"


def test_erreur_http_ne_leve_pas():
    gerer, _ = serveur(statut=503)
    passage = collecter(gerer)
    assert passage.statut == "erreur"
    assert passage.erreur == "HTTP 503"


def test_erreur_reseau_ne_leve_pas():
    def gerer(requete):
        raise httpx.ConnectTimeout("trop long", request=requete)

    passage = collecter(gerer)
    assert passage.statut == "erreur"
    assert "ConnectTimeout" in passage.erreur


def test_page_html_au_lieu_du_flux():
    gerer, _ = serveur(flux=b"<html><body>Maintenance</body></html>", type_="text/html")
    passage = collecter(gerer)
    assert passage.statut == "erreur"


def test_robots_txt_respecte():
    gerer, vues = serveur(robots="User-agent: *\nDisallow: /rss\n")
    passage = collecter(gerer)
    assert passage.statut == "interdit"
    assert all(v.url.path == "/robots.txt" for v in vues)  # le flux n'a pas été demandé


def test_robots_txt_lu_une_fois_par_site():
    gerer, vues = serveur(robots="User-agent: *\nAllow: /\n")
    with client(gerer) as c:
        robots = Robots(c, "LaGazette")
        collecter_source(c, robots, SOURCE, MAINTENANT, FENETRE)
        collecter_source(c, robots, SOURCE, MAINTENANT, FENETRE)
    assert sum(v.url.path == "/robots.txt" for v in vues) == 1
