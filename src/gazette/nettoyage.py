"""Un passage du nettoyage : chaque item brut pas encore traité est normalisé, jugé par les
règles, puis rangé dans articles_propres (gardé) ou rejets (écarté, avec sa règle).

Lancé par Airflow juste après la collecte (DAG `collecte`, tâche `nettoyer`), ou à la main
avec `gazette nettoyer`. Relancer ne fait rien de plus : un item déjà traité ne l'est pas deux
fois.
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from gazette import db
from gazette.modeles import Article, Verdict
from gazette.normalisation import borner, cle_titre, en_utc, normaliser_texte
from gazette.regles import Deja, Jeu, juger

log = logging.getLogger("gazette.nettoyage")


def normaliser(
    id_: str,
    source: str,
    lien: str,
    titre: str | None,
    resume: str | None,
    publie_le: datetime | str | None,
    rubrique: str | None,
) -> Article:
    """Un item brut (colonnes de articles_bruts) -> un article normalisé."""
    titre_propre = normaliser_texte(titre)
    return Article(
        id=id_,
        source=source,
        lien=lien.strip(),
        titre=titre_propre,
        titre_cle=cle_titre(titre_propre),
        extrait=borner(normaliser_texte(resume)),
        publie_le=en_utc(publie_le),
        rubrique=normaliser_texte(rubrique) or None,
    )


@dataclass
class Resultat:
    gardes: list[Article] = field(default_factory=list)
    rejetes: list[tuple[Article, Verdict]] = field(default_factory=list)

    @property
    def par_regle(self) -> Counter[str]:
        return Counter(v.regle for _, v in self.rejetes)


def trier(
    articles: list[Article], jeu: Jeu, maintenant: datetime, deja_gardes: list[Article]
) -> Resultat:
    """Applique les règles à chaque article, dans l'ordre d'arrivée. Pure : pas de base."""
    deja = Deja()
    for a in deja_gardes:
        deja.ajouter(a)
    resultat = Resultat()
    for article in articles:
        verdict = juger(jeu, article, maintenant, deja)
        if verdict is None:
            resultat.gardes.append(article)
            deja.ajouter(article)  # les suivants seront comparés à lui
        else:
            resultat.rejetes.append((article, verdict))
    return resultat


def fenetre_doublons(jeu: Jeu) -> timedelta:
    heures = [
        float(r.params.get("fenetre_heures", 72))
        for r in jeu.regles
        if r.type in ("doublon_exact", "doublon_proche")
    ]
    return timedelta(hours=max(heures, default=72))


def executer(database_url: str, jeu: Jeu, maintenant: datetime | None = None) -> dict[str, Any]:
    """Nettoie tous les items bruts en attente ; renvoie le bilan du passage."""
    debut = maintenant or datetime.now(UTC)
    bruts = db.bruts_a_nettoyer(database_url)
    articles = [normaliser(*ligne) for ligne in bruts]
    deja = db.propres_recents(database_url, debut - fenetre_doublons(jeu))
    resultat = trier(articles, jeu, debut, deja)
    fin = datetime.now(UTC) if maintenant is None else maintenant
    nettoyage_id = db.enregistrer_nettoyage(
        database_url, debut, fin, jeu.version, resultat.gardes, resultat.rejetes
    )
    bilan = {
        "nettoyage_id": nettoyage_id,
        "entres": len(articles),
        "gardes": len(resultat.gardes),
        "rejetes": len(resultat.rejetes),
        "par_regle": dict(resultat.par_regle.most_common()),
    }
    regles = " ".join(f"{r}={n}" for r, n in resultat.par_regle.most_common())
    log.info(
        "nettoyage id=%s entres=%d gardes=%d rejetes=%d %s",
        nettoyage_id,
        bilan["entres"],
        bilan["gardes"],
        bilan["rejetes"],
        regles,
    )
    return bilan
