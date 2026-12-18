# MLOps : les thèmes du jour

Toutes les 30 minutes, après le nettoyage, le pipeline prend les articles propres des dernières 24 h, les **vectorise**, les **regroupe** en thèmes, **nomme** chaque thème et **stocke** les thèmes avec leurs articles. Chaque exécution est un **run tracé** : quelles données, quels paramètres, quelles métriques, quels artefacts. On sait donc toujours quel run a produit les thèmes qui sont en base.

```mermaid
flowchart LR
    AP[(articles_propres<br/>dernières 24 h)] --> V["Vectoriser<br/>titre + extrait"]
    V <--> E[(embeddings<br/>cache)]
    V --> R["Regrouper<br/>HDBSCAN"]
    R --> N["Nommer<br/>c-TF-IDF"]
    N --> T[(themes<br/>articles_themes)]
    N --> M[MLflow<br/>params, métriques, artefacts]
    T --- RT[(runs_themes<br/>run_id = id MLflow)]
```

| Où | Quoi |
|---|---|
| `src/gazette/embeddings.py` | texte d'un article, encodeur sentence-transformers, cache en base |
| `src/gazette/themes.py` | un run : fenêtre, regroupement, nommage, métriques, artefacts, écriture en base |
| `src/gazette/suivi.py` | traçage dans MLflow |
| `config/clustering.yaml` | **tous** les paramètres : fenêtre, modèle et révision, HDBSCAN, nommage |
| `config/mots_vides_fr.txt` | mots écartés du nommage |
| `airflow/dags/collecte.py` | tâche `themes`, lancée après `nettoyer` |
| migration `004_themes.sql` | tables `embeddings`, `runs_themes`, `themes`, `articles_themes`, vue `themes_du_jour` |

## Le modèle d'embeddings

- **Modèle** : [`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2), 384 dimensions, multilingue (dont le français), ≈ 120 M de paramètres. Il tourne sur CPU en quelques secondes pour quelques centaines d'articles. Pas d'API externe : ni clé, ni coût, ni texte envoyé à un tiers.
- **Version** : figée par la **révision** (commit du dépôt Hugging Face) dans `config/clustering.yaml`. L'image Airflow télécharge le modèle à cette révision **au build**, puis les tâches tournent hors ligne (`HF_HUB_OFFLINE=1`) : le modèle utilisé est exactement celui tracé dans le run.
- **Entrée** : `titre + ". " + extrait` (extrait borné à 300 caractères au nettoyage). Vecteurs normalisés (norme 1).
- **Cache** : table `embeddings`, clé `(article_id, modele, revision)`, avec le hash du texte. Un article déjà vectorisé n'est pas recalculé ; si son texte change, ou si l'on change de révision, il l'est. La métrique `embeddings_en_cache` le montre à chaque run.
- **Pas de fine-tuning** : le modèle est utilisé tel quel.

## Le regroupement : pourquoi HDBSCAN

Les trois familles vues en séance :

| Approche | Nombre de thèmes | Articles isolés | Pour nous |
|---|---|---|---|
| K-means | à fixer d'avance (k) | forcés dans un groupe | on ne sait pas combien de sujets fera l'actualité du jour, et un fait divers isolé pollue un thème |
| **HDBSCAN** | trouvé seul | laissés en **bruit** | retenu : le nombre de thèmes varie chaque jour, le bruit est honnête et mesurable |
| BERTopic (UMAP + HDBSCAN + c-TF-IDF) | trouvé seul | bruit | toute la chaîne d'un coup, mais plus de paramètres et une réduction de dimension aléatoire : plus dur à évaluer et à reproduire au TD 6 |

On utilise `sklearn.cluster.HDBSCAN` (pas de dépendance en plus), sur les vecteurs normalisés avec la distance euclidienne, qui classe les paires comme la distance cosinus. Pas de réduction de dimension : moins de paramètres, résultat déterministe.

Paramètres (dans `config/clustering.yaml`) :

| Paramètre | Valeur | Effet |
|---|---|---|
| `fenetre_heures` | 24 | articles publiés dans les dernières 24 h |
| `min_cluster_size` | 4 | un thème compte au moins 4 articles |
| `min_samples` | 2 | plus grand = plus prudent, plus d'articles en bruit |
| `cluster_selection_method` | `eom` | thèmes de tailles variées (`leaf` : plus petits et plus nombreux) |
| `cluster_selection_epsilon` | 0.0 | > 0 fusionne les thèmes très proches |

Changer un paramètre : modifier le fichier, **augmenter `version`**, et c'est tout (le dossier `config/` est monté dans Airflow, pas besoin de reconstruire l'image). L'empreinte du fichier (`hash_config`) change d'elle-même et apparaît dans le run suivant.

## Le nommage

Pour chaque thème, les **mots les plus discriminants** par c-TF-IDF (la méthode de BERTopic) : un mot pèse lourd s'il est fréquent dans ce thème et rare dans les autres. Mots d'au moins 3 lettres, sans les mots vides de `config/mots_vides_fr.txt`, présents dans au moins 2 articles. On garde 5 mots-clés ; le **nom** du thème est fait des 3 premiers (« budget · déficit · finances »). Pas de LLM dans cette v1.

## Ce qu'un run trace

Chaque run est un run MLflow de l'expérience **`themes-du-jour`**, nommé `themes-AAAAMMJJ-HHMM` (UTC). Son `run_id` est aussi la clé de `runs_themes`, `themes` et `articles_themes`.

| Quoi | Dans MLflow | En base |
|---|---|---|
| **Données** : fenêtre (début, fin), nombre d'articles, empreinte de l'entrée | paramètres `fenetre_debut`, `fenetre_fin`, `nb_articles`, `hash_entree` | `runs_themes` |
| **Modèle** et sa version | `embeddings_modele`, `embeddings_revision` | `runs_themes.modele`, `revision` |
| **Paramètres** | `hdbscan_*`, `nommage_*`, `config_version`, `config_hash` | `runs_themes.parametres`, `version_config`, `hash_config` |
| **Métriques** | `nb_themes`, `taille_mediane`, `taille_max`, `part_bruit`, `silhouette` (cosinus, hors bruit), `embeddings_calcules`, `embeddings_en_cache`, `duree_s` | `runs_themes.metriques` |
| **Artefacts** | `themes.json` (thèmes nommés, mots-clés, taille, 5 titres d'exemple, résumé du run), `affectations.csv` (chaque article, son thème, sa probabilité), `clustering.yaml` (la config utilisée) | `themes`, `articles_themes` |
| **Statut** | `FINISHED` ou `FAILED` | `termine`, `echec` (+ `erreur`) |

Le run est noté en base dès son début (`en_cours`) : un run qui plante reste visible, avec son erreur. Les thèmes d'un run sont écrits en une seule transaction : en base en entier, ou pas du tout.

**Reproduire un run** : même `hash_entree` (mêmes articles, mêmes textes) + même `config_hash` + même révision du modèle = même résultat (HDBSCAN et le modèle sont déterministes sur CPU).

## Où sont stockés les runs

| Quoi | Où | Sauvegarde |
|---|---|---|
| Runs MLflow (paramètres, métriques, tags, registre au TD 6) | base `mlflow` de notre PostgreSQL (créée par le service `mlflow-init`) | `pg_dump` (TD 8), avec les articles et les thèmes |
| Artefacts (`themes.json`, `affectations.csv`, `clustering.yaml`) | volume Docker `mlflow-data`, envoyés par le serveur (les clients n'y accèdent pas directement) | Azure Blob Storage au TD 9 |
| Thèmes et lien vers le run | tables `runs_themes`, `themes`, `articles_themes` | `pg_dump` |

Pourquoi pas SQLite (le choix par défaut de MLflow) : le fichier serait hors de la sauvegarde PostgreSQL, perdu avec son volume, et verrouillé en entier à chaque écriture (pas d'écritures en parallèle).

Bonnes pratiques retenues pour la production :

- runs dans une vraie base (PostgreSQL), sauvegardée et dont la restauration est testée (TD 8) ;
- artefacts dans un stockage objet (Azure Blob au TD 9), servis par le serveur MLflow ;
- MLflow jamais exposé directement : port lié à `127.0.0.1` en local, derrière Caddy avec authentification et HTTPS sur la VM ; `MLFLOW_SERVER_ALLOWED_HOSTS` limite les noms d'hôte acceptés ;
- même version de MLflow pour le serveur (`mlflow/Dockerfile`) et le client (`requirements.txt`) ; sauvegarde de la base avant toute montée de version (MLflow met son schéma à jour au démarrage) ;
- mot de passe de la base seulement dans `.env` (jamais dans le dépôt), passé au serveur par variable d'environnement.

## Où regarder

**Dans MLflow** : http://localhost:5000 → expérience `themes-du-jour`. Chaque ligne est un run ; on peut trier par métrique, comparer des runs (cases à cocher puis *Compare*) et ouvrir les artefacts.

**En ligne de commande** :

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette themes-du-jour
```

**En SQL** (`docker compose exec postgres psql -U gazette`) :

```sql
-- Les thèmes du jour et le run qui les a produits
SELECT run_id, calcule_le, nom, taille, mots_cles FROM themes_du_jour ORDER BY taille DESC;

-- Les derniers runs
SELECT run_id, statut, fin, nb_articles, metriques->>'nb_themes' AS themes,
       round((metriques->>'part_bruit')::numeric, 2) AS bruit,
       round((metriques->>'silhouette')::numeric, 3) AS silhouette, version_config
FROM runs_themes ORDER BY debut DESC LIMIT 10;

-- Les articles d'un thème du jour
SELECT p.source, p.titre FROM articles_themes at
JOIN articles_propres p ON p.id = at.article_id
WHERE at.theme_id = <theme_id> ORDER BY at.probabilite DESC;
```

**Dans Airflow** : DAG `collecte`, tâche `themes` ; son journal donne le `run_id`, le nombre de thèmes, la part de bruit et la liste des thèmes.

Lancer un run à la main : `docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette themes`.

## Les thèmes du jour

Premier run sur les vraies données, lancé par le pipeline le 17 décembre 2026 :

| | |
|---|---|
| Run | `fc3420e35f0f456e8c9a4d2d8fba1527` (MLflow, expérience `themes-du-jour` ; même `run_id` dans `runs_themes`) |
| Terminé le | 17/12/2026 16:01 UTC |
| Fenêtre | 16/12 16:00 → 17/12 16:00 UTC, **406 articles** propres |
| Modèle | `paraphrase-multilingual-MiniLM-L12-v2`, révision `e8f8c211` |
| Configuration | `2026-12-17.1` (`min_cluster_size` 4, `min_samples` 2, `eom`) |
| Métriques | **25 thèmes**, part de bruit **47 %**, silhouette **0,281** |

Les thèmes, du plus gros au plus petit (nombre d'articles) :

| Thème | Articles | Thème | Articles |
|---|---|---|---|
| présidentielle · lisnard · pen | 41 | modem · assistants · bayrou | 5 |
| kolinka · ginette · hommage | 22 | grenoble · mineure · prostituée | 5 |
| manifestation · préfecture · octobre | 20 | nitrates · européenne · eau | 5 |
| victime · chute · match | 12 | mounim · sabhi · violences | 5 |
| collision · accident · grave | 12 | lycée · région · propos | 5 |
| habitants · ville · lyon | 10 | casques · syrie · bleus | 5 |
| ukraine · adhésion · guerre | 7 | obtempérer · pompiers · flammes | 5 |
| parlement · conjugal · crimes | 7 | loi · epstein · transparence | 5 |
| vanesa · meurtre · bus | 6 | chanteur · fnac · monthieu | 4 |
| tiktok · amende · utilisateurs | 6 | seixas · paul · tour | 4 |
| artificielle · intelligence · travail | 6 | ouest · histoire · afrique | 4 |
| économie · devrait · économique | 6 | chroniqueuse · cnews · kremlin | 4 |
| | | enfant · sexuelles · correctionnel | 4 |

Pour les retrouver : `gazette themes-du-jour`, la vue `themes_du_jour`, ou l'artefact `themes.json` du run dans MLflow.

**Ce qu'on observe** (matière pour le TD 6) :

- Les petits thèmes sont nets : un même événement repris par plusieurs titres (amende TikTok, nitrates, Bayrou relaxé, casques bleus en Syrie, Toulouse 3e ville de France).
- Les gros thèmes mélangent parfois : « présidentielle » réunit la campagne 2027 et le procès du RN ; « victime · chute · match » et « lycée · région · propos » rassemblent des faits divers sans lien, rapprochés par leur vocabulaire.
- Près d'un article sur deux est en bruit : avec `min_cluster_size` 4, un sujet couvert par moins de 4 articles n'est pas un thème. C'est voulu pour l'édition (un thème = un sujet repris par plusieurs titres), mais le seuil est à discuter.
- Quelques mots-clés pauvres : mois (« octobre »), verbes (« devrait »), morceaux de noms (« saint », « denis ») ; à ajouter aux mots vides.

## Pour le TD 6 : qu'est-ce qu'un « bon » regroupement ?

Questions ouvertes, à trancher avec des seuils mesurables :

- La silhouette mesure la séparation géométrique, pas le sens : un thème « Lyon » qui mêle football et faits divers peut avoir une bonne silhouette.
- Quelle part de bruit est acceptable ? Trop bas : thèmes fourre-tout. Trop haut : l'édition perd des sujets.
- Stabilité : deux runs à 30 minutes d'écart, sur presque les mêmes articles, donnent-ils les mêmes thèmes ?
- Couverture : un vrai thème de l'actualité est-il repris par plusieurs sources (nombre de sources distinctes par thème) ?
