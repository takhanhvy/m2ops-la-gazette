# Veille éclair · TD 1

Six sujets, deux options chacun (parfois trois), leurs limites et notre recommandation.
Elle justifie la stack retenue dans [cadrage.md](cadrage.md).

## 1. Récupérer la presse

| Option | Comment | Limites |
|---|---|---|
| **Flux RSS/Atom des éditeurs** | `httpx` + `feedparser`, 1 requête par flux toutes les 30 min | extrait parfois vide ou tronqué ; adresses qui changent sans prévenir ; certains flux limités à 20-50 items |
| Agrégateurs (Google News RSS, NewsAPI) | une seule API pour tous les titres | conditions d'usage restrictives ou payantes ; on dépend d'un intermédiaire ; provenance moins nette |
| Scraping HTML | parser les pages d'accueil | **interdit par le projet**, fragile, souvent contraire aux CGU |

Pièges : fuseaux horaires des dates (`pubDate` en RFC 822, parfois sans fuseau), encodages, items republiés avec une nouvelle date, dépêches AFP reprises par plusieurs titres, contenus réservés aux abonnés dans le flux.

**Reco** : flux RSS/Atom des éditeurs, en-têtes `ETag` / `If-Modified-Since`, User-Agent identifiant le projet, reprise avec backoff exponentiel.

## 2. Faire tourner chaque matin

| Option | Limites |
|---|---|
| cron en conteneur (supercronic) + table `runs` | léger, mais pas d'interface : il faut tracer nous-mêmes début, fin, statut ; pas de dépendances entre tâches |
| **Apache Airflow auto-hébergé** (Docker Compose, LocalExecutor) | dépendances, relances, historique et interface inclus, métriques StatsD vers Prometheus ; demande au moins 4 Go de RAM et plusieurs conteneurs |
| Airflow géré sur Azure (Data Factory ou Fabric) | Data Factory n'accepte plus de nouvelles instances depuis janvier 2026 ; l'Airflow job de Fabric n'expose ni journaux de diagnostic ni métriques et dépend d'une capacité Fabric allumée |
| Prefect, Dagster | même service qu'Airflow, mais moins connus dans l'équipe |
| Cron de GitHub Actions | gratuit, mais retards fréquents aux heures pleines, pas de garantie : inadapté à un rendez-vous de 7 h |

Relancer : chaque job est idempotent (rejouer une collecte ou une édition ne crée pas de doublon), et un `make rerun JOB=... DATE=...` est documenté dans le runbook.

**Reco** : Airflow auto-hébergé sur la VM, déjà connu de l'équipe. Deux DAG : collecte et nettoyage toutes les 30 min, chaîne du matin (thèmes, édition, contrôles, publication). Tâches idempotentes, alerte dead man's switch si l'édition n'est pas sortie à 7 h 05.

## 3. Stocker le brut et le propre

| Option | Limites |
|---|---|
| **PostgreSQL** (JSONB pour le brut, tables typées pour le propre) | un service à opérer et sauvegarder |
| SQLite | simple, mais un seul écrivain et pas adapté à plusieurs conteneurs |
| Fichiers Parquet sur stockage objet (MinIO) | idéal à grande échelle, surdimensionné pour quelques milliers d'items par jour, requêtes moins directes |

**Reco** : PostgreSQL. `articles_bruts` garde l'item tel quel avec sa source et sa date de collecte, unicité sur une empreinte (source + guid ou URL). `articles_propres` contient les champs normalisés et le motif d'exclusion.

## 4. Regrouper des textes par thèmes

| Option | Limites |
|---|---|
| TF-IDF + k-means | simple et rapide ; il faut fixer k, mal à l'aise avec les synonymes, sensible aux textes courts |
| **Embeddings multilingues + HDBSCAN** (approche type BERTopic), nommage par c-TF-IDF | modèle à télécharger (~100-400 Mo), plus lent sur CPU, hyperparamètres à régler ; met une partie des articles en « bruit » |
| LDA | conçu pour des documents longs, peu adapté à titre + chapô |

Mesure de qualité : score de silhouette, cohérence des mots-clés, part d'articles non classés, stabilité d'un jour à l'autre.

**Reco** : embeddings (`paraphrase-multilingual-MiniLM-L12-v2`) + HDBSCAN, nommage c-TF-IDF ; TF-IDF + k-means comme base de comparaison. Runs tracés et modèles versionnés dans MLflow.

## 5. Surveiller

| Option | Limites |
|---|---|
| **Prometheus + Pushgateway + Grafana + Alertmanager, Loki pour les journaux** | quatre services à opérer ; Pushgateway nécessaire pour des jobs batch |
| ELK / OpenSearch | puissant pour les journaux, gourmand en mémoire |
| SaaS (Datadog, Grafana Cloud) | rapide à mettre en place, payant au-delà d'un palier ou données hors de chez nous |

À surveiller : heure de publication, âge max des articles, items collectés par source, taux d'exclusion, durée et statut des runs, métriques du modèle, disque et mémoire.

**Reco** : la pile Prometheus/Grafana/Loki, auto-hébergée dans la même Compose.

## 6. Décrire l'infrastructure en code

| Option | Limites |
|---|---|
| **Terraform (`azurerm`) + cloud-init + Docker Compose** | Terraform crée les ressources mais n'installe pas le logiciel : cloud-init s'en charge au premier démarrage ; l'état Terraform doit être stocké à part (Blob) |
| Bicep | natif Azure, mais propre à Azure et nouveau pour l'équipe |
| Terraform + Ansible | plus souple pour reconfigurer la VM, mais un outil de plus à maîtriser |
| Kubernetes (AKS) + Helm | surdimensionné pour une seule machine, coûteux pour un crédit étudiant |

Hébergement Azure envisagé : une VM (Container Apps et AKS écartés : Airflow s'y prête mal et chaque service se paie). Services managés écartés pour préserver le crédit : Azure Database for PostgreSQL, Azure Container Registry, Microsoft Fabric.

**Reco** : Terraform (déjà connu de l'équipe) pour le groupe de ressources, le réseau, la VM, le stockage Blob et le budget ; cloud-init pour installer Docker et lancer la Compose. GitHub Actions s'authentifie à Azure par OIDC. Secrets dans les secrets GitHub et un `.env` non versionné.
