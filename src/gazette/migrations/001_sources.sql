-- 001 (TD 2) : la liste des flux, chargée depuis sources.csv par `gazette load-sources`.
CREATE TABLE IF NOT EXISTS sources (
    nom            TEXT PRIMARY KEY,
    type           TEXT NOT NULL CHECK (type IN ('PQR', 'PQN')),
    region         TEXT NOT NULL,
    url            TEXT NOT NULL,
    actif          BOOLEAN NOT NULL DEFAULT TRUE,
    mis_a_jour_le  TIMESTAMPTZ NOT NULL DEFAULT now()
);
