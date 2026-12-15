from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]


@pytest.fixture
def csv_sources(tmp_path):
    """Écrit un sources.csv de test et renvoie son chemin."""

    def _ecrire(lignes: list[str]) -> Path:
        chemin = tmp_path / "sources.csv"
        entete = "nom,type,region,acces,conditions,notes,actif"
        chemin.write_text("\n".join([entete, *lignes]) + "\n", encoding="utf-8")
        return chemin

    return _ecrire
