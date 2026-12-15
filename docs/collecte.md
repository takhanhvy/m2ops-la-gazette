# La collecte (TD 3)

Toutes les 30 minutes, La gazette lit les flux RSS des sources actives de `sources.csv` et range les nouveaux articles dans PostgreSQL. C'est Airflow qui déclenche la collecte : rien n'est lancé à la main.

## Le chemin d'un article

```mermaid
flowchart LR
    CSV["sources.csv"] -- "1. charger_sources" --> SRC[("sources")]
    SRC -- "sources actives + ETag" --> COL["2. collecter<br/>gazette collect"]
    RSS["Flux RSS"] -- "titre, extrait, lien, date" --> COL
    COL -- "nouveaux articles" --> BRU[("articles_bruts")]
    COL -- "un passage par source" --> JRN[("collectes")]
    COL -- "dernier état" --> ETAT[("etat_sources")]
```

Le DAG `collecte` (`airflow/dags/collecte.py`) enchaîne deux tâches :

1. **`charger_sources`** (`gazette load-sources`) synchronise la table `sources` avec `sources.csv`. Pour activer ou retirer une source, on modifie le CSV, jamais la base.
2. **`collecter`** (`gazette collect`) visite chaque source active, l'une après l'autre.

Pour chaque source, la collecte :

- **lit `robots.txt`** du site (une fois par passage) et s'abstient si le flux y est interdit ;
- **envoie une requête conditionnelle** : elle renvoie l'`ETag` et la date `Last-Modified` reçus la fois précédente. Si rien n'a changé, le serveur répond `304` sans contenu : moins de charge pour l'éditeur ;
- **lit les octets du flux sans se fier au `Content-Type`** (deux flux sont servis en `text/plain`) ;
- **garde seulement titre, extrait, lien et date**, avec le nom de la source ;
- **écarte les articles de plus de 48 h** (certains flux contiennent des articles de plusieurs mois). La fenêtre est volontairement plus large que les 24 h de l'édition, pour ne rien perdre si une collecte saute ; le filtre strict à 24 h se fera au nettoyage (TD 4) ;
- **n'insère pas les doublons** : un article est identifié par l'empreinte SHA-256 de son lien nettoyé (sans `utm_`, `xtor`...). Les directs de Libération ou du Figaro, dont le titre change, restent donc un seul article.

Une source en panne (site injoignable, erreur 503, page HTML au lieu du flux) **n'arrête pas les autres** : l'erreur est notée et la collecte continue. La tâche Airflow ne passe au rouge que si **aucune** source n'a répondu (réseau coupé, base absente) ; elle est alors relancée une fois après 2 minutes.

La politesse : un `User-Agent` qui dit qui nous sommes (`LaGazette/<version>`, modifiable par `GAZETTE_USER_AGENT`), un délai maximal de 20 s par requête, une requête par flux toutes les 30 min.

## Les tables

| Table | Une ligne par | Contenu |
|---|---|---|
| `articles_bruts` | article (lien unique) | source, titre, extrait, lien, `publie_le` (UTC, vide si le flux ne la donne pas), `collecte_le`, empreinte, passage d'origine |
| `collectes` | passage sur une source | début, fin, statut (`ok`, `inchange`, `erreur`, `interdit`), code HTTP, items lus / récents / nouveaux, message d'erreur |
| `etat_sources` | source | dernier passage et son statut, dernier succès, **échecs consécutifs**, articles nouveaux au dernier passage et au total, `ETag` et `Last-Modified` mémorisés |

`etat_sources` répond d'un coup d'œil à « quelle source est en panne, et depuis quand ? ». Elle servira aux alertes du TD 8 (par exemple : une source à 4 échecs consécutifs, soit 2 h sans nouvelles).

Le schéma est dans `db/init/002_collecte.sql`.

## Airflow en deux mots

Airflow est un **ordonnanceur** : il lance des tâches à l'heure dite, dans le bon ordre, les relance en cas d'échec et garde l'historique de chaque exécution. Le vocabulaire :

- un **DAG** est un enchaînement de tâches, décrit dans un fichier Python (`airflow/dags/collecte.py`) ;
- le **planning** (`schedule="*/30 * * * *"`) est une expression cron : aux minutes 0 et 30 de chaque heure, heure de Paris ;
- un **run** est une exécution du DAG ; chaque tâche y a un état (succès, échec, nouvelle tentative) et son journal.

Dans `docker-compose.yml`, Airflow occupe quatre services : `airflow-init` (prépare sa base et crée le compte admin, puis s'arrête), `airflow-apiserver` (l'interface web sur http://localhost:8080), `airflow-scheduler` (déclenche et exécute les tâches, en mode `LocalExecutor`) et `airflow-dag-processor` (lit les fichiers de DAG). Ses métadonnées sont dans une base `airflow` du même PostgreSQL.

L'image Airflow (`airflow/Dockerfile`) part de l'image officielle `apache/airflow:3.4.1` et y ajoute notre code dans un environnement virtuel séparé, pour que nos dépendances (`requirements.txt`) ne se mélangent jamais à celles d'Airflow. Les tâches appellent simplement la commande `gazette`.

Pourquoi Airflow 3 et non 2 : Airflow 2 n'est plus maintenu depuis avril 2026. La version 3 apporte une nouvelle interface et sépare le traitement des DAG du planificateur, d'où le service `airflow-dag-processor`.

## Vérifier que ça tourne

```bash
bin/dev -d                      # tout lancer en arrière-plan (la première fois : 3 à 5 min de build)
```

1. Ouvrir http://localhost:8080 (`admin` / `admin` par défaut) : le DAG `collecte` est actif et un premier run démarre dans la minute.
2. Cliquer sur le run puis sur la tâche `collecter` pour lire son journal : une ligne par source (`ok`, `inchange` ou l'erreur).
3. Regarder les données :

```bash
docker compose exec postgres psql -U gazette -d gazette -c "SELECT source, dernier_statut, echecs_consecutifs, items_nouveaux, total_articles FROM etat_sources ORDER BY source"
docker compose exec postgres psql -U gazette -d gazette -c "SELECT source, count(*) FROM articles_bruts GROUP BY source ORDER BY 2 DESC"
```

Sans Airflow, un passage à la main : `docker compose run --rm gazette collect`.

Airflow demande environ 2 à 3 Go de mémoire : dans Docker Desktop, en prévoir au moins 4 Go (Settings > Resources).
