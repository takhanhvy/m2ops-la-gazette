# Architecture de La gazette

Les six boîtes du pipeline, ce qui circule entre elles et où ça tourne.
Le schéma est en Mermaid : GitHub l'affiche directement.

```mermaid
flowchart LR
    subgraph EXT["Internet"]
        PQR["Flux RSS PQR<br/>(Ouest-France, Voix du Nord, ...)"]
        PQN["Flux RSS PQN<br/>(Le Monde, Libération, ...)"]
        LECTEUR(("Lecteur·rice"))
    end

    subgraph AZ["Azure for Students · région Danemark · créé par Terraform"]
    BLOB[("Azure Blob Storage<br/>sauvegardes + état Terraform")]
    subgraph SERVEUR["VM Linux Azure · Docker Compose (nos postes en dev)"]
        ORDO["Apache Airflow 3<br/>scheduler + api-server<br/>DAG collecte /30 min, DAG du matin"]

        COL["1 · Collecte<br/>feedparser + httpx<br/>ETag, reprise, politesse"]
        NET["3 · Nettoyage et qualité<br/>règles d'exclusion,<br/>dédoublonnage, rapport"]
        THE["4 · Thèmes<br/>embeddings + clustering,<br/>nommage c-TF-IDF"]
        LIV["5 · Livraison<br/>génération HTML (Jinja2),<br/>contrôles, archive"]

        subgraph PG["2 · Stockage · PostgreSQL"]
            SRC[("sources<br/>+ état de chacune")]
            BRU[("articles_bruts")]
            JRN[("collectes")]
            PRO[("articles_propres")]
            THD[("themes_du_jour")]
            RUNS[("runs")]
        end

        MLF["MLflow<br/>runs tracés + registre de modèles"]
        WEB["Caddy<br/>sert l'édition + l'archive"]

        subgraph SUP["6 · Supervision"]
            PROM["Prometheus<br/>+ Pushgateway"]
            GRAF["Grafana<br/>tableau de bord"]
            ALERT["Alertmanager<br/>alertes"]
            LOKI["Loki<br/>journaux"]
        end
    end
    end

    subgraph FORGE["GitHub"]
        REPO["Dépôt<br/>code + IaC + docs"]
        CI["GitHub Actions<br/>lint, tests, build,<br/>terraform plan/apply"]
        GHCR["GHCR<br/>images Docker"]
    end

    PQR -- "titre, extrait, lien, date" --> COL
    PQN -- "titre, extrait, lien, date" --> COL
    SRC -- "liste des flux actifs" --> COL
    COL -- "items tels quels + provenance" --> BRU
    COL -- "dernière réussite, échecs, sommeil" --> SRC
    COL -- "un passage par source" --> JRN
    BRU --> NET
    NET -- "items normalisés, < 24 h" --> PRO
    PRO --> THE
    THE -- "thèmes nommés + articles" --> THD
    THE -- "paramètres, métriques, artefacts" --> MLF
    MLF -- "version du modèle en service" --> THE
    THD --> LIV
    LIV -- "édition du jour, 7 h" --> WEB
    WEB --> LECTEUR

    ORDO -. "déclenche" .-> COL
    ORDO -. "déclenche" .-> NET
    ORDO -. "déclenche" .-> THE
    ORDO -. "déclenche 7 h" .-> LIV
    COL & NET & THE & LIV -- "début, fin, statut" --> RUNS
    COL & NET & THE & LIV -- "métriques" --> PROM
    PROM --> GRAF
    PROM --> ALERT
    LOKI --> GRAF

    REPO --> CI --> GHCR
    GHCR -- "docker compose pull" --> SERVEUR
    CI -- "Terraform via OIDC" --> AZ
    PG -- "pg_dump quotidien" --> BLOB
```

## Ce qui circule

| De | Vers | Quoi | Quand |
|---|---|---|---|
| Flux RSS | Collecte | titre, extrait (chapô), lien, date de publication, catégorie si présente | toutes les 30 min |
| Collecte | `articles_bruts` (table + fichiers JSON) | titre, résumé, lien, date de publication, rubrique, entrée complète (`payload`), source, date de récupération ; clé `(source, lien)` | à chaque collecte |
| Collecte | `sources`, `collectes` | dernière réussite, échecs consécutifs, sommeil, ETag ; un passage par source (statut, essais, reçus / écrits / ignorés, durée) | à chaque collecte |
| `articles_bruts` | Nettoyage | items pas encore traités | après chaque collecte |
| Nettoyage | `articles_propres`, `rejets` | titre et extrait (≤ 300 car.) normalisés, date UTC, lien, source ; pour un rejet, la règle (`R04_publi`…) | après chaque collecte |
| Contrôles de qualité | `controles`, `metriques/qualite.prom`, Discord | faits vérifiés (ok / échec, valeur, seuil) ; alerte si un fait devient faux | après chaque nettoyage |
| Rapport | `rapports/qualite-AAAA-MM-JJ.md` | entrés, gardés, rejetés par règle et par source, top 5 des rejets | après chaque nettoyage |
| `articles_propres` | Thèmes (TD 5) | titre + extrait des articles des dernières 24 h ; vecteurs en cache dans `embeddings` | après chaque nettoyage (toutes les 30 min) |
| Thèmes | `themes`, `articles_themes`, `runs_themes`, MLflow | thèmes nommés (mots-clés, taille), affectation de chaque article ; run tracé (données, paramètres, métriques, artefacts) | après chaque nettoyage |
| `themes_du_jour` | Livraison | thèmes, sources, liens | 6 h 45 |
| Livraison | Caddy | page HTML de l'édition + archive datée | 7 h 00 |
| Tous les jobs | Prometheus, `runs`, Loki | durée, nb d'items, statut, journaux | à chaque run |

## Où ça tourne

- **En développement** : sur nos postes, avec la même `docker compose` que la production.
- **En production** : une VM Linux sur notre abonnement Azure for Students (région Danemark), créée par Terraform avec son réseau, son stockage Blob et une alerte budgétaire. cloud-init installe Docker et lance la Compose ; les images viennent de GHCR. Rien n'est cliqué dans le portail.
- **Sauvegardes** : `pg_dump` quotidien vers Azure Blob Storage, qui garde aussi l'état Terraform.
- **La forge** : GitHub (dépôt, Actions, GHCR). GitHub Actions se connecte à Azure par identité OIDC (aucun mot de passe stocké) ; les autres secrets sont dans les secrets GitHub et un `.env` non versionné sur la VM.

## Organisation du code

```mermaid
flowchart TD
    airflow["Airflow : DAG collecte<br/>migrer >> charger_sources >> collecter<br/>>> nettoyer >> controler >> rapport<br/>nettoyer >> themes"] -->|lance la commande| cli
    humain["Un membre, dans un terminal"] --> cli
    cli["cli.py<br/>commandes gazette ..."] --> config["config.py<br/>réglages (variables d'environnement)"]
    cli --> sources["sources.py<br/>lit et vérifie sources.csv"]
    cli --> cp["collecte_planifiee.py<br/>un passage : robots, reprises,<br/>fraîcheur, sommeil, journaux, fichiers"]
    cli --> db["db.py<br/>migrations et SQL"]
    cp --> collecte["collecte.py<br/>client HTTP poli, flux RSS/Atom -> Items"]
    cp --> db
    collecte --> modeles["modeles.py<br/>Item, ArticleBrut, Passage, SourceACollecter,<br/>Article, Verdict"]
    cp --> modeles
    db --> modeles
    db --> sources
    cli --> nettoyage["nettoyage.py<br/>un passage : normaliser, juger, ranger"]
    nettoyage --> normalisation["normalisation.py<br/>fonctions pures (HTML, encodage, UTC…)"]
    nettoyage --> regles["regles.py + regles.toml<br/>règles d'exclusion R01…R14"]
    nettoyage --> db
    cli --> controles["controles.py<br/>faits SQL, métriques, alerte Discord"]
    cli --> rapport["rapport.py<br/>rapport de qualité du jour"]
    regles --> modeles
    cli --> deploiement["deploiement.py<br/>inscrire, évaluer, promouvoir,<br/>faire tourner la version en service"]
    deploiement --> registre["registre.py<br/>versions_modele, journal,<br/>promotion, retour arrière"]
    deploiement --> themes["themes.py + config/clustering.yaml<br/>un run : fenêtre 24 h, HDBSCAN,<br/>mots-clés c-TF-IDF, métriques"]
    themes --> evaluation["evaluation.py + config/evaluation.yaml<br/>seuils, dérive, verdict"]
    cli --> relecture["relecture.py<br/>échantillon relu par un humain"]
    registre --> db
    relecture --> db
    themes --> embeddings["embeddings.py<br/>titre + extrait -> vecteur,<br/>cache dans la table embeddings"]
    themes --> suivi["suivi.py<br/>traçage du run dans MLflow"]
    themes --> db
    embeddings --> db
```

- `cli.py` est le seul point d'entrée : Airflow lance les mêmes commandes qu'un membre dans son terminal. Airflow n'importe pas notre code (il vit dans son propre venv dans l'image), et le code de sortie de la commande donne la couleur de la tâche.
- Les dépendances vont dans un seul sens, de haut en bas : `modeles.py` n'importe rien du projet, et la base (`db.py`) ne dépend pas du code de collecte.
- Le nettoyage (TD 4) suit ce schéma : un module, une commande `gazette nettoyer`, une tâche du DAG. Le regroupement (TD 5) aussi : `gazette themes`, tâche `themes` ; au TD 6, la même commande lit la version en service dans le registre et évalue chaque run. La publication fera de même.

