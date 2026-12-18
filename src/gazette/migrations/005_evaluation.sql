-- 005 (TD 6) : évaluation, registre des versions, relecture humaine.
--
-- Une « version du modèle » est une configuration du regroupement : config/clustering.yaml et
-- config/mots_vides_fr.txt (modèle d'embeddings et sa révision, paramètres de HDBSCAN, nommage).
-- HDBSCAN se réapprend à chaque run : ce qu'on versionne, promeut et remet en service, ce sont
-- ces réglages. Le registre garde leur texte complet : la version en service se relit en base,
-- sans dépendre du fichier présent sur la machine.

CREATE TABLE versions_modele (
    version         TEXT PRIMARY KEY,                 -- champ version de clustering.yaml
    hash_config     TEXT NOT NULL UNIQUE,             -- sha256 des deux fichiers (fins de ligne LF)
    config_yaml     TEXT NOT NULL,                    -- clustering.yaml tel quel
    mots_vides      TEXT NOT NULL,                    -- mots_vides_fr.txt tel quel
    modele          TEXT NOT NULL,
    revision        TEXT NOT NULL,
    parametres      JSONB NOT NULL,                   -- les paramètres lisibles (comme dans MLflow)
    statut          TEXT NOT NULL
                    CHECK (statut IN ('candidat', 'production', 'retiree', 'recalee')),
    run_evaluation  TEXT,                             -- run qui l'a évaluée avant promotion
    inscrite_le     TIMESTAMPTZ NOT NULL DEFAULT now(),
    inscrite_par    TEXT NOT NULL,
    promue_le       TIMESTAMPTZ,                      -- dernière mise en service
    par_qui         TEXT,                             -- qui a fait le dernier changement de statut
    motif           TEXT
);
-- Une seule version en service à la fois : la base refuse une deuxième ligne « production ».
CREATE UNIQUE INDEX versions_modele_une_production ON versions_modele ((true))
    WHERE statut = 'production';

-- Le journal du registre : chaque changement de statut, qui, quand, pourquoi. Jamais modifié.
CREATE TABLE journal_versions (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    le          TIMESTAMPTZ NOT NULL DEFAULT now(),
    version     TEXT NOT NULL REFERENCES versions_modele (version),
    action      TEXT NOT NULL
                CHECK (action IN ('inscription', 'promotion', 'recalage', 'retrait',
                                  'retour_arriere')),
    de_statut   TEXT,
    a_statut    TEXT NOT NULL,
    par_qui     TEXT NOT NULL,
    motif       TEXT,
    run_id      TEXT
);
CREATE INDEX journal_versions_version ON journal_versions (version, le);

-- Le verdict de l'évaluation sur chaque run, et la version qui a tourné.
--   role    : production (la version en service) ou candidat (une version évaluée avant promotion)
--   verdict : accepte (seuils tenus), revue (dérive : un humain doit regarder, les thèmes sont
--             quand même publiés), recale (seuil franchi : les thèmes ne sont pas écrits)
ALTER TABLE runs_themes
    ADD COLUMN version TEXT,
    ADD COLUMN role    TEXT NOT NULL DEFAULT 'production' CHECK (role IN ('production', 'candidat')),
    ADD COLUMN verdict TEXT CHECK (verdict IN ('accepte', 'revue', 'recale')),
    ADD COLUMN motifs  JSONB NOT NULL DEFAULT '[]';
-- Les runs du TD 5, antérieurs au registre : leur version est celle de leur fichier.
UPDATE runs_themes SET version = version_config WHERE version IS NULL;

-- Les thèmes du jour : ceux du dernier run terminé et non recalé (un run recalé n'a pas de thèmes).
CREATE OR REPLACE VIEW themes_du_jour AS
SELECT t.run_id, r.fin AS calcule_le, t.id AS theme_id, t.numero, t.nom, t.mots_cles, t.taille
FROM themes t
JOIN runs_themes r USING (run_id)
WHERE t.run_id = (
    SELECT run_id FROM runs_themes
    WHERE statut = 'termine' AND verdict IS DISTINCT FROM 'recale'
    ORDER BY fin DESC LIMIT 1
);

-- La relecture humaine : un échantillon d'articles d'un run, chacun jugé bien ou mal placé.
CREATE TABLE relectures (
    run_id      TEXT NOT NULL REFERENCES runs_themes (run_id) ON DELETE CASCADE,
    article_id  TEXT NOT NULL,
    theme       TEXT NOT NULL,                        -- nom du thème au moment de la relecture
    bien_place  BOOLEAN NOT NULL,
    commentaire TEXT,
    relu_par    TEXT NOT NULL,
    relu_le     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, article_id)
);
