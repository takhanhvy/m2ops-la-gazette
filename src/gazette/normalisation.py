"""Normalisation des items bruts : une fonction pure par transformation.

« Pure » veut dire : le résultat ne dépend que des arguments (pas de base, pas de réseau, pas
d'horloge) et la fonction ne modifie rien autour d'elle. On peut donc tester chacune avec un
simple `assert fonction(entrée) == sortie attendue` (voir tests/test_normalisation.py).

L'ordre compte et est fixé par `normaliser_texte` : réparer l'encodage, décoder les entités,
retirer le HTML, puis compacter les espaces.
"""

import html
import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import urlsplit

EXTRAIT_MAX = 300  # caractères : un extrait court, pas l'article (droit de citation)

BALISE_HTML = re.compile(r"<[^>]+>")
# Balises qui séparent deux blocs de texte : remplacées par une espace (« fin<br>début »).
# Les autres (<b>, <a>, <em>…) sont dans le mot : simplement retirées (« d<b>é</b>but »).
BALISE_BLOC = re.compile(
    r"</?(?:p|br|div|li|ul|ol|h[1-6]|tr|td|th|table|blockquote|section|article|figure|img)\b[^>]*>",
    re.IGNORECASE,
)
BLOC_INVISIBLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
# Espaces exotiques (insécable, fine insécable, tabulation…) et caractères invisibles.
ESPACES = re.compile(r"\s+")
INVISIBLES = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))
# Traces typiques d'un texte UTF-8 relu comme du Windows-1252 : « Ã© » au lieu de « é »,
# « â€™ » au lieu de « ’ », « Â » devant une espace insécable.
MOJIBAKE = re.compile(
    "Ã[\u0080-\u00bf\u2018-\u203a\u0152\u0153\u0160\u0161\u0178\u017d]|â€|Â[\u00a0-\u00bf]|\ufffd"
)
# Préfixe de rubrique en tête de titre : « Consommation. », « REPORTAGE. », « EN DIRECT - ».
# Soit un mot-clé connu (EN DIRECT, REPLAY…), soit 2 à 40 caractères sans ponctuation suivis
# d'un point, puis d'une majuscule, d'un chiffre ou d'un guillemet.
PREFIXE_RUBRIQUE = re.compile(
    r"^(?:EN DIRECT|DIRECT|REPLAY|VIDÉO|VIDEO)\s*[-–:,.]\s*"
    r"|^[\w'’ -]{2,40}?\.\s+(?=[A-ZÀ-ÖØ-Þ0-9«\"“])",
)
DATE_DANS_LIEN = re.compile(r"/(20\d\d)/(\d\d)/(\d\d)/|[-_/](20\d\d)(\d\d)(\d\d)(?:[_/.-]|$)")
MOT = re.compile(r"[a-z0-9]+")


def reparer_encodage(texte: str) -> str:
    """« Ã©tÃ© » -> « été » : défait un double encodage UTF-8 lu comme du Windows-1252.

    Sans trace de double encodage, le texte est rendu tel quel. Si la réparation échoue
    (texte mélangé), on rend aussi le texte d'origine : la règle R10_encodage le rejettera."""
    if not MOJIBAKE.search(texte):
        return texte
    for codec in ("cp1252", "latin-1"):
        try:
            return texte.encode(codec).decode("utf-8")
        except UnicodeError:
            continue
    return texte


def decoder_entites(texte: str) -> str:
    """« L&#039;Est &amp;eacute; » -> « L'Est é ». Deux passes : certains flux encodent
    deux fois."""
    return html.unescape(html.unescape(texte))


def retirer_html(texte: str) -> str:
    """Enlève les balises (et le contenu des <script> / <style>). Une balise de bloc devient une
    espace pour ne pas coller deux mots ; une balise de mise en forme disparaît."""
    return BALISE_HTML.sub("", BALISE_BLOC.sub(" ", BLOC_INVISIBLE.sub(" ", texte)))


def normaliser_espaces(texte: str) -> str:
    """Supprime les caractères invisibles et réduit toute suite d'espaces à une seule espace."""
    return ESPACES.sub(" ", texte.translate(INVISIBLES)).strip()


def normaliser_texte(texte: str | None) -> str:
    """Les quatre transformations, dans l'ordre. Sert pour le titre, l'extrait et la rubrique."""
    if not texte:
        return ""
    return normaliser_espaces(retirer_html(decoder_entites(reparer_encodage(texte))))


def borner(texte: str, maximum: int = EXTRAIT_MAX) -> str:
    """Coupe un texte trop long à la fin d'un mot et ajoute « … » (longueur finale ≤ maximum)."""
    if len(texte) <= maximum:
        return texte
    coupe = texte[: maximum - 1]
    if " " in coupe:
        coupe = coupe.rsplit(" ", 1)[0]
    return coupe.rstrip(" ,;:.-–") + "…"


def en_utc(date: datetime | str | None) -> datetime | None:
    """Ramène une date en UTC. Une date sans fuseau est supposée déjà en UTC (c'est ce que
    produit la collecte) ; une chaîne ISO 8601 est acceptée."""
    if date is None or date == "":
        return None
    if isinstance(date, str):
        date = datetime.fromisoformat(date)
    if date.tzinfo is None:
        return date.replace(tzinfo=UTC)
    return date.astimezone(UTC)


def retirer_prefixe_rubrique(titre: str) -> str:
    """« Consommation. Un Noël plus responsable » -> « Un Noël plus responsable »."""
    sans = PREFIXE_RUBRIQUE.sub("", titre, count=1)
    return sans if len(sans) >= 10 else titre  # garde-fou : ne jamais vider un titre


def sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte)
    return "".join(c for c in decompose if not unicodedata.combining(c))


def cle_titre(titre: str) -> str:
    """Forme de comparaison d'un titre : sans préfixe de rubrique, en minuscules, sans accents
    ni ponctuation. « Guerre en Ukraine. Macron… » et « Macron… » ont la même clé."""
    return " ".join(MOT.findall(sans_accents(retirer_prefixe_rubrique(titre)).lower()))


def chemin_lien(lien: str) -> str:
    """Le chemin d'une URL sans le domaine : deux titres d'un même groupe (EBRA) publient le même
    article sous le même chemin sur deux domaines."""
    return urlsplit(lien).path.rstrip("/").lower()


def date_du_lien(lien: str) -> datetime | None:
    """La date écrite dans l'URL (…/2026/12/16/… ou …-20261216), s'il y en a une valide."""
    m = DATE_DANS_LIEN.search(urlsplit(lien).path)
    if not m:
        return None
    annee, mois, jour = (int(g) for g in (m.groups()[:3] if m.group(1) else m.groups()[3:]))
    try:
        return datetime(annee, mois, jour, tzinfo=UTC)
    except ValueError:  # 20261399 n'est pas une date
        return None


def mots(cle: str) -> set[str]:
    return set(cle.split())


def jaccard(a: set[str], b: set[str]) -> float:
    """Indice de Jaccard : mots communs / mots distincts des deux titres (0 à 1)."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)
