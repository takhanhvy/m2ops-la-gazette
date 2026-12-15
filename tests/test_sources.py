import pytest

from gazette.sources import (
    SourcesInvalidesError,
    extraire_url,
    lire_sources,
    verifier_couverture,
)
from tests.conftest import RACINE


def ligne(nom="A", type_="PQR", url="https://a.fr/rss.xml", actif="oui", notes="ok"):
    return f"{nom},{type_},Région,{url} (RSS 2.0),à relire,{notes},{actif}"


def test_le_vrai_sources_csv_est_valide():
    """Garde-fou : la CI casse si quelqu'un abîme sources.csv."""
    sources = lire_sources(RACINE / "sources.csv")
    verifier_couverture(sources)
    assert all(s.url.startswith("https://") for s in sources)


def test_extraire_url_garde_seulement_l_url():
    assert extraire_url("https://www.sudouest.fr/rss.xml (RSS 2.0)") == (
        "https://www.sudouest.fr/rss.xml"
    )


@pytest.mark.parametrize("acces", ["http://a.fr/rss", "", "rss.xml (RSS)"])
def test_extraire_url_refuse_les_url_non_https(acces):
    with pytest.raises(SourcesInvalidesError):
        extraire_url(acces)


def test_lecture_simple(csv_sources):
    sources = lire_sources(csv_sources([ligne(), ligne(nom="B", actif="non")]))
    assert [s.nom for s in sources] == ["A", "B"]
    assert [s.actif for s in sources] == [True, False]


def test_virgule_non_protegee_detectee(csv_sources):
    chemin = csv_sources([ligne(notes="16 items, sélection de la une")])
    with pytest.raises(SourcesInvalidesError, match="nombre de colonnes"):
        lire_sources(chemin)


def test_virgule_entre_guillemets_acceptee(csv_sources):
    chemin = csv_sources([ligne(notes='"16 items, sélection de la une"')])
    assert lire_sources(chemin)[0].nom == "A"


def test_doublon_refuse(csv_sources):
    with pytest.raises(SourcesInvalidesError, match="double"):
        lire_sources(csv_sources([ligne(), ligne()]))


def test_type_inconnu_refuse(csv_sources):
    with pytest.raises(SourcesInvalidesError, match="type"):
        lire_sources(csv_sources([ligne(type_="WEB")]))


def test_couverture_minimale(csv_sources):
    lignes = [ligne(nom=f"R{i}") for i in range(4)] + [
        ligne(nom=f"N{i}", type_="PQN") for i in range(3)
    ]
    with pytest.raises(SourcesInvalidesError, match="PQN"):
        verifier_couverture(lire_sources(csv_sources(lignes)))
