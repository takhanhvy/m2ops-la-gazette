"""DAG « collecte » : toutes les 30 minutes, lit les flux RSS actifs (articles_bruts), les nettoie
(articles_propres / rejets), vérifie la qualité des données et écrit le rapport du jour.
En parallèle des contrôles, regroupe les articles des dernières 24 h en thèmes (TD 5), run tracé
dans MLflow, évalué par des seuils, avec la version du modèle en service (TD 6).

Chaque tâche appelle la commande `gazette`, installée dans l'image Airflow (airflow/Dockerfile).
La base de La gazette est donnée par la variable d'environnement DATABASE_URL des conteneurs.
"""

from datetime import datetime, timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG

GAZETTE = "/opt/gazette/venv/bin/gazette"

with DAG(
    dag_id="collecte",
    description="Collecte, nettoyage et contrôles de qualité, toutes les 30 min",
    schedule="*/30 * * * *",  # cron : aux minutes 0 et 30 de chaque heure (heure de Paris)
    start_date=datetime(2026, 12, 1),
    catchup=False,  # pas de rattrapage des créneaux passés : un flux ne garde pas son historique
    max_active_runs=1,  # jamais deux collectes en même temps
    default_args={
        "retries": 1,  # une nouvelle tentative si la tâche échoue (réseau coupé, base absente)
        "retry_delay": timedelta(minutes=2),
        "execution_timeout": timedelta(minutes=20),  # 8 sources x 3 essais au pire
    },
    tags=["td3", "td4", "td5", "td6", "collecte", "qualite", "themes"],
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

    # 4. Normalise les nouveaux items bruts et applique les règles d'exclusion (regles.toml) :
    #    chacun va dans articles_propres ou dans rejets (avec l'id de la règle).
    nettoyer = BashOperator(
        task_id="nettoyer",
        bash_command=f"{GAZETTE} nettoyer",
    )

    # 5. Vérifie des faits sur les données (aucune date future, taux de rejet par source…),
    #    publie les métriques (metriques/qualite.prom) et alerte sur Discord si un fait devient
    #    faux. Rouge tant qu'un contrôle échoue ; pas de nouvel essai (le fait ne changera pas
    #    en 2 minutes).
    controler = BashOperator(
        task_id="controler",
        bash_command=f"{GAZETTE} controler",
        retries=0,
    )

    # 6. Réécrit rapports/qualite-AAAA-MM-JJ.md, même si un contrôle a échoué (all_done) :
    #    c'est justement là qu'on a besoin du rapport.
    rapport = BashOperator(
        task_id="rapport",
        bash_command=f"{GAZETTE} rapport",
        trigger_rule="all_done",
    )

    # 7. TD 5 : thèmes des dernières 24 h (vectoriser avec cache, HDBSCAN, mots-clés), écrits
    #    dans themes / articles_themes ; le run (données, paramètres, métriques, artefacts) est
    #    tracé dans MLflow et dans runs_themes. Lancé dès que le nettoyage a réussi, sans
    #    attendre les contrôles : un contrôle rouge se lit dans le rapport, pas dans les thèmes.
    #    TD 6 : la version en service est lue dans le registre (versions_modele) ; une nouvelle
    #    config/clustering.yaml est inscrite, évaluée puis promue si elle passe les seuils
    #    (config/evaluation.yaml). Un run recalé n'écrit pas de thèmes : tâche rouge.
    themes = BashOperator(
        task_id="themes",
        bash_command=f"{GAZETTE} themes",
        retries=0,  # un run en échec est tracé tel quel ; le suivant repartira de zéro
        execution_timeout=timedelta(minutes=10),
    )

    migrer >> charger_sources >> collecter >> nettoyer >> controler >> rapport
    nettoyer >> themes
