"""Lire un flux RSS/Atom : client HTTP poli et transformation du flux en Items.

Seuls le titre, l'extrait, le lien, la date et les catégories sont gardés (voir docs/cadrage.md).
"""

import hashlib
import html
import json
import re
from datetime import UTC, datetime
from time import struct_time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

from gazette import __version__
from gazette.modeles import Item

USER_AGENT = (
    f"LaGazette/{__version__} (projet etudiant M2Ops; "
    "+https://github.com/takhanhvy/m2ops-la-gazette)"
)
BALISE_HTML = re.compile(r"<[^>]+>")
ESPACES = re.compile(r"\s+")


def creer_client(user_agent: str = USER_AGENT, timeout_s: float = 20.0) -> httpx.Client:
    """Client HTTP poli : User-Agent identifié, délais bornés, redirections suivies."""
    return httpx.Client(
        headers={"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml, */*"},
        timeout=httpx.Timeout(timeout_s, connect=10.0),
        follow_redirects=True,
    )


class FluxIllisibleError(ValueError):
    """Le contenu reçu n'est pas un flux RSS/Atom exploitable."""


def nettoyer_lien(lien: str) -> str:
    """Retire les paramètres de suivi (utm_*, xtor…) qui rendraient un même article différent."""
    morceaux = urlsplit(lien.strip())
    garder = [
        (k, v)
        for k, v in parse_qsl(morceaux.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
        and k.lower() not in {"xtor", "at_medium", "at_campaign"}
    ]
    return urlunsplit(morceaux._replace(query=urlencode(garder), fragment=""))


def texte_brut(valeur: str) -> str:
    """Enlève les balises HTML et les entités, compacte les espaces."""
    return ESPACES.sub(" ", html.unescape(BALISE_HTML.sub(" ", valeur))).strip()


def date_utc(entree: Any) -> datetime | None:
    """feedparser normalise les dates en struct_time UTC (published, sinon updated)."""
    for cle in ("published_parsed", "updated_parsed"):
        valeur = entree.get(cle)
        if isinstance(valeur, struct_time):
            return datetime(*valeur[:6], tzinfo=UTC)
    return None


# Noms d'auteurs et de photographes : données personnelles, jamais stockées (TD 4, conformité).
CHAMPS_PERSONNELS = frozenset(
    {
        "author",
        "author_detail",
        "authors",
        "contributors",
        "credit",
        "media_credit",
        "publisher_detail",
    }
)


def payload_json(entree: Any) -> dict[str, Any]:
    """L'entrée feedparser en dictionnaire JSON, sans les *_parsed (doublons des dates texte)
    ni les champs personnels (auteurs, crédits photo)."""
    brut = {
        cle: valeur
        for cle, valeur in entree.items()
        if not cle.endswith("_parsed") and cle not in CHAMPS_PERSONNELS
    }
    resultat: dict[str, Any] = json.loads(json.dumps(brut, default=str, ensure_ascii=False))
    return resultat


def parser(contenu: bytes, source: str) -> list[Item]:
    """Transforme le contenu d'un flux en items. On ne se fie pas au Content-Type HTTP
    (certains flux sont servis en text/plain) : feedparser lit directement les octets."""
    flux = feedparser.parse(contenu)
    if not flux.entries:
        raison = flux.get("bozo_exception", "aucun item")
        raise FluxIllisibleError(f"{source} : flux illisible ou vide ({raison})")
    items = []
    for entree in flux.entries:
        lien = nettoyer_lien(entree.get("link", ""))
        titre = texte_brut(entree.get("title", ""))
        if not lien or not titre:
            continue  # un item sans titre ou sans lien est inutilisable
        items.append(
            Item(
                source=source,
                titre=titre,
                lien=lien,
                extrait=texte_brut(entree.get("summary", "")),
                publie_le=date_utc(entree),
                categories=[t["term"] for t in entree.get("tags", []) if t.get("term")],
                guid=entree.get("id", lien),
                empreinte=hashlib.sha256(lien.encode()).hexdigest(),
                payload=payload_json(entree),
            )
        )
    return items
