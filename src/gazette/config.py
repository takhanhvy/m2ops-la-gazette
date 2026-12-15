"""Configuration lue dans les variables d'environnement (jamais de secret dans le code)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sources_csv: Path
    # Collecte (TD 3). User-Agent : None = celui de gazette.collecte (LaGazette/<version> ...).
    user_agent: str | None = None
    timeout_s: float = 20.0
    # Fenêtre de fraîcheur à la collecte : plus large que les 24 h de l'édition, pour ne rien
    # perdre si une collecte saute ; le filtre strict à 24 h se fera au nettoyage (TD 4).
    fenetre_heures: int = 48


def load_settings() -> Settings:
    return Settings(
        database_url=os.environ.get("DATABASE_URL"),
        sources_csv=Path(os.environ.get("GAZETTE_SOURCES_CSV", "sources.csv")),
        user_agent=os.environ.get("GAZETTE_USER_AGENT") or None,
        timeout_s=float(os.environ.get("GAZETTE_TIMEOUT_S", "20")),
        fenetre_heures=int(os.environ.get("GAZETTE_FENETRE_HEURES", "48")),
    )
