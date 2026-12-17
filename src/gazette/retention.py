"""Rétention et conformité des items bruts (voir docs/donnees.md, « Rétention »).

- Les items bruts de plus de 90 jours (réglable) sont supprimés : lignes de articles_bruts
  (et, par cascade, leurs lignes articles_propres et rejets) et fichiers articles_bruts/.
- Les fichiers JSON plus récents sont débarrassés des champs personnels (auteurs, crédits
  photo) qu'une ancienne version de la collecte avait pu garder.

Lancé une fois par jour par Airflow (DAG `retention`), ou à la main : `gazette retention`.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from gazette import db
from gazette.collecte import CHAMPS_PERSONNELS
from gazette.controles import ecrire_atomique

log = logging.getLogger("gazette.retention")


def nettoyer_fichier(chemin: Path) -> bool:
    """Retire les champs personnels du payload d'un fichier ; True s'il a été réécrit."""
    document = json.loads(chemin.read_text(encoding="utf-8"))
    payload = document.get("payload") or {}
    a_retirer = CHAMPS_PERSONNELS & payload.keys()
    if not a_retirer:
        return False
    for cle in a_retirer:
        del payload[cle]
    ecrire_atomique(chemin, json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return True


def purger_fichiers(dossier: Path, avant: datetime) -> tuple[int, int]:
    """(supprimés, anonymisés). Un fichier est daté par son champ recupere_le."""
    supprimes = anonymises = 0
    for chemin in sorted(dossier.glob("*/*.json")):
        try:
            document = json.loads(chemin.read_text(encoding="utf-8"))
            recupere_le = datetime.fromisoformat(document["recupere_le"])
        except (ValueError, KeyError, OSError) as e:
            log.warning("fichier illisible ignoré : %s (%s)", chemin, e)
            continue
        if recupere_le < avant:
            chemin.unlink()
            supprimes += 1
        elif nettoyer_fichier(chemin):
            anonymises += 1
    return supprimes, anonymises


def executer(database_url: str, dossier: Path, jours: int) -> dict[str, int]:
    avant = datetime.now(UTC) - timedelta(days=jours)
    lignes = db.purger_bruts(database_url, avant)
    supprimes, anonymises = purger_fichiers(dossier, avant) if dossier.exists() else (0, 0)
    log.info(
        "retention jours=%d lignes_supprimees=%d fichiers_supprimes=%d fichiers_anonymises=%d",
        jours,
        lignes,
        supprimes,
        anonymises,
    )
    return {"lignes": lignes, "fichiers_supprimes": supprimes, "fichiers_anonymises": anonymises}
