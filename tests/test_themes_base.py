"""Un run de thèmes sur une vraie base : fenêtre, cache des vecteurs, tables, traçage."""

from datetime import timedelta

import psycopg
import pytest

from gazette import db, themes
from tests.conftest import MAINTENANT, RACINE
from tests.outils_themes import FauxEncodeur, FauxSuivi, articles_10

pytestmark = pytest.mark.integration


@pytest.fixture
def config():
    c = themes.charger_config(RACINE / "config" / "clustering.yaml")
    # Sur dix articles, des thèmes d'au moins 3 articles.
    return themes.Config(**{**c.__dict__, "regroupement": themes.ParamsRegroupement(3, 2)})


def test_run_complet(base, config):
    encodeur, suivi = FauxEncodeur(config.mots_vides), FauxSuivi()
    resume = themes.executer(base, config, encodeur, suivi, maintenant=MAINTENANT)

    # Données : la fenêtre de 24 h écarte l'article publié il y a 30 h.
    assert resume["nb_articles"] == 10
    assert encodeur.encodes == 10
    run_id = resume["run_id"]
    trace = suivi.runs[0]
    assert trace["reussi"] is True
    # Paramètres, données, métriques, artefacts : tout est tracé.
    assert trace["params"]["embeddings_modele"] == config.modele
    assert trace["params"]["hash_entree"] == themes.hash_entree(articles_10())
    assert trace["params"]["nb_articles"] == 10
    assert trace["metriques"]["nb_themes"] == 2
    assert trace["metriques"]["part_bruit"] == pytest.approx(0.2)
    assert "silhouette" in trace["metriques"]
    assert {"themes.json", "affectations.csv", "clustering.yaml"} <= set(trace["fichiers"])

    with psycopg.connect(base) as conn:
        run = conn.execute(
            "SELECT statut, nb_articles, hash_entree, revision, metriques FROM runs_themes"
        ).fetchall()
        assert run == [("termine", 10, trace["params"]["hash_entree"], config.revision, run[0][4])]
        lignes = conn.execute(
            "SELECT run_id, nom, mots_cles, taille FROM themes ORDER BY taille DESC, numero"
        ).fetchall()
        assert [(r, t) for r, _, _, t in lignes] == [(run_id, 4), (run_id, 4)]
        assert all(len(m) <= 5 and n == " · ".join(m[:3]) for _, n, m, _ in lignes)
        assert conn.execute("SELECT count(*) FROM articles_themes").fetchone() == (10,)
        assert conn.execute(
            "SELECT count(*) FROM articles_themes WHERE theme_id IS NULL"
        ).fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM embeddings").fetchone() == (10,)
        assert conn.execute("SELECT count(DISTINCT run_id) FROM themes_du_jour").fetchone() == (1,)


def test_deuxieme_run_utilise_le_cache(base, config):
    suivi = FauxSuivi()
    themes.executer(base, config, FauxEncodeur(config.mots_vides), suivi, maintenant=MAINTENANT)
    encodeur = FauxEncodeur(config.mots_vides)
    plus_tard = MAINTENANT + timedelta(minutes=30)
    themes.executer(base, config, encodeur, suivi, maintenant=plus_tard)
    assert encodeur.encodes == 0  # rien à recalculer
    assert suivi.runs[1]["metriques"]["embeddings_en_cache"] == 10
    # Même entrée, même empreinte : les deux runs sont comparables.
    assert suivi.runs[0]["params"]["hash_entree"] == suivi.runs[1]["params"]["hash_entree"]

    run, liste = db.themes_du_jour(base)
    assert run is not None and run["run_id"] == "run002"
    assert len(liste) == 2 and all(titres for *_, titres in liste)


def test_run_en_echec_est_trace(base, config):
    class EncodeurCasse(FauxEncodeur):
        def encoder(self, textes):
            raise RuntimeError("modèle introuvable")

    suivi = FauxSuivi()
    with pytest.raises(RuntimeError):
        themes.executer(base, config, EncodeurCasse(), suivi, maintenant=MAINTENANT)
    assert suivi.runs[0]["reussi"] is False
    with psycopg.connect(base) as conn:
        statut, erreur = conn.execute("SELECT statut, erreur FROM runs_themes").fetchone()
    assert statut == "echec" and "modèle introuvable" in erreur
    assert db.themes_du_jour(base) == (None, [])


def test_cache_recalcule_un_texte_modifie(base, config):
    from gazette.embeddings import vectoriser

    articles = db.articles_fenetre(base, MAINTENANT - timedelta(hours=24), MAINTENANT)
    vectoriser(base, articles, FauxEncodeur())
    modifie = articles[0].__class__(**{**articles[0].__dict__, "extrait": "Nouvel extrait."})
    encodeur = FauxEncodeur()
    v = vectoriser(base, [modifie, *articles[1:]], encodeur)
    assert encodeur.encodes == 1 and v.calcules == 1 and v.en_cache == 9
    assert v.vecteurs.shape == (10, 2048)


def test_commande_themes_du_jour(base, config, monkeypatch, capsys):
    from gazette import cli

    monkeypatch.setenv("DATABASE_URL", base)
    assert cli.main(["themes-du-jour"]) == 1  # aucun run encore
    themes.executer(base, config, FauxEncodeur(config.mots_vides), FauxSuivi(), MAINTENANT)
    assert cli.main(["themes-du-jour"]) == 0
    sortie = capsys.readouterr().out
    assert "Run run001" in sortie and "2 thèmes" in sortie and "budget" in sortie
