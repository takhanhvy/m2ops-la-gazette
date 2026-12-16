"""DAG « collecte » : toutes les 30 minutes, lit les flux RSS actifs et remplit articles_bruts.

Chaque tâche appelle la commande `gazette`, installée dans l'image Airflow (airflow/Dockerfile).
La base de La gazette est donnée par la variable d'environnement DATABASE_URL des conteneurs.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

GAZETTE = "/opt/gazette/venv/bin/gazette"

with DAG(
    dag_id="collecte",
    description="Collecte des flux RSS vers articles_bruts, toutes les 30 min",
    schedule="*/30 * * * *",  # cron : aux minutes 0 et 30 de chaque heure (heure de Paris)
    start_date=datetime(2026, 12, 1),
    catchup=False,  # pas de rattrapage des créneaux passés : un flux ne garde pas son historique
    max_active_runs=1,  # jamais deux collectes en même temps
    default_args={
        "retries": 1,  # une nouvelle tentative si la tâche échoue (réseau coupé, base absente)
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=20),  # 8 sources x 3 essais au pire
    },
    tags=["td3", "collecte"],
    doc_md=__doc__,
) as dag:
    # 1. Met le schéma de la base à jour (migrations versionnées, sans effet si déjà fait).
    migrer = BashOperator(
        task_id="migrer",
        bash_command=f"{GAZETTE} migrate",
    )

    # 2. Synchronise la table sources avec sources.csv (idempotent) : activer ou retirer
    #    une source se fait dans le CSV, pas à la main dans la base.
    charger_sources = BashOperator(
        task_id="charger_sources",
        bash_command=f"{GAZETTE} load-sources",
    )

    # 3. Collecte chaque source active et éveillée : backoff, mise en sommeil à 3 échecs,
    #    items écrits dans articles_bruts (table + fichiers JSON). Échoue seulement si
    #    aucune source n'a répondu.
    collecter = BashOperator(
        task_id="collecter",
        bash_command=f"{GAZETTE} collect",
    )

    migrer >> charger_sources >> collecter
