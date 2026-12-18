"""Relecture humaine d'un échantillon (TD 6) : dix articles classés, sont-ils bien placés ?

Les métriques internes ne disent pas si un thème a du sens. Une fois de temps en temps (et à
chaque nouvelle version), un humain relit un échantillon :

    gazette relecture tirer               -> relectures/relecture-<run>.csv, colonne bien_place vide
    (remplir bien_place par oui / non, et un commentaire si besoin)
    gazette relecture importer <fichier>  -> table relectures, métriques sur le run dans MLflow

Sous le seuil de config/evaluation.yaml (7 sur 10), le run passe en « revue ».
"""

import csv
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gazette import db
from gazette.evaluation import Relecture
from gazette.suivi import Suivi

COLONNES = [
    "run_id",
    "article_id",
    "source",
    "titre",
    "theme",
    "mots_cles",
    "bien_place",
    "commentaire",
]
OUI = {"oui", "o", "1", "x", "vrai", "yes", "y"}
NON = {"non", "n", "0", "faux", "no"}


class RelectureInvalideError(Exception):
    """Fichier de relecture incomplet ou mal rempli."""


def tirer(
    database_url: str, run_id: str, taille: int, graine: int | None = None
) -> list[tuple[Any, ...]]:
    """Un échantillon aléatoire d'articles classés du run (pas le bruit : on juge les thèmes)."""
    classes = db.articles_classes(database_url, run_id)
    return random.Random(graine).sample(classes, min(taille, len(classes)))  # noqa: S311


def ecrire(chemin: Path, run_id: str, echantillon: list[tuple[Any, ...]]) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig : le fichier s'ouvre avec les bons accents dans Excel.
    with chemin.open("w", encoding="utf-8-sig", newline="") as f:
        ecrivain = csv.writer(f, delimiter=";")
        ecrivain.writerow(COLONNES)
        for article_id, source, titre, theme, mots_cles in echantillon:
            ecrivain.writerow(
                [run_id, article_id, source, titre, theme, ", ".join(mots_cles), "", ""]
            )


@dataclass(frozen=True)
class Jugement:
    article_id: str
    theme: str
    bien_place: bool
    commentaire: str | None


def lire(chemin: Path) -> tuple[str, list[Jugement]]:
    """Lit un fichier rempli : (run relu, jugements). Refuse une ligne sans réponse claire
    (oui / non) et un fichier qui mélange plusieurs runs."""
    with chemin.open(encoding="utf-8-sig", newline="") as f:
        echantillon = f.read(2048)
        f.seek(0)
        dialecte = csv.Sniffer().sniff(echantillon, delimiters=";,")
        lignes = list(csv.DictReader(f, dialect=dialecte))
    if not lignes:
        raise RelectureInvalideError(f"{chemin} : aucune ligne")
    jugements = []
    for numero, ligne in enumerate(lignes, start=2):
        reponse = (ligne.get("bien_place") or "").strip().lower()
        if reponse not in OUI | NON:
            raise RelectureInvalideError(
                f"{chemin}, ligne {numero} : bien_place doit valoir oui ou non (lu : {reponse!r})"
            )
        jugements.append(
            Jugement(
                article_id=(ligne.get("article_id") or "").strip(),
                theme=(ligne.get("theme") or "").strip(),
                bien_place=reponse in OUI,
                commentaire=(ligne.get("commentaire") or "").strip() or None,
            )
        )
    runs = {(ligne.get("run_id") or "").strip() for ligne in lignes}
    if len(runs) != 1 or "" in runs:
        raise RelectureInvalideError(f"{chemin} : un seul run_id attendu, lu {sorted(runs)}")
    return runs.pop(), jugements


@dataclass(frozen=True)
class Bilan:
    run_id: str
    bien_places: int
    total: int
    minimum: int
    sous_le_seuil: bool


def importer(
    database_url: str,
    run_id: str,
    jugements: list[Jugement],
    regles: Relecture,
    relu_par: str,
    suivi: Suivi | None,
) -> Bilan:
    """Enregistre la relecture en base (et sur le run dans MLflow si `suivi` est donné).
    Le minimum est ramené à la taille de l'échantillon (7 sur 10 -> 4 sur 5, arrondi au-dessus)."""
    total = len(jugements)
    bien = sum(j.bien_place for j in jugements)
    minimum = -(-regles.bien_places_min * total // regles.taille_echantillon)
    sous = bien < minimum
    db.enregistrer_relecture(
        database_url,
        run_id,
        [(j.article_id, j.theme, j.bien_place, j.commentaire) for j in jugements],
        relu_par,
        f"relecture : {bien}/{total} bien placés < {minimum}" if sous else None,
    )
    if suivi is not None:
        suivi.annoter(
            run_id,
            {"relecture_bien_places": float(bien), "relecture_taille": float(total)},
            {"relecture_par": relu_par, "relecture": "sous le seuil" if sous else "ok"},
        )
    return Bilan(run_id, bien, total, minimum, sous)
