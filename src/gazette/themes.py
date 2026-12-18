"""Les thèmes du jour (TD 5) : vectoriser, regrouper, nommer, stocker, tracer.

Un run :
1. lit config/clustering.yaml (modèle, paramètres de HDBSCAN, nommage) ;
2. prend les articles propres des dernières 24 h (fenêtre) et calcule l'empreinte de l'entrée ;
3. vectorise titre + extrait (cache en base : table embeddings) ;
4. regroupe avec HDBSCAN (le nombre de thèmes n'est pas fixé, les articles isolés = bruit) ;
5. nomme chaque thème par ses mots les plus discriminants (c-TF-IDF) ;
6. écrit themes et articles_themes, et trace tout dans MLflow : données, paramètres,
   métriques, artefacts. Le run_id MLflow est la clé de runs_themes, themes et articles_themes.

Lancé par Airflow après le nettoyage (DAG `collecte`, tâche `themes`), ou avec `gazette themes`.
"""

import csv
import hashlib
import json
import logging
import re
import statistics
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from gazette import db
from gazette.embeddings import Encodeur, Matrice, hash_texte, texte_article, vectoriser
from gazette.modeles import Article
from gazette.suivi import Suivi

log = logging.getLogger("gazette.themes")

BRUIT = -1  # étiquette HDBSCAN des articles qui ne rejoignent aucun thème


class ConfigInvalideError(Exception):
    """config/clustering.yaml absent ou incomplet."""


# --- Configuration ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ParamsRegroupement:
    min_cluster_size: int = 4
    min_samples: int = 2
    cluster_selection_method: str = "eom"
    cluster_selection_epsilon: float = 0.0


@dataclass(frozen=True)
class ParamsNommage:
    nb_mots_cles: int = 5
    nb_mots_nom: int = 3


@dataclass(frozen=True)
class Config:
    version: str
    hash: str  # sha256 du fichier : deux runs au même hash ont les mêmes paramètres
    fenetre_heures: float
    modele: str
    revision: str
    taille_lot: int
    regroupement: ParamsRegroupement
    nommage: ParamsNommage
    mots_vides: frozenset[str]
    chemin: Path

    def parametres(self) -> dict[str, str | int | float]:
        """Les paramètres tracés à chaque run (MLflow et runs_themes)."""
        return {
            "config_version": self.version,
            "config_hash": self.hash[:12],
            "fenetre_heures": self.fenetre_heures,
            "embeddings_modele": self.modele,
            "embeddings_revision": self.revision,
            "algorithme": "hdbscan",
            **{f"hdbscan_{k}": v for k, v in asdict(self.regroupement).items()},
            **{f"nommage_{k}": v for k, v in asdict(self.nommage).items()},
            "nb_mots_vides": len(self.mots_vides),
        }


def charger_config(chemin: Path) -> Config:
    try:
        contenu = chemin.read_bytes()
        brut = yaml.safe_load(contenu)
        emb = brut["embeddings"]
        reg = brut["regroupement"]
        nom = brut["nommage"]
        if reg.get("algorithme", "hdbscan") != "hdbscan":
            raise ConfigInvalideError("seul l'algorithme hdbscan est pris en charge")
        fichier_mots = chemin.parent / nom["mots_vides"]
        mots = {
            ligne.strip().lower()
            for ligne in fichier_mots.read_text(encoding="utf-8").splitlines()
            if ligne.strip() and not ligne.startswith("#")
        }
        return Config(
            version=str(brut["version"]),
            # Le fichier de mots vides fait partie des paramètres : il entre dans l'empreinte.
            hash=hashlib.sha256(contenu + fichier_mots.read_bytes()).hexdigest(),
            fenetre_heures=float(brut["fenetre_heures"]),
            modele=str(emb["modele"]),
            revision=str(emb["revision"]),
            taille_lot=int(emb.get("taille_lot", 64)),
            regroupement=ParamsRegroupement(
                min_cluster_size=int(reg["min_cluster_size"]),
                min_samples=int(reg["min_samples"]),
                cluster_selection_method=str(reg.get("cluster_selection_method", "eom")),
                cluster_selection_epsilon=float(reg.get("cluster_selection_epsilon", 0.0)),
            ),
            nommage=ParamsNommage(
                nb_mots_cles=int(nom["nb_mots_cles"]), nb_mots_nom=int(nom["nb_mots_nom"])
            ),
            mots_vides=frozenset(mots),
            chemin=chemin,
        )
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as e:
        raise ConfigInvalideError(f"{chemin} : {e!r}") from e


# --- Regroupement --------------------------------------------------------------------------


@dataclass(frozen=True)
class Regroupement:
    etiquettes: list[int]  # numéro de thème de chaque article, -1 = bruit
    probabilites: list[float]


def regrouper(vecteurs: Matrice, params: ParamsRegroupement) -> Regroupement:
    """HDBSCAN sur les vecteurs (normalisés : euclidien ~ cosinus)."""
    n = len(vecteurs)
    if n < max(params.min_cluster_size, 2):
        return Regroupement([BRUIT] * n, [0.0] * n)  # trop peu d'articles pour un thème
    from sklearn.cluster import HDBSCAN

    modele = HDBSCAN(
        min_cluster_size=params.min_cluster_size,
        min_samples=min(params.min_samples, n - 1),
        cluster_selection_method=params.cluster_selection_method,
        cluster_selection_epsilon=params.cluster_selection_epsilon,
        metric="euclidean",
        copy=True,
    )
    modele.fit(vecteurs)
    return Regroupement([int(e) for e in modele.labels_], [float(p) for p in modele.probabilities_])


# --- Nommage (c-TF-IDF) -----------------------------------------------------------------------

MOT = re.compile(r"[^\W\d_]{3,}")  # mots d'au moins 3 lettres (accents compris), sans chiffres


def mots(texte: str, mots_vides: frozenset[str]) -> list[str]:
    texte = texte.lower().replace("’", " ").replace("'", " ")
    return [m for m in MOT.findall(texte) if m not in mots_vides]


def nommer(
    textes: list[str], etiquettes: list[int], params: ParamsNommage, mots_vides: frozenset[str]
) -> dict[int, list[str]]:
    """Les mots-clés de chaque thème, par c-TF-IDF (la variante de BERTopic) :
    poids(mot, thème) = fréquence du mot dans le thème × log(1 + A / fréquence du mot partout),
    A = nombre moyen de mots par groupe. Le bruit compte comme un groupe pour la rareté,
    mais n'est pas nommé. Un mot qui n'apparaît que dans un seul article est ignoré."""
    groupes: dict[int, Counter[str]] = {}
    documents: Counter[str] = Counter()  # nombre d'articles où chaque mot apparaît
    for texte, etiquette in zip(textes, etiquettes, strict=True):
        liste = mots(texte, mots_vides)
        groupes.setdefault(etiquette, Counter()).update(liste)
        documents.update(set(liste))
    if not groupes:
        return {}
    total: Counter[str] = Counter()
    for compte in groupes.values():
        total.update(compte)
    moyenne = sum(total.values()) / len(groupes)
    resultat: dict[int, list[str]] = {}
    for etiquette, compte in groupes.items():
        if etiquette == BRUIT:
            continue
        taille = sum(compte.values()) or 1
        poids = {
            mot: (n / taille) * np.log(1 + moyenne / total[mot])
            for mot, n in compte.items()
            if documents[mot] >= 2
        }
        classes = sorted(poids, key=lambda m: (-poids[m], m))
        resultat[etiquette] = classes[: params.nb_mots_cles]
    return resultat


def nom_theme(mots_cles: list[str], nb_mots: int) -> str:
    return " · ".join(mots_cles[:nb_mots]) or "(sans nom)"


# --- Métriques ---------------------------------------------------------------------------------


def metriques(vecteurs: Matrice, etiquettes: list[int]) -> dict[str, float | None]:
    """nb de thèmes, taille médiane, part de bruit, silhouette (hors bruit, None si < 2 thèmes)."""
    n = len(etiquettes)
    tailles = Counter(e for e in etiquettes if e != BRUIT)
    bruit = sum(1 for e in etiquettes if e == BRUIT)
    silhouette: float | None = None
    garde = [i for i, e in enumerate(etiquettes) if e != BRUIT]
    if len(tailles) >= 2 and len(garde) > len(tailles):
        from sklearn.metrics import silhouette_score

        silhouette = float(
            silhouette_score(vecteurs[garde], [etiquettes[i] for i in garde], metric="cosine")
        )
    return {
        "nb_articles": float(n),
        "nb_themes": float(len(tailles)),
        "taille_mediane": float(statistics.median(tailles.values())) if tailles else 0.0,
        "taille_max": float(max(tailles.values(), default=0)),
        "part_bruit": bruit / n if n else 0.0,
        "silhouette": silhouette,
    }


def hash_entree(articles: list[Article]) -> str:
    """Empreinte de l'entrée : mêmes articles avec les mêmes textes -> même empreinte."""
    h = hashlib.sha256()
    for a in sorted(articles, key=lambda a: a.id):
        h.update(f"{a.id}\t{hash_texte(texte_article(a.titre, a.extrait))}\n".encode())
    return h.hexdigest()


# --- Artefacts ---------------------------------------------------------------------------------


def ecrire_artefacts(
    dossier: Path,
    config: Config,
    articles: list[Article],
    regroupement: Regroupement,
    themes: list[tuple[int, str, list[str], int]],
    resume: dict[str, Any],
) -> None:
    """themes.json (thèmes nommés + résumé du run), affectations.csv, et la configuration."""
    titres: dict[int, list[str]] = {}
    for a, e in zip(articles, regroupement.etiquettes, strict=True):
        titres.setdefault(e, []).append(a.titre)
    document = {
        **resume,
        "themes": [
            {
                "numero": numero,
                "nom": nom,
                "mots_cles": mots_cles,
                "taille": taille,
                "exemples": titres.get(numero, [])[:5],
            }
            for numero, nom, mots_cles, taille in themes
        ],
    }
    (dossier / "themes.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    noms = {numero: nom for numero, nom, _, _ in themes}
    with (dossier / "affectations.csv").open("w", encoding="utf-8", newline="") as f:
        ecrivain = csv.writer(f)
        ecrivain.writerow(["article_id", "source", "theme", "nom_theme", "probabilite", "titre"])
        for a, e, p in zip(
            articles, regroupement.etiquettes, regroupement.probabilites, strict=True
        ):
            ecrivain.writerow([a.id, a.source, e, noms.get(e, "bruit"), f"{p:.3f}", a.titre])
    (dossier / "clustering.yaml").write_bytes(config.chemin.read_bytes())


# --- Un run ------------------------------------------------------------------------------------


def executer(
    database_url: str,
    config: Config,
    encodeur: Encodeur,
    suivi: Suivi,
    maintenant: datetime | None = None,
) -> dict[str, Any]:
    """Un run complet ; renvoie son résumé. En cas d'erreur, le run est marqué en échec
    (MLflow et runs_themes) et l'erreur remonte (tâche rouge dans Airflow)."""
    debut = maintenant or datetime.now(UTC)
    fenetre_debut = debut - timedelta(hours=config.fenetre_heures)
    articles = db.articles_fenetre(database_url, fenetre_debut, debut)
    empreinte = hash_entree(articles)

    run_id = suivi.demarrer(f"themes-{debut:%Y%m%d-%H%M}")
    parametres = config.parametres()
    donnees: dict[str, str | int | float] = {
        "fenetre_debut": fenetre_debut.isoformat(timespec="seconds"),
        "fenetre_fin": debut.isoformat(timespec="seconds"),
        "nb_articles": len(articles),
        "hash_entree": empreinte,
    }
    suivi.parametres({**parametres, **donnees})
    suivi.etiquettes({"declencheur": "gazette themes", "hash_entree": empreinte})
    db.debuter_run(
        database_url,
        {
            "run_id": run_id,
            "debut": debut,
            "fenetre_debut": fenetre_debut,
            "fenetre_fin": debut,
            "nb_articles": len(articles),
            "hash_entree": empreinte,
            "modele": config.modele,
            "revision": config.revision,
            "version_config": config.version,
            "hash_config": config.hash,
            "parametres": parametres,
        },
    )
    try:
        vect = vectoriser(database_url, articles, encodeur)
        regroupement = regrouper(vect.vecteurs, config.regroupement)
        textes = [texte_article(a.titre, a.extrait) for a in articles]
        mots_cles = nommer(textes, regroupement.etiquettes, config.nommage, config.mots_vides)
        tailles = Counter(e for e in regroupement.etiquettes if e != BRUIT)
        themes = [
            (
                numero,
                nom_theme(mots_cles[numero], config.nommage.nb_mots_nom),
                mots_cles[numero],
                taille,
            )
            for numero, taille in sorted(tailles.items(), key=lambda t: (-t[1], t[0]))
        ]
        mesures = metriques(vect.vecteurs, regroupement.etiquettes)
        fin = datetime.now(UTC) if maintenant is None else maintenant
        mesures |= {
            "embeddings_calcules": float(vect.calcules),
            "embeddings_en_cache": float(vect.en_cache),
            "duree_s": (fin - debut).total_seconds(),
        }
        suivi.metriques({k: v for k, v in mesures.items() if v is not None})
        resume = {"run_id": run_id, **donnees, "parametres": parametres, "metriques": mesures}
        with tempfile.TemporaryDirectory() as tmp:
            ecrire_artefacts(Path(tmp), config, articles, regroupement, themes, resume)
            suivi.artefacts(Path(tmp))
        affectations = [
            (a.id, e, p)
            for a, e, p in zip(
                articles, regroupement.etiquettes, regroupement.probabilites, strict=True
            )
        ]
        db.terminer_run(database_url, run_id, fin, mesures, themes, affectations)
    except Exception as e:
        db.echouer_run(database_url, run_id, datetime.now(UTC), repr(e))
        suivi.terminer(reussi=False)
        raise
    suivi.terminer(reussi=True)
    log.info(
        "run %s : %d articles, %d thèmes, bruit %.0f %%, silhouette %s",
        run_id,
        len(articles),
        len(themes),
        100 * (mesures["part_bruit"] or 0),
        f"{mesures['silhouette']:.3f}" if mesures["silhouette"] is not None else "-",
    )
    for _, nom, _, taille in themes:
        log.info("  %3d  %s", taille, nom)
    return {**resume, "themes": themes}
