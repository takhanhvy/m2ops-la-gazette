"""Configuration lue dans les variables d'environnement (jamais de secret dans le code)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sources_csv: Path
    # --- Collecte (TD 3) ---
    dossier_bruts: Path = Path("articles_bruts")  # items bruts en JSON
    user_agent: str | None = None  # None = celui de gazette.collecte (LaGazette/<version> ...)
    timeout_s: float = 20.0
    # Fenêtre de fraîcheur : plus large que les 24 h de l'édition, pour ne rien perdre si une
    # collecte saute ; le filtre strict à 24 h se fera au nettoyage (TD 4).
    fenetre_heures: int = 48
    tentatives: int = 3  # essais par source en cas d'erreur transitoire (backoff)
    attente_s: float = 2.0  # première attente du backoff, doublée à chaque essai
    seuil_sommeil: int = 3  # échecs consécutifs avant la mise en sommeil
    sommeil_heures: int = 6


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        database_url=env("DATABASE_URL"),
        sources_csv=Path(env("GAZETTE_SOURCES_CSV", "sources.csv")),
        dossier_bruts=Path(env("GAZETTE_DOSSIER_BRUTS", "articles_bruts")),
        user_agent=env("GAZETTE_USER_AGENT") or None,
        timeout_s=float(env("GAZETTE_TIMEOUT_S", "20")),
        fenetre_heures=int(env("GAZETTE_FENETRE_HEURES", "48")),
        tentatives=int(env("GAZETTE_TENTATIVES", "3")),
        attente_s=float(env("GAZETTE_ATTENTE_S", "2")),
        seuil_sommeil=int(env("GAZETTE_SEUIL_SOMMEIL", "3")),
        sommeil_heures=int(env("GAZETTE_SOMMEIL_HEURES", "6")),
    )
