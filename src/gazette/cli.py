"""Point d'entrée en ligne de commande : `gazette <commande>`."""

import argparse
import logging
import sys
from pathlib import Path

import httpx

from gazette import __version__
from gazette.collecte import FluxIllisibleError
from gazette.config import load_settings
from gazette.sources import SourcesInvalidesError, lire_sources, verifier_couverture

log = logging.getLogger("gazette")


def cmd_check_sources(_args: argparse.Namespace) -> int:
    settings = load_settings()
    sources = lire_sources(settings.sources_csv)
    verifier_couverture(sources)
    actives = [s for s in sources if s.actif]
    log.info("%d sources lues, %d actives", len(sources), len(actives))
    return 0


def cmd_load_sources(_args: argparse.Namespace) -> int:
    from gazette import db  # importé ici : les autres commandes n'ont pas besoin de la base

    settings = load_settings()
    if not settings.database_url:
        log.error("DATABASE_URL n'est pas définie")
        return 2
    sources = lire_sources(settings.sources_csv)
    verifier_couverture(sources)
    log.info("PostgreSQL %s joignable", db.ping(settings.database_url))
    n = db.charger_sources(settings.database_url, sources)
    log.info("%d sources chargées dans la table sources", n)
    return 0


def slug(nom: str) -> str:
    """« Le Monde » -> « le-monde » (pour nommer le fichier de sortie)."""
    import unicodedata

    ascii_ = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in ascii_).lower().split())


def cmd_fetch(args: argparse.Namespace) -> int:
    from gazette import collecte

    settings = load_settings()
    sources = {s.nom: s for s in lire_sources(settings.sources_csv)}
    source = sources.get(args.source)
    if source is None:
        log.error(
            "source %r absente de sources.csv (connues : %s)", args.source, ", ".join(sources)
        )
        return 2
    if args.depuis:
        contenu = Path(args.depuis).read_bytes()
    else:
        contenu = collecte.telecharger(source.url)
    if args.brut:
        Path(args.brut).write_bytes(contenu)
        log.info("flux brut enregistré dans %s", args.brut)
    items = collecte.parser(contenu, source.nom)
    sortie = Path(args.out or f"data/{slug(source.nom)}.json")
    collecte.ecrire_json(items, source.nom, source.url, sortie)
    log.info("%s : %d items écrits dans %s", source.nom, len(items), sortie)
    return 0


def cmd_collect(_args: argparse.Namespace) -> int:
    from datetime import timedelta

    from gazette import collecte_planifiee

    settings = load_settings()
    if not settings.database_url:
        log.error("DATABASE_URL n'est pas définie")
        return 2
    bilan = collecte_planifiee.executer(
        settings.database_url,
        user_agent=settings.user_agent,
        timeout_s=settings.timeout_s,
        fenetre=timedelta(hours=settings.fenetre_heures),
    )
    log.info(
        "collecte terminée : %d sources, %d en erreur, %d nouveaux articles",
        bilan.sources,
        bilan.en_erreur,
        bilan.nouveaux,
    )
    # Échec du passage (tâche rouge dans Airflow) seulement si aucune source n'a répondu :
    # une source isolée en panne se lit dans etat_sources, sans bloquer les autres.
    if bilan.sources == 0 or bilan.en_erreur == bilan.sources:
        log.error("aucune source collectée")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gazette", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="commande", required=True)
    sub.add_parser("check-sources", help="valide sources.csv").set_defaults(func=cmd_check_sources)
    sub.add_parser(
        "load-sources", help="charge sources.csv dans PostgreSQL (idempotent)"
    ).set_defaults(func=cmd_load_sources)
    fetch = sub.add_parser("fetch", help="lit une source et écrit ses items en JSON")
    fetch.add_argument("--source", default="Le Monde", help="nom de la source dans sources.csv")
    fetch.add_argument("--out", help="fichier JSON de sortie (défaut : data/<source>.json)")
    fetch.add_argument("--depuis", help="lire un flux enregistré au lieu du réseau")
    fetch.add_argument("--brut", help="enregistrer aussi le flux brut (pour créer une fixture)")
    fetch.set_defaults(func=cmd_fetch)
    sub.add_parser(
        "collect", help="collecte toutes les sources actives dans articles_bruts (TD 3)"
    ).set_defaults(func=cmd_collect)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    args = build_parser().parse_args(argv)
    try:
        code: int = args.func(args)
        return code
    except SourcesInvalidesError as e:
        log.error("sources.csv invalide : %s", e)
        return 1
    except FluxIllisibleError as e:
        log.error("%s", e)
        return 1
    except httpx.HTTPError as e:
        log.error("erreur réseau : %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
