# La gazette

[![CI](https://github.com/takhanhvy/m2ops-la-gazette/actions/workflows/ci.yml/badge.svg)](https://github.com/takhanhvy/m2ops-la-gazette/actions/workflows/ci.yml)

Pipeline MLOps/DataOps qui lit chaque matin les flux RSS de la presse régionale et nationale, regroupe les articles par thèmes et publie l'édition du jour à 7 h sans intervention humaine.

Projet M2Ops · M2 Data Engineering & IA (Efrei) · groupe M2-DE3.

Équipe : Khanh Vy TA et  Alice Colombe Madoungou Moundoubi.

## Ce que couvre le projet

**Objectif fonctionnel :**  
Chaque matin à 7 h, publier automatiquement une édition qui résume les thèmes abordés par la presse française (PQR et PQN) : les sujets du jour, les sources qui en parlent et le lien vers chaque article. Seuls les titres, extraits, liens et dates sont utilisés, dans le respect des conditions des éditeurs.

**Objectifs techniques**
- **DataOps** : collecte planifiée et polie des flux, stockage brut sans doublon avec sa provenance, nettoyage par règles documentées et testées, rapport de qualité à chaque passage.
- **MLOps** : regroupement thématique reproductible, chaque run tracé (données, paramètres, métriques, artefacts), évaluation automatique avec seuils, registre de versions et retour arrière testé.
- **CI/CD et conteneurs** : chaque push déclenche lint, tests et build, puis publie une image Docker ; le déploiement se fait à partir de ces images.
- **Orchestration et livraison** : la chaîne du matin tourne seule, avec des contrôles en sortie et une archive des éditions.
- **Observabilité et exploitation** : tableau de bord, alertes, journaux, runbook d'incident, sauvegardes restaurées et journal de bord.
- **Infrastructure en code** : toute l'infrastructure est décrite et versionnée, les secrets restent hors du dépôt, et une reconstruction de zéro est démontrée.

## Documentation

- [Note de cadrage](docs/cadrage.md)
- [Architecture](docs/architecture.md)
- [Veille technologique](docs/veille.md)
- [Sources de presse](sources.csv)
- [Stratégie CI/CD](docs/ci-cd.md)
- [La collecte planifiée (Airflow)](docs/collecte.md)
- [Dictionnaire de données](docs/donnees.md)
- [Qualité des données : nettoyage, règles, contrôles](docs/qualite.md)
- [Rapports de qualité du jour](rapports/)
- [MLOps : thèmes du jour, runs tracés, évaluation, registre, promotion, retour arrière](docs/mlops.md)
- [Fiche modèle](docs/fiche-modele.md)
- [Contribuer](CONTRIBUTING.md)

## Lancer le projet

Il faut seulement Git et Docker (Docker Desktop sous Windows ou macOS). Sous Windows, lancer les scripts `bin/` dans **Git Bash**.

```bash
git clone https://github.com/takhanhvy/m2ops-la-gazette.git && cd m2ops-la-gazette
bin/dev
```

`bin/dev` lance `docker compose up --build`, qui :
1. démarre PostgreSQL 16 avec le schéma de `db/init/` ;
2. construit l'image et charge `sources.csv` dans la table `sources` (`gazette-1 exited with code 0`) ;
3. lit une première source (Le Monde) et écrit ses items dans `data/premiere-source.json` (`premiere-source-1 exited with code 0`).
4. démarre **Airflow**, qui collecte toutes les sources actives toutes les 30 minutes : les items bruts vont dans la table `articles_bruts` et en JSON dans le dossier `articles_bruts/`, et la table `sources` donne pour chacune sa dernière réussite et ses échecs. Interface : http://localhost:8080 (`admin` / `admin`). Voir [docs/collecte.md](docs/collecte.md).
5. après chaque collecte, Airflow **nettoie** les nouveaux items (table `articles_propres`, rejets dans `rejets` avec leur règle), **contrôle** la qualité des données (alerte Discord si un fait devient faux, métriques dans `metriques/`) et réécrit le **rapport du jour** `rapports/qualite-AAAA-MM-JJ.md`. Voir [docs/qualite.md](docs/qualite.md).
6. après chaque nettoyage, Airflow regroupe les articles des dernières 24 h en **thèmes** (tables `themes` et `articles_themes`) ; chaque run est tracé dans **MLflow** : http://localhost:5000. `docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette themes-du-jour` affiche les thèmes du jour et le run qui les a produits. Voir [docs/mlops.md](docs/mlops.md).
7. chaque run est **évalué** par les seuils de `config/evaluation.yaml` (un run recalé ne remplace pas les thèmes affichés) ; la version du modèle en service est lue dans le **registre** (`gazette version en-service`), une nouvelle configuration mergée est évaluée puis promue, et `gazette version retour-arriere` remet la précédente. Voir [docs/mlops.md](docs/mlops.md#le-registre-des-versions) et la [fiche modèle](docs/fiche-modele.md).

Le premier build télécharge torch (version CPU) et le modèle d'embeddings (~500 Mo) : compter quelques minutes.

PostgreSQL reste disponible sur `localhost:5432` et Airflow continue de collecter. `Ctrl+C` arrête tout ; `docker compose down -v` repart de zéro. Une autre source : `GAZETTE_SOURCE="Sud Ouest" bin/dev`. Les valeurs par défaut suffisent en local ; pour les changer, copier `.env.example` en `.env` (jamais commité).

## Tester

```bash
bin/test
```

Lance dans un conteneur les mêmes contrôles que la CI : `ruff` (lint et mise en forme), `mypy` (types) et `pytest` (tests unitaires et tests d'intégration sur un PostgreSQL jetable). Seul Docker est nécessaire.

## Développer

Pour coder avec son éditeur, il faut Python 3.12. Les dépendances sont figées dans `requirements.txt` (application) et `requirements-dev.txt` (tests et lint).

```bash
python -m venv .venv
.venv\Scripts\activate                          # Windows (macOS/Linux : source .venv/bin/activate)
pip install -r requirements-dev.txt -e .         # dépendances + notre code en mode éditable
ruff check . && ruff format .                    # lint et mise en forme
mypy                                             # vérification des types (src/)
pytest                                           # tests (ceux qui demandent PostgreSQL sont sautés sans DATABASE_URL)
gazette check-sources                            # valide sources.csv
gazette fetch --source "Le Monde"                # lit une source -> data/le-monde.json
gazette migrate                                  # met le schéma à jour (demande DATABASE_URL)
gazette collect                                  # un passage de collecte
gazette etat                                     # état de chaque source (réussite, échecs, sommeil)
gazette themes                                   # un run de thèmes (demande MLFLOW_TRACKING_URI)
gazette themes-du-jour                           # thèmes du dernier run et le run qui les a produits
```

Pour ajouter une dépendance : l'écrire avec sa version exacte dans `requirements.txt` (ou `requirements-dev.txt` pour un outil de dev), et dans `dependencies` de `pyproject.toml` sans version figée.

Arborescence :

```
src/gazette/      code Python, organisation détaillée dans docs/architecture.md
                  (cli.py = commandes `gazette ...`, modeles.py = objets partagés,
                  sources.py = sources.csv, collecte.py = lecture d'un flux,
                  collecte_planifiee.py = passage sur toutes les sources, db.py = PostgreSQL)
mlflow/           image du serveur MLflow (suivi des runs de thèmes, base PostgreSQL « mlflow »)
airflow/          image Airflow et DAG (airflow/dags/collecte.py : collecte toutes les 30 min)
config/           paramètres des thèmes (clustering.yaml : modèle, HDBSCAN, nommage ; mots vides)
tests/            tests pytest ; tests/fixtures/ = flux enregistrés pour les tests
docs/             cadrage, architecture, veille, stratégie CI/CD
infra/            infrastructure en code (déploiement, supervision, Terraform à venir)
src/gazette/migrations/  schéma SQL en migrations versionnées (`gazette migrate`)
db/init/          création de la base d'Airflow au premier démarrage de PostgreSQL
articles_bruts/   items collectés en JSON (créé par la collecte, ignoré par Git)
bin/dev, bin/test lancer le projet, lancer les tests
docker-compose.yml, Dockerfile, .github/workflows/ci.yml
```

## Contribuer

Une branche par sujet, une pull request relue avant de merger dans `main`, une CI verte obligatoire. Les conventions (nommage, commits, qui merge) sont dans [CONTRIBUTING.md](CONTRIBUTING.md).

## Intégration continue

À chaque push sur `main` et à chaque pull request, GitHub Actions enchaîne **lint** (`ruff`, `mypy`) → **tests** (`pytest` contre un vrai PostgreSQL) → **build** de l'image Docker et test de fumée. Sur `main`, l'image est publiée sur GHCR (`ghcr.io/takhanhvy/m2ops-la-gazette`) avec un tag qui dit d'où elle vient, `AAAAMMJJHHMMSS-sha` (par ex. `20261214154702-3f9c2a1`), et `latest`. Détails : [docs/ci-cd.md](docs/ci-cd.md).
