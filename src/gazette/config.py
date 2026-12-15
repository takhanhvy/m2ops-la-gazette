"""Configuration lue dans les variables d'environnement (jamais de secret dans le code)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sources_csv: Path


def load_settings() -> Settings:
    return Settings(
        database_url=os.environ.get("DATABASE_URL"),
        sources_csv=Path(os.environ.get("GAZETTE_SOURCES_CSV", "sources.csv")),
    )
