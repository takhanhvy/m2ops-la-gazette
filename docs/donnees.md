# Dictionnaire et contrat de données

Les tables de PostgreSQL et les fichiers produits par La gazette, et ce qu'on promet sur eux (le **contrat** : schéma, fraîcheur, rétention, ce qu'on ne stocke pas). Schéma : `src/gazette/migrations/`. Toutes les dates sont en UTC (`TIMESTAMPTZ`).

## Le contrat en bref

| Engagement | Valeur | Vérifié par |
|---|---|---|
| Schéma | celui de ce document, versionné par migrations (`schema_migrations`) | `gazette migrate` à chaque passage |
| Fraîcheur | une collecte réussie il y a moins de 2 h ; les items bruts sont nettoyés dans la demi-heure | contrôles `fraicheur_collecte_h`, `tout_brut_traite` |
| Qualité de `articles_propres` | pas de titre vide, pas de date future, pas de lien en double, extrait ≤ 300 caractères, ≥ 30 articles par 24 h | contrôles de qualité (`docs/qualite.md`) |
| Traçabilité | chaque article propre ou rejeté porte l'`id` de son item brut, qui porte sa source et son passage de collecte | clés étrangères |
| Rétention du brut | **90 jours** (table `articles_bruts`, fichiers `articles_bruts/`) ; `articles_propres` et `rejets` partent avec leur brut | DAG `retention`, chaque nuit |
| Rétention des éditions (TD 7) | les éditions de moins d'un mois restent servies sur la VM ; plus vieilles, elles sont déplacées vers un stockage froid (Azure Blob, niveau *Cool* puis *Archive*) et gardées 1 an | à mettre en place au TD 7 |
| Rapports et contrôles | rapports de qualité gardés dans `rapports/` ; table `controles` gardée 1 an | |

### Ce qu'on stocke, et ce qu'on ne stocke pas

On ne garde que ce qu'on a le droit de republier : **titre, extrait court (≤ 300 caractères), lien, date, source** (et la rubrique donnée par le flux). Jamais le texte intégral d'un article : les flux RSS n'en donnent qu'un chapô, et on ne visite pas les pages.

**Aucune donnée personnelle** n'est stockée sur les lecteurs ni sur les journalistes : les champs d'auteur et de crédit photo (`author`, `authors`, `author_detail`, `contributors`, `credit`, `media_credit`, `publisher_detail`) sont retirés de l'entrée du flux avant stockage (`collecte.CHAMPS_PERSONNELS`). La migration 003 les a retirés des items déjà en base, et le DAG `retention` les retire des fichiers JSON. Les noms de personnes cités dans un titre d'actualité restent : ils font partie de l'information publiée par le journal.

### Traçabilité

D'un article propre, on remonte à l'item brut, à sa source et au passage de collecte qui l'a trouvé :

```sql
SELECT p.titre, b.recupere_le, b.payload->>'link' AS lien_du_flux, s.url_flux, c.debut AS collecte
FROM articles_propres p
JOIN articles_bruts b ON b.id = p.id           -- même id : l'item brut
JOIN sources s ON s.nom = b.source             -- le flux d'origine
JOIN collectes c ON c.id = b.collecte_id       -- le passage de collecte
WHERE p.id = '...';
```

Le fichier `articles_bruts/<source>/<id>.json` garde l'item tel que reçu. Un rejet se relit de la même façon (`rejets.id`), avec sa règle, ce qui l'a déclenchée (`detail`) et, pour un doublon, l'article gardé (`doublon_de`).

## `sources` : les flux et leur état

Une ligne par flux de `sources.csv`. Les premières colonnes viennent du CSV (`gazette load-sources`), les suivantes sont tenues par la collecte.

| Champ | Type | Origine | Description |
|---|---|---|---|
| `nom` | texte, clé | CSV | nom de la source (« Le Monde ») |
| `type` | `PQR` / `PQN` | CSV | presse quotidienne régionale ou nationale |
| `region` | texte | CSV | région couverte (« National » pour la PQN) |
| `url_flux` | texte | CSV | adresse du flux RSS / Atom |
| `actif` | booléen | CSV | la source est-elle collectée |
| `mis_a_jour_le` | date | CSV | dernier chargement depuis le CSV |
| `derniere_collecte` | date | collecte | dernier passage, réussi ou non |
| `dernier_statut` | texte | collecte | `ok`, `inchange` (304), `erreur` ou `interdit` (robots.txt) |
| `derniere_erreur` | texte | collecte | message de la dernière erreur, vide après une réussite |
| `derniere_reussite` | date | collecte | dernier passage `ok` ou `inchange` |
| `echecs_consecutifs` | entier | collecte | passages en échec d'affilée ; remis à 0 par une réussite |
| `en_sommeil_jusqu_a` | date | collecte | renseigné au 3ᵉ échec d'affilée : la source n'est plus interrogée avant cette date |
| `etag` | texte | collecte | en-tête `ETag` du dernier flux reçu, renvoyé en `If-None-Match` |
| `last_modified` | texte | collecte | en-tête `Last-Modified`, renvoyé en `If-Modified-Since` |

## `articles_bruts` : les items tels que reçus

Une ligne par item. Clé naturelle : `(source, lien)`, unique. Le même contenu est écrit en JSON dans `articles_bruts/<source>/<id>.json`.

| Champ | Type | Description |
|---|---|---|
| `id` | texte, clé | 16 premiers caractères hexadécimaux du SHA-256 de `source` + `lien` : stable d'un passage à l'autre |
| `source` | texte | nom de la source (référence `sources.nom`) |
| `lien` | texte | adresse de l'article, sans paramètres de suivi (`utm_*`, `xtor`, `at_medium`, `at_campaign`) ni ancre |
| `titre` | texte | titre, sans balises HTML ni entités |
| `resume` | texte | chapô ou extrait (`description` en RSS, `summary` en Atom), sans HTML ; peut être vide |
| `publie_le` | date | date de publication (`pubDate` en RSS, `published` ou `updated` en Atom), convertie en UTC ; vide si le flux n'en donne pas |
| `recupere_le` | date | moment où la collecte l'a lu |
| `rubrique` | texte | catégories du flux (`category` / `tags`), séparées par des virgules ; vide si absentes |
| `payload` | JSON | l'entrée du flux telle que reçue (dont `guid` / `id`, image…), **sans** les champs d'auteur et de crédit photo (données personnelles) |
| `collecte_id` | entier | passage qui l'a trouvé (référence `collectes.id`) ; table seulement |

## `collectes` : le journal des passages

Une ligne par source et par passage.

| Champ | Type | Description |
|---|---|---|
| `id` | entier, clé | numéro du passage |
| `source` | texte | source interrogée |
| `debut`, `fin` | date | début et fin du passage sur cette source |
| `duree_ms` | entier | durée en millisecondes, essais et attentes compris |
| `statut` | texte | `ok`, `inchange`, `erreur` ou `interdit` |
| `code_http` | entier | dernier code HTTP reçu ; vide si le serveur n'a pas répondu |
| `tentatives` | entier | nombre d'essais (plus de 1 : erreur transitoire réessayée) |
| `recus` | entier | items valides dans le flux |
| `ecrits` | entier | items nouveaux, ajoutés à `articles_bruts` |
| `ignores` | entier | items trop anciens (plus de 48 h) ou déjà connus |
| `erreur` | texte | message d'erreur |
| `mise_en_sommeil` | booléen | ce passage a mis la source en sommeil |

## `articles_propres` : les articles gardés par le nettoyage (TD 4)

Une ligne par item brut gardé. Clé : le même `id` que dans `articles_bruts`.

| Champ | Type | Description |
|---|---|---|
| `id` | texte, clé | id de l'item brut (référence `articles_bruts.id`) |
| `source` | texte | source (référence `sources.nom`) |
| `lien` | texte | adresse de l'article |
| `titre` | texte, non vide | titre normalisé : encodage réparé, sans HTML, entités décodées, espaces compactés |
| `titre_cle` | texte | forme de comparaison : sans préfixe de rubrique, minuscules, sans accents ni ponctuation (doublons, et regroupement au TD 5) |
| `extrait` | texte, ≤ 300 caractères | résumé normalisé, coupé à la fin d'un mot avec « … » ; peut être vide |
| `publie_le` | date | date de publication en UTC ; vide si le flux n'en donne pas |
| `rubrique` | texte | rubriques du flux, normalisées |
| `nettoye_le` | date | moment du nettoyage |
| `nettoyage_id` | entier | passage du nettoyage (référence `nettoyages.id`) |

## `rejets` : les items écartés, et pourquoi

| Champ | Type | Description |
|---|---|---|
| `id` | texte, clé | id de l'item brut |
| `source` | texte | source |
| `regle` | texte | identifiant de la règle (`R04_publi`…, voir `docs/qualite.md`) |
| `detail` | texte | ce qui a déclenché la règle (texte trouvé, score de Jaccard…) |
| `doublon_de` | texte | pour un doublon : l'id de l'article gardé |
| `rejete_le`, `nettoyage_id` | date, entier | moment et passage du nettoyage |

## `nettoyages` : le journal des passages du nettoyage

`id`, `debut`, `fin`, `version_regles` (champ `version` de `regles.toml`), `entres`, `gardes`, `rejetes`.

## `controles` : l'historique des contrôles de qualité

Une ligne par contrôle et par passage : `verifie_le`, `nom`, `valeur` mesurée, `seuil`, `ok`, `detail` (par exemple les ids en cause).

## Thèmes du jour (TD 5)

Le détail (modèle, paramètres, où lire les runs) est dans [mlops.md](mlops.md).

### `embeddings` : le cache des vecteurs

Clé : `(article_id, modele, revision)`. `article_id` référence `articles_propres.id` (supprimé avec l'article). `texte_hash` = sha256 du texte vectorisé (titre + extrait) : s'il change, le vecteur est recalculé. `dimension` (384), `vecteur` (tableau de réels), `calcule_le`.

### `runs_themes` : un run de regroupement

| Champ | Type | Description |
|---|---|---|
| `run_id` | texte, clé | identifiant du run dans MLflow (même valeur des deux côtés) |
| `debut`, `fin` | date | début et fin du run |
| `statut` | texte | `en_cours`, `termine` ou `echec` |
| `fenetre_debut`, `fenetre_fin` | date | articles publiés (ou nettoyés, sans date de publication) dans cet intervalle |
| `nb_articles` | entier | articles en entrée |
| `hash_entree` | texte | sha256 des (id, texte) des articles en entrée : même valeur = même entrée |
| `modele`, `revision` | texte | modèle d'embeddings et commit Hugging Face |
| `version_config`, `hash_config` | texte | champ `version` et empreinte de `config/clustering.yaml` (+ mots vides) |
| `parametres`, `metriques` | JSON | paramètres du run ; nb de thèmes, taille médiane, part de bruit, silhouette, durée… |
| `erreur` | texte | message d'erreur d'un run en échec |

### `themes` et `articles_themes`

`themes` : `id`, `run_id` (référence `runs_themes`), `numero` (étiquette HDBSCAN), `nom` (3 premiers mots-clés), `mots_cles` (tableau de 5 mots), `taille`.

`articles_themes` : clé `(run_id, article_id)`, `theme_id` (vide = bruit : article isolé), `probabilite` (force d'appartenance donnée par HDBSCAN). Chaque run garde ses propres thèmes : on compare deux runs sans rien écraser.

La vue `themes_du_jour` donne les thèmes du dernier run terminé **et non recalé**, avec son `run_id`.

## Évaluation et registre (TD 6)

Le détail (seuils, promotion, retour arrière) est dans [mlops.md](mlops.md).

Colonnes ajoutées à `runs_themes` : `version` (version du modèle qui a tourné), `role` (`production` ou `candidat`), `verdict` (`accepte`, `revue`, `recale` ; vide pour les runs du TD 5), `motifs` (JSON : liste des seuils franchis ou règles déclenchées).

### `versions_modele` : le registre

| Champ | Type | Description |
|---|---|---|
| `version` | texte, clé | champ `version` de `config/clustering.yaml` |
| `hash_config` | texte, unique | sha256 des deux fichiers (fins de ligne Unix) |
| `config_yaml`, `mots_vides` | texte | le texte complet des deux fichiers : la version se relit sans le fichier |
| `modele`, `revision`, `parametres` | texte, JSON | les paramètres lisibles |
| `statut` | texte | `candidat`, `production` (une seule ligne, index unique), `retiree`, `recalee` |
| `run_evaluation` | texte | run qui l'a évaluée |
| `inscrite_le`, `inscrite_par` | date, texte | inscription |
| `promue_le`, `par_qui`, `motif` | date, texte | dernière mise en service ; dernier changement de statut, par qui, pourquoi |

### `journal_versions` : l'historique du registre

Une ligne par changement de statut, jamais modifiée : `le`, `version`, `action` (`inscription`, `promotion`, `recalage`, `retrait`, `retour_arriere`), `de_statut`, `a_statut`, `par_qui`, `motif`, `run_id`.

### `relectures` : la relecture humaine

Clé `(run_id, article_id)` : `theme` (nom du thème au moment de la relecture), `bien_place` (booléen), `commentaire`, `relu_par`, `relu_le`.

## `schema_migrations`

Une ligne par migration appliquée : `version`, `nom` du fichier, `applique_le`.

## Fichiers

| Chemin | Contenu |
|---|---|
| `eval/jeu-hier.jsonl` | articles propres d'une journée (un JSON par ligne : `id, source, lien, titre, titre_cle, extrait, publie_le, rubrique`), évalués par la CI. Commité (dépôt privé). |
| `relectures/relecture-*.csv` | échantillons relus (séparateur `;`) : `run_id, article_id, source, titre, theme, mots_cles, bien_place, commentaire`. Commités. |
| `articles_bruts/<source>/<id>.json` | un item : `id, source, lien, titre, resume, publie_le, recupere_le, rubrique, payload` (dates en ISO 8601 UTC). Écrit une seule fois. Ignoré par Git. |
| `rapports/qualite-AAAA-MM-JJ.md` et `.json` | rapport de qualité du jour (jour UTC), réécrit à chaque passage : entrés, gardés, rejetés par règle et par source, top 5 des rejets, contrôles |
| `metriques/qualite.prom` | métriques au format Prometheus, réécrites à chaque contrôle. Ignoré par Git. |
| `data/<source>.json` | sortie de `gazette fetch` (TD 2) : les items d'une source lue une fois, au même format que `articles_bruts` |
