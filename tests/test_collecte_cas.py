"""Cas rencontrés sur les vrais flux (TD 3) : Atom, items anciens ou sans date, liens à nettoyer."""

from datetime import UTC, datetime, timedelta

from gazette.collecte import parser
from gazette.collecte_planifiee import garder_recents
from tests.conftest import RACINE

FIXTURES = RACINE / "tests" / "fixtures"
RSS = (FIXTURES / "rss_exemple.xml").read_bytes()


def test_rss_lien_sans_suivi_et_date_en_utc():
    items = parser(RSS, "Exemple")
    assert len(items) == 4  # l'item sans lien est ignoré
    premier = items[0]
    assert premier.lien == "https://www.journal-exemple.fr/bretagne/tempete-20000-foyers.html"
    assert premier.extrait == (
        "Les rafales ont atteint 130 km/h dans la nuit & les coupures continuent."
    )
    assert premier.publie_le == datetime(2026, 12, 14, 13, 30, tzinfo=UTC)  # +0100 -> UTC


def test_item_sans_date():
    assert parser(RSS, "Exemple")[-1].publie_le is None


def test_flux_atom():
    (item,) = parser((FIXTURES / "atom_exemple.xml").read_bytes(), "Exemple")
    assert item.lien == "https://www.quotidien-exemple.fr/politique/budget-2027"
    assert item.publie_le == datetime(2026, 12, 14, 12, 45, tzinfo=UTC)


def test_sans_declaration_d_encodage():
    """Les flux servis en text/plain arrivent ici en octets bruts : ils sont lus pareil."""
    assert len(parser(RSS.replace(b' encoding="UTF-8"', b""), "Exemple")) == 4


def test_filtre_de_fraicheur():
    items = parser(RSS, "Exemple")
    maintenant = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    recents = garder_recents(items, maintenant, timedelta(hours=48))
    assert "Les marchés de Noël ouvrent ce week-end" not in [i.titre for i in recents]  # 2025
    assert len(recents) == 3  # dont l'item sans date, gardé
