-- Base séparée pour les métadonnées d'Airflow (historique des runs, état des tâches),
-- dans le même serveur PostgreSQL que nos données pour économiser la mémoire.
CREATE DATABASE airflow;
