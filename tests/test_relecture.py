"""Relecture humaine tracée, export du jeu d'hier et évaluation en CI (TD 6)."""

import csv
import json
from datetime import timedelta

import psycopg
import pytest

from gazette import cli, db, relecture
from gazette.evaluation import Relecture
from tests.conftest import MAINTENANT
from tests.outils_themes import FauxEncodeur, FauxSuivi, config, passage

pytestmark = pytest.mark.integration


def remplir(chemin, reponses):
    with chemin.open(encoding="utf-8-sig", newline="") as f:
        lignes = list(csv.DictReader(f, delimiter=";"))
    for ligne, reponse in zip(lignes, reponses, strict=False):
        ligne["bien_place"] = reponse
    with chemin.open("w", encoding="utf-8-sig", newline="") as f:
        ecrivain = csv.DictWriter(f, fieldnames=relecture.COLONNES, delimiter=";")
        ecrivain.writeheader()
        ecrivain.writerows(lignes)
    return lignes


def test_relecture_aller_retour(base, tmp_path):
    run_id = passage(base, config("v1"))[0]["run_id"]
    echantillon = relecture.tirer(base, run_id, 10, graine=1)
    assert len(echantillon) == 8  # 8 articles classés, le bruit n'est pas relu
    assert relecture.tirer(base, run_id, 10, graine=1) == echantillon  # reproductible
    chemin = tmp_path / "r.csv"
    relecture.ecrire(chemin, run_id, echantillon)
    remplir(chemin, ["oui"] * 6 + ["non", "Non"])
    lu_run, jugements = relecture.lire(chemin)
    assert lu_run == run_id and sum(j.bien_place for j in jugements) == 6

    suivi = FauxSuivi()
    bilan = relecture.importer(base, run_id, jugements, Relecture(10, 7), "Vy", suivi)
    # 7 sur 10 ramené à 8 articles : 6 au minimum (arrondi au-dessus de 5,6).
    assert (bilan.bien_places, bilan.total, bilan.minimum, bilan.sous_le_seuil) == (6, 8, 6, False)
    assert suivi.annotations == [
        (
            run_id,
            {"relecture_bien_places": 6.0, "relecture_taille": 8.0},
            {"relecture_par": "Vy", "relecture": "ok"},
        )
    ]
    with psycopg.connect(base) as conn:
        assert conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE bien_place) FROM relectures"
        ).fetchone() == (8, 6)
        assert conn.execute("SELECT verdict FROM runs_themes").fetchone() == ("accepte",)

    # Une relecture sous le seuil fait passer le run en « revue ».
    remplir(chemin, ["oui"] * 3 + ["non"] * 5)
    _, jugements = relecture.lire(chemin)
    assert relecture.importer(base, run_id, jugements, Relecture(10, 7), "Vy", None).sous_le_seuil
    with psycopg.connect(base) as conn:
        verdict, motifs = conn.execute("SELECT verdict, motifs FROM runs_themes").fetchone()
    assert verdict == "revue" and motifs == ["relecture : 3/8 bien placés < 6"]


def test_relecture_incomplete_refusee(base, tmp_path):
    run_id = passage(base, config("v1"))[0]["run_id"]
    chemin = tmp_path / "r.csv"
    relecture.ecrire(chemin, run_id, relecture.tirer(base, run_id, 10))
    remplir(chemin, ["oui", "peut-être"])
    with pytest.raises(relecture.RelectureInvalideError, match="ligne 3"):
        relecture.lire(chemin)


def test_commandes_relecture(base, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", base)
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    monkeypatch.setenv("GAZETTE_DOSSIER_RELECTURES", str(tmp_path))
    assert cli.main(["relecture", "tirer"]) == 1  # aucun run publié
    passage(base, config("v1"))
    assert cli.main(["relecture", "tirer", "--graine", "3"]) == 0
    (fichier,) = tmp_path.glob("relecture-*.csv")
    remplir(fichier, ["oui"] * 8)
    assert cli.main(["relecture", "importer", str(fichier), "--par", "Vy"]) == 0
    remplir(fichier, ["non"] * 8)
    assert cli.main(["relecture", "importer", str(fichier), "--par", "Vy"]) == 1


def test_exporter_puis_evaluer(base, tmp_path, monkeypatch, capsys):
    """Le circuit de la CI : jeu d'hier exporté, puis évalué sans base."""
    monkeypatch.setenv("DATABASE_URL", base)
    jeu = tmp_path / "jeu.jsonl"
    jour = (MAINTENANT - timedelta(hours=2)).date().isoformat()
    assert cli.main(["exporter-jeu", "--jour", jour, "--sortie", str(jeu)]) == 0
    lignes = [json.loads(x) for x in jeu.read_text(encoding="utf-8").splitlines()]
    assert len(lignes) == 10 and lignes[0]["id"] == "a01" and lignes[0]["publie_le"]
    assert cli.main(["exporter-jeu", "--jour", "2020-01-01", "--sortie", str(jeu)]) == 1

    cli.main(["exporter-jeu", "--jour", jour, "--sortie", str(jeu)])
    articles = cli.lire_jeu(jeu)
    assert [a.id for a in articles] == [
        a.id for a in db.articles_fenetre(base, MAINTENANT - timedelta(hours=24), MAINTENANT)
    ]

    # La CI n'a pas de base : on coupe DATABASE_URL, et on remplace le vrai modèle.
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setattr(cli, "_fabrique_encodeur", lambda c: FauxEncodeur(c.mots_vides))
    conf = tmp_path / "clustering.yaml"
    conf.write_text(config("v9").texte_yaml, encoding="utf-8")
    (tmp_path / "mots_vides_fr.txt").write_text(config("v9").texte_mots_vides, encoding="utf-8")
    seuils = tmp_path / "evaluation.yaml"
    seuils.write_text(
        "version: t\nseuils: {nb_articles_min: 5, nb_themes_min: 2, part_plus_gros_theme_max: 0.6,"
        " silhouette_min: 0.0}\nderive: {}\nrelecture: {}\n",
        encoding="utf-8",
    )
    rapport = tmp_path / "resume.md"
    capsys.readouterr()
    code = cli.main(
        [
            "evaluer",
            "--config",
            str(conf),
            "--evaluation",
            str(seuils),
            "--jeu",
            str(jeu),
            "--rapport",
            str(rapport),
        ]
    )
    sortie = capsys.readouterr().out
    assert code == 0, sortie
    assert "version v9 : **accepte**" in sortie and "| thèmes | 2 |" in sortie
    assert rapport.read_text(encoding="utf-8") in sortie + "\n"
    # Avec les seuils du dépôt (50 articles au minimum), les 10 articles sont recalés.
    assert cli.main(["evaluer", "--config", str(conf), "--jeu", str(jeu)]) == 1
    assert "10 articles < 50" in capsys.readouterr().out
