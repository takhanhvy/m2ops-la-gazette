import json
from datetime import UTC, datetime

import pytest

from gazette import collecte
from gazette.cli import main
from tests.conftest import RACINE

FIXTURE = RACINE / "tests" / "fixtures" / "le_monde.xml"


@pytest.fixture
def items():
    return collecte.parser(FIXTURE.read_bytes(), "Le Monde")


def test_parser_garde_les_items_utilisables(items):
    assert len(items) == 3  # l'item sans titre est ignoré
    assert all(i.source == "Le Monde" for i in items)


def test_parser_champs_du_premier_item(items):
    premier = items[0]
    assert premier.titre == "Le budget 2027 adopté en première lecture à l'Assemblée"
    assert premier.lien == (
        "https://www.lemonde.fr/politique/article/2026/12/14/le-budget-2027-adopte_1234567_823448.html"
    )
    assert premier.extrait == (
        "Les députés ont voté le texte par 289 voix contre 251, après trois semaines de débats."
    )
    assert premier.publie_le == datetime(
        2026, 12, 14, 14, 2, 11, tzinfo=UTC
    )  # 15:02 Paris = 14:02 UTC
    assert premier.categories == ["Politique"]
    assert len(premier.empreinte) == 64


def test_entites_html_decodees(items):
    assert "d’électricité" in items[1].titre
    assert "130 km/h" in items[1].extrait  # espace insécable normalisée


def test_item_sans_categorie(items):
    assert items[2].categories == []


@pytest.mark.parametrize(
    ("brut", "attendu"),
    [
        ("https://a.fr/x.html?utm_source=rss&utm_medium=flux", "https://a.fr/x.html"),
        ("https://a.fr/x.html?id=3&xtor=RSS-1#haut", "https://a.fr/x.html?id=3"),
        ("https://a.fr/x.html", "https://a.fr/x.html"),
    ],
)
def test_nettoyer_lien(brut, attendu):
    assert collecte.nettoyer_lien(brut) == attendu


def test_meme_article_meme_empreinte():
    xml = FIXTURE.read_bytes()
    a = collecte.parser(xml, "Le Monde")[0]
    b = collecte.parser(xml.replace(b"utm_source=rss&amp;", b""), "Le Monde")[0]
    assert a.empreinte == b.empreinte


def test_contenu_qui_n_est_pas_un_flux():
    with pytest.raises(collecte.FluxIllisibleError):
        collecte.parser(b"<html><body>Erreur 503</body></html>", "Le Monde")


def test_client_http_poli():
    with collecte.creer_client() as client:
        assert client.headers["User-Agent"].startswith("LaGazette/")
        assert client.follow_redirects


def test_commande_fetch_ecrit_le_json(tmp_path, monkeypatch):
    monkeypatch.setenv("GAZETTE_SOURCES_CSV", str(RACINE / "sources.csv"))
    sortie = tmp_path / "le-monde.json"
    code = main(["fetch", "--source", "Le Monde", "--depuis", str(FIXTURE), "--out", str(sortie)])
    assert code == 0
    document = json.loads(sortie.read_text(encoding="utf-8"))
    assert document["source"] == "Le Monde"
    assert document["nb_items"] == len(document["items"]) == 3
    assert document["items"][0]["publie_le"] == "2026-12-14T14:02:11+00:00"
    # Même format d'item que articles_bruts (voir docs/donnees.md).
    assert set(document["items"][0]) == {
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


def test_commande_fetch_source_inconnue(monkeypatch):
    monkeypatch.setenv("GAZETTE_SOURCES_CSV", str(RACINE / "sources.csv"))
    assert main(["fetch", "--source", "Inconnu"]) == 2


def test_payload_garde_l_entree_telle_que_recue(items):
    payload = items[0].payload
    assert payload["title"] == items[0].titre
    assert "published" in payload  # date texte d'origine
    assert not any(cle.endswith("_parsed") for cle in payload)
