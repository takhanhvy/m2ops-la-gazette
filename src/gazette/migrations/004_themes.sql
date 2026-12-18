-- 004 (TD 5) : les thèmes du jour. Les articles propres des dernières 24 h sont vectorisés
-- (table embeddings, qui sert de cache), regroupés par HDBSCAN et nommés par mots-clés.
-- Chaque passage est un « run » tracé dans MLflow ; runs_themes en garde le résumé en base,
-- pour qu'une requête SQL dise quel run a produit les thèmes affichés.

-- Cache des vecteurs : un article n'est vectorisé qu'une fois par modèle et par révision.
-- texte_hash change si le titre ou l'extrait change : le vecteur est alors recalculé.
CREATE TABLE embeddings (
    article_id  TEXT NOT NULL REFERENCES articles_propres (id) ON DELETE CASCADE,
    modele      TEXT NOT NULL,                     -- ex. sentence-transformers/paraphrase-...
    revision    TEXT NOT NULL,                     -- commit du modèle sur Hugging Face
    texte_hash  TEXT NOT NULL,                     -- sha256 du texte vectorisé
    dimension   INTEGER NOT NULL,
    vecteur     REAL[] NOT NULL CHECK (cardinality(vecteur) = dimension),
    calcule_le  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (article_id, modele, revision)
);

-- Un run de regroupement. run_id = l'identifiant du run dans MLflow (même valeur des deux côtés).
CREATE TABLE runs_themes (
    run_id          TEXT PRIMARY KEY,
    debut           TIMESTAMPTZ NOT NULL,
    fin             TIMESTAMPTZ,
    statut          TEXT NOT NULL CHECK (statut IN ('en_cours', 'termine', 'echec')),
    fenetre_debut   TIMESTAMPTZ NOT NULL,          -- articles publiés (ou nettoyés) entre ces dates
    fenetre_fin     TIMESTAMPTZ NOT NULL,
    nb_articles     INTEGER NOT NULL,
    hash_entree     TEXT NOT NULL,                 -- sha256 des (id, texte) des articles en entrée
    modele          TEXT NOT NULL,
    revision        TEXT NOT NULL,
    version_config  TEXT NOT NULL,                 -- champ version de config/clustering.yaml
    hash_config     TEXT NOT NULL,                 -- sha256 du fichier de configuration
    parametres      JSONB NOT NULL,
    metriques       JSONB,
    erreur          TEXT
);
CREATE INDEX runs_themes_statut_fin ON runs_themes (statut, fin DESC);

CREATE TABLE themes (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     TEXT NOT NULL REFERENCES runs_themes (run_id) ON DELETE CASCADE,
    numero     INTEGER NOT NULL,                   -- étiquette donnée par HDBSCAN (0, 1, 2…)
    nom        TEXT NOT NULL,
    mots_cles  TEXT[] NOT NULL,
    taille     INTEGER NOT NULL CHECK (taille > 0),
    UNIQUE (run_id, numero)
);

-- Affectation de chaque article de la fenêtre ; theme_id NULL = bruit (article isolé).
CREATE TABLE articles_themes (
    run_id      TEXT NOT NULL REFERENCES runs_themes (run_id) ON DELETE CASCADE,
    article_id  TEXT NOT NULL REFERENCES articles_propres (id) ON DELETE CASCADE,
    theme_id    BIGINT REFERENCES themes (id) ON DELETE CASCADE,
    probabilite REAL,                              -- force d'appartenance donnée par HDBSCAN
    PRIMARY KEY (run_id, article_id)
);
CREATE INDEX articles_themes_theme ON articles_themes (theme_id);

-- Les thèmes du jour : ceux du dernier run terminé, avec le run qui les a produits.
CREATE VIEW themes_du_jour AS
SELECT t.run_id, r.fin AS calcule_le, t.id AS theme_id, t.numero, t.nom, t.mots_cles, t.taille
FROM themes t
JOIN runs_themes r USING (run_id)
WHERE t.run_id = (
    SELECT run_id FROM runs_themes WHERE statut = 'termine' ORDER BY fin DESC LIMIT 1
);
