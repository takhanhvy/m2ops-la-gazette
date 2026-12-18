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
| `src/gazette/evaluation.py` (TD 6) | seuils, dérive, verdict d'un run |
| `src/gazette/registre.py`, `deploiement.py` (TD 6) | registre des versions ; un passage : inscrire, évaluer, promouvoir, faire tourner la version en service |
| `src/gazette/relecture.py` (TD 6) | relecture humaine d'un échantillon |
| `config/evaluation.yaml` (TD 6) | seuils, règles de dérive, relecture |
| migration `005_evaluation.sql` (TD 6) | `versions_modele`, `journal_versions`, `relectures`, verdict sur `runs_themes` |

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

Changer un paramètre : depuis le TD 6, c'est une **PR** qui modifie le fichier et **augmente `version`** ; la CI l'évalue, le merge la fait promouvoir par le pipeline (voir [Promotion par la CI](#promotion-par-la-ci)). Le dossier `config/` est monté dans Airflow : pas besoin de reconstruire l'image.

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
| **Évaluation** (TD 6) | étiquettes `verdict`, `motifs`, `version`, `role` ; métrique `recale` ; paramètres `seuil_*`, `derive_*`, `evaluation_version` | `runs_themes.verdict`, `motifs`, `version`, `role` |

Le run est noté en base dès son début (`en_cours`) : un run qui plante reste visible, avec son erreur. Les thèmes d'un run sont écrits en une seule transaction : en base en entier, ou pas du tout.

**Reproduire un run** : même `hash_entree` (mêmes articles, mêmes textes) + même `config_hash` + même révision du modèle = même résultat (HDBSCAN et le modèle sont déterministes sur CPU).

## Où sont stockés les runs

| Quoi | Où | Sauvegarde |
|---|---|---|
| Runs MLflow (paramètres, métriques, tags) | base `mlflow` de notre PostgreSQL (créée par le service `mlflow-init`) | `pg_dump` (TD 8), avec les articles et les thèmes |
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

## Évaluer sans vérité terrain (TD 6)

Personne ne nous donne la « bonne » liste de thèmes du jour. On juge donc un regroupement de trois façons :

| Ce qu'on mesure | Comment | Ce que ça ne dit pas |
|---|---|---|
| Séparation des thèmes | **silhouette** (cosinus, hors bruit) | le sens : un thème « Lyon » qui mêle football et faits divers peut être bien séparé |
| Couverture | **part de bruit** (articles sans thème) | trop bas = thèmes fourre-tout ; trop haut = l'édition perd des sujets |
| Garde-fous de forme | **nombre de thèmes**, **part du plus gros thème** parmi les articles classés | si les thèmes sont justes |
| Reprise par plusieurs titres | **sources par thème** (médiane), mesurée et tracée, sans seuil pour l'instant | |
| Le sens | **relecture humaine** de 10 articles, résultat enregistré | ce n'est qu'un échantillon |
| L'évolution | **dérive** : comparaison avec les jours précédents | la cause (actualité calme ou modèle à revoir) |

Ce qu'on **ne peut pas** mesurer automatiquement : si un thème correspond à un vrai sujet d'actualité, si son nom est compréhensible, si un sujet important manque. C'est le rôle de la relecture.

### Les seuils (`config/evaluation.yaml`)

Choisis par l'équipe le 18/12/2026 à partir du premier run réel (406 articles, 25 thèmes, 47 % de bruit, silhouette 0,281), avec de la marge pour les jours calmes.

| Verdict | Règle | Valeur | Effet |
|---|---|---|---|
| **recale** | articles dans la fenêtre | < 50 | le run n'écrit **pas** de thèmes ; ceux d'avant restent affichés ; une candidate recalée n'est pas promue ; tâche Airflow rouge |
| | part de bruit | > 65 % | |
| | silhouette | < 0,15 (ou non calculable) | |
| | plus gros thème | > 15 % des articles classés | |
| | nombre de thèmes | hors de 5 à 60 | |
| **revue** (dérive) | silhouette | < 0,22 deux jours de suite | thèmes publiés ; un humain doit regarder (verdict et motif sur le run) |
| | part de bruit | > 55 % deux jours de suite | |
| | nombre de thèmes | à plus de 50 % de la médiane des 7 jours d'avant, deux jours de suite | |
| | relecture | < 7 bien placés sur 10 | |
| **accepte** | tout le reste | | thèmes publiés |

« Deux jours de suite » : le run courant **et** la médiane des runs en service de la veille (jours UTC) franchissent la règle. Une seule mauvaise journée n'est pas une dérive : la presse change de sujets tous les jours. Ces règles sont vérifiées **à chaque run**, dans le pipeline (`src/gazette/evaluation.py`).

Ce qui déclenche une **revue** (et éventuellement un changement de paramètres, par une PR) : un verdict `revue`, deux runs `recale` dans la même journée, ou une relecture sous le seuil. Pas de ré-entraînement automatique : HDBSCAN se réapprend déjà à chaque run, ce qu'on change ce sont ses réglages, et c'est une décision humaine.

### Relecture humaine

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette relecture tirer
# -> relectures/relecture-AAAAMMJJ-HHMM-<run>.csv : 10 articles classés du dernier run publié
# Ouvrir le fichier (Excel ou éditeur), remplir bien_place par oui / non, un commentaire si besoin.
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette relecture importer \
    /opt/gazette/relectures/relecture-....csv --par Vy
```

Le résultat va dans la table `relectures` (qui, quand, chaque jugement), sur le run dans MLflow (métriques `relecture_bien_places`, `relecture_taille`, étiquette `relecture_par`), et le fichier rempli reste dans `relectures/` (commité). Sous 7 sur 10, le run passe en `revue`. On relit à chaque nouvelle version, et une fois par semaine.

## Le registre des versions

Une **version du modèle** est une configuration : `config/clustering.yaml` + `config/mots_vides_fr.txt` (modèle d'embeddings et sa révision, paramètres de HDBSCAN, nommage). HDBSCAN est réappris à chaque run : il n'y a pas d'objet entraîné à versionner, ce sont ces réglages qu'on promeut et qu'on remet en service. On a préféré une table PostgreSQL au registre de modèles de MLflow, pensé pour des modèles entraînés : le pipeline lit déjà la base, et une requête suffit.

Table `versions_modele` (migration `005_evaluation.sql`) : `version`, `hash_config`, le **texte complet** des deux fichiers, `parametres`, `statut`, `run_evaluation`, `promue_le`, `par_qui`, `motif`. Statuts : `candidat` → `production` → `retiree`, ou `candidat` → `recalee`. **Une seule** version `production` (index unique). Chaque changement de statut est une ligne de `journal_versions` (qui, quand, pourquoi, quel run).

**Au démarrage, le pipeline lit la version en service dans le registre**, pas dans le fichier : le fichier *propose* une version, le registre *dispose*.

Quelle version tourne ce matin, et avec quels paramètres ?

```sql
SELECT version, promue_le, par_qui, motif, parametres
FROM versions_modele WHERE statut = 'production';
```

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version en-service
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version liste
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version journal
```

## Promotion par la CI

```mermaid
flowchart LR
    PR["PR : clustering.yaml<br/>+ version augmentée"] --> CI["CI, job evaluation<br/>articles d'hier, vrai modèle,<br/>seuils"]
    CI -- recalée --> X[merge bloqué]
    CI -- acceptée --> M[merge sur main]
    M --> P["git pull sur la machine<br/>(config/ monté dans Airflow)"]
    P --> I["run suivant : empreinte inconnue<br/>-> inscrite « candidat »"]
    I --> E["run candidat sur les données<br/>du moment, évalué"]
    E -- passe --> PROD["promue « production »<br/>par pipeline, tracé au journal"]
    E -- recalée --> R["« recalee » ; la version<br/>en service continue"]
```

1. **Changer un paramètre = une PR.** On modifie `config/clustering.yaml` (ou les mots vides) et on **augmente `version`** (la CI le vérifie). On rafraîchit le jeu d'hier : `gazette exporter-jeu` → `eval/jeu-hier.jsonl` (voir `eval/README.md` ; le dépôt est privé).
2. **La CI évalue.** Le job `evaluation` lance `gazette evaluer` : la configuration de la PR, le vrai modèle, les articles d'hier, les seuils de `config/evaluation.yaml`. Le tableau des métriques s'affiche dans le résumé du run GitHub Actions. Recalée → job rouge → merge impossible (le job `evaluation` est un contrôle obligatoire de la protection de branche).
3. **Le merge promeut.** Une fois la config sur la machine, le run suivant voit une empreinte inconnue : il l'inscrit comme candidate, la fait tourner sur les données du moment, et la promeut si elle passe les seuils (sinon elle est recalée et la version en service continue). Le journal garde la promotion (`par_qui` = `pipeline`, motif, run d'évaluation) ; la PR garde qui a décidé.

Aujourd'hui, l'arrivée de la config sur la machine est un `git pull` ; au TD 7/9, le déploiement automatique sur la VM supprimera ce geste.

Garde-fous : une version déjà connue n'est jamais réinscrite (après un retour arrière, le fichier plus récent ne revient pas tout seul) ; une version au même nom mais à l'empreinte différente est refusée (le pipeline continue avec la version en service et le signale dans son journal) ; une candidate dont le modèle n'est pas dans l'image (nouvelle révision) échoue et est recalée : changer de révision demande aussi de reconstruire l'image Airflow.

## Retour arrière

Revenir à la version précédente est **une commande** ; le run suivant l'utilise (pas de redémarrage) :

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version retour-arriere \
    --motif "thèmes fourre-tout depuis la 2026-12-18.1" --par Vy
# -> Retour arrière : 2026-12-18.1 -> 2026-12-17.1

# Revenir à la version actuelle :
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version promouvoir 2026-12-18.1 \
    --motif "fin du test de retour arrière" --par Vy

# Vérifier :
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette version journal -n 5
```

- La version quittée passe en `retiree`, la précédente en `production`, dans une seule transaction (jamais zéro ni deux versions en service).
- `--motif` est obligatoire : le journal dit qui a fait quoi et pourquoi.
- Promouvoir une version `recalee` demande `--forcer`.
- Testé automatiquement : `tests/test_registre.py::test_retour_arriere_aller_retour` (v1 → v2 → retour à v1, le pipeline fait tourner v1 malgré le fichier v2 → retour à v2, journal vérifié).

**Exécution réelle** : le 18/12/2026, sur le PC de Vy (heures du journal en UTC ; +1 h pour Paris).

1. 11:01 : après le merge de la PR #7, le run suivant a inscrit `2026-12-18.1` (mots vides complétés), l'a évaluée sur 507 articles (verdict `accepte`, run `0b0ef2a2…`) et l'a promue ; `2026-12-17.1` est passée en `retiree`.
2. 11:12 : `gazette version retour-arriere --motif "test du TD 6" --par Vy` a remis `2026-12-17.1` en service.
3. 11:13 : `gazette version promouvoir 2026-12-18.1 --motif "fin du test" --par Vy` a remis la version actuelle.

```text
$ gazette version journal -n 6
18/12/2026 11:13:13  2026-12-18.1     promotion       retiree -> production  par Vy : fin du test
18/12/2026 11:13:13  2026-12-17.1     retrait         production -> retiree  par Vy : remplacée par 2026-12-18.1 (promotion)
18/12/2026 11:12:34  2026-12-17.1     retour_arriere  retiree -> production  par Vy : test du TD 6
18/12/2026 11:12:34  2026-12-18.1     retrait         production -> retiree  par Vy : remplacée par 2026-12-17.1 (retour_arriere)
18/12/2026 11:01:13  2026-12-18.1     promotion       candidat -> production  par pipeline : évaluation accepte sur 507 articles [run 0b0ef2a2c7554b7eaff082abc651da79]
18/12/2026 11:01:13  2026-12-17.1     retrait         production -> retiree  par pipeline : remplacée par 2026-12-18.1 (promotion)
```

Première relecture humaine, sur le run `0b0ef2a2…` (version `2026-12-18.1`) : **9 articles bien placés sur 10** (minimum 7), fichier [`relectures/relecture-20261218-1100-0b0ef2a2.csv`](../relectures/relecture-20261218-1100-0b0ef2a2.csv), relu par Claude et vérifié par Vy. Le mal placé : un portrait d'éleveur rangé dans un thème fourre-tout de faits divers (« homme · interpellé · originale ») ; à surveiller : un thème « enlèvement » qui semble mêler deux affaires.

## Fiche modèle

Voir [`docs/fiche-modele.md`](fiche-modele.md) : ce que fait le modèle, les données, les métriques, les limites connues, qui décide d'une promotion.
