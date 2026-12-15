"""Un passage de la collecte : lit chaque source active et remplit articles_bruts.

Lancé toutes les 30 minutes par Airflow (DAG `collecte`), ou à la main avec `gazette collect`.
Une source en panne n'arrête pas les autres : son erreur est notée dans `collectes`
et `etat_sources`, et le passage continue.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from gazette.collecte import USER_AGENT, FluxIllisibleError, Item, parser

log = logging.getLogger(__name__)

TAILLE_MAX_FLUX = 5 * 1024 * 1024  # 5 Mo : au-delà, ce n'est pas un flux normal


@dataclass(frozen=True)
class SourceACollecter:
    nom: str
    url: str
    etag: str | None = None
    last_modified: str | None = None


@dataclass
class Passage:
    """Résultat de la collecte d'une source, enregistré tel quel en base."""

    source: str
    debut: datetime
    fin: datetime | None = None
    statut: str = "erreur"  # ok, inchange, erreur, interdit
    code_http: int | None = None
    items_lus: int = 0
    items: list[Item] = field(default_factory=list)  # après le filtre de fraîcheur
    erreur: str | None = None
    etag: str | None = None
    last_modified: str | None = None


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


def collecter_source(
    client: httpx.Client,
    robots: Robots,
    source: SourceACollecter,
    maintenant: datetime,
    fenetre: timedelta,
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

        # En-têtes conditionnels : si le flux n'a pas changé, le serveur répond 304 sans contenu.
        entetes = {}
        if source.etag:
            entetes["If-None-Match"] = source.etag
        if source.last_modified:
            entetes["If-Modified-Since"] = source.last_modified

        reponse = client.get(source.url, headers=entetes)
        passage.code_http = reponse.status_code
        if reponse.status_code == 304:
            passage.statut = "inchange"
            return passage
        reponse.raise_for_status()
        if len(reponse.content) > TAILLE_MAX_FLUX:
            raise FluxIllisibleError(f"flux trop gros ({len(reponse.content)} octets)")

        # On donne les octets bruts au parser, sans se fier au Content-Type annoncé.
        items = parser(reponse.content, source.nom)
        passage.items_lus = len(items)
        passage.items = garder_recents(items, maintenant, fenetre)
        passage.etag = reponse.headers.get("ETag")
        passage.last_modified = reponse.headers.get("Last-Modified")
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


def creer_client(user_agent: str = USER_AGENT, timeout_s: float = 20.0) -> httpx.Client:
    """Client HTTP poli : User-Agent identifié, délais bornés, redirections suivies."""
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml, */*"},
        timeout=httpx.Timeout(timeout_s, connect=10.0),
        follow_redirects=True,
    )


@dataclass(frozen=True)
class Bilan:
    sources: int
    en_erreur: int
    nouveaux: int


def executer(
    database_url: str, user_agent: str | None, timeout_s: float, fenetre: timedelta
) -> Bilan:
    """Collecte toutes les sources actives, l'une après l'autre, et enregistre chaque passage."""
    from gazette import db  # import local : db importe ce module

    sources = db.sources_a_collecter(database_url)
    maintenant = datetime.now(UTC)
    en_erreur = nouveaux_total = 0
    ua = user_agent or USER_AGENT
    with creer_client(ua, timeout_s) as client:
        robots = Robots(client, ua)
        for source in sources:
            passage = collecter_source(client, robots, source, maintenant, fenetre)
            nouveaux = db.enregistrer_passage(database_url, passage)
            nouveaux_total += nouveaux
            if passage.statut in ("erreur", "interdit"):
                en_erreur += 1
                log.warning("%s : %s (%s)", source.nom, passage.statut, passage.erreur)
            else:
                log.info(
                    "%s : %s, %d items lus, %d récents, %d nouveaux",
                    source.nom,
                    passage.statut,
                    passage.items_lus,
                    len(passage.items),
                    nouveaux,
                )
    return Bilan(sources=len(sources), en_erreur=en_erreur, nouveaux=nouveaux_total)
