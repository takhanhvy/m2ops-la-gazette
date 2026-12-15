# La collecte (TD 3)

Toutes les 30 minutes, La gazette lit les flux RSS de toutes les sources actives de `sources.csv`, garde les items bruts sans doublon (dans PostgreSQL et en fichiers JSON sous `articles_bruts/`), journalise ce qu'elle fait, réessaie après une erreur passagère et met en sommeil une source qui échoue trop. C'est Airflow qui la déclenche : personne n'appuie sur un bouton.

Le détail des tables et des champs est dans le [dictionnaire de données](donnees.md).

## Le chemin d'un article

```mermaid
flowchart LR
    CSV["sources.csv"] -- "2. charger_sources" --> SRC[("sources<br/>+ état de chacune")]
    MIG["src/gazette/migrations/"] -- "1. migrer" --> SRC
    SRC -- "sources actives et éveillées<br/>+ ETag" --> COL["3. collecter<br/>gazette collect"]
    RSS["Flux RSS / Atom"] -- "titre, résumé, lien, date, rubrique" --> COL
    COL -- "items nouveaux" --> BRU[("articles_bruts<br/>(table)")]
    COL -- "un fichier par item" --> FIC["articles_bruts/&lt;source&gt;/&lt;id&gt;.json"]
    COL -- "un passage par source" --> JRN[("collectes")]
    COL -- "dernière réussite, échecs, sommeil" --> SRC
```

Le DAG `collecte` (`airflow/dags/collecte.py`) enchaîne trois tâches :

1. **`migrer`** (`gazette migrate`) met le schéma de la base à jour (voir plus bas) ;
2. **`charger_sources`** (`gazette load-sources`) synchronise la table `sources` avec `sources.csv`. Pour activer ou retirer une source, on modifie le CSV, jamais la base ;
3. **`collecter`** (`gazette collect`) visite chaque source active et éveillée, l'une après l'autre (jamais deux requêtes en parallèle vers un éditeur).

## Ce que fait la collecte pour chaque source

- **Politesse** : `robots.txt` est lu une fois par site et respecté ; le `User-Agent` dit qui nous sommes (`LaGazette/<version>`) ; chaque requête a un délai maximal de 20 s ; une requête par flux toutes les 30 min.
- **Requêtes conditionnelles** : l'`ETag` et le `Last-Modified` reçus la fois précédente sont renvoyés ; si rien n'a changé, le serveur répond `304` sans contenu (statut `inchange`).
- **Parseur éprouvé** : `feedparser` lit RSS 2.0 comme Atom (`pubDate` / `updated`, `description` / `summary`, `guid` / `id`), tous les formats de date et d'encodage. On lui donne les octets bruts, sans se fier au `Content-Type` (deux flux sont servis en `text/plain`).
- **Ce qu'on garde** : titre, résumé, lien (sans `utm_`, `xtor`…), date de publication en UTC, rubrique, et l'entrée complète telle que reçue (`payload`). Pas le texte intégral, pas les images, pas les commentaires.
- **Fraîcheur** : les items de plus de 48 h sont ignorés (certains flux contiennent des articles de plusieurs mois). La fenêtre est plus large que les 24 h de l'édition pour ne rien perdre si une collecte saute ; le filtre strict se fera au nettoyage (TD 4).
- **Idempotence** : la clé naturelle d'un item est `(source, lien)`. Son identifiant en est tiré (16 premiers caractères de son SHA-256), la table a une contrainte `UNIQUE (source, lien)` et le fichier JSON n'est écrit que s'il n'existe pas. Lancer la collecte deux fois ne crée aucun doublon. Le `guid` est gardé dans le `payload`, mais pas utilisé comme clé : il n'est pas fiable partout.

## Erreurs, reprise et sommeil

| Erreur | Exemple | Ce que fait la collecte |
|---|---|---|
| transitoire | `503`, `429`, `500`, délai dépassé, réseau coupé | réessaie avec une attente croissante (**backoff**) : 2 s, puis 4 s ; 3 essais au total |
| permanente | `404`, `403`, page HTML au lieu du flux, flux cassé | pas de nouvel essai pendant ce passage |
| interdit | `robots.txt` refuse le flux | la source n'est pas demandée |

Dans tous les cas, l'erreur est notée et **les autres sources sont collectées normalement**.

Chaque passage en échec (après ses essais) augmente `echecs_consecutifs` dans la table `sources` ; une réussite le remet à 0. **Au 3ᵉ échec d'affilée, la source est mise en sommeil** pendant 6 h (`en_sommeil_jusqu_a`) : elle n'est plus interrogée, une ligne `mise_en_sommeil` (niveau WARNING) est journalisée, la colonne `mise_en_sommeil` du passage est cochée dans `collectes`, et chaque passage suivant rappelle qu'elle dort. Au bout de 6 h, elle est retentée ; si elle échoue encore, elle se rendort.

Pour voir qui dort : `gazette etat` (ou la requête plus bas). Pour réveiller une source tout de suite, après avoir corrigé son URL par exemple : `gazette reveiller "Le Monde"`. Les alertes viendront au TD 8.

La tâche Airflow `collecter` ne passe au rouge que si **aucune** source n'a répondu (réseau ou base en panne) ; Airflow la relance alors une fois, 2 minutes plus tard.

À savoir : une coupure réseau de plus d'une heure sur la machine fera dormir toutes les sources 6 h. C'est le comportement voulu (on ne martèle pas), et elles se réveillent seules ; `gazette reveiller` permet d'aller plus vite.

## Journaux et compteurs

Une ligne structurée (format `clé=valeur`, lisible et analysable par Loki au TD 8) par source et par passage :

```
source source="Sud Ouest" statut=ok http=200 tentatives=1 recus=20 ecrits=6 ignores=14 duree_ms=412 echecs=0
source source="Le Figaro" statut=inchange http=304 tentatives=1 recus=0 ecrits=0 ignores=0 duree_ms=95 echecs=0
source source="Le Monde" statut=erreur http=503 tentatives=3 recus=0 ecrits=0 ignores=0 duree_ms=6210 echecs=3 erreur="HTTP 503"
mise_en_sommeil source="Le Monde" echecs=3 jusqu_a=2026-12-15T20:41:25+00:00
bilan sources=8 ok=6 inchange=1 erreur=1 mises_en_sommeil=1 en_sommeil=0 recus=212 ecrits=38 ignores=174 duree_ms=9120
```

`recus` = items valides dans le flux, `ecrits` = items nouveaux, `ignores` = trop anciens ou déjà connus. Les mêmes compteurs sont gardés pour chaque passage dans la table `collectes`, ce qui permet de répondre plus tard à « combien d'articles par source, et lesquelles ont dormi ? ».

## Le schéma : des migrations versionnées

Le schéma de la base n'est plus créé par `db/init/` mais par des **migrations** : des fichiers SQL numérotés dans `src/gazette/migrations/` (`001_sources.sql`, `002_collecte.sql`…). `gazette migrate` applique, dans l'ordre, celles qui ne l'ont pas encore été, et les note dans la table `schema_migrations`. Pour faire évoluer le schéma, on ajoute un fichier avec le numéro suivant ; on ne modifie jamais un fichier déjà appliqué. Une base du TD 2 est ainsi mise à niveau sans être recréée. `db/init/` ne sert plus qu'à créer la base `airflow` au tout premier démarrage.

## Airflow en deux mots

Airflow est un **ordonnanceur** : il lance des tâches à l'heure dite, dans le bon ordre, les relance en cas d'échec et garde l'historique de chaque exécution. Le vocabulaire :

- un **DAG** est un enchaînement de tâches, décrit dans un fichier Python (`airflow/dags/collecte.py`) : l'orchestration est donc décrite en code, dans le dépôt ;
- le **planning** (`schedule="*/30 * * * *"`) est une expression cron : aux minutes 0 et 30 de chaque heure, heure de Paris ;
- un **run** est une exécution du DAG ; chaque tâche y a un état (succès, échec, nouvelle tentative) et son journal.

Dans `docker-compose.yml`, Airflow occupe quatre services : `airflow-init` (prépare sa base et crée le compte admin, puis s'arrête), `airflow-apiserver` (l'interface web sur http://localhost:8080), `airflow-scheduler` (déclenche et exécute les tâches, en mode `LocalExecutor`) et `airflow-dag-processor` (lit les fichiers de DAG). Ses métadonnées sont dans une base `airflow` du même PostgreSQL.

L'image Airflow (`airflow/Dockerfile`) part de l'image officielle `apache/airflow:3.4.1` et y ajoute notre code dans un environnement virtuel séparé, pour que nos dépendances ne se mélangent jamais à celles d'Airflow. Les tâches appellent simplement la commande `gazette`.

**Pourquoi Airflow** (choix de l'orchestrateur) : il est relançable (un run échoué se relance d'un clic ou tout seul), il garde l'historique et les journaux de chaque tâche, il gère les dépendances entre tâches (utile dès le DAG du matin : thèmes puis édition), et l'équipe le connaît. Un `cron` aurait suffi pour la seule collecte, mais sans historique ni reprise. **Pourquoi la version 3** : Airflow 2 n'est plus maintenu depuis avril 2026.

## Lancer et laisser tourner

```bash
bin/dev -d                      # tout lancer en arrière-plan (la première fois : 3 à 5 min de build)
```

1. Ouvrir http://localhost:8080 (`admin` / `admin` par défaut) : le DAG `collecte` est actif et un premier run démarre dans la minute.
2. Cliquer sur le run puis sur la tâche `collecter` pour lire son journal : une ligne par source.
3. Les fichiers arrivent dans `articles_bruts/` à la racine du dépôt (ignoré par Git).
4. L'état des sources :

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette etat
docker compose exec postgres psql -U gazette -d gazette -c "SELECT source, count(*) AS articles, sum(CASE WHEN mise_en_sommeil THEN 1 ELSE 0 END) AS sommeils FROM collectes GROUP BY source ORDER BY source"
```

Pour la laisser tourner jusqu'à la séance suivante : garder Docker Desktop ouvert et l'ordinateur allumé (sans mise en veille). Les conteneurs redémarrent seuls si Docker redémarre. Airflow demande environ 2 à 3 Go de mémoire : dans Docker Desktop, en prévoir au moins 4 Go (Settings > Resources).

Sans Airflow, un passage à la main : `docker compose run --rm gazette collect`.

Sous Linux (la VM du TD 7), le dossier `articles_bruts/` devra appartenir à l'utilisateur d'Airflow (uid 50000) : `sudo chown 50000 articles_bruts`. Sous Windows et macOS, rien à faire.
