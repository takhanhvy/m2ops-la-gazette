"""Point d'entrée en ligne de commande : `gazette <commande>`."""

import argparse
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from gazette import __version__
from gazette.collecte import FluxIllisibleError
from gazette.config import load_settings
from gazette.deploiement import AucuneVersionError
from gazette.evaluation import EvaluationInvalideError
from gazette.registre import RegistreError
from gazette.regles import ReglesInvalidesError
from gazette.relecture import RelectureInvalideError
from gazette.sources import SourcesInvalidesError, lire_sources, verifier_couverture
from gazette.suivi import SuiviIndisponibleError
from gazette.themes import ConfigInvalideError

if TYPE_CHECKING:
    from gazette.embeddings import Encodeur
    from gazette.modeles import Article
    from gazette.themes import Config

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


def _fabrique_encodeur(config: "Config") -> "Encodeur":
    from gazette.embeddings import EncodeurST

    return EncodeurST(config.modele, config.revision, config.taille_lot)


def cmd_themes(args: argparse.Namespace) -> int:
    """Un passage : inscrire la config du fichier, évaluer une candidate, faire tourner la
    version en service (TD 6, voir deploiement.py). Code 1 si les thèmes n'ont pas été mis à
    jour (run en service recalé) : la tâche Airflow passe au rouge."""
    from gazette import deploiement, themes
    from gazette.evaluation import charger_evaluation
    from gazette.suivi import SuiviMlflow

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    config = themes.charger_config(Path(args.config) if args.config else settings.config_themes)
    evaluation = charger_evaluation(settings.config_evaluation)
    runs = deploiement.passage(url, config, _fabrique_encodeur, SuiviMlflow(), evaluation)
    dernier = runs[-1]
    if dernier["verdict"] == "recale":
        log.error("run %s recalé : %s", dernier["run_id"], " ; ".join(dernier["motifs"]))
        return 1
    if dernier["verdict"] == "revue":
        log.warning("run %s à revoir : %s", dernier["run_id"], " ; ".join(dernier["motifs"]))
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
        + f" ; verdict {run['verdict'] or '-'}"
        + (f" ({' ; '.join(run['motifs'])})" if run["motifs"] else "")
        + "\n"
    )
    for nom, mots_cles, taille, titres in themes:
        print(f"- {nom} ({taille} articles) : {', '.join(mots_cles)}")
        for titre in (titres or [])[:3]:
            print(f"    · {titre}")
    return 0


# --- Évaluation, registre, relecture (TD 6) -----------------------------------------------------


def cmd_exporter_jeu(args: argparse.Namespace) -> int:
    """Exporte les articles propres d'une journée (UTC) en JSON Lines : le jeu « hier » que la
    CI évalue à chaque PR qui touche au modèle."""
    import json
    from dataclasses import asdict
    from datetime import UTC, date, datetime, timedelta

    from gazette import db

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    jour = date.fromisoformat(args.jour) if args.jour else datetime.now(UTC).date() - timedelta(1)
    debut = datetime(jour.year, jour.month, jour.day, tzinfo=UTC)
    articles = db.articles_fenetre(url, debut, debut + timedelta(days=1))
    sortie = Path(args.sortie) if args.sortie else settings.jeu_evaluation
    sortie.parent.mkdir(parents=True, exist_ok=True)
    with sortie.open("w", encoding="utf-8", newline="\n") as f:
        for a in articles:
            f.write(json.dumps(asdict(a), ensure_ascii=False, default=str) + "\n")
    log.info("%d articles du %s écrits dans %s", len(articles), jour, sortie)
    return 0 if articles else 1


def lire_jeu(chemin: Path) -> "list[Article]":
    import json
    from datetime import datetime

    from gazette.modeles import Article

    articles = []
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        if ligne.strip():
            d = json.loads(ligne)
            d["publie_le"] = datetime.fromisoformat(d["publie_le"]) if d["publie_le"] else None
            articles.append(Article(**d))
    return sorted(articles, key=lambda a: a.id)


def cmd_evaluer(args: argparse.Namespace) -> int:
    """Évalue une configuration sur un jeu d'articles, sans base ni MLflow (la CI). Écrit un
    rapport Markdown ; code 1 si la configuration est recalée."""
    from gazette import themes
    from gazette.evaluation import charger_evaluation, evaluer

    settings = load_settings()
    config = themes.charger_config(Path(args.config) if args.config else settings.config_themes)
    regles = charger_evaluation(
        Path(args.evaluation) if args.evaluation else settings.config_evaluation
    )
    jeu = Path(args.jeu) if args.jeu else settings.jeu_evaluation
    articles = lire_jeu(jeu)
    from gazette.embeddings import texte_article

    vecteurs = _fabrique_encodeur(config).encoder(
        [texte_article(a.titre, a.extrait) for a in articles]
    )
    res = themes.calculer(articles, vecteurs, config)
    verdict = evaluer(res.mesures, regles)
    dates = sorted(a.publie_le for a in articles if a.publie_le)
    periode = f"{dates[0]:%d/%m/%Y %H:%M} -> {dates[-1]:%d/%m/%Y %H:%M} UTC" if dates else "-"
    s = regles.seuils
    m = res.mesures
    sil = m["silhouette"]
    lignes = [
        f"## Évaluation de la version {config.version} : **{verdict.verdict}**",
        "",
        f"Jeu `{jeu}` : {len(articles)} articles ({periode}). Empreinte de la config "
        f"`{config.hash[:12]}`, seuils `{regles.version}`.",
        "",
        "| Métrique | Valeur | Seuil |",
        "|---|---|---|",
        f"| articles | {m['nb_articles']:g} | ≥ {s.nb_articles_min} |",
        f"| thèmes | {m['nb_themes']:g} | {s.nb_themes_min} à {s.nb_themes_max} |",
        f"| part de bruit | {m['part_bruit'] or 0:.1%} | ≤ {s.part_bruit_max:.0%} |",
        f"| silhouette | {f'{sil:.3f}' if sil is not None else '-'} | ≥ {s.silhouette_min} |",
        f"| plus gros thème | {m['part_plus_gros_theme'] or 0:.1%} | "
        f"≤ {s.part_plus_gros_theme_max:.0%} |",
        f"| taille médiane | {m['taille_mediane']:g} | |",
        f"| sources par thème (médiane) | {m.get('sources_par_theme_mediane') or 0:g} | |",
        "",
    ]
    if verdict.motifs:
        lignes += ["Motifs : " + " ; ".join(verdict.motifs), ""]
    lignes += ["Les 10 plus gros thèmes :", ""]
    lignes += [f"- {nom} ({taille})" for _, nom, _, taille in res.themes[:10]]
    rapport = "\n".join(lignes) + "\n"
    print(rapport)
    if args.rapport:
        with Path(args.rapport).open("a", encoding="utf-8") as f:
            f.write(rapport)
    return 1 if verdict.verdict == "recale" else 0


def cmd_relecture_tirer(args: argparse.Namespace) -> int:
    from gazette import db, relecture
    from gazette.evaluation import charger_evaluation

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    run = db.run_publie(url, args.run)
    if run is None:
        log.error("aucun run publié%s", f" avec l'id {args.run}" if args.run else "")
        return 1
    taille = charger_evaluation(settings.config_evaluation).relecture.taille_echantillon
    echantillon = relecture.tirer(url, run["run_id"], taille, args.graine)
    sortie = (
        Path(args.sortie)
        if args.sortie
        else settings.dossier_relectures
        / f"relecture-{run['fin']:%Y%m%d-%H%M}-{run['run_id'][:8]}.csv"
    )
    relecture.ecrire(sortie, run["run_id"], echantillon)
    log.info(
        "%d articles du run %s (version %s) à relire dans %s : remplir bien_place (oui / non), "
        "puis `gazette relecture importer`",
        len(echantillon),
        run["run_id"],
        run["version"],
        sortie,
    )
    return 0


def cmd_relecture_importer(args: argparse.Namespace) -> int:
    import os

    from gazette import relecture
    from gazette.evaluation import charger_evaluation
    from gazette.suivi import SuiviMlflow

    settings = load_settings()
    url = _base_requise()
    if not url:
        return 2
    run_id, jugements = relecture.lire(Path(args.fichier))
    regles = charger_evaluation(settings.config_evaluation).relecture
    suivi = SuiviMlflow() if os.environ.get("MLFLOW_TRACKING_URI") else None
    if suivi is None:
        log.warning("MLFLOW_TRACKING_URI non définie : relecture enregistrée en base seulement")
    bilan = relecture.importer(
        url, run_id, jugements, regles, args.par or settings.operateur, suivi
    )
    texte = f"relecture du run {run_id} : {bilan.bien_places}/{bilan.total} bien placés"
    if bilan.sous_le_seuil:
        log.warning("%s, sous le minimum (%d) : run passé en revue", texte, bilan.minimum)
        return 1
    log.info("%s (minimum %d) : ok", texte, bilan.minimum)
    return 0


def cmd_version_liste(_args: argparse.Namespace) -> int:
    from gazette import registre

    url = _base_requise()
    if not url:
        return 2
    versions = registre.lister(url)
    if not versions:
        print("Registre vide : le prochain `gazette themes` inscrira config/clustering.yaml.")
        return 0
    print(f"{'version':<16} {'statut':<11} {'promue le':<17} {'par':<24} motif")
    for v in versions:
        promue = f"{v.promue_le:%d/%m/%Y %H:%M}" if v.promue_le else "-"
        print(
            f"{v.version:<16} {v.statut:<11} {promue:<17} {(v.par_qui or '-')[:24]:<24} "
            f"{v.motif or ''}"
        )
    return 0


def cmd_version_en_service(_args: argparse.Namespace) -> int:
    """Quelle version tourne, depuis quand, décidée par qui, avec quels paramètres."""
    from gazette import registre

    url = _base_requise()
    if not url:
        return 2
    v = registre.en_service(url)
    if v is None:
        log.error("aucune version en service")
        return 1
    print(f"Version en service : {v.version} (empreinte {v.hash_config[:12]})")
    if v.promue_le:
        print(f"Promue le {v.promue_le:%d/%m/%Y %H:%M} UTC par {v.par_qui} : {v.motif}")
    print(f"Run d'évaluation : {v.run_evaluation or '-'}")
    for cle, valeur in v.parametres.items():
        print(f"  {cle} = {valeur}")
    return 0


def cmd_version_journal(args: argparse.Namespace) -> int:
    from gazette import registre

    url = _base_requise()
    if not url:
        return 2
    for le, version, action, de, a, par_qui, motif, run_id in registre.journal(url, args.n):
        print(
            f"{le:%d/%m/%Y %H:%M:%S}  {version:<16} {action:<15} {de or '-'} -> {a}  "
            f"par {par_qui}"
            + (f" : {motif}" if motif else "")
            + (f" [run {run_id}]" if run_id else "")
        )
    return 0


def cmd_version_promouvoir(args: argparse.Namespace) -> int:
    from gazette import registre

    url = _base_requise()
    if not url:
        return 2
    par = args.par or load_settings().operateur
    ancienne = registre.promouvoir(url, args.version, par, args.motif, forcer=args.forcer)
    print(f"{args.version} en service (remplace {ancienne or 'rien'}), par {par}.")
    return 0


def cmd_version_retour_arriere(args: argparse.Namespace) -> int:
    """Remet en service la version précédente ; le prochain run l'utilise."""
    from gazette import registre

    url = _base_requise()
    if not url:
        return 2
    par = args.par or load_settings().operateur
    quittee, remise = registre.retour_arriere(url, par, args.motif)
    print(
        f"Retour arrière : {quittee} -> {remise} (par {par}). "
        f'Pour revenir : gazette version promouvoir {quittee} --motif "..."'
    )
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

    # --- TD 6 ---
    exporter = sub.add_parser(
        "exporter-jeu", help="exporte les articles propres d'une journée pour l'évaluation en CI"
    )
    exporter.add_argument("--jour", help="AAAA-MM-JJ, en UTC (défaut : hier)")
    exporter.add_argument("--sortie", help="fichier JSON Lines (défaut : eval/jeu-hier.jsonl)")
    exporter.set_defaults(func=cmd_exporter_jeu)
    evaluer = sub.add_parser(
        "evaluer", help="évalue une configuration sur un jeu d'articles, sans base (CI)"
    )
    evaluer.add_argument("--config", help="défaut : config/clustering.yaml")
    evaluer.add_argument("--evaluation", help="défaut : config/evaluation.yaml")
    evaluer.add_argument("--jeu", help="défaut : eval/jeu-hier.jsonl")
    evaluer.add_argument("--rapport", help="ajoute le rapport Markdown à ce fichier")
    evaluer.set_defaults(func=cmd_evaluer)

    relire = sub.add_parser("relecture", help="relecture humaine d'un échantillon d'articles")
    relire_sub = relire.add_subparsers(dest="action", required=True)
    tirer = relire_sub.add_parser("tirer", help="écrit un échantillon à relire (CSV)")
    tirer.add_argument("--run", help="run à relire (défaut : le dernier publié)")
    tirer.add_argument("--sortie", help="fichier CSV (défaut : relectures/relecture-...csv)")
    tirer.add_argument("--graine", type=int, help="graine du tirage (reproductible)")
    tirer.set_defaults(func=cmd_relecture_tirer)
    importer = relire_sub.add_parser("importer", help="enregistre un échantillon relu")
    importer.add_argument("fichier", help="le CSV rempli (colonne bien_place : oui / non)")
    importer.add_argument("--par", help="qui a relu (défaut : GAZETTE_OPERATEUR)")
    importer.set_defaults(func=cmd_relecture_importer)

    version = sub.add_parser("version", help="registre des versions du modèle")
    version_sub = version.add_subparsers(dest="action", required=True)
    version_sub.add_parser("liste", help="toutes les versions et leur statut").set_defaults(
        func=cmd_version_liste
    )
    version_sub.add_parser(
        "en-service", help="la version qui tourne et ses paramètres"
    ).set_defaults(func=cmd_version_en_service)
    journal = version_sub.add_parser("journal", help="les derniers changements de statut")
    journal.add_argument("-n", type=int, default=20, help="nombre de lignes")
    journal.set_defaults(func=cmd_version_journal)
    promouvoir = version_sub.add_parser("promouvoir", help="met une version en service")
    promouvoir.add_argument("version")
    promouvoir.add_argument("--motif", required=True, help="pourquoi (gardé dans le journal)")
    promouvoir.add_argument("--par", help="qui (défaut : GAZETTE_OPERATEUR)")
    promouvoir.add_argument("--forcer", action="store_true", help="accepter une version recalée")
    promouvoir.set_defaults(func=cmd_version_promouvoir)
    retour = version_sub.add_parser("retour-arriere", help="remet en service la version précédente")
    retour.add_argument("--motif", required=True, help="pourquoi (gardé dans le journal)")
    retour.add_argument("--par", help="qui (défaut : GAZETTE_OPERATEUR)")
    retour.set_defaults(func=cmd_version_retour_arriere)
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
    except EvaluationInvalideError as e:
        log.error("configuration de l'évaluation invalide : %s", e)
        return 1
    except (RegistreError, AucuneVersionError, RelectureInvalideError) as e:
        log.error("%s", e)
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
