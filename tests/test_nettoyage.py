"""Le nettoyage de bout en bout sur une vraie base : bruts -> articles_propres / rejets,
contrôles de qualité, alerte, rapport du jour, rétention."""

import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from gazette import controles, db, nettoyage, rapport, regles, retention
from gazette.modeles import ArticleBrut, Passage
from gazette.sources import lire_sources
from tests.conftest import RACINE

MAINTENANT = datetime.now(UTC)


def brut(source, lien, titre, resume="Un résumé de l'article.", **kw):
    return ArticleBrut(
        id=f"{abs(hash((source, lien))):016x}"[:16],
        source=source,
        lien=lien,
        titre=titre,
        resume=resume,
        publie_le=kw.get("publie_le", MAINTENANT - timedelta(hours=2)),
        recupere_le=kw.get("recupere_le", MAINTENANT - timedelta(minutes=30)),
        rubrique=kw.get("rubrique"),
        payload=kw.get("payload", {"title": titre}),
    )


def remplir(url, articles):
    db.charger_sources(url, lire_sources(RACINE / "sources.csv"))
    for source in {a.source for a in articles}:
        passage = Passage(source=source, debut=MAINTENANT, fin=MAINTENANT, statut="ok")
        db.enregistrer_passage(url, passage, [a for a in articles if a.source == source])


BRUTS = [
    brut(
        "Le Progrès",
        "https://www.leprogres.fr/societe/2026/12/16/saumon",
        "Consommation. Foodwatch appelle à retirer le saumon norvégien des étals",
    ),
    brut(
        "L'Est Républicain",
        "https://www.estrepublicain.fr/societe/2026/12/16/saumon",
        "Consommation. Foodwatch appelle à retirer le saumon norvégien des étals",
        recupere_le=MAINTENANT - timedelta(minutes=10),  # arrivé après Le Progrès
    ),
    brut(
        "Libération",
        "https://www.liberation.fr/forums/la-vallee-du-ciron",
        "Dans les Landes de Gascogne, la vallée du Ciron n'a pas dit son dernier flot",
    ),
    brut(
        "Le Monde",
        "https://www.lemonde.fr/politique/article/2026/12/16/budget",
        "Budget 2027 : le &laquo;&nbsp;PLFSS&nbsp;&raquo; d<b>&eacute;finitivement</b> adopté",
        resume="<p>" + "Très long résumé. " * 40 + "</p>",
    ),
]


@pytest.fixture
def base_remplie(base_vide):
    remplir(base_vide, BRUTS)
    return base_vide


def test_nettoyage_range_chaque_item_une_seule_fois(base_remplie):
    jeu = regles.charger()
    bilan = nettoyage.executer(base_remplie, jeu)
    assert (bilan["entres"], bilan["gardes"], bilan["rejetes"]) == (4, 2, 2)
    assert bilan["par_regle"] == {"R13_doublon_exact": 1, "R04_publi": 1}
    # Relancer ne retraite rien.
    assert nettoyage.executer(base_remplie, jeu)["entres"] == 0

    with psycopg.connect(base_remplie) as conn:
        titre, extrait = conn.execute(
            "SELECT titre, extrait FROM articles_propres WHERE source = 'Le Monde'"
        ).fetchone()
        # Traçabilité : d'un article propre on retrouve l'item brut et la source.
        trace = conn.execute(
            """SELECT b.lien, s.url_flux FROM articles_propres p
               JOIN articles_bruts b ON b.id = p.id JOIN sources s ON s.nom = b.source
               WHERE p.source = 'Le Monde'"""
        ).fetchone()
        doublon_de = conn.execute(
            "SELECT p.source FROM rejets r JOIN articles_propres p ON p.id = r.doublon_de "
            "WHERE r.regle = 'R13_doublon_exact'"
        ).fetchone()
    assert titre == "Budget 2027 : le « PLFSS » définitivement adopté"
    assert len(extrait) <= 300 and extrait.endswith("…") and "<p>" not in extrait
    assert trace[0].startswith("https://www.lemonde.fr/") and trace[1]
    assert doublon_de == ("Le Progrès",)  # le premier arrivé est gardé


def test_controles_alerte_au_changement_seulement(base_remplie, tmp_path):
    nettoyage.executer(base_remplie, regles.charger())
    envoyes = []
    metriques = tmp_path / "qualite.prom"

    def lancer(seuil):
        liste = controles.controles(seuil_taux_rejet=seuil, volume_min=1, fraicheur_h=999)
        return controles.executer(
            base_remplie,
            liste,
            metriques,
            "https://discord.test/webhook",
            envoyer=lambda url, texte: envoyes.append(texte),
        )

    assert all(r.ok for r in lancer(0.8))
    assert envoyes == []

    # Seuil abaissé : Libération (1 rejet sur 1)… mais moins de 10 items, donc ignorée.
    # On force un vrai dépassement avec plus de données.
    remplir(
        base_remplie,
        [
            brut(
                "Libération",
                f"https://www.liberation.fr/forums/p{i}",
                f"Contenu de forum numéro {i}",
            )
            for i in range(12)
        ],
    )
    nettoyage.executer(base_remplie, regles.charger())
    resultats = lancer(0.8)
    echec = next(r for r in resultats if r.controle.nom == "taux_rejet_max_par_source")
    assert not echec.ok and "Libération" in echec.detail
    assert len(envoyes) == 1 and "taux_rejet_max_par_source" in envoyes[0]

    lancer(0.8)  # toujours en échec : pas de nouvelle alerte
    assert len(envoyes) == 1
    lancer(1.0)  # rétabli
    assert len(envoyes) == 2 and "Rétabli" in envoyes[1]

    texte = metriques.read_text(encoding="utf-8")
    assert 'gazette_qualite_controle_ok{controle="taux_rejet_max_par_source"} 1' in texte
    assert 'gazette_nettoyage_rejets_24h{regle="R04_publi"} 13' in texte


def test_controle_date_future_detecte_une_violation(base_remplie):
    """Le contrôle vérifie la table, même si une règle a été contournée."""
    nettoyage.executer(base_remplie, regles.charger())
    with psycopg.connect(base_remplie) as conn:
        conn.execute("UPDATE articles_propres SET publie_le = now() + interval '3 days'")
    resultats = controles.verifier(base_remplie, controles.controles())
    future = next(r for r in resultats if r.controle.nom == "aucune_date_future")
    assert (future.ok, future.valeur) == (False, 2)


def test_rapport_du_jour(base_remplie, tmp_path):
    jeu = regles.charger()
    nettoyage.executer(base_remplie, jeu)
    r = rapport.construire(
        base_remplie, datetime.now(UTC).date(), {x.id: x.description for x in jeu.regles}
    )
    assert (r.entres, r.gardes, r.rejetes) == (4, 2, 2)
    assert {x["regle"] for x in r.par_regle} == {"R04_publi", "R13_doublon_exact"}
    assert len(r.top5) == 2
    chemin = rapport.ecrire(r, tmp_path)
    assert chemin.name == f"qualite-{datetime.now(UTC).date().isoformat()}.md"
    texte = chemin.read_text(encoding="utf-8")
    assert "| 4 | 2 | 2 | 50% |" in texte and "`R04_publi`" in texte
    assert json.loads(chemin.with_suffix(".json").read_text(encoding="utf-8"))["rejetes"] == 2


def test_retention_supprime_le_vieux_et_les_donnees_personnelles(base_vide, tmp_path):
    vieux = brut(
        "Le Monde",
        "https://www.lemonde.fr/vieux",
        "Un article de plus de 90 jours",
        recupere_le=MAINTENANT - timedelta(days=100),
    )
    recent = brut(
        "Le Monde",
        "https://www.lemonde.fr/recent",
        "Un article d'aujourd'hui",
        payload={"title": "x", "author": "Jeanne Dupont", "credit": "AFP"},
    )
    remplir(base_vide, [vieux, recent])
    dossier = tmp_path / "articles_bruts"
    (dossier / "le-monde").mkdir(parents=True)
    for a in (vieux, recent):
        (dossier / "le-monde" / f"{a.id}.json").write_text(
            json.dumps(a.en_json(), default=str), encoding="utf-8"
        )

    bilan = retention.executer(base_vide, dossier, jours=90)

    assert bilan == {"lignes": 1, "fichiers_supprimes": 1, "fichiers_anonymises": 1}
    restant = json.loads((dossier / "le-monde" / f"{recent.id}.json").read_text("utf-8"))
    assert restant["payload"] == {"title": "x"}
    assert not (dossier / "le-monde" / f"{vieux.id}.json").exists()
