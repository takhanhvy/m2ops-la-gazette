"""Le registre des versions du modèle (TD 6) : quelle version tourne, laquelle attend, l'historique.

Une version = une configuration du regroupement (config/clustering.yaml + mots vides), repérée
par le champ `version` du fichier et par son empreinte. Statuts :

    candidat    inscrite, pas encore évaluée sur des données réelles
    production  la version en service : c'est elle que le pipeline lit au démarrage (une seule)
    retiree     a été en service, remplacée (par une promotion ou un retour arrière)
    recalee     évaluée et refusée par les seuils (ou run en échec)

Chaque changement de statut est une ligne du journal (journal_versions) : qui, quand, pourquoi.
Quelle version tourne ce matin, et avec quels paramètres ?

    SELECT version, promue_le, par_qui, parametres FROM versions_modele
    WHERE statut = 'production';
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from gazette.themes import Config, config_depuis_textes

log = logging.getLogger("gazette.registre")


class RegistreError(Exception):
    """Opération refusée par le registre (version inconnue, conflit, rien à restaurer...)."""


@dataclass(frozen=True)
class Version:
    version: str
    statut: str
    hash_config: str
    promue_le: datetime | None
    par_qui: str | None
    motif: str | None
    run_evaluation: str | None
    inscrite_le: datetime
    parametres: dict[str, Any]


COLONNES = (
    "version, statut, hash_config, promue_le, par_qui, motif, run_evaluation, inscrite_le, "
    "parametres"
)


def _noter(
    conn: psycopg.Connection[Any],
    version: str,
    action: str,
    de: str | None,
    a: str,
    par_qui: str,
    motif: str | None,
    run_id: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO journal_versions (version, action, de_statut, a_statut, par_qui, motif, run_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (version, action, de, a, par_qui, motif, run_id),
    )


def inscrire(database_url: str, config: Config, par_qui: str) -> bool:
    """Inscrit la configuration comme candidate si son empreinte est inconnue ; renvoie True si
    elle vient d'être inscrite. Une empreinte déjà connue (même retirée ou recalée) n'est jamais
    réinscrite : après un retour arrière, le fichier plus récent ne revient pas tout seul.
    Refuse une version déjà prise par une autre empreinte (oubli d'augmenter `version`)."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(20261218)")
        if conn.execute(
            "SELECT 1 FROM versions_modele WHERE hash_config = %s", (config.hash,)
        ).fetchone():
            return False
        if conn.execute(
            "SELECT 1 FROM versions_modele WHERE version = %s", (config.version,)
        ).fetchone():
            raise RegistreError(
                f"la version {config.version} existe déjà avec d'autres paramètres : "
                "augmenter le champ version de config/clustering.yaml"
            )
        conn.execute(
            """
            INSERT INTO versions_modele (version, hash_config, config_yaml, mots_vides, modele,
                                         revision, parametres, statut, inscrite_par)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'candidat', %s)
            """,
            (
                config.version,
                config.hash,
                config.texte_yaml,
                config.texte_mots_vides,
                config.modele,
                config.revision,
                Jsonb(config.parametres()),
                par_qui,
            ),
        )
        _noter(conn, config.version, "inscription", None, "candidat", par_qui, config.origine)
    log.info("version %s inscrite comme candidate (%s)", config.version, config.hash[:12])
    return True


def _config(database_url: str, condition: str, valeur: str | None = None) -> Config | None:
    with psycopg.connect(database_url) as conn:
        ligne = conn.execute(
            f"SELECT version, config_yaml, mots_vides FROM versions_modele WHERE {condition} "  # noqa: S608
            "ORDER BY inscrite_le DESC LIMIT 1",
            (valeur,) if valeur is not None else None,
        ).fetchone()
    if ligne is None:
        return None
    version, texte_yaml, mots = ligne
    return config_depuis_textes(texte_yaml, mots, f"registre:{version}")


def config_production(database_url: str) -> Config | None:
    """La configuration en service, relue dans le registre (pas dans le fichier)."""
    return _config(database_url, "statut = 'production'")


def config_candidate(database_url: str) -> Config | None:
    """La dernière candidate inscrite, s'il y en a une."""
    return _config(database_url, "statut = 'candidat'")


def config_version(database_url: str, version: str) -> Config | None:
    return _config(database_url, "version = %s", version)


def lister(database_url: str) -> list[Version]:
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            f"SELECT {COLONNES} FROM versions_modele ORDER BY inscrite_le, version"  # noqa: S608
        ).fetchall()
    return [Version(*ligne) for ligne in lignes]


def en_service(database_url: str) -> Version | None:
    with psycopg.connect(database_url) as conn:
        ligne = conn.execute(
            f"SELECT {COLONNES} FROM versions_modele WHERE statut = 'production'"  # noqa: S608
        ).fetchone()
    return Version(*ligne) if ligne else None


def journal(database_url: str, limite: int = 20) -> list[tuple[Any, ...]]:
    """(le, version, action, de_statut, a_statut, par_qui, motif, run_id), du plus récent."""
    with psycopg.connect(database_url) as conn:
        return conn.execute(
            """
            SELECT le, version, action, de_statut, a_statut, par_qui, motif, run_id
            FROM journal_versions ORDER BY le DESC, id DESC LIMIT %s
            """,
            (limite,),
        ).fetchall()


def promouvoir(
    database_url: str,
    version: str,
    par_qui: str,
    motif: str,
    run_id: str | None = None,
    action: str = "promotion",
    forcer: bool = False,
) -> str | None:
    """Met `version` en service ; l'ancienne version en service passe en « retiree ». Une seule
    transaction : à aucun moment il n'y a zéro ou deux versions en production. Renvoie la
    version remplacée. Une version recalée ne se promeut qu'avec forcer=True."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(20261218)")
        ligne = conn.execute(
            "SELECT statut FROM versions_modele WHERE version = %s FOR UPDATE", (version,)
        ).fetchone()
        if ligne is None:
            raise RegistreError(f"version inconnue : {version}")
        statut = ligne[0]
        if statut == "production":
            raise RegistreError(f"la version {version} est déjà en service")
        if statut == "recalee" and not forcer:
            raise RegistreError(
                f"la version {version} a été recalée par l'évaluation : --forcer pour passer outre"
            )
        ancienne = conn.execute(
            "SELECT version FROM versions_modele WHERE statut = 'production' FOR UPDATE"
        ).fetchone()
        if ancienne:
            conn.execute(
                "UPDATE versions_modele SET statut = 'retiree', par_qui = %s, motif = %s "
                "WHERE version = %s",
                (par_qui, f"remplacée par {version}", ancienne[0]),
            )
            _noter(
                conn,
                ancienne[0],
                "retrait",
                "production",
                "retiree",
                par_qui,
                f"remplacée par {version} ({action})",
            )
        conn.execute(
            """
            UPDATE versions_modele
            SET statut = 'production', promue_le = now(), par_qui = %s, motif = %s,
                run_evaluation = coalesce(%s, run_evaluation)
            WHERE version = %s
            """,
            (par_qui, motif, run_id, version),
        )
        _noter(conn, version, action, statut, "production", par_qui, motif, run_id)
    log.info(
        "version %s en service (%s, par %s) ; remplace %s",
        version,
        action,
        par_qui,
        ancienne[0] if ancienne else "rien",
    )
    return ancienne[0] if ancienne else None


def recaler(
    database_url: str, version: str, par_qui: str, motif: str, run_id: str | None = None
) -> None:
    """Une candidate refusée par l'évaluation : elle ne sera pas promue (ni réessayée)."""
    with psycopg.connect(database_url) as conn, conn.transaction():
        ligne = conn.execute(
            "SELECT statut FROM versions_modele WHERE version = %s FOR UPDATE", (version,)
        ).fetchone()
        if ligne is None:
            raise RegistreError(f"version inconnue : {version}")
        conn.execute(
            """
            UPDATE versions_modele
            SET statut = 'recalee', par_qui = %s, motif = %s, run_evaluation = %s
            WHERE version = %s
            """,
            (par_qui, motif[:2000], run_id, version),
        )
        _noter(conn, version, "recalage", ligne[0], "recalee", par_qui, motif[:2000], run_id)
    log.warning("version %s recalée : %s", version, motif)


def precedente(database_url: str) -> str | None:
    """La version qui était en service juste avant l'actuelle (et qui est retirée depuis)."""
    with psycopg.connect(database_url) as conn:
        ligne = conn.execute(
            """
            SELECT j.version
            FROM journal_versions j
            JOIN versions_modele v ON v.version = j.version
            WHERE j.a_statut = 'production' AND v.statut = 'retiree'
            ORDER BY j.le DESC, j.id DESC
            LIMIT 1
            """
        ).fetchone()
    return ligne[0] if ligne else None


def retour_arriere(database_url: str, par_qui: str, motif: str) -> tuple[str, str]:
    """Remet en service la version précédente ; renvoie (version quittée, version remise)."""
    actuelle = en_service(database_url)
    if actuelle is None:
        raise RegistreError("aucune version en service")
    cible = precedente(database_url)
    if cible is None:
        raise RegistreError(
            f"pas de version précédente à remettre en service ({actuelle.version} "
            "est la seule à avoir tourné)"
        )
    promouvoir(database_url, cible, par_qui, motif, action="retour_arriere")
    return actuelle.version, cible
