# Image de La gazette : python slim, torch CPU, utilisateur non root.

# --- Étape 1 : installer les dépendances et le code dans un environnement virtuel ---
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /src

# D'abord les dépendances seules : cette couche reste en cache tant que requirements.txt ne change pas.
COPY requirements.txt ./
RUN pip install -r requirements.txt

# Puis notre code (sans réinstaller les dépendances).
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-deps .

# --- Étape « test » : outils de dev + tests, utilisée par `bin/test` ---
# Elle n'entre pas dans l'image publiée (la dernière étape du fichier est l'image finale).
FROM build AS test
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY sources.csv ./
COPY config ./config
COPY db ./db
COPY tests ./tests
# docs/qualite.md : un test vérifie que chaque règle d'exclusion y est décrite.
COPY docs ./docs
CMD ["sh", "-c", "ruff check . && ruff format --check . && mypy && pytest"]

# --- Étape 2 : image finale, sans les fichiers de build ---
FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/takhanhvy/m2ops-la-gazette" \
      org.opencontainers.image.description="La gazette : pipeline DataOps/MLOps de la presse française"

RUN useradd --create-home --uid 1000 gazette
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY sources.csv ./
COPY config ./config
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    GAZETTE_SOURCES_CSV=/app/sources.csv \
    GAZETTE_CONFIG_THEMES=/app/config/clustering.yaml
USER gazette

ENTRYPOINT ["gazette"]
CMD ["check-sources"]
