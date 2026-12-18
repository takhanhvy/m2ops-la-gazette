"""Le vrai modèle d'embeddings sur les dix articles de la fixture.

Lent (chargement du modèle) et demande le modèle en local ou le réseau : lancé seulement si
GAZETTE_TEST_MODELE=1 (dans l'image Airflow, où le modèle est déjà téléchargé, et dans la CI).
"""

import os

import numpy as np
import pytest

from gazette.embeddings import EncodeurST, texte_article
from gazette.themes import charger_config
from tests.conftest import RACINE
from tests.outils_themes import articles_10

pytestmark = pytest.mark.skipif(
    os.environ.get("GAZETTE_TEST_MODELE") != "1", reason="GAZETTE_TEST_MODELE=1 pour ce test"
)


def test_dix_articles_avec_le_vrai_modele():
    config = charger_config(RACINE / "config" / "clustering.yaml")
    encodeur = EncodeurST(config.modele, config.revision)
    articles = articles_10()
    v = encodeur.encoder([texte_article(a.titre, a.extrait) for a in articles])
    assert v.shape == (10, 384)
    assert np.allclose(np.linalg.norm(v, axis=1), 1, atol=1e-3)
    sim = v @ v.T
    budget, tempete = slice(0, 4), slice(4, 8)
    # Deux articles du même sujet sont plus proches que deux articles de sujets différents.
    assert sim[budget, budget].mean() > sim[budget, tempete].mean() + 0.2
    assert sim[tempete, tempete].mean() > sim[budget, tempete].mean() + 0.2
