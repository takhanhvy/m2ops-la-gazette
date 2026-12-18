"""Thèmes du jour, sans base : configuration, regroupement, nommage, métriques, empreinte."""

import numpy as np
import pytest

from gazette import themes
from gazette.embeddings import texte_article
from tests.conftest import RACINE
from tests.outils_themes import FauxEncodeur, articles_10

CONFIG = RACINE / "config" / "clustering.yaml"


@pytest.fixture(scope="module")
def config():
    return themes.charger_config(CONFIG)


@pytest.fixture(scope="module")
def resultat(config):
    articles = articles_10()
    textes = [texte_article(a.titre, a.extrait) for a in articles]
    vecteurs = FauxEncodeur(config.mots_vides).encoder(textes)
    params = themes.ParamsRegroupement(min_cluster_size=3, min_samples=2)
    regroupement = themes.regrouper(vecteurs, params)
    return articles, textes, vecteurs, regroupement


def test_config_du_depot(config):
    assert config.modele.startswith("sentence-transformers/")
    assert config.fenetre_heures == 24
    assert config.regroupement.min_cluster_size >= 2
    assert "dans" in config.mots_vides
    assert len(config.hash) == 64
    p = config.parametres()
    assert p["algorithme"] == "hdbscan"
    assert p["hdbscan_min_cluster_size"] == config.regroupement.min_cluster_size


def test_config_invalide(tmp_path):
    (tmp_path / "c.yaml").write_text("version: 1\n", encoding="utf-8")
    with pytest.raises(themes.ConfigInvalideError):
        themes.charger_config(tmp_path / "c.yaml")


def test_hash_config_suit_le_fichier(tmp_path, config):
    copie = tmp_path / "clustering.yaml"
    copie.write_bytes(CONFIG.read_bytes())
    (tmp_path / "mots_vides_fr.txt").write_bytes((CONFIG.parent / "mots_vides_fr.txt").read_bytes())
    assert themes.charger_config(copie).hash == config.hash
    copie.write_text(CONFIG.read_text(encoding="utf-8").replace("min_samples: 2", "min_samples: 3"))
    autre = themes.charger_config(copie)
    assert autre.hash != config.hash
    assert autre.regroupement.min_samples == 3


def test_regroupe_les_deux_sujets(resultat):
    articles, _, _, r = resultat
    par_id = dict(zip([a.id for a in articles], r.etiquettes, strict=True))
    budget = {par_id[i] for i in ("a01", "a02", "a03", "a04")}
    tempete = {par_id[i] for i in ("a05", "a06", "a07", "a08")}
    assert len(budget) == 1 and len(tempete) == 1
    assert budget != tempete
    assert themes.BRUIT not in budget | tempete
    assert par_id["a09"] == themes.BRUIT and par_id["a10"] == themes.BRUIT


def test_nomme_par_mots_discriminants(config, resultat):
    articles, textes, _, r = resultat
    noms = themes.nommer(textes, r.etiquettes, config.nommage, config.mots_vides)
    assert themes.BRUIT not in noms
    tous = {e: set(m) for e, m in noms.items()}
    assert any("budget" in m for m in tous.values())
    assert any("tempête" in m for m in tous.values())
    for m in noms.values():
        assert len(m) <= config.nommage.nb_mots_cles
        assert not set(m) & config.mots_vides
    assert (
        themes.nom_theme(["budget", "déficit", "finances", "loi"], 3)
        == "budget · déficit · finances"
    )


def test_metriques(resultat):
    _, _, vecteurs, r = resultat
    m = themes.metriques(vecteurs, r.etiquettes)
    assert m["nb_articles"] == 10
    assert m["nb_themes"] == 2
    assert m["taille_mediane"] == 4
    assert m["part_bruit"] == pytest.approx(0.2)
    assert m["silhouette"] is not None and 0 < m["silhouette"] <= 1


def test_trop_peu_d_articles_tout_en_bruit():
    r = themes.regrouper(np.eye(2, dtype=np.float32), themes.ParamsRegroupement())
    assert r.etiquettes == [themes.BRUIT, themes.BRUIT]
    m = themes.metriques(np.eye(2, dtype=np.float32), r.etiquettes)
    assert m["nb_themes"] == 0 and m["part_bruit"] == 1 and m["silhouette"] is None
    assert themes.metriques(np.zeros((0, 3), dtype=np.float32), [])["part_bruit"] == 0


def test_hash_entree_ne_depend_pas_de_l_ordre():
    articles = articles_10()
    assert themes.hash_entree(articles) == themes.hash_entree(list(reversed(articles)))
    assert themes.hash_entree(articles) != themes.hash_entree(articles[:-1])


def test_texte_article():
    assert texte_article("Titre", "Extrait.") == "Titre. Extrait."
    assert texte_article("Titre ?", "Extrait.") == "Titre ? Extrait."
    assert texte_article(" Titre ", "") == "Titre"
