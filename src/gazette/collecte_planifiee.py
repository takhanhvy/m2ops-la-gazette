"""Un passage de la collecte : lit chaque source active et remplit articles_bruts.

Lancé toutes les 30 minutes par Airflow (DAG `collecte`), ou à la main avec `gazette collect`.

- Une source en panne n'arrête pas les autres : son erreur est journalisée et le passage continue.
- Une erreur transitoire (503, 429, délai dépassé, réseau) est réessayée avec une attente
  croissante (backoff). Une erreur permanente (404, flux illisible) ne l'est pas.
- Après 3 passages en échec d'affilée, la source est mise en sommeil (6 h par défaut) :
  elle n'est plus interrogée, un avertissement est journalisé et la table sources le montre.
"""

import hashlib
import json
import logging
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from gazette.collecte import USER_AGENT, FluxIllisibleError, Item, parser

log = logging.getLogger("gazette.collecte")

TAILLE_MAX_FLUX = 5 * 1024 * 1024  # 5 Mo : au-delà, ce n'est pas un flux normal
CODES_TRANSITOIRES = {408, 425, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Reglages:
    fenetre: timedelta = timedelta(hours=48)  # fraîcheur : les items plus vieux sont ignorés
    tentatives: int = 3  # essais par source et par passage (erreurs transitoires)
    attente_s: float = 2.0  # backoff : 2 s, puis 4 s, puis 8 s...
    seuil_sommeil: int = 3  # échecs consécutifs avant la mise en sommeil
    duree_sommeil: timedelta = timedelta(hours=6)


@dataclass(frozen=True)
class SourceACollecter:
    nom: str
    url: str
    etag: str | None = None
    last_modified: str | None = None
    echecs_consecutifs: int = 0


@dataclass
class Passage:
    """Résultat de la collecte d'une source, enregistré tel quel en base."""

    source: str
    debut: datetime
    fin: datetime | None = None
    statut: str = "erreur"  # ok, inchange, erreur, interdit
    code_http: int | None = None
    tentatives: int = 0
    recus: int = 0  # items valides dans le flux
    items: list[Item] = field(default_factory=list)  # après le filtre de fraîcheur
    erreur: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    # Calculés après la collecte (voir appliquer_echecs) :
    echecs_consecutifs: int = 0
    en_sommeil_jusqu_a: datetime | None = None
    mise_en_sommeil: bool = False

    @property
    def succes(self) -> bool:
        return self.statut in ("ok", "inchange")

    @property
    def duree_ms(self) -> int:
        fin = self.fin or self.debut
        return int((fin - self.debut).total_seconds() * 1000)


def identifiant(source: str, lien: str) -> str:
    """Identifiant stable d'un item, tiré de sa clé naturelle (source, lien)."""
    return hashlib.sha256(f"{source}\n{lien}".encode()).hexdigest()[:16]


@dataclass(frozen=True)
class ArticleBrut:
    """Un item tel que stocké dans articles_bruts (table et fichier JSON)."""

    id: str
    source: str
    lien: str
    titre: str
    resume: str
    publie_le: datetime | None
    recupere_le: datetime
    rubrique: str | None
    payload: dict[str, Any]

    @staticmethod
    def depuis_item(item: Item, recupere_le: datetime) -> "ArticleBrut":
        return ArticleBrut(
            id=identifiant(item.source, item.lien),
            source=item.source,
            lien=item.lien,
            titre=item.titre,
            resume=item.extrait,
            publie_le=item.publie_le,
            recupere_le=recupere_le,
            rubrique=", ".join(item.categories) or None,
            payload=item.payload,
        )

    def en_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "lien": self.lien,
            "titre": self.titre,
            "resume": self.resume,
            "publie_le": self.publie_le.isoformat() if self.publie_le else None,
            "recupere_le": self.recupere_le.isoformat(),
            "rubrique": self.rubrique,
            "payload": self.payload,
        }


def logfmt(evenement: str, **champs: object) -> str:
    """Journal structuré : une ligne « clé=valeur » (lisible, et analysable par Loki au TD 8)."""
    morceaux = [evenement]
    for cle, valeur in champs.items():
        if valeur is None:
            continue
        texte = str(valeur)
        if not texte or any(c in texte for c in ' ="'):
            texte = '"' + texte.replace('"', "'") + '"'
        morceaux.append(f"{cle}={texte}")
    return " ".join(morceaux)


def garder_recents(items: list[Item], maintenant: datetime, fenetre: timedelta) -> list[Item]:
    """Écarte les items plus vieux que la fenêtre (certains flux mêlent des articles de
    plusieurs mois). Un item sans date est gardé : le nettoyage (TD 4) tranchera."""
    limite = maintenant - fenetre
    return [i for i in items if i.publie_le is None or i.publie_le >= limite]


class Robots:
    """Lit robots.txt une fois par site et par passage, et dit si un flux peut être lu."""

    def __init__(self, client: httpx.Client, user_agent: str) -> None:
        self._client = client
        self._user_agent = user_agent
        self._cache: dict[str, RobotFileParser | None] = {}

    def autorise(self, url: str) -> bool:
        morceaux = urlsplit(url)
        site = f"{morceaux.scheme}://{morceaux.netloc}"
        if site not in self._cache:
            self._cache[site] = self._lire(site)
        regles = self._cache[site]
        return regles is None or regles.can_fetch(self._user_agent, url)

    def _lire(self, site: str) -> RobotFileParser | None:
        try:
            reponse = self._client.get(f"{site}/robots.txt")
        except httpx.HTTPError:
            return None  # robots.txt injoignable : on ne bloque pas pour autant
        if reponse.status_code != 200:
            return None  # pas de robots.txt : tout est permis
        regles = RobotFileParser()
        regles.parse(reponse.text.splitlines())
        return regles


class ErreurTransitoireError(Exception):
    """Erreur qui vaut la peine d'être réessayée (serveur surchargé, réseau, délai)."""


def _telecharger(client: httpx.Client, source: SourceACollecter, passage: Passage) -> bytes | None:
    """Une requête conditionnelle. Renvoie None si le flux n'a pas changé (304)."""
    entetes = {}
    if source.etag:
        entetes["If-None-Match"] = source.etag
    if source.last_modified:
        entetes["If-Modified-Since"] = source.last_modified
    try:
        reponse = client.get(source.url, headers=entetes)
    except (httpx.TimeoutException, httpx.TransportError) as e:
        raise ErreurTransitoireError(f"{type(e).__name__} : {e}") from e
    passage.code_http = reponse.status_code
    if reponse.status_code == 304:
        return None
    if reponse.status_code in CODES_TRANSITOIRES:
        raise ErreurTransitoireError(f"HTTP {reponse.status_code}")
    reponse.raise_for_status()  # autres 4xx/5xx : erreur permanente
    if len(reponse.content) > TAILLE_MAX_FLUX:
        raise FluxIllisibleError(f"flux trop gros ({len(reponse.content)} octets)")
    passage.etag = reponse.headers.get("ETag")
    passage.last_modified = reponse.headers.get("Last-Modified")
    return reponse.content


def collecter_source(
    client: httpx.Client,
    robots: Robots,
    source: SourceACollecter,
    maintenant: datetime,
    reglages: Reglages,
    dormir: Callable[[float], None] = time.sleep,
) -> Passage:
    """Télécharge et lit un flux. Ne lève jamais d'exception : l'erreur va dans le Passage."""
    passage = Passage(
        source=source.nom,
        debut=datetime.now(UTC),
        etag=source.etag,
        last_modified=source.last_modified,
    )
    try:
        if not robots.autorise(source.url):
            passage.statut = "interdit"
            passage.erreur = "robots.txt refuse ce flux"
            return passage

        contenu: bytes | None = None
        for essai in range(1, reglages.tentatives + 1):
            passage.tentatives = essai
            try:
                contenu = _telecharger(client, source, passage)
                break
            except ErreurTransitoireError as e:
                passage.erreur = str(e)
                if essai == reglages.tentatives:
                    return passage  # toujours en erreur après le dernier essai
                attente = reglages.attente_s * 2 ** (essai - 1)
                log.info(logfmt("nouvel_essai", source=source.nom, erreur=e, attente_s=attente))
                dormir(attente)

        passage.erreur = None
        if contenu is None:
            passage.statut = "inchange"
            return passage
        # On donne les octets bruts au parser, sans se fier au Content-Type annoncé.
        items = parser(contenu, source.nom)
        passage.recus = len(items)
        passage.items = garder_recents(items, maintenant, reglages.fenetre)
        passage.statut = "ok"
    except httpx.HTTPStatusError as e:
        passage.erreur = f"HTTP {e.response.status_code}"
    except httpx.HTTPError as e:
        passage.erreur = f"{type(e).__name__} : {e}"
    except FluxIllisibleError as e:
        passage.erreur = str(e)
    finally:
        passage.fin = datetime.now(UTC)
    return passage


def appliquer_echecs(passage: Passage, avant: int, reglages: Reglages) -> None:
    """Compte les échecs consécutifs et décide de la mise en sommeil."""
    if passage.succes:
        passage.echecs_consecutifs = 0
        return
    passage.echecs_consecutifs = avant + 1
    if passage.echecs_consecutifs >= reglages.seuil_sommeil:
        passage.mise_en_sommeil = True
        passage.en_sommeil_jusqu_a = (passage.fin or passage.debut) + reglages.duree_sommeil


def slug(nom: str) -> str:
    """« La Dépêche du Midi » -> « la-depeche-du-midi » (nom de dossier sans accent)."""
    ascii_ = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in ascii_).lower().split())


def ecrire_fichiers(dossier: Path, articles: list[ArticleBrut]) -> int:
    """Écrit chaque item dans articles_bruts/<source>/<id>.json, sauf s'il existe déjà.

    L'identifiant vient de (source, lien) : un même item ne s'écrit jamais deux fois.
    """
    ecrits = 0
    for article in articles:
        chemin = dossier / slug(article.source) / f"{article.id}.json"
        if chemin.exists():
            continue
        chemin.parent.mkdir(parents=True, exist_ok=True)
        provisoire = chemin.with_suffix(".tmp")
        provisoire.write_text(
            json.dumps(article.en_json(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        provisoire.replace(chemin)  # écriture atomique : jamais de fichier à moitié écrit
        ecrits += 1
    return ecrits


def creer_client(user_agent: str = USER_AGENT, timeout_s: float = 20.0) -> httpx.Client:
    """Client HTTP poli : User-Agent identifié, délais bornés, redirections suivies."""
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml, */*"},
        timeout=httpx.Timeout(timeout_s, connect=10.0),
        follow_redirects=True,
    )


@dataclass
class Bilan:
    """Compteurs d'un passage complet."""

    sources: int = 0
    ok: int = 0
    inchange: int = 0
    erreur: int = 0
    mises_en_sommeil: int = 0  # endormies pendant ce passage
    en_sommeil: int = 0  # sautées car déjà en sommeil
    recus: int = 0
    ecrits: int = 0
    ignores: int = 0

    @property
    def interrogees(self) -> int:
        return self.ok + self.inchange + self.erreur


def executer(
    database_url: str,
    dossier: Path,
    user_agent: str | None = None,
    timeout_s: float = 20.0,
    reglages: Reglages | None = None,
    dormir: Callable[[float], None] = time.sleep,
) -> Bilan:
    """Collecte toutes les sources actives et éveillées, l'une après l'autre."""
    from gazette import db  # import local : db importe ce module

    reglages = reglages or Reglages()
    ua = user_agent or USER_AGENT
    chrono = time.monotonic()
    bilan = Bilan()

    for nom, jusqu_a in db.sources_en_sommeil(database_url):
        bilan.en_sommeil += 1
        log.warning(logfmt("source", source=nom, statut="sommeil", jusqu_a=jusqu_a.isoformat()))

    sources = db.sources_a_collecter(database_url)
    bilan.sources = len(sources) + bilan.en_sommeil
    maintenant = datetime.now(UTC)
    with creer_client(ua, timeout_s) as client:
        robots = Robots(client, ua)
        for source in sources:
            passage = collecter_source(client, robots, source, maintenant, reglages, dormir)
            appliquer_echecs(passage, source.echecs_consecutifs, reglages)
            recupere_le = passage.fin or maintenant
            articles = [ArticleBrut.depuis_item(i, recupere_le) for i in passage.items]
            nouveaux = db.enregistrer_passage(database_url, passage, articles)
            # Fichiers écrits d'après la base : un item déjà connu n'est jamais réécrit.
            ecrire_fichiers(dossier, nouveaux)
            _compter(bilan, passage, len(nouveaux))

    log.info(
        logfmt(
            "bilan",
            sources=bilan.sources,
            ok=bilan.ok,
            inchange=bilan.inchange,
            erreur=bilan.erreur,
            mises_en_sommeil=bilan.mises_en_sommeil,
            en_sommeil=bilan.en_sommeil,
            recus=bilan.recus,
            ecrits=bilan.ecrits,
            ignores=bilan.ignores,
            duree_ms=int((time.monotonic() - chrono) * 1000),
        )
    )
    return bilan


def _compter(bilan: Bilan, passage: Passage, ecrits: int) -> None:
    """Met à jour les compteurs et écrit la ligne de journal de la source."""
    ignores = passage.recus - ecrits  # trop anciens ou déjà connus
    bilan.recus += passage.recus
    bilan.ecrits += ecrits
    bilan.ignores += ignores
    if passage.statut == "ok":
        bilan.ok += 1
    elif passage.statut == "inchange":
        bilan.inchange += 1
    else:
        bilan.erreur += 1
    log.log(
        logging.INFO if passage.succes else logging.WARNING,
        logfmt(
            "source",
            source=passage.source,
            statut=passage.statut,
            http=passage.code_http,
            tentatives=passage.tentatives,
            recus=passage.recus,
            ecrits=ecrits,
            ignores=ignores,
            duree_ms=passage.duree_ms,
            echecs=passage.echecs_consecutifs,
            erreur=passage.erreur,
        ),
    )
    if passage.mise_en_sommeil and passage.en_sommeil_jusqu_a:
        bilan.mises_en_sommeil += 1
        log.warning(
            logfmt(
                "mise_en_sommeil",
                source=passage.source,
                echecs=passage.echecs_consecutifs,
                jusqu_a=passage.en_sommeil_jusqu_a.isoformat(),
            )
        )
