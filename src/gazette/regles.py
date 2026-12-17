"""Règles d'exclusion : chargées depuis regles.toml, appliquées à un article normalisé.

Une règle = un identifiant (R04_publi…), une description, et un type qui dit comment elle
décide. `juger` essaie les règles dans l'ordre du fichier et renvoie la première qui
s'applique (ou None : l'article est gardé).
"""

import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

from gazette.modeles import Article, Verdict
from gazette.normalisation import MOJIBAKE, chemin_lien, date_du_lien, jaccard, mots

TYPES = {
    "motif",
    "titre_invalide",
    "encodage",
    "date_future",
    "resume_vide_question",
    "doublon_exact",
    "doublon_proche",
}
CHAMPS = {"titre", "resume", "lien", "rubrique"}


class ReglesInvalidesError(ValueError):
    """regles.toml est mal écrit (id en double, type inconnu, regex invalide…)."""


@dataclass(frozen=True)
class Regle:
    id: str
    type: str
    description: str
    pourquoi: str
    exemple: str
    champs: tuple[str, ...] = ()
    motif: re.Pattern[str] | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Jeu:
    """L'ensemble des règles chargées, avec la version du fichier (notée à chaque passage)."""

    version: str
    regles: tuple[Regle, ...]

    @property
    def ids(self) -> list[str]:
        return [r.id for r in self.regles]

    def regle(self, id_: str) -> Regle:
        return next(r for r in self.regles if r.id == id_)


def charger(chemin: Path | None = None) -> Jeu:
    """Lit regles.toml (celui du paquet par défaut) et vérifie chaque règle."""
    if chemin is None:
        texte = (resources.files("gazette") / "regles.toml").read_text(encoding="utf-8")
    else:
        texte = chemin.read_text(encoding="utf-8")
    donnees = tomllib.loads(texte)
    regles = []
    vus: set[str] = set()
    for brute in donnees.get("regle", []):
        id_ = brute.get("id", "")
        if not re.fullmatch(r"R\d\d_[a-z_]+", id_):
            raise ReglesInvalidesError(f"identifiant invalide : {id_!r} (attendu Rnn_nom)")
        if id_ in vus:
            raise ReglesInvalidesError(f"identifiant en double : {id_}")
        vus.add(id_)
        type_ = brute.get("type")
        if type_ not in TYPES:
            raise ReglesInvalidesError(f"{id_} : type inconnu {type_!r}")
        champs = tuple(brute.get("champs", ()))
        if not set(champs) <= CHAMPS:
            raise ReglesInvalidesError(f"{id_} : champs inconnus {set(champs) - CHAMPS}")
        motif = None
        if "motif" in brute:
            try:
                motif = re.compile(brute["motif"], re.IGNORECASE)
            except re.error as e:
                raise ReglesInvalidesError(f"{id_} : motif invalide ({e})") from e
        if type_ == "motif" and (motif is None or not champs):
            raise ReglesInvalidesError(f"{id_} : une règle « motif » demande motif et champs")
        connus = {"id", "type", "description", "pourquoi", "exemple", "champs", "motif"}
        regles.append(
            Regle(
                id=id_,
                type=type_,
                description=brute.get("description", ""),
                pourquoi=brute.get("pourquoi", ""),
                exemple=brute.get("exemple", ""),
                champs=champs,
                motif=motif,
                params={k: v for k, v in brute.items() if k not in connus},
            )
        )
    if not regles:
        raise ReglesInvalidesError("aucune règle")
    return Jeu(version=str(donnees.get("version", "?")), regles=tuple(regles))


class Deja:
    """Les articles déjà gardés (en base depuis quelques jours, plus ceux du passage en cours),
    indexés pour repérer les doublons."""

    def __init__(self) -> None:
        self.par_chemin: dict[str, str] = {}
        self.par_cle: dict[str, str] = {}
        self.mots: list[tuple[str, set[str]]] = []  # (id, mots du titre)

    def ajouter(self, article: Article) -> None:
        self.par_chemin.setdefault(chemin_lien(article.lien), article.id)
        self.par_cle.setdefault(article.titre_cle, article.id)
        self.mots.append((article.id, mots(article.titre_cle)))


def _court(texte: str, n: int = 80) -> str:
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def _appliquer(regle: Regle, a: Article, maintenant: datetime, deja: Deja) -> Verdict | None:
    p = regle.params
    if regle.type == "motif":
        if regle.motif is None:  # impossible : vérifié au chargement
            return None
        valeurs = {"titre": a.titre, "resume": a.extrait, "lien": a.lien, "rubrique": a.rubrique}
        for champ in regle.champs:
            m = regle.motif.search(valeurs[champ] or "")
            if m:
                return Verdict(regle.id, f"{champ} : « {m.group(0)} »")
        return None

    if regle.type == "titre_invalide":
        if not a.titre:
            return Verdict(regle.id, "titre vide")
        if regle.motif and (m := regle.motif.search(a.titre)):
            return Verdict(regle.id, f"gabarit non rempli : « {m.group(0)} »")
        if len(a.titre.split()) < int(p.get("min_mots", 3)):
            return Verdict(regle.id, f"titre trop court : « {a.titre} »")
        return None

    if regle.type == "encodage":
        for champ, valeur in (("titre", a.titre), ("resume", a.extrait)):
            if m := MOJIBAKE.search(valeur):
                return Verdict(regle.id, f"{champ} : « {m.group(0)} »")
        return None

    if regle.type == "date_future":
        limite = maintenant + timedelta(hours=float(p.get("tolerance_heures", 2)))
        if a.publie_le and a.publie_le > limite:
            return Verdict(regle.id, f"publie_le {a.publie_le:%Y-%m-%d %H:%M} UTC")
        date_lien = date_du_lien(a.lien)
        # La date du lien n'a pas d'heure : on la compare au lendemain.
        if date_lien and date_lien > limite + timedelta(days=1):
            return Verdict(regle.id, f"date du lien {date_lien:%Y-%m-%d}")
        return None

    if regle.type == "resume_vide_question":
        if not a.extrait and a.titre.rstrip().endswith("?"):
            return Verdict(regle.id, "résumé vide et titre en question")
        return None

    if regle.type == "doublon_exact":
        chemin = chemin_lien(a.lien)
        if chemin and chemin in deja.par_chemin:
            return Verdict(regle.id, f"même chemin {_court(chemin)}", deja.par_chemin[chemin])
        if a.titre_cle in deja.par_cle:
            return Verdict(regle.id, "même titre normalisé", deja.par_cle[a.titre_cle])
        return None

    if regle.type == "doublon_proche":
        seuil = float(p.get("seuil", 0.7))
        min_mots = int(p.get("min_mots", 5))
        les_miens = mots(a.titre_cle)
        if len(les_miens) < min_mots:
            return None
        meilleur: tuple[float, str] | None = None
        for id_, autres in deja.mots:
            if len(autres) < min_mots:
                continue
            score = jaccard(les_miens, autres)
            if score >= seuil and (meilleur is None or score > meilleur[0]):
                meilleur = (score, id_)
        if meilleur:
            return Verdict(regle.id, f"Jaccard {meilleur[0]:.2f}", meilleur[1])
        return None

    raise ReglesInvalidesError(f"type non géré : {regle.type}")  # pragma: no cover


def juger(jeu: Jeu, article: Article, maintenant: datetime, deja: Deja) -> Verdict | None:
    """La première règle qui écarte l'article, ou None s'il est gardé."""
    for regle in jeu.regles:
        verdict = _appliquer(regle, article, maintenant, deja)
        if verdict:
            return verdict
    return None
