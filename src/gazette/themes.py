"""Les thèmes du jour (TD 5) : vectoriser, regrouper, nommer, stocker, tracer.

Un run :
1. lit config/clustering.yaml (modèle, paramètres de HDBSCAN, nommage) ;
2. prend les articles propres des dernières 24 h (fenêtre) et calcule l'empreinte de l'entrée ;
3. vectorise titre + extrait (cache en base : table embeddings) ;
4. regroupe avec HDBSCAN (le nombre de thèmes n'est pas fixé, les articles isolés = bruit) ;
5. nomme chaque thème par ses mots les plus discriminants (c-TF-IDF) ;
6. évalue le run (TD 6, config/evaluation.yaml) : verdict accepte, revue ou recale ;
7. écrit themes et articles_themes (sauf si recalé), et trace tout dans MLflow : données,
   paramètres, métriques, verdict, artefacts. Le run_id MLflow est la clé de runs_themes,
   themes et articles_themes.

La configuration vient du registre des versions (la version en service) : voir deploiement.py.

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
from gazette.evaluation import ConfigEvaluation, Evaluation, evaluer, medianes_par_jour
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
    hash: str  # sha256 des deux fichiers : deux runs au même hash ont les mêmes paramètres
    fenetre_heures: float
    modele: str
    revision: str
    taille_lot: int
    regroupement: ParamsRegroupement
    nommage: ParamsNommage
    mots_vides: frozenset[str]
    origine: str  # d'où vient la configuration : un chemin de fichier, ou « registre »
    # Le texte des deux fichiers : gardé dans le registre (TD 6) et joint à chaque run.
    texte_yaml: str = ""
    texte_mots_vides: str = ""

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


def _lf(texte: str) -> str:
    """Fins de ligne Unix : le même fichier a la même empreinte sous Windows et sous Linux."""
    return texte.replace("\r\n", "\n")


def hash_config(texte_yaml: str, texte_mots_vides: str) -> str:
    return hashlib.sha256((_lf(texte_yaml) + _lf(texte_mots_vides)).encode("utf-8")).hexdigest()


def config_depuis_textes(texte_yaml: str, texte_mots_vides: str, origine: str) -> Config:
    """Construit la configuration à partir du texte des deux fichiers (lus sur le disque, ou
    relus dans le registre des versions)."""
    try:
        texte_yaml, texte_mots_vides = _lf(texte_yaml), _lf(texte_mots_vides)
        brut = yaml.safe_load(texte_yaml)
        emb = brut["embeddings"]
        reg = brut["regroupement"]
        nom = brut["nommage"]
        if reg.get("algorithme", "hdbscan") != "hdbscan":
            raise ConfigInvalideError("seul l'algorithme hdbscan est pris en charge")
        mots = {
            ligne.strip().lower()
            for ligne in texte_mots_vides.splitlines()
            if ligne.strip() and not ligne.startswith("#")
        }
        return Config(
            version=str(brut["version"]),
            # Le fichier de mots vides fait partie des paramètres : il entre dans l'empreinte.
            hash=hash_config(texte_yaml, texte_mots_vides),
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
            origine=origine,
            texte_yaml=texte_yaml,
            texte_mots_vides=texte_mots_vides,
        )
    except (KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as e:
        raise ConfigInvalideError(f"{origine} : {e!r}") from e


def charger_config(chemin: Path) -> Config:
    """Lit config/clustering.yaml et le fichier de mots vides qu'il désigne."""
    try:
        texte_yaml = chemin.read_text(encoding="utf-8")
        brut = yaml.safe_load(texte_yaml)
        fichier_mots = chemin.parent / brut["nommage"]["mots_vides"]
        texte_mots = fichier_mots.read_text(encoding="utf-8")
    except (OSError, KeyError, TypeError, yaml.YAMLError) as e:
        raise ConfigInvalideError(f"{chemin} : {e!r}") from e
    return config_depuis_textes(texte_yaml, texte_mots, str(chemin))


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


def metriques(
    vecteurs: Matrice, etiquettes: list[int], sources: list[str] | None = None
) -> dict[str, float | None]:
    """nb de thèmes, tailles, part de bruit, part du plus gros thème parmi les articles classés,
    silhouette (hors bruit, None si < 2 thèmes) et, si les sources sont données, le nombre
    médian de sources distinctes par thème (un vrai sujet est repris par plusieurs titres)."""
    n = len(etiquettes)
    tailles = Counter(e for e in etiquettes if e != BRUIT)
    bruit = sum(1 for e in etiquettes if e == BRUIT)
    classes = n - bruit
    silhouette: float | None = None
    garde = [i for i, e in enumerate(etiquettes) if e != BRUIT]
    if len(tailles) >= 2 and len(garde) > len(tailles):
        from sklearn.metrics import silhouette_score

        silhouette = float(
            silhouette_score(vecteurs[garde], [etiquettes[i] for i in garde], metric="cosine")
        )
    resultat: dict[str, float | None] = {
        "nb_articles": float(n),
        "nb_themes": float(len(tailles)),
        "taille_mediane": float(statistics.median(tailles.values())) if tailles else 0.0,
        "taille_max": float(max(tailles.values(), default=0)),
        "part_bruit": bruit / n if n else 0.0,
        "part_plus_gros_theme": max(tailles.values(), default=0) / classes if classes else 0.0,
        "silhouette": silhouette,
    }
    if sources is not None:
        par_theme: dict[int, set[str]] = {}
        for e, s in zip(etiquettes, sources, strict=True):
            if e != BRUIT:
                par_theme.setdefault(e, set()).add(s)
        resultat["sources_par_theme_mediane"] = (
            float(statistics.median(len(v) for v in par_theme.values())) if par_theme else 0.0
        )
    return resultat


def hash_entree(articles: list[Article]) -> str:
    """Empreinte de l'entrée : mêmes articles avec les mêmes textes -> même empreinte."""
    h = hashlib.sha256()
    for a in sorted(articles, key=lambda a: a.id):
        h.update(f"{a.id}\t{hash_texte(texte_article(a.titre, a.extrait))}\n".encode())
    return h.hexdigest()


# --- Le calcul, sans base ----------------------------------------------------------------------


Theme = tuple[int, str, list[str], int]  # (numéro HDBSCAN, nom, mots-clés, taille)


@dataclass(frozen=True)
class Resultat:
    regroupement: Regroupement
    themes: list[Theme]  # du plus gros au plus petit
    mesures: dict[str, float | None]


def calculer(articles: list[Article], vecteurs: Matrice, config: Config) -> Resultat:
    """Regroupe, nomme et mesure. Partagé par le pipeline (`gazette themes`) et la CI
    (`gazette evaluer`, sans base) : les deux jugent exactement le même calcul."""
    regroupement = regrouper(vecteurs, config.regroupement)
    textes = [texte_article(a.titre, a.extrait) for a in articles]
    mots_cles = nommer(textes, regroupement.etiquettes, config.nommage, config.mots_vides)
    tailles = Counter(e for e in regroupement.etiquettes if e != BRUIT)
    themes = [
        (numero, nom_theme(mots_cles[numero], config.nommage.nb_mots_nom), mots_cles[numero], t)
        for numero, t in sorted(tailles.items(), key=lambda x: (-x[1], x[0]))
    ]
    mesures = metriques(vecteurs, regroupement.etiquettes, [a.source for a in articles])
    return Resultat(regroupement, themes, mesures)


# --- Artefacts ---------------------------------------------------------------------------------


def ecrire_artefacts(
    dossier: Path,
    config: Config,
    articles: list[Article],
    regroupement: Regroupement,
    themes: list[Theme],
    resume: dict[str, Any],
) -> None:
    """themes.json (thèmes nommés + résumé du run et verdict), affectations.csv, et la
    configuration (les deux fichiers)."""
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
    (dossier / "clustering.yaml").write_text(config.texte_yaml, encoding="utf-8")
    (dossier / "mots_vides_fr.txt").write_text(config.texte_mots_vides, encoding="utf-8")


# --- Un run ------------------------------------------------------------------------------------


def executer(
    database_url: str,
    config: Config,
    encodeur: Encodeur,
    suivi: Suivi,
    maintenant: datetime | None = None,
    evaluation: ConfigEvaluation | None = None,
    role: str = "production",
) -> dict[str, Any]:
    """Un run complet ; renvoie son résumé, verdict compris.

    Après le regroupement, le run est évalué (seuils et dérive de config/evaluation.yaml) :
    accepte ou revue -> les thèmes sont écrits en base ; recale -> rien n'est écrit dans themes
    et articles_themes, les thèmes affichés restent ceux du dernier run non recalé. Sans
    `evaluation` (tests du TD 5), tout run est accepté.

    En cas d'erreur, le run est marqué en échec (MLflow et runs_themes) et l'erreur remonte."""
    debut = maintenant or datetime.now(UTC)
    fenetre_debut = debut - timedelta(hours=config.fenetre_heures)
    articles = db.articles_fenetre(database_url, fenetre_debut, debut)
    empreinte = hash_entree(articles)

    run_id = suivi.demarrer(f"themes-{debut:%Y%m%d-%H%M}-{role}")
    parametres = config.parametres()
    donnees: dict[str, str | int | float] = {
        "fenetre_debut": fenetre_debut.isoformat(timespec="seconds"),
        "fenetre_fin": debut.isoformat(timespec="seconds"),
        "nb_articles": len(articles),
        "hash_entree": empreinte,
    }
    suivi.parametres({**parametres, **donnees, **(evaluation.parametres() if evaluation else {})})
    suivi.etiquettes(
        {
            "declencheur": "gazette themes",
            "hash_entree": empreinte,
            "version": config.version,
            "role": role,
        }
    )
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
            "version": config.version,
            "role": role,
        },
    )
    try:
        vect = vectoriser(database_url, articles, encodeur)
        res = calculer(articles, vect.vecteurs, config)
        mesures = dict(res.mesures)
        fin = datetime.now(UTC) if maintenant is None else maintenant
        mesures |= {
            "embeddings_calcules": float(vect.calcules),
            "embeddings_en_cache": float(vect.en_cache),
            "duree_s": (fin - debut).total_seconds(),
        }
        if evaluation is None:
            verdict = Evaluation("accepte", [])
        else:
            historique = medianes_par_jour(db.historique_production(database_url, debut))
            verdict = evaluer(mesures, evaluation, debut.date(), historique)
        suivi.metriques(
            {k: v for k, v in mesures.items() if v is not None}
            | {"recale": float(verdict.verdict == "recale")}
        )
        suivi.etiquettes(
            {"verdict": verdict.verdict, "motifs": " ; ".join(verdict.motifs)[:4900] or "-"}
        )
        resume = {
            "run_id": run_id,
            **donnees,
            "version": config.version,
            "role": role,
            "verdict": verdict.verdict,
            "motifs": verdict.motifs,
            "parametres": parametres,
            "metriques": mesures,
        }
        with tempfile.TemporaryDirectory() as tmp:
            ecrire_artefacts(Path(tmp), config, articles, res.regroupement, res.themes, resume)
            suivi.artefacts(Path(tmp))
        affectations = [
            (a.id, e, p)
            for a, e, p in zip(
                articles, res.regroupement.etiquettes, res.regroupement.probabilites, strict=True
            )
        ]
        publie = verdict.verdict != "recale"
        db.terminer_run(
            database_url,
            run_id,
            fin,
            mesures,
            res.themes if publie else [],
            affectations if publie else [],
            verdict=verdict.verdict,
            motifs=verdict.motifs,
        )
    except Exception as e:
        db.echouer_run(database_url, run_id, datetime.now(UTC), repr(e))
        suivi.terminer(reussi=False)
        raise
    suivi.terminer(reussi=True)
    log.info(
        "run %s (%s %s) : %d articles, %d thèmes, bruit %.0f %%, silhouette %s -> %s",
        run_id,
        role,
        config.version,
        len(articles),
        len(res.themes),
        100 * (mesures["part_bruit"] or 0),
        f"{mesures['silhouette']:.3f}" if mesures["silhouette"] is not None else "-",
        verdict.resume(),
    )
    for _, nom, _, taille in res.themes:
        log.info("  %3d  %s", taille, nom)
    return {**resume, "themes": res.themes}
