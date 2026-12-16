-- 002 (TD 3) : la collecte. L'état de chaque source vit dans la table sources ;
-- chaque passage est journalisé dans collectes ; les items sont dans articles_bruts.

-- Remplace la toute première version du TD 3 (tables créées par db/init, sans migration).
DROP TABLE IF EXISTS etat_sources, articles_bruts, collectes CASCADE;

ALTER TABLE sources RENAME COLUMN url TO url_flux;
ALTER TABLE sources
    ADD COLUMN derniere_reussite   TIMESTAMPTZ,              -- dernier passage ok ou 304
    ADD COLUMN echecs_consecutifs  INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN en_sommeil_jusqu_a  TIMESTAMPTZ,              -- non vide : source en sommeil
    ADD COLUMN derniere_collecte   TIMESTAMPTZ,
    ADD COLUMN dernier_statut      TEXT,
    ADD COLUMN derniere_erreur     TEXT,
    ADD COLUMN etag                TEXT,                     -- renvoyés au passage suivant :
    ADD COLUMN last_modified       TEXT;                     -- le serveur répond 304 si rien n'a changé

-- Un passage de la collecte sur une source.
CREATE TABLE collectes (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source            TEXT NOT NULL REFERENCES sources (nom),
    debut             TIMESTAMPTZ NOT NULL,
    fin               TIMESTAMPTZ NOT NULL,
    duree_ms          INTEGER NOT NULL,
    -- ok : flux lu ; inchange : 304 ; erreur : réseau, HTTP ou flux illisible ;
    -- interdit : robots.txt refuse le flux.
    statut            TEXT NOT NULL CHECK (statut IN ('ok', 'inchange', 'erreur', 'interdit')),
    code_http         INTEGER,
    tentatives        INTEGER NOT NULL DEFAULT 1,  -- > 1 : erreur transitoire réessayée
    recus             INTEGER NOT NULL DEFAULT 0,  -- items valides dans le flux
    ecrits            INTEGER NOT NULL DEFAULT 0,  -- items nouveaux, écrits
    ignores           INTEGER NOT NULL DEFAULT 0,  -- trop anciens ou déjà connus
    erreur            TEXT,
    mise_en_sommeil   BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX collectes_source_debut ON collectes (source, debut DESC);

-- Les items tels que reçus. Clé naturelle : (source, lien). Copie en JSON dans articles_bruts/.
CREATE TABLE articles_bruts (
    id            TEXT PRIMARY KEY,               -- 16 premiers caractères de sha256(source, lien)
    source        TEXT NOT NULL REFERENCES sources (nom),
    lien          TEXT NOT NULL,
    titre         TEXT NOT NULL,
    resume        TEXT NOT NULL DEFAULT '',
    publie_le     TIMESTAMPTZ,                    -- UTC ; vide si le flux ne la donne pas
    recupere_le   TIMESTAMPTZ NOT NULL,
    rubrique      TEXT,
    payload       JSONB NOT NULL,                 -- l'entrée du flux complète
    collecte_id   BIGINT NOT NULL REFERENCES collectes (id),
    UNIQUE (source, lien)
);
CREATE INDEX articles_bruts_publie_le ON articles_bruts (publie_le);
CREATE INDEX articles_bruts_source_recupere ON articles_bruts (source, recupere_le DESC);
