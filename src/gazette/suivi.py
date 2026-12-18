"""Traçage des runs dans MLflow : paramètres, métriques, artefacts (TD 5).

Le serveur MLflow tourne dans le Compose (service `mlflow`, http://localhost:5000) ; les
tâches Airflow lui parlent via MLFLOW_TRACKING_URI=http://mlflow:5000 ; depuis le PC, c'est
http://localhost:5000. Pas de run sans traçage : sans cette variable, la commande s'arrête.

`Suivi` est l'interface dont le pipeline a besoin : les tests en donnent une version en
mémoire, sans serveur.
"""

import logging
import os
from pathlib import Path
from typing import Protocol

log = logging.getLogger("gazette.suivi")

EXPERIENCE = "themes-du-jour"


class SuiviIndisponibleError(Exception):
    """Pas de serveur MLflow configuré."""


class Suivi(Protocol):
    def demarrer(self, nom: str) -> str:
        """Ouvre un run et renvoie son identifiant."""
        ...

    def parametres(self, valeurs: dict[str, str | int | float]) -> None: ...

    def etiquettes(self, valeurs: dict[str, str]) -> None: ...

    def metriques(self, valeurs: dict[str, float]) -> None: ...

    def artefacts(self, dossier: Path) -> None:
        """Joint au run tous les fichiers d'un dossier."""
        ...

    def terminer(self, reussi: bool) -> None: ...

    def annoter(self, run_id: str, metriques: dict[str, float], etiquettes: dict[str, str]) -> None:
        """Ajoute des métriques et des étiquettes à un run déjà terminé (relecture, TD 6)."""
        ...


class SuiviMlflow:
    def __init__(self, tracking_uri: str | None = None, experience: str = EXPERIENCE) -> None:
        import mlflow

        self._mlflow = mlflow
        uri = tracking_uri or os.environ.get("MLFLOW_TRACKING_URI")
        if not uri:
            raise SuiviIndisponibleError(
                "MLFLOW_TRACKING_URI n'est pas définie (ex. http://localhost:5000) : "
                "un run de thèmes doit être tracé"
            )
        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(experience)
        log.info("runs tracés dans MLflow : %s (expérience %s)", uri, experience)

    def demarrer(self, nom: str) -> str:
        run = self._mlflow.start_run(run_name=nom)
        return str(run.info.run_id)

    def parametres(self, valeurs: dict[str, str | int | float]) -> None:
        self._mlflow.log_params(valeurs)

    def etiquettes(self, valeurs: dict[str, str]) -> None:
        self._mlflow.set_tags(valeurs)

    def metriques(self, valeurs: dict[str, float]) -> None:
        self._mlflow.log_metrics(valeurs)

    def artefacts(self, dossier: Path) -> None:
        self._mlflow.log_artifacts(str(dossier))

    def terminer(self, reussi: bool) -> None:
        self._mlflow.end_run(status="FINISHED" if reussi else "FAILED")

    def annoter(self, run_id: str, metriques: dict[str, float], etiquettes: dict[str, str]) -> None:
        client = self._mlflow.MlflowClient()
        for cle, valeur in metriques.items():
            client.log_metric(run_id, cle, valeur)
        for cle, texte in etiquettes.items():
            client.set_tag(run_id, cle, texte)
