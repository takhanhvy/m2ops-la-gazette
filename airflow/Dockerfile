# Image Airflow de La gazette : l'image officielle + notre code dans un environnement séparé.
# Construite depuis la racine du dépôt (voir docker-compose.yml : context: ., dockerfile: airflow/Dockerfile).
FROM apache/airflow:3.4.1-python3.12

# Notre code a ses propres dépendances figées (requirements.txt) : on les installe dans un
# venv à part pour ne jamais entrer en conflit avec les bibliothèques d'Airflow.
USER root
RUN mkdir -p /opt/gazette/articles_bruts /opt/gazette/rapports /opt/gazette/metriques \
    && chown -R airflow:root /opt/gazette
USER airflow
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

COPY --chown=airflow:root requirements.txt /opt/gazette/
RUN python -m venv /opt/gazette/venv \
    && /opt/gazette/venv/bin/pip install -r /opt/gazette/requirements.txt

COPY --chown=airflow:root pyproject.toml README.md /tmp/gazette/
COPY --chown=airflow:root src /tmp/gazette/src
RUN /opt/gazette/venv/bin/pip install --no-deps /tmp/gazette && rm -rf /tmp/gazette

COPY --chown=airflow:root sources.csv /opt/gazette/sources.csv
COPY --chown=airflow:root airflow/dags /opt/airflow/dags
ENV GAZETTE_SOURCES_CSV=/opt/gazette/sources.csv \
    GAZETTE_DOSSIER_BRUTS=/opt/gazette/articles_bruts \
    GAZETTE_DOSSIER_RAPPORTS=/opt/gazette/rapports \
    GAZETTE_FICHIER_METRIQUES=/opt/gazette/metriques/qualite.prom
