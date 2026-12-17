"""Une fonction de normalisation = au moins un test. Toutes sont pures : entrée -> sortie."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from gazette import normalisation as n


def test_reparer_encodage_double_utf8():
    assert n.reparer_encodage("Le prÃ©sident Ã\u00a0 lâ€™Ã‰lysÃ©e") == "Le président à l’Élysée"


def test_reparer_encodage_laisse_un_texte_sain():
    assert n.reparer_encodage("Âgé de 22 ans, à l’Élysée") == "Âgé de 22 ans, à l’Élysée"


def test_reparer_encodage_rend_le_texte_si_irreparable():
    melange = "prÃ©sident et président"  # moitié cassé, moitié sain : on ne touche à rien
    assert n.reparer_encodage(melange) == melange


def test_decoder_entites_y_compris_double_encodage():
    assert n.decoder_entites("L&#039;Est &amp;eacute;t&eacute;") == "L'Est été"


def test_retirer_html():
    texte = "<p>Fin<br>début <script>alert(1)</script><b>gras</b></p>"
    assert n.normaliser_espaces(n.retirer_html(texte)) == "Fin début gras"


def test_normaliser_espaces():
    assert n.normaliser_espaces("  un deux \ttrois​\n quatre ") == ("un deux trois quatre")


def test_normaliser_texte_enchaine_tout():
    assert n.normaliser_texte(" <p>Le prÃ©sident&nbsp;: &laquo;&nbsp;oui&nbsp;&raquo;</p> ") == (
        "Le président : « oui »"
    )
    assert n.normaliser_texte(None) == ""


def test_borner_coupe_a_la_fin_d_un_mot():
    texte = "mot " * 100
    court = n.borner(texte.strip(), 30)
    assert len(court) <= 30
    assert court.endswith("mot…")
    assert n.borner("court", 30) == "court"


def test_en_utc():
    paris = timezone(timedelta(hours=1))
    assert n.en_utc(datetime(2026, 12, 16, 10, 0, tzinfo=paris)) == datetime(
        2026, 12, 16, 9, 0, tzinfo=UTC
    )
    assert n.en_utc("2026-12-16T10:00:00+01:00") == datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    assert n.en_utc(datetime(2026, 12, 16, 9, 0)).tzinfo == UTC  # sans fuseau : déjà UTC
    assert n.en_utc(None) is None


@pytest.mark.parametrize(
    ("titre", "attendu"),
    [
        ("Consommation. Un Noël plus responsable", "Un Noël plus responsable"),
        ("REPORTAGE. L'unique simulateur Transall", "L'unique simulateur Transall"),
        ("EN DIRECT - Guerre en Ukraine : le point", "Guerre en Ukraine : le point"),
        ("Nancy Open Air. Le rappeur Ninho déboule", "Le rappeur Ninho déboule"),
        ("Pas de préfixe : un titre normal", "Pas de préfixe : un titre normal"),
        ("Ain. Court", "Ain. Court"),  # garde-fou : on ne vide pas un titre
    ],
)
def test_retirer_prefixe_rubrique(titre, attendu):
    assert n.retirer_prefixe_rubrique(titre) == attendu


def test_cle_titre_ignore_prefixe_casse_accents_ponctuation():
    a = n.cle_titre("Guerre en Ukraine. Macron demande d'accélérer les livraisons !")
    b = n.cle_titre("MACRON demande d’accélérer les livraisons")
    assert a == b == "macron demande d accelerer les livraisons"


def test_chemin_lien():
    assert n.chemin_lien("https://www.leprogres.fr/societe/2026/12/16/saumon/") == (
        "/societe/2026/12/16/saumon"
    )


@pytest.mark.parametrize(
    ("lien", "attendu"),
    [
        ("https://www.leprogres.fr/faits-divers/2027/01/31/expertes", datetime(2027, 1, 31)),
        ("https://www.la-croix.com/international/cuba-20260313", datetime(2026, 3, 13)),
        ("https://www.lemonde.fr/article/sans-date", None),
        ("https://www.exemple.fr/article-20261399", None),  # 99 n'est pas un jour
    ],
)
def test_date_du_lien(lien, attendu):
    assert n.date_du_lien(lien) == (attendu.replace(tzinfo=UTC) if attendu else None)


def test_jaccard():
    assert n.jaccard({"a", "b", "c"}, {"a", "b", "d"}) == 0.5
    assert n.jaccard(set(), {"a"}) == 0.0
    assert n.mots("un deux deux") == {"un", "deux"}
