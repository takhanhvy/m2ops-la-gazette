# Serveur MLflow de La gazette : l'image officielle + le pilote PostgreSQL (psycopg 3, le même
# que notre code), pour garder les runs dans la base « mlflow » de notre PostgreSQL au lieu
# d'un fichier SQLite. Même version que mlflow-skinny dans requirements.txt.
FROM ghcr.io/mlflow/mlflow:v3.18.1
RUN pip install --no-cache-dir "psycopg[binary]==3.3.10"
