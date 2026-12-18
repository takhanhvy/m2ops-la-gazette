"""Doublures pour les tests des thèmes : un encodeur déterministe, un suivi en mémoire, et
(TD 6) des configurations de test et un passage du pipeline."""

import hashlib
import json
import re
from pathlib import Path

import numpy as np

from gazette import deploiement, themes
from gazette.evaluation import ConfigEvaluation, Seuils
from gazette.modeles import Article
from gazette.themes import mots
from tests.conftest import MAINTENANT, RACINE

FIXTURE = RACINE / "tests" / "fixtures" / "articles_10.json"


def articles_10(publie_le=None) -> list[Article]:
    """Dix articles fictifs : 4 sur le budget, 4 sur une tempête, 2 isolés."""
    return [
        Article(
            id=d["id"],
            source=d["source"],
            lien=f"https://exemple.fr/{d['id']}",
            titre=d["titre"],
            titre_cle=d["titre"].lower(),
            extrait=d["extrait"],
            publie_le=publie_le,
            rubrique=None,
        )
        for d in json.loads(FIXTURE.read_text(encoding="utf-8"))
    ]


class FauxEncodeur:
    """Sac de mots haché sur 2048 dimensions, normalisé : deux textes qui partagent des mots
    ont des vecteurs proches. Compte les textes qu'on lui fait encoder (test du cache)."""

    modele = "faux/sac-de-mots"
    revision = "v1"

    def __init__(self, mots_vides=frozenset()) -> None:
        self.mots_vides = mots_vides
        self.encodes = 0

    def encoder(self, textes):
        self.encodes += len(textes)
        sortie = np.zeros((len(textes), 2048), dtype=np.float32)
        for i, texte in enumerate(textes):
            for mot in mots(texte, self.mots_vides):
                case = int(hashlib.md5(mot.encode()).hexdigest(), 16) % 2048  # noqa: S324
                sortie[i, case] += 1
            norme = np.linalg.norm(sortie[i])
            if norme:
                sortie[i] /= norme
        return sortie


class FauxSuivi:
    """Garde en mémoire ce qu'un run envoie à MLflow."""

    def __init__(self) -> None:
        self.runs: list[dict] = []

    def demarrer(self, nom):
        self.runs.append({"nom": nom, "params": {}, "tags": {}, "metriques": {}, "fichiers": {}})
        return f"run{len(self.runs):03d}"

    def parametres(self, valeurs):
        self.runs[-1]["params"].update(valeurs)

    def etiquettes(self, valeurs):
        self.runs[-1]["tags"].update(valeurs)

    def metriques(self, valeurs):
        self.runs[-1]["metriques"].update(valeurs)

    def artefacts(self, dossier: Path):
        for f in dossier.iterdir():
            self.runs[-1]["fichiers"][f.name] = f.read_text(encoding="utf-8")

    def terminer(self, reussi):
        self.runs[-1]["reussi"] = reussi

    def annoter(self, run_id, metriques, etiquettes):
        self.annotations = getattr(self, "annotations", [])
        self.annotations.append((run_id, metriques, etiquettes))


YAML = (RACINE / "config" / "clustering.yaml").read_text(encoding="utf-8")
MOTS = (RACINE / "config" / "mots_vides_fr.txt").read_text(encoding="utf-8")
# Sur dix articles : 2 thèmes de 4 et 2 articles en bruit. Seuils adaptés à cette taille.
EVALUATION = ConfigEvaluation(
    "test",
    "0" * 64,
    Seuils(nb_articles_min=5, nb_themes_min=2, part_plus_gros_theme_max=0.6, silhouette_min=0.0),
)


def config(version: str, min_cluster_size: int = 3) -> themes.Config:
    texte = re.sub(r'^version: ".*"$', f'version: "{version}"', YAML, flags=re.M).replace(
        "min_cluster_size: 4", f"min_cluster_size: {min_cluster_size}"
    )
    return themes.config_depuis_textes(texte, MOTS, f"test:{version}")


SUIVI: list[FauxSuivi] = []  # remis à neuf avant chaque test (conftest.suivi_partage)


def passage(url, conf, suivi=None, quand=MAINTENANT, par_qui="pipeline"):
    return deploiement.passage(
        url,
        conf,
        lambda c: FauxEncodeur(c.mots_vides),
        suivi or SUIVI[0],
        EVALUATION,
        par_qui=par_qui,
        maintenant=quand,
    )
