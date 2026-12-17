"""Chaque règle de regles.toml a au moins un cas écarté et un cas gardé.

Les exemples viennent des vrais items relevés le 16 décembre 2026 (docs/qualite.md)."""

from datetime import UTC, datetime

import pytest

from gazette import regles
from gazette.nettoyage import normaliser
from tests.conftest import RACINE

MAINTENANT = datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
JEU = regles.charger()


def article(titre, lien="https://www.exemple.fr/actu/2026/12/16/a", resume="Un résumé.", **kw):
    """Un article normalisé, comme le nettoyage le construit à partir d'un item brut."""
    return normaliser(
        kw.get("id", lien),
        kw.get("source", "Test"),
        lien,
        titre,
        resume,
        kw.get("publie_le", datetime(2026, 12, 16, 9, 0, tzinfo=UTC)),
        kw.get("rubrique"),
    )


def juger(a, deja=()):
    d = regles.Deja()
    for x in deja:
        d.ajouter(x)
    verdict = regles.juger(JEU, a, MAINTENANT, d)
    return verdict.regle if verdict else None


# (règle attendue, article) : un cas réel écarté par chaque règle.
ECARTES = [
    ("R01_titre_invalide", article("Vidéo. $content.TitleNoTags")),
    ("R01_titre_invalide", article("   ")),
    ("R01_titre_invalide", article("Météo")),
    ("R02_encodage", article("Le prÃ©sident et le président")),
    (
        "R03_date_future",
        article("Un article programmé", publie_le=datetime(2026, 12, 20, tzinfo=UTC)),
    ),
    (
        "R03_date_future",
        article(
            "Loire. « Dans l'imaginaire, les malades psychiatriques tuent »",
            lien="https://www.leprogres.fr/faits-divers-justice/2027/01/31/expertes",
        ),
    ),
    (
        "R04_publi",
        article(
            "En Camargue, des cultures venues d'Amérique centrale",
            lien="https://www.liberation.fr/forums/en-camargue-des-cultures-20261216_X/",
        ),
    ),
    ("R04_publi", article("Isolation : les solutions d'un expert", resume="Contenu partenaire.")),
    (
        "R05_horoscope_rituel",
        article("Un bouleversement radical. Commentaire de l'Évangile du mercredi 16 décembre"),
    ),
    ("R05_horoscope_rituel", article("Horoscope du jour : ce que vous réservent les astres")),
    (
        "R06_programme_tv",
        article("Prodiges 2026 : ce qui vous attend à partir de ce mardi soir sur France 2"),
    ),
    ("R06_programme_tv", article("Le grand concert de Noël", rubrique="Télé - médias")),
    ("R07_jeux_concours", article("Jeu-concours : deux places pour le concert de Noël")),
    ("R07_jeux_concours", article("Résultats du Loto du mercredi 16 décembre")),
    (
        "R08_appel_lecteurs",
        article("APPEL À TÉMOIGNAGES : vous avez percuté un sanglier, racontez-nous"),
    ),
    (
        "R09_conso_lifestyle",
        article(
            "Ski en janvier : 10 beaux hôtels des Alpes à réserver",
            lien="https://www.lefigaro.fr/voyages/hotels/ski-en-janvier-20261216",
        ),
    ),
    ("R09_conso_lifestyle", article("Un Noël plus responsable : nos conseils pour offrir mieux")),
    ("R10_agenda_recap", article("Déclaration du G20… L'actu de ce mercredi 16 décembre au matin")),
    ("R10_agenda_recap", article("« Dune », « Carmen »… Les sorties cinéma du mercredi")),
    (
        "R11_galerie",
        article("Le château de Puymartin sous toutes les coutures en images", resume="PORTFOLIO"),
    ),
    (
        "R12_question_sans_resume",
        article("Le RN doit-il assister à l'hommage national ?", resume=""),
    ),
]


@pytest.mark.parametrize(("regle", "a"), ECARTES, ids=[r for r, _ in ECARTES])
def test_chaque_regle_ecarte_son_exemple(regle, a):
    assert juger(a) == regle


GARDES = [
    article("Guerre en Ukraine : Emmanuel Macron demande d'accélérer les livraisons"),
    article("Un survivant du 7-Octobre gagne des millions au loto"),  # pas « résultats du loto »
    article("Un appel à témoins après la disparition inquiétante de Luka, 21 ans"),
    article(
        "Publicité en ligne : Meta sanctionné à hauteur de 275 millions d'euros",
        lien="https://www.lemonde.fr/pixels/article/2026/12/15/publicite-en-ligne",
    ),
    article("Télévision : des chaînes locales lancent leur plateforme commune"),
    article("Âgé de 22 ans, l'un des agresseurs reste en prison"),  # « Â » légitime
    article("Faut-il renouveler les concessions des autoroutes ?"),  # question avec résumé
    article("Une dépêche sans date de publication", publie_le=None),
]


@pytest.mark.parametrize("a", GARDES, ids=[a.titre[:30] for a in GARDES])
def test_les_vraies_informations_sont_gardees(a):
    assert juger(a) is None


def test_doublon_exact_meme_chemin_sur_deux_domaines():
    progres = article(
        "Consommation. Foodwatch appelle à retirer le saumon norvégien",
        lien="https://www.leprogres.fr/societe/2026/12/16/hemorragies-aux-yeux",
    )
    est = article(
        "Consommation. Foodwatch demande le retrait du saumon",
        lien="https://www.estrepublicain.fr/societe/2026/12/16/hemorragies-aux-yeux",
    )
    d = regles.Deja()
    d.ajouter(progres)
    verdict = regles.juger(JEU, est, MAINTENANT, d)
    assert verdict is not None
    assert (verdict.regle, verdict.doublon_de) == ("R13_doublon_exact", progres.id)


def test_doublon_exact_meme_titre_normalise():
    a = article("Justice. Le procès du RN : décision ce mercredi", lien="https://a.fr/1")
    b = article("Le procès du RN : décision ce mercredi !", lien="https://b.fr/2")
    assert juger(b, deja=[a]) == "R13_doublon_exact"


def test_doublon_proche_a_deux_mots_pres():
    monde = article(
        "Le militant d'extrême droite britannique Tommy Robinson condamné à un an de prison",
        lien="https://www.lemonde.fr/x",
    )
    sud_ouest = article(
        "Le militant d'extrême droite britannique Tommy Robinson condamné à un an de prison ferme",
        lien="https://www.sudouest.fr/y",
    )
    assert juger(sud_ouest, deja=[monde]) == "R14_doublon_proche"


def test_meme_sujet_mais_autre_article_n_est_pas_un_doublon():
    """Jaccard 0,62 sur des données réelles : même affaire, information différente (TD 5)."""
    a = article(
        "Affaire Patrick Bruel : la cour d'appel de Versailles écarte la prescription",
        lien="https://a.fr/1",
    )
    b = article(
        "Affaire Patrick Bruel : la cour d'appel de Versailles demande l'instruction des plaintes",
        lien="https://b.fr/2",
    )
    assert juger(b, deja=[a]) is None


def test_l_ordre_des_regles_donne_la_vraie_raison():
    """Une publi en double est comptée comme publi, pas comme doublon."""
    lien = "https://www.liberation.fr/forums/vallee-du-ciron"
    a = article("Dans les Landes, la vallée du Ciron n'a pas dit son dernier flot", lien=lien)
    assert juger(a, deja=[a]) == "R04_publi"


def test_toutes_les_regles_sont_testees():
    testees = {r for r, _ in ECARTES} | {"R13_doublon_exact", "R14_doublon_proche"}
    assert testees == set(JEU.ids)


def test_toutes_les_regles_sont_documentees():
    doc = (RACINE / "docs" / "qualite.md").read_text(encoding="utf-8")
    absentes = [id_ for id_ in JEU.ids if f"`{id_}`" not in doc]
    assert absentes == [], "règles à décrire dans docs/qualite.md"


@pytest.mark.parametrize(
    ("contenu", "message"),
    [
        ('[[regle]]\nid = "publi"\ntype = "motif"', "identifiant invalide"),
        ('[[regle]]\nid = "R01_a"\ntype = "inconnu"', "type inconnu"),
        ('[[regle]]\nid = "R01_a"\ntype = "motif"\nchamps = ["titre"]\nmotif = "("', "motif"),
        ('[[regle]]\nid = "R01_a"\ntype = "motif"\nchamps = ["auteur"]\nmotif = "x"', "champs"),
        ('[[regle]]\nid = "R01_a"\ntype = "encodage"\n' * 2, "en double"),
        ('version = "1"', "aucune règle"),
    ],
)
def test_regles_invalides_refusees(tmp_path, contenu, message):
    fichier = tmp_path / "regles.toml"
    fichier.write_text(contenu, encoding="utf-8")
    with pytest.raises(regles.ReglesInvalidesError, match=message):
        regles.charger(fichier)
