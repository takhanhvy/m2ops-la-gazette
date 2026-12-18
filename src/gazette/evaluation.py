"""Évaluation automatique d'un run de thèmes (TD 6) : seuils, dérive, verdict.

Il n'y a pas de vérité terrain : on juge le regroupement sur des métriques internes (part de
bruit, silhouette, taille du plus gros thème, nombre de thèmes), sur leur évolution d'un jour à
l'autre (dérive) et sur une relecture humaine d'un échantillon. Les seuils sont dans
config/evaluation.yaml ; ce module ne touche pas à la base : il reçoit des chiffres et rend
un verdict avec ses motifs, lisibles par un humain.
"""

import hashlib
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml

Verdict = Literal["accepte", "revue", "recale"]


class EvaluationInvalideError(Exception):
    """config/evaluation.yaml absent ou incomplet."""


@dataclass(frozen=True)
class Seuils:
    nb_articles_min: int = 50
    part_bruit_max: float = 0.65
    silhouette_min: float = 0.15
    part_plus_gros_theme_max: float = 0.15
    nb_themes_min: int = 5
    nb_themes_max: int = 60


@dataclass(frozen=True)
class Derive:
    jours_consecutifs: int = 2
    silhouette_min: float = 0.22
    part_bruit_max: float = 0.55
    nb_themes_ecart_max: float = 0.5
    jours_reference: int = 7


@dataclass(frozen=True)
class Relecture:
    taille_echantillon: int = 10
    bien_places_min: int = 7


@dataclass(frozen=True)
class ConfigEvaluation:
    version: str
    hash: str
    seuils: Seuils = field(default_factory=Seuils)
    derive: Derive = field(default_factory=Derive)
    relecture: Relecture = field(default_factory=Relecture)

    def parametres(self) -> dict[str, str | int | float]:
        """Tracés dans MLflow avec chaque run : on sait avec quels seuils il a été jugé."""
        valeurs: dict[str, str | int | float] = {
            "evaluation_version": self.version,
            "evaluation_hash": self.hash[:12],
        }
        for nom, groupe in (("seuil", self.seuils), ("derive", self.derive)):
            for cle, valeur in groupe.__dict__.items():
                valeurs[f"{nom}_{cle}"] = valeur
        return valeurs


def charger_evaluation(chemin: Path) -> ConfigEvaluation:
    try:
        contenu = chemin.read_bytes()
        brut = yaml.safe_load(contenu)
        return ConfigEvaluation(
            version=str(brut["version"]),
            hash=hashlib.sha256(contenu.replace(b"\r\n", b"\n")).hexdigest(),
            seuils=Seuils(**brut["seuils"]),
            derive=Derive(**brut["derive"]),
            relecture=Relecture(**brut["relecture"]),
        )
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as e:
        raise EvaluationInvalideError(f"{chemin} : {e!r}") from e


# --- Seuils ------------------------------------------------------------------------------------


def verifier_seuils(m: dict[str, Any], s: Seuils) -> list[str]:
    """Les seuils franchis par un run (liste vide : le run passe)."""
    motifs = []
    nb_articles = int(m.get("nb_articles") or 0)
    if nb_articles < s.nb_articles_min:
        # Sur trop peu d'articles, les autres métriques ne veulent rien dire.
        return [f"{nb_articles} articles < {s.nb_articles_min}"]
    nb_themes = int(m.get("nb_themes") or 0)
    if nb_themes < s.nb_themes_min:
        motifs.append(f"{nb_themes} thèmes < {s.nb_themes_min}")
    if nb_themes > s.nb_themes_max:
        motifs.append(f"{nb_themes} thèmes > {s.nb_themes_max}")
    bruit = float(m.get("part_bruit") or 0.0)
    if bruit > s.part_bruit_max:
        motifs.append(f"bruit {bruit:.0%} > {s.part_bruit_max:.0%}")
    silhouette = m.get("silhouette")
    if silhouette is None:
        motifs.append("silhouette non calculable (moins de 2 thèmes)")
    elif silhouette < s.silhouette_min:
        motifs.append(f"silhouette {silhouette:.3f} < {s.silhouette_min}")
    gros = float(m.get("part_plus_gros_theme") or 0.0)
    if gros > s.part_plus_gros_theme_max:
        motifs.append(
            f"plus gros thème {gros:.0%} des articles classés > {s.part_plus_gros_theme_max:.0%}"
        )
    return motifs


# --- Dérive ------------------------------------------------------------------------------------


def medianes_par_jour(runs: list[tuple[date, dict[str, Any]]]) -> dict[date, dict[str, float]]:
    """{jour: médiane de chaque métrique} à partir des runs (jour, métriques)."""
    par_jour: dict[date, list[dict[str, Any]]] = {}
    for jour, m in runs:
        par_jour.setdefault(jour, []).append(m)
    resultat: dict[date, dict[str, float]] = {}
    for jour, liste in par_jour.items():
        resultat[jour] = {}
        for cle in ("silhouette", "part_bruit", "nb_themes"):
            valeurs = [float(m[cle]) for m in liste if m.get(cle) is not None]
            if valeurs:
                resultat[jour][cle] = float(statistics.median(valeurs))
    return resultat


def verifier_derive(
    m: dict[str, Any],
    aujourdhui: date,
    historique: dict[date, dict[str, float]],
    d: Derive,
) -> list[str]:
    """Les règles de dérive déclenchées : franchies par ce run ET par la médiane de chacun des
    (jours_consecutifs - 1) jours précédents. `historique` : médianes des runs en service des
    jours passés (sans aujourd'hui). Sans assez d'historique, une règle ne se déclenche pas."""
    precedents = [aujourdhui - timedelta(days=i) for i in range(1, d.jours_consecutifs)]
    if any(j not in historique for j in precedents):
        return []
    jours = [historique[j] for j in precedents]
    courant = {k: m.get(k) for k in ("silhouette", "part_bruit", "nb_themes")}
    n = d.jours_consecutifs
    motifs = []

    def tous(test: Any, cle: str) -> bool:
        valeurs = [courant.get(cle), *(j.get(cle) for j in jours)]
        return all(v is not None and test(float(v)) for v in valeurs)

    if tous(lambda v: v < d.silhouette_min, "silhouette"):
        motifs.append(f"dérive : silhouette < {d.silhouette_min} depuis {n} jours")
    if tous(lambda v: v > d.part_bruit_max, "part_bruit"):
        motifs.append(f"dérive : bruit > {d.part_bruit_max:.0%} depuis {n} jours")
    # Nombre de thèmes : comparé à la médiane des jours qui précèdent la fenêtre de n jours.
    debut = min(precedents, default=aujourdhui)
    reference = [
        historique[j]["nb_themes"]
        for j in (debut - timedelta(days=i) for i in range(1, d.jours_reference + 1))
        if j in historique and "nb_themes" in historique[j]
    ]
    if reference:
        ref = float(statistics.median(reference))
        if ref > 0 and tous(lambda v: abs(v - ref) / ref > d.nb_themes_ecart_max, "nb_themes"):
            motifs.append(
                f"dérive : nombre de thèmes à plus de {d.nb_themes_ecart_max:.0%} de la "
                f"référence ({ref:g}) depuis {n} jours"
            )
    return motifs


# --- Verdict -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Evaluation:
    verdict: Verdict
    motifs: list[str]

    def resume(self) -> str:
        return self.verdict + (" : " + " ; ".join(self.motifs) if self.motifs else "")


def evaluer(
    m: dict[str, Any],
    config: ConfigEvaluation,
    aujourdhui: date | None = None,
    historique: dict[date, dict[str, float]] | None = None,
) -> Evaluation:
    """Recalé si un seuil est franchi ; sinon revue si une règle de dérive se déclenche ;
    sinon accepté. Sans historique (en CI par exemple), la dérive n'est pas vérifiée."""
    recale = verifier_seuils(m, config.seuils)
    if recale:
        return Evaluation("recale", recale)
    if aujourdhui is not None and historique:
        derive = verifier_derive(m, aujourdhui, historique, config.derive)
        if derive:
            return Evaluation("revue", derive)
    return Evaluation("accepte", [])
