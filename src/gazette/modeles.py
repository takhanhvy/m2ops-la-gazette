"""Les objets qui circulent entre la lecture des flux, la collecte, le nettoyage et la base.

Les rassembler ici évite que la base (db.py) dépende du code de collecte :
chaque module importe ses types d'ici, et ce module n'importe rien du projet.
"""

import hashlib
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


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


def slug(nom: str) -> str:
    """« La Dépêche du Midi » -> « la-depeche-du-midi » (nom de dossier sans accent)."""
    ascii_ = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in ascii_).lower().split())


# --- Nettoyage (TD 4) ---


@dataclass(frozen=True)
class Article:
    """Un article normalisé, candidat à articles_propres."""

    id: str  # le même que dans articles_bruts : traçabilité
    source: str
    lien: str
    titre: str
    titre_cle: str  # forme de comparaison (normalisation.cle_titre)
    extrait: str
    publie_le: datetime | None
    rubrique: str | None


@dataclass(frozen=True)
class Verdict:
    regle: str
    detail: str  # ce qui a déclenché la règle : texte trouvé, score…
    doublon_de: str | None = None  # id de l'article gardé dont celui-ci est le doublon
