"""Évaluation automatique (TD 6), sans base : seuils, dérive, verdict, config du dépôt."""

from datetime import date, timedelta

import pytest

from gazette import evaluation as ev
from tests.conftest import RACINE

BON = {
    "nb_articles": 400.0,
    "nb_themes": 25.0,
    "part_bruit": 0.47,
    "silhouette": 0.28,
    "part_plus_gros_theme": 0.08,
}
AUJOURDHUI = date(2026, 12, 18)


@pytest.fixture(scope="module")
def regles():
    return ev.charger_evaluation(RACINE / "config" / "evaluation.yaml")


def test_config_du_depot(regles):
    assert regles.seuils.part_bruit_max == 0.65
    assert regles.derive.jours_consecutifs == 2
    assert regles.relecture.taille_echantillon == 10
    assert len(regles.hash) == 64
    p = regles.parametres()
    assert p["seuil_silhouette_min"] == 0.15 and p["derive_jours_reference"] == 7


def test_config_invalide(tmp_path):
    (tmp_path / "e.yaml").write_text("version: 1\nseuils: {inconnu: 3}\n", encoding="utf-8")
    with pytest.raises(ev.EvaluationInvalideError):
        ev.charger_evaluation(tmp_path / "e.yaml")


def test_premier_run_reel_accepte(regles):
    assert ev.evaluer(BON, regles) == ev.Evaluation("accepte", [])


@pytest.mark.parametrize(
    ("changement", "motif"),
    [
        ({"part_bruit": 0.8}, "bruit 80% > 65%"),
        ({"silhouette": 0.1}, "silhouette 0.100 < 0.15"),
        ({"silhouette": None}, "silhouette non calculable"),
        ({"part_plus_gros_theme": 0.4}, "plus gros thème 40%"),
        ({"nb_themes": 2.0}, "2 thèmes < 5"),
        ({"nb_themes": 90.0}, "90 thèmes > 60"),
    ],
)
def test_un_seuil_franchi_recale(regles, changement, motif):
    e = ev.evaluer(BON | changement, regles)
    assert e.verdict == "recale"
    assert any(m.startswith(motif) for m in e.motifs), e.motifs


def test_trop_peu_d_articles_un_seul_motif(regles):
    e = ev.evaluer(BON | {"nb_articles": 12.0, "part_bruit": 0.9}, regles)
    assert e == ev.Evaluation("recale", ["12 articles < 50"])


def test_medianes_par_jour():
    j = date(2026, 12, 17)
    runs = [
        (j, {"silhouette": 0.1, "part_bruit": 0.5}),
        (j, {"silhouette": 0.3}),
        (j, {"silhouette": 0.2, "nb_themes": 10}),
    ]
    m = ev.medianes_par_jour(runs)[j]
    assert m == {"silhouette": 0.2, "part_bruit": 0.5, "nb_themes": 10.0}


def _historique(**par_jour):
    """j1 = hier, j2 = avant-hier..."""
    return {AUJOURDHUI - timedelta(days=int(k[1:])): v for k, v in par_jour.items()}


def test_derive_deux_jours_de_suite_revue(regles):
    faible = BON | {"silhouette": 0.2}
    hist = _historique(j1={"silhouette": 0.21, "part_bruit": 0.4, "nb_themes": 25})
    e = ev.evaluer(faible, regles, AUJOURDHUI, hist)
    assert e.verdict == "revue"
    assert e.motifs == ["dérive : silhouette < 0.22 depuis 2 jours"]


def test_un_seul_mauvais_jour_ne_declenche_rien(regles):
    hist = _historique(j1={"silhouette": 0.3, "part_bruit": 0.4, "nb_themes": 25})
    assert ev.evaluer(BON | {"silhouette": 0.2}, regles, AUJOURDHUI, hist).verdict == "accepte"


def test_sans_historique_d_hier_pas_de_derive(regles):
    hist = _historique(j2={"silhouette": 0.1, "part_bruit": 0.9, "nb_themes": 25})
    assert ev.evaluer(BON | {"silhouette": 0.2}, regles, AUJOURDHUI, hist).verdict == "accepte"


def test_derive_du_nombre_de_themes(regles):
    reference = {
        f"j{i}": {"silhouette": 0.3, "part_bruit": 0.4, "nb_themes": 25} for i in range(2, 9)
    }
    hist = _historique(j1={"silhouette": 0.3, "part_bruit": 0.4, "nb_themes": 50}, **reference)
    e = ev.evaluer(BON | {"nb_themes": 45.0}, regles, AUJOURDHUI, hist)
    assert e.verdict == "revue"
    assert "nombre de thèmes" in e.motifs[0] and "(25)" in e.motifs[0]
    # Hier normal : pas de dérive, même si aujourd'hui s'écarte.
    hist[AUJOURDHUI - timedelta(days=1)]["nb_themes"] = 26
    assert ev.evaluer(BON | {"nb_themes": 45.0}, regles, AUJOURDHUI, hist).verdict == "accepte"


def test_recale_passe_avant_la_derive(regles):
    hist = _historique(j1={"silhouette": 0.1, "part_bruit": 0.9, "nb_themes": 25})
    assert ev.evaluer(BON | {"part_bruit": 0.9}, regles, AUJOURDHUI, hist).verdict == "recale"
