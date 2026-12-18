"""Un passage de `gazette themes` (TD 6) : inscrire, évaluer, promouvoir, puis faire tourner la
version en service.

1. La configuration du fichier (config/clustering.yaml, arrivée par un merge sur main) est
   inscrite au registre si son empreinte est nouvelle : elle devient « candidat ».
2. S'il y a une candidate, elle tourne sur les données du moment (run « candidat ») :
   - pas recalée -> elle est promue : elle devient la version en service, son run publie les
     thèmes, et le passage s'arrête là ;
   - recalée (ou run en échec) -> elle est marquée « recalee » et ne sera pas réessayée.
3. Sinon, la version en service (lue dans le registre, pas dans le fichier) tourne et publie.

Le fichier propose, le registre dispose : après un retour arrière, le fichier plus récent
(déjà connu du registre) ne revient pas tout seul en service.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from gazette import registre, themes
from gazette.embeddings import Encodeur
from gazette.evaluation import ConfigEvaluation
from gazette.suivi import Suivi

log = logging.getLogger("gazette.deploiement")


class AucuneVersionError(Exception):
    """Pas de version en service : rien ne peut publier de thèmes."""


def passage(
    database_url: str,
    config_fichier: themes.Config,
    fabrique_encodeur: Callable[[themes.Config], Encodeur],
    suivi: Suivi,
    evaluation: ConfigEvaluation,
    par_qui: str = "pipeline",
    maintenant: datetime | None = None,
) -> list[dict[str, Any]]:
    """Renvoie le résumé de chaque run lancé (candidat et/ou production), dans l'ordre."""
    maintenant = maintenant or datetime.now(UTC)
    try:
        registre.inscrire(database_url, config_fichier, par_qui=f"{par_qui} (fichier)")
    except registre.RegistreError as e:
        # On n'arrête pas l'édition pour autant : la version en service continue de tourner.
        log.error("%s", e)

    runs: list[dict[str, Any]] = []
    candidate = registre.config_candidate(database_url)
    if candidate is not None:
        log.info("évaluation de la version candidate %s", candidate.version)
        try:
            resume = themes.executer(
                database_url,
                candidate,
                fabrique_encodeur(candidate),
                suivi,
                maintenant,
                evaluation=evaluation,
                role="candidat",
            )
        except Exception as e:  # le run est déjà marqué en échec ; la candidate est écartée
            log.exception("run de la candidate %s en échec", candidate.version)
            registre.recaler(database_url, candidate.version, par_qui, f"run en échec : {e!r}")
        else:
            runs.append(resume)
            if resume["verdict"] == "recale":
                registre.recaler(
                    database_url,
                    candidate.version,
                    par_qui,
                    "évaluation : " + " ; ".join(resume["motifs"]),
                    resume["run_id"],
                )
            else:
                registre.promouvoir(
                    database_url,
                    candidate.version,
                    par_qui,
                    f"évaluation {resume['verdict']} sur {resume['nb_articles']} articles",
                    run_id=resume["run_id"],
                )
                return runs  # le run de la candidate a publié les thèmes

    production = registre.config_production(database_url)
    if production is None:
        raise AucuneVersionError(
            "aucune version en service dans le registre (la première candidate a été recalée ?) : "
            "corriger config/clustering.yaml ou `gazette version promouvoir <version> --forcer`"
        )
    runs.append(
        themes.executer(
            database_url,
            production,
            fabrique_encodeur(production),
            suivi,
            maintenant,
            evaluation=evaluation,
            role="production",
        )
    )
    return runs
