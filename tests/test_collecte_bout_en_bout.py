"""`gazette collect` de bout en bout : vrai PostgreSQL et vrai serveur HTTP local.

Les deux tests demandés par le TD 3 : « source en panne » et « deux passages, zéro doublon ».
"""

import psycopg
import pytest

from gazette.cli import main
from tests.conftest import RACINE
from tests.serveur_http import ServeurDeFlux

pytestmark = pytest.mark.integration

RSS = (RACINE / "tests" / "fixtures" / "rss_exemple.xml").read_bytes()
ATOM = (RACINE / "tests" / "fixtures" / "atom_exemple.xml").read_bytes()


@pytest.fixture
def editeurs(base_vide, tmp_path, monkeypatch):
    """Trois sources qui pointent vers un serveur local : deux saines, une en panne (503)."""
    with ServeurDeFlux() as serveur:
        serveur.reponses["/regional.xml"] = [(200, RSS)]
        serveur.reponses["/national.xml"] = [(200, ATOM)]
        serveur.reponses["/panne.xml"] = [(503, b"")]
        with psycopg.connect(base_vide) as conn:
            for nom, type_, chemin in [
                ("Régional", "PQR", "/regional.xml"),
                ("National", "PQN", "/national.xml"),
                ("En panne", "PQR", "/panne.xml"),
            ]:
                conn.execute(
                    "INSERT INTO sources (nom, type, region, url_flux) VALUES (%s, %s, 'T', %s)",
                    (nom, type_, serveur.url + chemin),
                )
        monkeypatch.setenv("DATABASE_URL", base_vide)
        monkeypatch.setenv("GAZETTE_DOSSIER_BRUTS", str(tmp_path / "articles_bruts"))
        monkeypatch.setenv("GAZETTE_FENETRE_HEURES", str(24 * 365 * 10))  # fixtures datées
        monkeypatch.setenv("GAZETTE_ATTENTE_S", "0.01")  # backoff accéléré pour le test
        yield serveur, base_vide, tmp_path / "articles_bruts"


def etat(url, nom):
    with psycopg.connect(url) as conn:
        return conn.execute(
            "SELECT dernier_statut, echecs_consecutifs, en_sommeil_jusqu_a IS NOT NULL"
            " FROM sources WHERE nom = %s",
            (nom,),
        ).fetchone()


def compter(url, sql):
    with psycopg.connect(url) as conn:
        return conn.execute(sql).fetchone()[0]


def test_deux_passages_zero_doublon(editeurs):
    serveur, url, dossier = editeurs
    serveur.respecter_etag = False  # le serveur renvoie tout le flux à chaque fois

    assert main(["collect"]) == 0
    articles = compter(url, "SELECT count(*) FROM articles_bruts")
    fichiers = sorted(p.name for p in dossier.rglob("*.json"))
    assert articles == 5 and len(fichiers) == 5  # 4 items RSS + 1 Atom

    assert main(["collect"]) == 0
    assert compter(url, "SELECT count(*) FROM articles_bruts") == articles
    assert sorted(p.name for p in dossier.rglob("*.json")) == fichiers
    # le second passage a tout reçu et tout ignoré
    assert compter(url, "SELECT sum(ecrits) FROM collectes WHERE statut = 'ok'") == 5
    assert compter(url, "SELECT sum(ignores) FROM collectes WHERE statut = 'ok'") == 5


def test_requetes_conditionnelles_entre_deux_passages(editeurs):
    _, url, _ = editeurs
    main(["collect"])
    main(["collect"])
    assert etat(url, "Régional")[0] == "inchange"  # 304 grâce à l'ETag mémorisé


def test_source_en_panne(editeurs):
    serveur, url, _ = editeurs

    # Passages 1 et 2 : la source en panne échoue (après 3 essais chacun), les autres passent.
    assert main(["collect"]) == 0
    assert etat(url, "En panne") == ("erreur", 1, False)
    assert main(["collect"]) == 0
    assert etat(url, "En panne") == ("erreur", 2, False)
    assert serveur.requetes["/panne.xml"] == 6  # backoff : 3 essais par passage

    # Passage 3 : troisième échec d'affilée -> mise en sommeil.
    assert main(["collect"]) == 0
    assert etat(url, "En panne") == ("erreur", 3, True)
    assert compter(url, "SELECT count(*) FROM collectes WHERE mise_en_sommeil") == 1

    # Passage 4 : la source dort, elle n'est plus interrogée ; les autres continuent.
    assert main(["collect"]) == 0
    assert serveur.requetes["/panne.xml"] == 9
    assert etat(url, "Régional")[1] == 0

    # Réveil manuel : elle sera de nouveau interrogée.
    assert main(["reveiller", "En panne"]) == 0
    main(["collect"])
    assert serveur.requetes["/panne.xml"] == 12


def test_tout_en_panne_rend_la_tache_rouge(editeurs):
    serveur, _, _ = editeurs
    serveur.reponses["/regional.xml"] = [(500, b"")]
    serveur.reponses["/national.xml"] = [(404, b"")]
    assert main(["collect"]) == 1
