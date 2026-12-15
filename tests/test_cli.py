import pytest

from gazette import __version__
from gazette.cli import main
from tests.conftest import RACINE


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_check_sources_ok(monkeypatch):
    monkeypatch.setenv("GAZETTE_SOURCES_CSV", str(RACINE / "sources.csv"))
    assert main(["check-sources"]) == 0


def test_check_sources_fichier_invalide(monkeypatch, csv_sources):
    chemin = csv_sources(["A,PQR,R,https://a.fr/rss,c,n,peut-être"])
    monkeypatch.setenv("GAZETTE_SOURCES_CSV", str(chemin))
    assert main(["check-sources"]) == 1


def test_load_sources_sans_base(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main(["load-sources"]) == 2
