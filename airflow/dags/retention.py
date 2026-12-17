"""DAG « retention » : chaque nuit, applique la durée de conservation des items bruts.

Supprime les items bruts de plus de 90 jours (GAZETTE_RETENTION_JOURS) dans la base et dans
articles_bruts/, et retire les champs personnels des fichiers restants. Voir docs/donnees.md.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

GAZETTE = "/opt/gazette/venv/bin/gazette"

with DAG(
    dag_id="retention",
    description="Rétention des items bruts (90 jours) et conformité",
    schedule="30 3 * * *",  # chaque nuit à 3 h 30 (heure de Paris), hors des heures de collecte
    start_date=datetime(2026, 12, 1),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=5)},
    tags=["td4", "conformite"],
    doc_md=__doc__,
) as dag:
    BashOperator(task_id="retention", bash_command=f"{GAZETTE} retention")
