"""Lecture et validation de sources.csv, la liste des flux de presse."""

import csv
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

COLONNES = ("nom", "type", "region", "acces", "conditions", "notes", "actif")
TYPES = ("PQR", "PQN")
MIN_ACTIVES_PAR_TYPE = 4


class SourcesInvalidesError(ValueError):
    """sources.csv ne respecte pas le format attendu."""


@dataclass(frozen=True)
class Source:
    nom: str
    type: str
    region: str
    url: str
    actif: bool


def extraire_url(acces: str) -> str:
    """La colonne acces vaut par exemple « https://x.fr/rss.xml (RSS 2.0) » : on garde l'URL."""
    morceaux = acces.split()
    url = morceaux[0] if morceaux else ""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise SourcesInvalidesError(f"URL de flux invalide (https attendu) : {acces!r}")
    return url


def lire_sources(chemin: Path) -> list[Source]:
    """Lit sources.csv et lève SourcesInvalidesError à la première ligne mal formée."""
    with chemin.open(encoding="utf-8", newline="") as f:
        lecteur = csv.DictReader(f)
        if tuple(lecteur.fieldnames or ()) != COLONNES:
            raise SourcesInvalidesError(
                f"colonnes attendues {COLONNES}, reçues {lecteur.fieldnames}"
            )
        sources = []
        for numero, ligne in enumerate(lecteur, start=2):
            # Une virgule non protégée par des guillemets crée une colonne en trop (clé None).
            if None in ligne or any(v is None for v in ligne.values()):
                raise SourcesInvalidesError(f"ligne {numero} : mauvais nombre de colonnes")
            if ligne["type"] not in TYPES:
                raise SourcesInvalidesError(f"ligne {numero} : type {ligne['type']!r} inconnu")
            if ligne["actif"] not in ("oui", "non"):
                raise SourcesInvalidesError(f"ligne {numero} : actif doit valoir oui ou non")
            sources.append(
                Source(
                    nom=ligne["nom"].strip(),
                    type=ligne["type"],
                    region=ligne["region"].strip(),
                    url=extraire_url(ligne["acces"]),
                    actif=ligne["actif"] == "oui",
                )
            )
    noms = [s.nom for s in sources]
    doublons = {n for n in noms if noms.count(n) > 1}
    if doublons:
        raise SourcesInvalidesError(f"sources en double : {sorted(doublons)}")
    return sources


def verifier_couverture(sources: list[Source]) -> None:
    """Le cadrage impose au moins 4 titres de PQR et 4 de PQN actifs."""
    for type_ in TYPES:
        actives = [s for s in sources if s.actif and s.type == type_]
        if len(actives) < MIN_ACTIVES_PAR_TYPE:
            raise SourcesInvalidesError(
                f"{len(actives)} source(s) {type_} active(s), il en faut {MIN_ACTIVES_PAR_TYPE}"
            )
