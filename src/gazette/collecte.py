"""Première source : lire un flux RSS/Atom, le parser et écrire ses items en JSON.

Seuls le titre, l'extrait, le lien, la date et les catégories sont gardés (voir docs/cadrage.md).
"""

import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import struct_time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

from gazette import __version__

USER_AGENT = (
    f"LaGazette/{__version__} (projet etudiant M2Ops; "
    "+https://github.com/takhanhvy/m2ops-la-gazette)"
)
DELAI_S = 15.0
BALISE_HTML = re.compile(r"<[^>]+>")
ESPACES = re.compile(r"\s+")


class FluxIllisibleError(ValueError):
    """Le contenu reçu n'est pas un flux RSS/Atom exploitable."""


@dataclass(frozen=True)
class Item:
    source: str
    titre: str
    lien: str
    extrait: str
    publie_le: datetime | None  # en UTC, None si le flux ne donne pas de date
    categories: list[str]
    guid: str
    empreinte: str  # sha256 du lien nettoyé : sert au dédoublonnage (TD 3)
    # L'entrée du flux telle que reçue (tous ses champs, en JSON) : gardée dans les items bruts.
    payload: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)


def telecharger(url: str, client: httpx.Client | None = None) -> bytes:
    """Télécharge un flux, poliment : User-Agent identifié, délai court, redirections suivies."""
    proprietaire = client is None
    client = client or httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=DELAI_S, follow_redirects=True
    )
    try:
        reponse = client.get(url)
        reponse.raise_for_status()
        return reponse.content
    finally:
        if proprietaire:
            client.close()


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


def payload_json(entree: Any) -> dict[str, Any]:
    """L'entrée feedparser en dictionnaire JSON (sans les *_parsed, doublons des dates texte)."""
    brut = {cle: valeur for cle, valeur in entree.items() if not cle.endswith("_parsed")}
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


def ecrire_json(items: list[Item], source: str, url: str, chemin: Path) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "source": source,
        "url_flux": url,
        "collecte_le": datetime.now(UTC).isoformat(timespec="seconds"),
        "nb_items": len(items),
        "items": [
            {**asdict(i), "publie_le": i.publie_le.isoformat() if i.publie_le else None}
            for i in items
        ],
    }
    chemin.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
