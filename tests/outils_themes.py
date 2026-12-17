"""Doublures pour les tests des thèmes : un encodeur déterministe et un suivi en mémoire."""

import hashlib
import json
from pathlib import Path

import numpy as np

from gazette.modeles import Article
from gazette.themes import mots
from tests.conftest import RACINE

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
