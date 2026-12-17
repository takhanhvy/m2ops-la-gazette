"""Point d'entrée en ligne de commande : `gazette <commande>`."""

import argparse
import logging
import sys
from pathlib import Path

import httpx

from gazette import __version__
from gazette.collecte import FluxIllisibleError
from gazette.config import load_settings
from gazette.regles import ReglesInvalidesError
from gazette.sources import SourcesInvalidesError, lire_sources, verifier_couverture
from gazette.suivi import SuiviIndisponibleError
from gazette.themes import ConfigInvalideError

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
    db.migrer(settings.database_url)  # le schéma doit exister avant de charger
    n = db.charger_sources(settings.database_url, sources)
    log.info("%d sources chargées dans la table sources", n)
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    """Lit une seule source et écrit ses items dans un fichier JSON (sans base de données).

    Même client HTTP et même format d'item que la collecte planifiée."""
    import json
    from datetime import UTC, datetime

    from gazette import collecte
    from gazette.modeles import ArticleBrut, slug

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
        ua = settings.user_agent or collecte.USER_AGENT
        with collecte.creer_client(ua, settings.timeout_s) as client:
            reponse = client.get(source.url)
            reponse.raise_for_status()
            contenu = reponse.content
    if args.brut:
        Path(args.brut).write_bytes(contenu)
        log.info("flux brut enregistré dans %s", args.brut)
    maintenant = datetime.now(UTC)
    items = collecte.parser(contenu, source.nom)
    articles = [ArticleBrut.depuis_item(i, maintenant) for i in items]
    sortie = Path(args.out or f"data/{slug(source.nom)}.json")
    sortie.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "source": source.nom,
        "url_flux": source.url,
        "collecte_le": maintenant.isoformat(timespec="seconds"),
        "nb_items": len(articles),
        "items": [a.en_json() for a in articles],
    }
    sortie.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("%s : %d items écrits dans %s", source.nom, len(articles), sortie)
    return 0


def _base_requise() -> str | None:
    url = load_settings().database_url
    if not url:
        log.error("DATABASE_URL n'est pas définie")
    return url


def cmd_migrate(_args: argparse.Namespace) -> int:
    from gazette import db

    url = _base_requise()
    if not url:
        return 2
    appliquees = db.migrer(url)
    log.info("schéma à jour (%d migration(s) appliquée(s))", len(appliquees))
    return 0


def cmd_collect(_args: argparse.Namespace) -> int:
    from datetime import timedelta

    from gazette import collecte_planifiee

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    reglages = collecte_planifiee.Reglages(
        fenetre=timedelta(hours=settings.fenetre_heures),
        tentatives=settings.tentatives,
        attente_s=settings.attente_s,
        seuil_sommeil=settings.seuil_sommeil,
        duree_sommeil=timedelta(hours=settings.sommeil_heures),
    )
    bilan = collecte_planifiee.executer(
        url,
        settings.dossier_bruts,
        user_agent=settings.user_agent,
        timeout_s=settings.timeout_s,
        reglages=reglages,
    )
    # Échec du passage (tâche rouge dans Airflow) seulement si aucune source n'a répondu :
    # une source isolée en panne se lit dans la table sources, sans bloquer les autres.
    if bilan.interrogees and bilan.ok + bilan.inchange == 0:
        log.error("aucune source n'a répondu")
        return 1
    return 0


def cmd_etat(_args: argparse.Namespace) -> int:
    from gazette import db

    url = _base_requise()
    if not url:
        return 2
    entete = f"{'source':<20} {'actif':<5} {'statut':<9} {'derniere_reussite':<17} "
    entete += f"{'echecs':>6} {'en sommeil jusqu a':<18} {'articles':>8}"
    print(entete)
    for nom, actif, statut, reussite, echecs, sommeil, articles in db.etat_sources(url):
        date = reussite.strftime("%d/%m %H:%M") if reussite else "-"
        dodo = sommeil.strftime("%d/%m %H:%M") if sommeil else "-"
        print(
            f"{nom!s:<20} {'oui' if actif else 'non':<5} {statut or '-'!s:<9} {date:<17} "
            f"{echecs!s:>6} {dodo:<18} {articles!s:>8}"
        )
    return 0


def cmd_reveiller(args: argparse.Namespace) -> int:
    from gazette import db

    url = _base_requise()
    if not url:
        return 2
    if not db.reveiller(url, args.source):
        log.error("source %r inconnue", args.source)
        return 2
    log.info("%s réveillée : elle sera collectée au prochain passage", args.source)
    return 0


def cmd_tester_flux(args: argparse.Namespace) -> int:
    """Teste des flux avant de les ajouter à sources.csv, avec les règles de la collecte."""
    from datetime import UTC, datetime

    from gazette import collecte_planifiee as cp
    from gazette.collecte import USER_AGENT, creer_client
    from gazette.modeles import SourceACollecter

    settings = load_settings()
    ua = settings.user_agent or USER_AGENT
    reglages = cp.Reglages(tentatives=1)
    print(f"{'statut':<9} {'http':>4} {'recus':>5} {'recents':>7}  url / erreur")
    with creer_client(ua, settings.timeout_s) as client:
        robots = cp.Robots(client, ua)
        for url in args.urls:
            source = SourceACollecter(nom="test", url=url)
            p = cp.collecter_source(client, robots, source, datetime.now(UTC), reglages)
            print(
                f"{p.statut:<9} {p.code_http or '-'!s:>4} {p.recus:>5} {len(p.items):>7}  {url}"
                + (f"  ({p.erreur})" if p.erreur else "")
            )
    return 0


# --- Nettoyage et qualité (TD 4) --------------------------------------------------------------


def cmd_nettoyer(_args: argparse.Namespace) -> int:
    from gazette import nettoyage, regles

    url = _base_requise()
    if not url:
        return 2
    nettoyage.executer(url, regles.charger())
    return 0


def cmd_controler(args: argparse.Namespace) -> int:
    from gazette import controles

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    seuil = settings.seuil_taux_rejet if args.seuil_taux_rejet is None else args.seuil_taux_rejet
    liste = controles.controles(seuil, settings.volume_min_24h, settings.fraicheur_heures)
    resultats = controles.executer(url, liste, settings.fichier_metriques, settings.discord_webhook)
    en_echec = [r.controle.nom for r in resultats if not r.ok]
    if en_echec:
        log.error("%d contrôle(s) en échec : %s", len(en_echec), ", ".join(en_echec))
        return 1  # tâche rouge dans Airflow
    log.info("%d contrôles ok", len(resultats))
    return 0


def cmd_rapport(args: argparse.Namespace) -> int:
    from datetime import UTC, date, datetime

    from gazette import rapport, regles

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    jour = date.fromisoformat(args.jour) if args.jour else datetime.now(UTC).date()
    descriptions = {r.id: r.description for r in regles.charger().regles}
    r = rapport.construire(url, jour, descriptions)
    chemin = rapport.ecrire(r, settings.dossier_rapports)
    log.info("rapport %s : %d entrés, %d gardés, %d rejetés", chemin, r.entres, r.gardes, r.rejetes)
    return 0


def cmd_regles(_args: argparse.Namespace) -> int:
    """Affiche les règles en tableau markdown (à coller dans docs/qualite.md)."""
    from gazette import regles

    jeu = regles.charger()
    print(f"Version des règles : {jeu.version}\n")
    print("| Id | Ce qu'elle écarte | Pourquoi | Exemple réel |")
    print("|---|---|---|---|")
    for r in jeu.regles:
        print(f"| `{r.id}` | {r.description} | {r.pourquoi} | {r.exemple} |")
    return 0


def cmd_retention(_args: argparse.Namespace) -> int:
    from gazette import retention

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    retention.executer(url, settings.dossier_bruts, settings.retention_jours)
    return 0


# --- Thèmes du jour (TD 5) ---------------------------------------------------------------------


def cmd_themes(args: argparse.Namespace) -> int:
    from gazette import themes
    from gazette.embeddings import EncodeurST
    from gazette.suivi import SuiviMlflow

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    config = themes.charger_config(Path(args.config) if args.config else settings.config_themes)
    encodeur = EncodeurST(config.modele, config.revision, config.taille_lot)
    themes.executer(url, config, encodeur, SuiviMlflow())
    return 0


def cmd_themes_du_jour(_args: argparse.Namespace) -> int:
    """Affiche les thèmes du dernier run terminé et le run qui les a produits."""
    from gazette import db

    url = _base_requise()
    if not url:
        return 2
    run, themes = db.themes_du_jour(url)
    if run is None:
        log.error("aucun run de thèmes terminé : lancer `gazette themes`")
        return 1
    m = run["metriques"] or {}
    silhouette = m.get("silhouette")
    print(f"Run {run['run_id']} (terminé le {run['fin']:%d/%m/%Y %H:%M} UTC)")
    print(
        f"Fenêtre {run['fenetre_debut']:%d/%m %H:%M} -> {run['fenetre_fin']:%d/%m %H:%M} UTC, "
        f"{run['nb_articles']} articles ; modèle {run['modele']}@{run['revision'][:8]}, "
        f"config {run['version_config']}"
    )
    print(
        f"{len(themes)} thèmes, bruit {100 * m.get('part_bruit', 0):.0f} %, silhouette "
        + (f"{silhouette:.3f}" if silhouette is not None else "-")
        + "\n"
    )
    for nom, mots_cles, taille, titres in themes:
        print(f"- {nom} ({taille} articles) : {', '.join(mots_cles)}")
        for titre in (titres or [])[:3]:
            print(f"    · {titre}")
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
    sub.add_parser("migrate", help="applique les migrations du schéma").set_defaults(
        func=cmd_migrate
    )
    sub.add_parser(
        "collect", help="collecte toutes les sources actives dans articles_bruts (TD 3)"
    ).set_defaults(func=cmd_collect)
    sub.add_parser("etat", help="affiche l'état de chaque source").set_defaults(func=cmd_etat)
    reveil = sub.add_parser("reveiller", help="sort une source du sommeil")
    reveil.add_argument("source", help="nom de la source dans sources.csv")
    reveil.set_defaults(func=cmd_reveiller)
    tester = sub.add_parser(
        "tester-flux", help="teste des URL de flux (robots.txt, HTTP, items récents)"
    )
    tester.add_argument("urls", nargs="+", help="adresses des flux à tester")
    tester.set_defaults(func=cmd_tester_flux)
    sub.add_parser(
        "nettoyer", help="normalise les items bruts et remplit articles_propres / rejets (TD 4)"
    ).set_defaults(func=cmd_nettoyer)
    controler = sub.add_parser(
        "controler", help="vérifie les faits de qualité, publie les métriques, alerte"
    )
    controler.add_argument(
        "--seuil-taux-rejet",
        type=float,
        help="remplace GAZETTE_SEUIL_TAUX_REJET pour ce passage (ex. 0.05 pour tester l'alerte)",
    )
    controler.set_defaults(func=cmd_controler)
    rapport = sub.add_parser("rapport", help="écrit le rapport de qualité du jour")
    rapport.add_argument("--jour", help="AAAA-MM-JJ (défaut : aujourd'hui, en UTC)")
    rapport.set_defaults(func=cmd_rapport)
    sub.add_parser("regles", help="affiche les règles d'exclusion").set_defaults(func=cmd_regles)
    sub.add_parser(
        "retention", help="supprime les items bruts trop anciens, retire les données personnelles"
    ).set_defaults(func=cmd_retention)
    themes = sub.add_parser(
        "themes", help="regroupe les articles des dernières 24 h en thèmes, run tracé (TD 5)"
    )
    themes.add_argument("--config", help="fichier de paramètres (défaut : config/clustering.yaml)")
    themes.set_defaults(func=cmd_themes)
    sub.add_parser(
        "themes-du-jour", help="affiche les thèmes du dernier run et le run qui les a produits"
    ).set_defaults(func=cmd_themes_du_jour)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx journalise chaque URL appelée en INFO : celle du webhook Discord contient son jeton
    # secret, qui finirait dans les journaux d'Airflow. On ne garde que ses avertissements.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = build_parser().parse_args(argv)
    try:
        code: int = args.func(args)
        return code
    except SourcesInvalidesError as e:
        log.error("sources.csv invalide : %s", e)
        return 1
    except ReglesInvalidesError as e:
        log.error("regles.toml invalide : %s", e)
        return 1
    except ConfigInvalideError as e:
        log.error("configuration des thèmes invalide : %s", e)
        return 1
    except SuiviIndisponibleError as e:
        log.error("%s", e)
        return 1
    except FluxIllisibleError as e:
        log.error("%s", e)
        return 1
    except httpx.HTTPError as e:
        log.error("erreur réseau : %s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
