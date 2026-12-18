"""Registre des versions, évaluation dans le pipeline, promotion et retour arrière (TD 6)."""

from datetime import timedelta

import psycopg
import pytest

from gazette import db, deploiement, registre, themes
from gazette.evaluation import ConfigEvaluation, Seuils
from tests.conftest import MAINTENANT
from tests.outils_themes import MOTS, SUIVI, YAML, FauxEncodeur, config, passage

pytestmark = pytest.mark.integration


def statuts(url):
    return {v.version: v.statut for v in registre.lister(url)}


def test_config_relue_dans_le_registre_identique(base):
    c = config("v1")
    registre.inscrire(base, c, "test")
    relue = registre.config_candidate(base)
    assert relue is not None
    assert (relue.hash, relue.parametres()) == (c.hash, c.parametres())
    assert relue.origine == "registre:v1"


def test_empreinte_independante_des_fins_de_ligne():
    windows = themes.config_depuis_textes(YAML.replace("\n", "\r\n"), MOTS, "crlf")
    assert windows.hash == themes.config_depuis_textes(YAML, MOTS, "lf").hash


def test_premier_passage_promeut_la_candidate(base):
    suivi = SUIVI[0]
    runs = passage(base, config("v1"), suivi)
    assert [(r["role"], r["verdict"]) for r in runs] == [("candidat", "accepte")]
    assert statuts(base) == {"v1": "production"}
    v = registre.en_service(base)
    assert v is not None and v.run_evaluation == runs[0]["run_id"] and v.par_qui == "pipeline"
    assert suivi.runs[0]["tags"]["verdict"] == "accepte"
    assert suivi.runs[0]["params"]["evaluation_version"] == "test"
    # Le passage suivant, même fichier : rien à inscrire, la version en service tourne.
    runs = passage(base, config("v1"), quand=MAINTENANT + timedelta(minutes=30))
    assert [(r["role"], r["version"]) for r in runs] == [("production", "v1")]
    actions = [a for _, _, a, *_ in registre.journal(base)]
    assert actions == ["promotion", "inscription"]


def test_candidate_recalee_ne_touche_pas_aux_themes(base):
    passage(base, config("v1"))
    run_v1, themes_v1 = db.themes_du_jour(base)
    # v2 : min_cluster_size 6 sur 10 articles -> aucun thème -> recalée.
    runs = passage(base, config("v2", min_cluster_size=6), quand=MAINTENANT + timedelta(hours=1))
    assert [(r["role"], r["verdict"]) for r in runs] == [
        ("candidat", "recale"),
        ("production", "accepte"),
    ]
    assert statuts(base) == {"v1": "production", "v2": "recalee"}
    with psycopg.connect(base) as conn:
        candidat = runs[0]["run_id"]
        assert conn.execute(
            "SELECT count(*) FROM themes WHERE run_id = %s", (candidat,)
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT verdict, motifs FROM runs_themes WHERE run_id = %s", (candidat,)
        ).fetchone() == (
            "recale",
            ["0 thèmes < 2", "bruit 100% > 65%", "silhouette non calculable (moins de 2 thèmes)"],
        )
    # Les thèmes affichés viennent du run de production v1, pas du candidat.
    run, liste = db.themes_du_jour(base)
    assert run is not None and run["run_id"] == runs[1]["run_id"] and len(liste) == len(themes_v1)
    # Une version recalée n'est pas réessayée au passage suivant.
    runs = passage(base, config("v2", min_cluster_size=6), quand=MAINTENANT + timedelta(hours=2))
    assert [r["role"] for r in runs] == ["production"]


def test_run_en_service_recale_garde_les_anciens_themes(base):
    passage(base, config("v1"))
    avant, _ = db.themes_du_jour(base)
    severe = ConfigEvaluation("severe", "1" * 64, Seuils(nb_articles_min=50))
    runs = deploiement.passage(
        base,
        config("v1"),
        lambda c: FauxEncodeur(c.mots_vides),
        SUIVI[0],
        severe,
        maintenant=MAINTENANT + timedelta(minutes=30),
    )
    assert runs[-1]["verdict"] == "recale" and runs[-1]["motifs"] == ["10 articles < 50"]
    apres, _ = db.themes_du_jour(base)
    assert apres is not None and avant is not None and apres["run_id"] == avant["run_id"]


def test_version_en_conflit_n_arrete_pas_l_edition(base):
    passage(base, config("v1"))
    # Paramètres changés sans augmenter la version : refusé, v1 continue de tourner.
    runs = passage(base, config("v1", min_cluster_size=4), quand=MAINTENANT + timedelta(hours=1))
    assert [(r["role"], r["version"]) for r in runs] == [("production", "v1")]
    with pytest.raises(registre.RegistreError, match="augmenter le champ version"):
        registre.inscrire(base, config("v1", min_cluster_size=4), "test")


def test_une_seule_version_en_production(base):
    registre.inscrire(base, config("v1"), "test")
    registre.inscrire(base, config("v2", min_cluster_size=4), "test")
    with psycopg.connect(base) as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("UPDATE versions_modele SET statut = 'production'")


def test_retour_arriere_aller_retour(base):
    """Le scénario du TD : v1 en service, v2 promue, retour à v1, puis retour à v2."""
    passage(base, config("v1"))
    passage(base, config("v2", min_cluster_size=4), quand=MAINTENANT + timedelta(hours=1))
    assert statuts(base) == {"v1": "retiree", "v2": "production"}

    quittee, remise = registre.retour_arriere(base, "Vy", "test du retour arrière")
    assert (quittee, remise) == ("v2", "v1")
    assert statuts(base) == {"v1": "production", "v2": "retiree"}
    # Le fichier propose toujours v2, mais le registre dispose : le pipeline fait tourner v1.
    runs = passage(base, config("v2", min_cluster_size=4), quand=MAINTENANT + timedelta(hours=2))
    assert [(r["role"], r["version"]) for r in runs] == [("production", "v1")]
    run, _ = db.themes_du_jour(base)
    assert run is not None and run["version_config"] == "v1"

    registre.promouvoir(base, "v2", "Vy", "retour à la version actuelle")
    assert statuts(base) == {"v1": "retiree", "v2": "production"}
    runs = passage(base, config("v2", min_cluster_size=4), quand=MAINTENANT + timedelta(hours=3))
    assert runs[0]["version"] == "v2"

    journal = [(v, a, de, vers, par) for _, v, a, de, vers, par, *_ in registre.journal(base)]
    assert journal[:4] == [
        ("v2", "promotion", "retiree", "production", "Vy"),
        ("v1", "retrait", "production", "retiree", "Vy"),
        ("v1", "retour_arriere", "retiree", "production", "Vy"),
        ("v2", "retrait", "production", "retiree", "Vy"),
    ]


def test_retour_arriere_impossible_sans_precedente(base):
    with pytest.raises(registre.RegistreError, match="aucune version en service"):
        registre.retour_arriere(base, "Vy", "rien")
    passage(base, config("v1"))
    with pytest.raises(registre.RegistreError, match="pas de version précédente"):
        registre.retour_arriere(base, "Vy", "rien")


def test_promouvoir_une_recalee_demande_forcer(base):
    passage(base, config("v1"))
    passage(base, config("v2", min_cluster_size=6), quand=MAINTENANT + timedelta(hours=1))
    with pytest.raises(registre.RegistreError, match="--forcer"):
        registre.promouvoir(base, "v2", "Vy", "essai")
    registre.promouvoir(base, "v2", "Vy", "essai", forcer=True)
    assert statuts(base)["v2"] == "production"


def test_aucune_version_en_service(base):
    with pytest.raises(deploiement.AucuneVersionError):
        passage(base, config("v2", min_cluster_size=6))
    assert statuts(base) == {"v2": "recalee"}


def test_historique_de_production_par_jour(base):
    passage(base, config("v1"))  # run « candidat » : pas dans l'historique de production
    for heures in (1, 24, 25, 48):
        passage(base, config("v1"), quand=MAINTENANT + timedelta(hours=heures))
    lendemain = MAINTENANT + timedelta(days=2)
    jours = [j for j, _ in db.historique_production(base, lendemain)]
    # Le jour du calcul (19/12) est exclu.
    assert [str(j) for j in jours] == ["2026-12-17", "2026-12-18", "2026-12-18"]


def test_commandes_version(base, monkeypatch, capsys):
    from gazette import cli

    monkeypatch.setenv("DATABASE_URL", base)
    monkeypatch.setenv("GAZETTE_OPERATEUR", "Vy")
    assert cli.main(["version", "en-service"]) == 1
    assert cli.main(["version", "liste"]) == 0
    passage(base, config("v1"))
    passage(base, config("v2", min_cluster_size=4), quand=MAINTENANT + timedelta(hours=1))
    capsys.readouterr()
    assert cli.main(["version", "en-service"]) == 0
    sortie = capsys.readouterr().out
    assert "Version en service : v2" in sortie and "hdbscan_min_cluster_size = 4" in sortie
    assert cli.main(["version", "retour-arriere", "--motif", "démo"]) == 0
    assert "v2 -> v1 (par Vy)" in capsys.readouterr().out
    assert cli.main(["version", "promouvoir", "v2", "--motif", "retour"]) == 0
    assert cli.main(["version", "promouvoir", "v2", "--motif", "encore"]) == 1  # déjà en service
    assert cli.main(["version", "liste"]) == 0
    assert cli.main(["version", "journal", "-n", "3"]) == 0
    sortie = capsys.readouterr().out
    assert "v2               production" in sortie and "retour_arriere" in sortie
