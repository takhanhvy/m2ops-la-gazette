# Note de cadrage

## 1. Le besoin

Chaque matin à 7 h, publier sans geste humain une page qui résume **les thèmes dont parle la presse française** (régionale et nationale) : pour chaque thème, un nom, les titres qui en parlent, leurs sources et le lien pour lire la suite.

Le vrai produit n'est pas la page, c'est la preuve qu'elle sort **tous les matins pendant que personne ne regarde** : chaque run est tracé, mesuré, et un incident se voit dans une alerte et dans le journal de bord.

**Objectif de service (SLO)** : l'édition est publiée à 7 h 00 (Europe/Paris) chaque jour, et chaque article cité a moins de 24 h. Mesuré : heure réelle de publication, âge maximal des articles, nombre de sources effectivement lues.

## 2. Le périmètre

**Dedans**
- Lire au moins 4 titres de PQR et 4 de PQN par leurs **flux RSS/Atom publics** (voir `sources.csv`).
- Garder titre, extrait, lien, date, source. Rien d'autre.
- Nettoyer et dédoublonner selon des règles écrites et testées.
- Regrouper les articles du jour en thèmes, nommer chaque thème ; chaque run tracé, évalué, versionné, avec retour arrière possible.
- Générer, contrôler, publier et archiver une édition HTML par jour.
- Tableau de bord, alertes, runbook, sauvegardes ; toute l'infrastructure décrite en code.

**Dehors**
- Le texte intégral des articles, les images, les commentaires : jamais, ni par scraping.
- Toute donnée personnelle (commentaires, profils, abonné·es, suivi des lecteurs).
- Le résumé par LLM, le « beau front » : du temps en trop va dans la robustesse et l'observabilité.
- Les sources payantes ou derrière connexion, les API commerciales.

## 3. Les contraintes

| Contrainte | Conséquence pour nous |
|---|---|
| Conditions des éditeurs | relues et notées dans `sources.csv` ; lien systématique vers l'article ; collecte polie (User-Agent identifié, 1 requête par flux toutes les 30 min, `ETag` / `If-Modified-Since`, respect de `robots.txt`) |
| Budget : abonnement Azure for Students (crédit limité) | une seule VM, pas de services managés payants (PostgreSQL managé, ACR, Fabric) ; alerte budgétaire Azure ; outils open source auto-hébergés ; nos postes jusqu'à la mise en production sur Azure |
| Région Azure imposée par l'abonnement | Danemark (à confirmer au premier `terraform apply`) |
| 7 h, < 24 h | collecte toutes les 30 min (certains flux ne couvrent qu’une à deux heures), chaîne du matin calée à rebours depuis 7 h, contrôles avant publication |
| Infra en code dès le TD 2 | Terraform pour Azure, Docker Compose pour les services ; rien de cliqué dans le portail Azure ni sur la VM |
| Une équipe de 3 ou 4 | nous sommes 2 : il faut trouver un troisième membre (voir risques) |

## 4. La stack retenue

Détail des options et de leurs limites : [veille.md](veille.md). Schéma : [architecture.md](architecture.md).

| Brique | Retenu | Alternatives écartées, et pourquoi |
|---|---|---|
| Langage | Python 3.12, `pip` + `requirements.txt` aux versions figées | Go (écosystème ML pauvre) ; R (peu fait pour l'exploitation) |
| Collecte | flux RSS/Atom, `httpx` + `feedparser` | scraping HTML (interdit, fragile) ; API d'agrégateurs type NewsAPI (payantes, conditions floues) |
| Ordonnancement | Apache Airflow 3 (LocalExecutor) en conteneurs (Airflow 2 n'est plus maintenu depuis avril 2026) : un DAG de collecte et nettoyage toutes les 30 min, un DAG du matin thèmes puis édition ; tâches idempotentes | cron / supercronic (ni dépendances ni historique des runs) ; Airflow géré d'Azure Data Factory (plus de création depuis janvier 2026) ; Airflow job de Fabric (pas de métriques ni de journaux exposés, dépend d'une capacité Fabric) ; cron de GitHub Actions (retards fréquents, pas fiable pour 7 h) |
| Stockage | PostgreSQL 16 en conteneur sur la VM (JSONB pour le brut), sauvegardes `pg_dump` vers Azure Blob Storage | Azure Database for PostgreSQL (consomme le crédit étudiant) ; SQLite (un seul écrivain) ; Lakehouse Microsoft Fabric (surdimensionné pour quelques milliers de titres par jour, reconstruction de zéro plus difficile) |
| Thèmes | embeddings multilingues (`sentence-transformers`) + HDBSCAN, nommage par mots-clés c-TF-IDF ; base de référence TF-IDF + k-means | LDA (mauvaise sur des textes courts) ; LLM (hors périmètre, coût) |
| MLOps | MLflow (tracking + registre) | DVC seul (pas de registre de modèles servi) ; Weights & Biases (SaaS, données hors de chez nous) |
| Livraison | HTML statique (Jinja2) servi par Caddy, archive par date | GitHub Pages (publication depuis le serveur = jeton d'écriture sur le dépôt) ; newsletter e-mail (données personnelles) |
| Supervision | Prometheus + Pushgateway, Grafana, Alertmanager, Loki | ELK (gourmand en mémoire) ; Datadog (payant) |
| CI/CD | GitHub Actions, images sur GitHub Container Registry (GHCR), `ruff` + `pytest` ; déploiement par identité OIDC (pas de secret Azure stocké) | GitLab CI (le dépôt est sur GitHub) ; Jenkins (à héberger nous-mêmes) ; Docker Hub (limites de téléchargement, un seul dépôt privé gratuit) ; Azure Container Registry (payant) |
| Hébergement | une VM Linux Azure (Ubuntu 24.04, taille B2s 4 Go au minimum, B2ms 8 Go si le crédit le permet), région Danemark | Azure Container Apps (Airflow mal adapté, plusieurs services à payer) ; AKS (surdimensionné, coûteux) |
| IaC | Terraform (`azurerm`) : groupe de ressources, réseau, VM, stockage Blob, budget ; la VM s'installe par cloud-init ; état Terraform dans un conteneur Blob | Bicep (propre à Azure, nouveau pour nous) ; Pulumi (même besoin, moins connu) ; Ansible (un outil de plus, cloud-init suffit pour une VM) |

## 5. Les risques

| Risque | Effet | Parade |
|---|---|---|
| Un flux change d'adresse, disparaît ou se vide | moins de sources, thèmes biaisés | table `sources` avec état par flux ; alerte si une source ne renvoie rien depuis 24 h ; plus de 4+4 sources |
| Un éditeur nous bloque ou change ses conditions | source perdue | collecte polie, conditions relues à chaque TD, source de remplacement prête |
| Une machine éteinte (avant la mise en production) | pas d'édition | passer sur la VM Azure au plus tôt ; d'ici là le journal de bord le dit |
| Crédit Azure épuisé | VM arrêtée, plus d'édition | budget Azure avec alertes à 50 % et 80 %, pas de service managé, VM dimensionnée au plus juste |
| VM unique (point de panne) ou mémoire saturée par Airflow + modèle | pas d'édition | redémarrage automatique des conteneurs, swap, sauvegardes restaurables, reconstruction Terraform chronométrée (TD 9) |
| Un run du matin échoue ou dépasse | édition en retard | jobs idempotents et relançables, marge de 45 min avant 7 h, alerte « pas d'édition à 7 h 05 » (dead man's switch) |
| Thèmes incohérents ou modèle qui dérive | édition illisible | métriques de qualité avec seuils (TD 6), registre et retour arrière vers la version précédente |
| Doublons (dépêches AFP reprises partout) | un thème gonflé artificiellement | dédoublonnage par empreinte d'URL et proximité de titre |
| Équipe de 2 au lieu de 3 | charge trop forte, ne respecte pas la règle | chercher un troisième membre cette semaine ; sinon voir avec Paul |
| Secrets commités par erreur | fuite | `.env` dans `.gitignore`, détection de secrets en CI |

## 6. Les rôles dans l'équipe

Chacun·e touche à tout, mais chaque brique a un·e référent·e qui la présente au jury.

| Rôle | Référent·e | Briques |
|---|---|---|
| Données | Alice (à confirmer) | collecte, stockage, nettoyage et qualité |
| Modèle | Vy (à confirmer) | thèmes, MLflow, évaluation, registre |
| Plateforme | partagé, puis le/la 3ᵉ membre | CI/CD, IaC, supervision, livraison |

À partir du TD 7 : un·e responsable d'exploitation par semaine, en alternance, qui tient le journal de bord.

## 7. La suite

- **TD 2, le socle** : dépôt structuré, `docker compose up` qui lance PostgreSQL, première CI verte (lint, tests, build) publiant une image sur GHCR, README en deux commandes.
- **TD 3, la collecte** : job toutes les 30 min qui remplit `articles_bruts` depuis `sources.csv`, avec l'état de chaque source.
