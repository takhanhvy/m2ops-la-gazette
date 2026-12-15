-- Exécuté une seule fois, au premier démarrage de PostgreSQL (volume vide).
-- Base séparée pour les métadonnées d'Airflow (historique des runs, état des tâches),
-- dans le même serveur PostgreSQL que nos données pour économiser la mémoire.
-- Le schéma de La gazette n'est pas ici : il est créé et mis à jour par les migrations
-- versionnées de src/gazette/migrations/ (commande `gazette migrate`).
CREATE DATABASE airflow;
