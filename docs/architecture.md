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
| Nettoyage | `articles_propres` | texte normalisé (titre + extrait), langue, date UTC, motif d'exclusion le cas échéant | après chaque collecte |
| `articles_propres` | Thèmes | articles des dernières 24 h | 6 h 15 |
| Thèmes | `themes_du_jour`, MLflow | thèmes nommés, articles rattachés ; run tracé | 6 h 15 – 6 h 40 |
| `themes_du_jour` | Livraison | thèmes, sources, liens | 6 h 45 |
| Livraison | Caddy | page HTML de l'édition + archive datée | 7 h 00 |
| Tous les jobs | Prometheus, `runs`, Loki | durée, nb d'items, statut, journaux | à chaque run |

## Où ça tourne

- **En développement** : sur nos postes, avec la même `docker compose` que la production.
- **En production** : une VM Linux sur notre abonnement Azure for Students (région Danemark), créée par Terraform avec son réseau, son stockage Blob et une alerte budgétaire. cloud-init installe Docker et lance la Compose ; les images viennent de GHCR. Rien n'est cliqué dans le portail.
- **Sauvegardes** : `pg_dump` quotidien vers Azure Blob Storage, qui garde aussi l'état Terraform.
- **La forge** : GitHub (dépôt, Actions, GHCR). GitHub Actions se connecte à Azure par identité OIDC (aucun mot de passe stocké) ; les autres secrets sont dans les secrets GitHub et un `.env` non versionné sur la VM.
