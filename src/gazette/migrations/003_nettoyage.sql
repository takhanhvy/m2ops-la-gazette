-- 003 (TD 4) : le nettoyage. Chaque item brut finit soit dans articles_propres (gardé), soit
-- dans rejets (écarté, avec l'identifiant de la règle). Les deux tables reprennent l'id du brut :
-- d'un article propre, on retrouve l'item brut (articles_bruts.id) et sa source.

-- Un passage du nettoyage (lancé après chaque collecte).
CREATE TABLE nettoyages (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    debut           TIMESTAMPTZ NOT NULL,
    fin             TIMESTAMPTZ NOT NULL,
    version_regles  TEXT NOT NULL,                 -- champ version de regles.toml
    entres          INTEGER NOT NULL,              -- items bruts traités
    gardes          INTEGER NOT NULL,
    rejetes         INTEGER NOT NULL
);

CREATE TABLE articles_propres (
    id            TEXT PRIMARY KEY REFERENCES articles_bruts (id) ON DELETE CASCADE,
    source        TEXT NOT NULL REFERENCES sources (nom),
    lien          TEXT NOT NULL,
    titre         TEXT NOT NULL CHECK (titre <> ''),
    titre_cle     TEXT NOT NULL,                   -- minuscules, sans accents ni préfixe : comparaison
    extrait       TEXT NOT NULL DEFAULT '' CHECK (length(extrait) <= 300),
    publie_le     TIMESTAMPTZ,                     -- UTC
    rubrique      TEXT,
    nettoye_le    TIMESTAMPTZ NOT NULL,
    nettoyage_id  BIGINT NOT NULL REFERENCES nettoyages (id)
);
CREATE INDEX articles_propres_publie_le ON articles_propres (publie_le);
CREATE INDEX articles_propres_nettoye_le ON articles_propres (nettoye_le);

CREATE TABLE rejets (
    id            TEXT PRIMARY KEY REFERENCES articles_bruts (id) ON DELETE CASCADE,
    source        TEXT NOT NULL REFERENCES sources (nom),
    regle         TEXT NOT NULL,                   -- R04_publi, R13_doublon_exact…
    detail        TEXT,                            -- ce qui a déclenché la règle
    doublon_de    TEXT REFERENCES articles_propres (id) ON DELETE SET NULL,
    rejete_le     TIMESTAMPTZ NOT NULL,
    nettoyage_id  BIGINT NOT NULL REFERENCES nettoyages (id)
);
CREATE INDEX rejets_rejete_le ON rejets (rejete_le);
CREATE INDEX rejets_regle ON rejets (regle);

-- Résultat de chaque contrôle de qualité, à chaque passage : l'historique des faits vérifiés.
CREATE TABLE controles (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    verifie_le  TIMESTAMPTZ NOT NULL,
    nom         TEXT NOT NULL,
    valeur      DOUBLE PRECISION,
    seuil       DOUBLE PRECISION,
    ok          BOOLEAN NOT NULL,
    detail      TEXT
);
CREATE INDEX controles_nom_verifie ON controles (nom, verifie_le DESC);

-- Conformité : aucune donnée personnelle dans les items bruts. Les noms d'auteurs et de
-- photographes que certains flux fournissent sont retirés des payloads déjà stockés
-- (la collecte ne les garde plus, voir collecte.CHAMPS_PERSONNELS).
UPDATE articles_bruts
SET payload = payload - 'author' - 'author_detail' - 'authors' - 'contributors'
                      - 'credit' - 'media_credit' - 'publisher_detail'
WHERE payload ?| ARRAY['author', 'author_detail', 'authors', 'contributors',
                       'credit', 'media_credit', 'publisher_detail'];
