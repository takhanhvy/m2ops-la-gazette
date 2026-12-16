# Dictionnaire de données

Les tables de PostgreSQL et les fichiers produits par La gazette. Schéma : `src/gazette/migrations/`. Toutes les dates sont en UTC (`TIMESTAMPTZ`).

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
| `payload` | JSON | l'entrée du flux complète, telle que reçue (dont `guid` / `id`, auteur, etc.) |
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

## `schema_migrations`

Une ligne par migration appliquée : `version`, `nom` du fichier, `applique_le`.

## Fichiers

| Chemin | Contenu |
|---|---|
| `articles_bruts/<source>/<id>.json` | un item : `id, source, lien, titre, resume, publie_le, recupere_le, rubrique, payload` (dates en ISO 8601 UTC). Écrit une seule fois. Ignoré par Git. |
| `data/<source>.json` | sortie de `gazette fetch` (TD 2) : les items d'une source lue une fois, au même format que `articles_bruts` |
