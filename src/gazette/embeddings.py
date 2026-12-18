"""Vectorisation des articles propres : titre + extrait -> un vecteur, avec un cache en base.

Le modèle (sentence-transformers, multilingue, sur CPU) n'est chargé que s'il reste des
articles à vectoriser : un passage où tout est déjà en cache ne le charge pas.
"""

import hashlib
import logging
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import numpy.typing as npt

from gazette import db
from gazette.modeles import Article

log = logging.getLogger("gazette.embeddings")

Matrice = npt.NDArray[np.float32]


def texte_article(titre: str, extrait: str) -> str:
    """Le texte vectorisé : le titre, puis l'extrait s'il y en a un."""
    titre, extrait = titre.strip(), extrait.strip()
    if not extrait:
        return titre
    return (
        f"{titre}. {extrait}" if not titre.endswith((".", "!", "?", "…")) else f"{titre} {extrait}"
    )


def hash_texte(texte: str) -> str:
    return hashlib.sha256(texte.encode("utf-8")).hexdigest()


class Encodeur(Protocol):
    """Ce dont la vectorisation a besoin : un nom de modèle, sa révision, et `encoder`."""

    modele: str
    revision: str

    def encoder(self, textes: list[str]) -> Matrice:
        """Une ligne par texte, vecteurs de norme 1."""
        ...


class EncodeurST:
    """Le vrai modèle, via sentence-transformers (chargé au premier appel d'`encoder`)."""

    def __init__(self, modele: str, revision: str, taille_lot: int = 64) -> None:
        self.modele = modele
        self.revision = revision
        self.taille_lot = taille_lot
        self._st: object | None = None

    def _charger(self) -> object:
        if self._st is None:
            from sentence_transformers import SentenceTransformer

            log.info("chargement du modèle %s (révision %s)", self.modele, self.revision)
            self._st = SentenceTransformer(self.modele, revision=self.revision, device="cpu")
        return self._st

    def encoder(self, textes: list[str]) -> Matrice:
        modele = self._charger()
        vecteurs = modele.encode(  # type: ignore[attr-defined]
            textes,
            batch_size=self.taille_lot,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return np.asarray(vecteurs, dtype=np.float32)


@dataclass(frozen=True)
class Vectorisation:
    vecteurs: Matrice  # une ligne par article, dans l'ordre des articles donnés
    calcules: int  # vecteurs calculés pendant ce passage
    en_cache: int  # vecteurs relus dans la table embeddings


def vectoriser(database_url: str, articles: list[Article], encodeur: Encodeur) -> Vectorisation:
    """Renvoie le vecteur de chaque article : relu dans le cache s'il existe pour ce modèle,
    cette révision et ce texte ; sinon calculé, puis écrit dans le cache."""
    textes = [texte_article(a.titre, a.extrait) for a in articles]
    hashes = [hash_texte(t) for t in textes]
    cache = db.lire_embeddings(
        database_url, [a.id for a in articles], encodeur.modele, encodeur.revision
    )
    manquants = [
        i
        for i, (a, h) in enumerate(zip(articles, hashes, strict=True))
        if cache.get(a.id, ("",))[0] != h
    ]
    nouveaux: dict[str, list[float]] = {}
    if manquants:
        calcules = encodeur.encoder([textes[i] for i in manquants])
        lignes = []
        for i, vecteur in zip(manquants, calcules, strict=True):
            nouveaux[articles[i].id] = vecteur.tolist()
            lignes.append((articles[i].id, hashes[i], vecteur.tolist()))
        db.ecrire_embeddings(database_url, encodeur.modele, encodeur.revision, lignes)
    vecteurs = [nouveaux[a.id] if a.id in nouveaux else cache[a.id][1] for a in articles]
    dimension = len(vecteurs[0]) if vecteurs else 0
    matrice = np.asarray(vecteurs, dtype=np.float32).reshape(len(articles), dimension)
    log.info(
        "vectorisation : %d articles, %d calculés, %d relus dans le cache",
        len(articles),
        len(manquants),
        len(articles) - len(manquants),
    )
    return Vectorisation(matrice, calcules=len(manquants), en_cache=len(articles) - len(manquants))
