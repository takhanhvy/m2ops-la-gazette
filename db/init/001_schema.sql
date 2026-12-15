-- Schéma initial, exécuté par l'image postgres au premier démarrage (volume vide).
-- Les tables articles_bruts, articles_propres, etc. arrivent aux TD suivants.

CREATE TABLE IF NOT EXISTS sources (
    nom            TEXT PRIMARY KEY,
    type           TEXT NOT NULL CHECK (type IN ('PQR', 'PQN')),
    region         TEXT NOT NULL,
    url            TEXT NOT NULL,
    actif          BOOLEAN NOT NULL DEFAULT TRUE,
    mis_a_jour_le  TIMESTAMPTZ NOT NULL DEFAULT now()
);
