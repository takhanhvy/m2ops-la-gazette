# Fiche modèle : les thèmes du jour

Fiche à tenir à jour à chaque nouvelle version en service. Détails techniques : [mlops.md](mlops.md).

| | |
|---|---|
| **Nom** | Thèmes du jour de La gazette |
| **Version en service** | lue dans le registre : `gazette version en-service` (ou la requête SQL de [mlops.md](mlops.md#le-registre-des-versions)). Au 18/12/2026 : `2026-12-18.1` |
| **Responsables** | Vy et Alice |
| **Dernière mise à jour de la fiche** | 18/12/2026 |

## Ce que fait le modèle

Toutes les 30 minutes, il prend les articles de presse française publiés dans les dernières 24 heures (titre et court extrait), et les **regroupe par sujet** : les articles de plusieurs journaux qui parlent du même événement forment un thème. Chaque thème reçoit un **nom** fait de ses mots les plus caractéristiques (« budget · déficit · finances »). Les articles qui ne ressemblent à aucun autre restent **sans thème** (le « bruit »).

Ces thèmes alimentent l'édition du matin (TD 7).

**Comment** : chaque article est transformé en vecteur par un modèle de langue multilingue pré-entraîné (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, révision figée, utilisé tel quel, sur CPU) ; les vecteurs proches sont regroupés par **HDBSCAN** (le nombre de thèmes n'est pas fixé d'avance) ; les noms viennent d'un **c-TF-IDF** (mots fréquents dans le thème, rares ailleurs). Pas de LLM, pas d'API externe : aucun texte ne quitte la machine.

**Ce qu'il ne fait pas** : il ne résume pas les articles, ne juge pas leur importance, ne vérifie pas les faits, ne classe pas dans des rubriques fixes (politique, sport…).

## Les données

| | |
|---|---|
| **Entrée** | table `articles_propres` : titre + extrait (300 caractères au plus) des articles publiés dans les 24 dernières heures |
| **Origine** | flux RSS publics de 8 titres (4 de presse régionale, 4 de presse nationale), voir [sources.csv](../sources.csv) ; collecte polie (robots.txt respecté, toutes les 30 min) |
| **Nettoyage** | règles R01 à R14 ([qualite.md](qualite.md)) : doublons, articles vides, trop anciens, hors sujet (horoscope, jeux…) |
| **Volume** | environ 400 articles par fenêtre de 24 h (406 au premier run réel) |
| **Langue** | français |
| **Données personnelles** | aucune donnée de lecteur ; seuls des titres et extraits publiés par les journaux |
| **Entraînement** | aucun : le modèle de langue est pré-entraîné, HDBSCAN se recalcule à chaque run sur la fenêtre du moment |

## Les métriques

Il n'y a pas de « bonne réponse » de référence : on juge le regroupement sur des métriques internes, leur évolution, et une relecture humaine. Seuils dans `config/evaluation.yaml`.

| Métrique | Premier run réel (17/12/2026) | Seuil de recalage | Seuil de revue (2 jours de suite) |
|---|---|---|---|
| Articles dans la fenêtre | 406 | < 50 | |
| Nombre de thèmes | 25 | hors de 5 à 60 | à plus de 50 % de la médiane des 7 jours d'avant |
| Part de bruit | 47 % | > 65 % | > 55 % |
| Silhouette (cosinus, hors bruit) | 0,281 | < 0,15 | < 0,22 |
| Part du plus gros thème | à mesurer | > 15 % des articles classés | |
| Sources par thème (médiane) | à mesurer | (suivie, sans seuil) | |
| Relecture humaine | 9/10 (18/12/2026, version `2026-12-18.1`) | | < 7 articles bien placés sur 10 |

Chaque run porte son verdict (`accepte`, `revue`, `recale`) en base et dans MLflow. Un run recalé ne remplace pas les thèmes affichés.

## Limites connues

- **Thèmes fourre-tout** : des articles sans lien mais au vocabulaire proche peuvent se retrouver ensemble (faits divers « victime · chute · match ») ; un grand sujet peut en absorber un autre (« présidentielle » a mêlé la campagne 2027 et un procès).
- **Beaucoup de bruit** : près d'un article sur deux n'a pas de thème. C'est voulu (un thème = un sujet repris par au moins 4 articles), mais un sujet couvert par un seul journal n'apparaît pas.
- **Noms parfois pauvres** : mois, verbes ou morceaux de noms propres (« octobre », « devrait », « saint ») dans les noms de thèmes ; la liste de mots vides est à compléter.
- **Titre + extrait seulement** : le modèle ne lit pas l'article entier ; un titre ironique ou vague peut être mal placé.
- **Couverture** : 8 sources, plutôt nationales et de quelques régions ; les thèmes reflètent ce que ces titres publient.
- **Silhouette ≠ sens** : une bonne silhouette dit que les thèmes sont séparés, pas qu'ils sont justes : d'où la relecture.
- **Changer de révision du modèle** demande de reconstruire l'image Airflow (le modèle est téléchargé au build, les tâches tournent hors ligne) ; sinon la candidate échoue et est recalée.
- **Jours calmes** (week-end, fêtes) : moins d'articles, des métriques qui bougent ; les règles de dérive attendent deux jours de suite avant d'alerter.

## Qui décide d'une promotion

1. **Proposer** : n'importe quel membre de l'équipe ouvre une PR qui modifie `config/clustering.yaml` (et augmente `version`), avec le jeu d'hier rafraîchi.
2. **Vérifier** : la CI évalue la configuration sur les articles d'hier ; recalée, elle ne peut pas être mergée.
3. **Décider** : l'autre membre de l'équipe relit la PR (le tableau de la CI, les thèmes obtenus) et l'approuve. **Le merge est la décision de promotion** ; il est tracé dans Git (qui, quand, pourquoi).
4. **Promouvoir** : le pipeline réévalue la configuration sur les données du moment et la met en service si elle passe les seuils ; le registre note la promotion (`par_qui = pipeline`, run d'évaluation).
5. **Revenir en arrière** : n'importe quel membre peut lancer `gazette version retour-arriere --motif "..."` s'il voit un problème ; le motif et son nom sont gardés au journal. On en parle ensuite à l'autre membre, et la correction passe par une nouvelle PR.
6. **Relire** : à chaque nouvelle version, et une fois par semaine, un membre relit 10 articles (`gazette relecture`).

## Historique des versions

| Version | En service depuis | Changement | Décidé par |
|---|---|---|---|
| `2026-12-17.1` | premier run du TD 6 | version initiale du TD 5 : `min_cluster_size` 4, `min_samples` 2, `eom` | Vy et Alice |
| `2026-12-18.1` | 18/12/2026 12:01 (promue par le pipeline après la PR #7 ; retour arrière testé à 12:12, remise à 12:13) | mots vides complétés : mois, verbes (« devrait », « pourrait »…), « saint » ; mêmes paramètres HDBSCAN | Vy et Alice |

L'historique complet, à jour, est dans le registre : `gazette version journal`.
