-- TD 3 : tables de la collecte. Exécuté au premier démarrage de PostgreSQL (volume vide),
-- Pour une base déjà créée au TD 2 : `docker compose down -v` puis relancer.

-- Un passage de la collecte sur une source : le journal de bord de chaque requête.
CREATE TABLE IF NOT EXISTS collectes (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source           TEXT NOT NULL REFERENCES sources (nom),
    debut            TIMESTAMPTZ NOT NULL,
    fin              TIMESTAMPTZ NOT NULL,
    -- ok : flux lu ; inchange : 304, rien de neuf ; erreur : réseau, HTTP ou flux illisible ;
    -- interdit : robots.txt nous refuse ce flux.
    statut           TEXT NOT NULL CHECK (statut IN ('ok', 'inchange', 'erreur', 'interdit')),
    code_http        INTEGER,
    items_lus        INTEGER NOT NULL DEFAULT 0,  -- items valides dans le flux
    items_recents    INTEGER NOT NULL DEFAULT 0,  -- après le filtre de fraîcheur
    items_nouveaux   INTEGER NOT NULL DEFAULT 0,  -- réellement ajoutés (hors doublons)
    erreur           TEXT
);
CREATE INDEX IF NOT EXISTS collectes_source_debut ON collectes (source, debut DESC);

-- Les articles tels que lus dans les flux : seulement titre, extrait, lien et date,
-- avec leur provenance. Un même lien n'est stocké qu'une fois (empreinte unique).
CREATE TABLE IF NOT EXISTS articles_bruts (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    empreinte        TEXT NOT NULL UNIQUE,         -- SHA-256 du lien normalisé
    source           TEXT NOT NULL REFERENCES sources (nom),
    titre            TEXT NOT NULL,
    extrait          TEXT NOT NULL DEFAULT '',
    lien             TEXT NOT NULL,
    publie_le        TIMESTAMPTZ,                  -- date annoncée par le flux (UTC), peut manquer
    collecte_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    collecte_id      BIGINT NOT NULL REFERENCES collectes (id)
);
CREATE INDEX IF NOT EXISTS articles_bruts_publie_le ON articles_bruts (publie_le);
CREATE INDEX IF NOT EXISTS articles_bruts_source ON articles_bruts (source, collecte_le DESC);

-- L'état de chaque source, mis à jour à chaque passage : de quoi voir d'un coup d'œil
-- quelle source est en panne, depuis quand, et ce qu'elle a rapporté.
CREATE TABLE IF NOT EXISTS etat_sources (
    source               TEXT PRIMARY KEY REFERENCES sources (nom),
    derniere_collecte    TIMESTAMPTZ NOT NULL,
    dernier_statut       TEXT NOT NULL,
    dernier_code_http    INTEGER,
    derniere_erreur      TEXT,
    dernier_succes       TIMESTAMPTZ,              -- dernier passage ok ou inchange
    echecs_consecutifs   INTEGER NOT NULL DEFAULT 0,
    items_nouveaux       INTEGER NOT NULL DEFAULT 0, -- au dernier passage
    total_articles       INTEGER NOT NULL DEFAULT 0, -- depuis le début
    -- Mémorisés pour la requête suivante : le serveur répond 304 si rien n'a changé.
    etag                 TEXT,
    last_modified        TEXT
);
