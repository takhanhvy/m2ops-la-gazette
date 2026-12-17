"""Contrôles de qualité : des faits vérifiés sur les vraies données après chaque passage.

Ce ne sont pas des tests de code (ceux-là tournent dans la CI) : on interroge la base et on
vérifie qu'un fait est vrai (« aucun article propre n'a de date dans le futur »). Chaque
contrôle est une requête SQL qui renvoie un nombre, comparé à un seuil.

Après chaque passage (tâche Airflow `controler`) :
1. les résultats sont enregistrés dans la table `controles` (historique) ;
2. ils sont publiés en métriques au format Prometheus dans un fichier (metriques/qualite.prom),
   que Prometheus viendra lire au TD 8 ;
3. si un contrôle vient de passer au rouge, une alerte part sur le webhook Discord de l'équipe
   (et un message « rétabli » quand il repasse au vert) ;
4. la commande échoue (code 1) tant qu'un contrôle est faux : la tâche Airflow est rouge.

Pourquoi des assertions maison plutôt que Great Expectations ou Soda : une dizaine de faits,
tous exprimables en une requête SQL ; pas de nouvelle dépendance lourde à faire cohabiter avec
Airflow ; le code se lit et se teste comme le reste du projet.
"""

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg

log = logging.getLogger("gazette.controles")


@dataclass(frozen=True)
class Controle:
    nom: str
    description: str  # le fait vérifié, en français
    sql: str  # renvoie une ligne : (valeur, détail)
    seuil: float
    # « max » : le fait est vrai si valeur <= seuil ; « min » : si valeur >= seuil.
    sens: str = "max"


@dataclass(frozen=True)
class Resultat:
    controle: Controle
    valeur: float | None
    detail: str
    ok: bool


def controles(
    seuil_taux_rejet: float = 0.8, volume_min: int = 30, fraicheur_h: float = 2
) -> list[Controle]:
    """La liste des faits vérifiés. Les seuils réglables viennent de la configuration."""
    return [
        Controle(
            "aucune_date_future",
            "Aucun article propre n'a une date de publication dans le futur (tolérance 2 h)",
            "SELECT count(*), string_agg(id, ', ') FROM articles_propres "
            "WHERE publie_le > now() + interval '2 hours'",
            0,
        ),
        Controle(
            "aucun_titre_vide",
            "Aucun article propre n'a un titre vide",
            "SELECT count(*), string_agg(id, ', ') FROM articles_propres WHERE btrim(titre) = ''",
            0,
        ),
        Controle(
            "aucun_doublon_de_lien",
            "Aucun lien n'apparaît deux fois dans articles_propres",
            "SELECT count(*), string_agg(lien, ', ') FROM "
            "(SELECT lien FROM articles_propres GROUP BY lien HAVING count(*) > 1) d",
            0,
        ),
        Controle(
            "extrait_borne",
            "Aucun extrait ne dépasse 300 caractères",
            "SELECT coalesce(max(length(extrait)), 0), NULL FROM articles_propres",
            300,
        ),
        Controle(
            "tout_brut_traite",
            "Chaque item brut de plus d'une heure est soit gardé, soit rejeté",
            "SELECT count(*), string_agg(b.id, ', ') FROM articles_bruts b "
            "WHERE b.recupere_le < now() - interval '1 hour' "
            "AND NOT EXISTS (SELECT 1 FROM articles_propres p WHERE p.id = b.id) "
            "AND NOT EXISTS (SELECT 1 FROM rejets r WHERE r.id = b.id)",
            0,
        ),
        Controle(
            "taux_rejet_max_par_source",
            f"Sur 24 h, aucune source (≥ 10 items) n'a plus de {seuil_taux_rejet:.0%} de rejets",
            """
            WITH t AS (
                SELECT source, count(*) FILTER (WHERE r) AS rejetes, count(*) AS total FROM (
                    SELECT source, false AS r FROM articles_propres
                    WHERE nettoye_le > now() - interval '24 hours'
                    UNION ALL
                    SELECT source, true FROM rejets WHERE rejete_le > now() - interval '24 hours'
                ) x GROUP BY source HAVING count(*) >= 10
            )
            SELECT coalesce(max(rejetes::float / total), 0),
                   (SELECT source || ' ' || rejetes || '/' || total FROM t
                    ORDER BY rejetes::float / total DESC LIMIT 1)
            FROM t
            """,
            seuil_taux_rejet,
        ),
        Controle(
            "volume_24h",
            f"Au moins {volume_min} articles propres sur les dernières 24 h",
            "SELECT count(*), NULL FROM articles_propres "
            "WHERE nettoye_le > now() - interval '24 hours'",
            volume_min,
            sens="min",
        ),
        Controle(
            "fraicheur_collecte_h",
            f"Une collecte a réussi il y a moins de {fraicheur_h:g} h",
            "SELECT coalesce(extract(epoch FROM now() - max(derniere_reussite)) / 3600, 999), "
            "NULL FROM sources WHERE actif",
            fraicheur_h,
        ),
    ]


def verifier(database_url: str, liste: list[Controle]) -> list[Resultat]:
    resultats = []
    with psycopg.connect(database_url) as conn:
        for c in liste:
            ligne = conn.execute(c.sql).fetchone()  # requêtes fixes, écrites ci-dessus
            valeur = None if ligne is None or ligne[0] is None else float(ligne[0])
            detail = "" if ligne is None or ligne[1] is None else str(ligne[1])[:300]
            if valeur is None:
                ok = False
            elif c.sens == "min":
                ok = valeur >= c.seuil
            else:
                ok = valeur <= c.seuil
            resultats.append(Resultat(c, valeur, detail, ok))
    return resultats


def etats_precedents(database_url: str) -> dict[str, bool]:
    """Le dernier état (ok ou non) connu de chaque contrôle."""
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            "SELECT DISTINCT ON (nom) nom, ok FROM controles ORDER BY nom, verifie_le DESC"
        ).fetchall()
    return {nom: ok for nom, ok in lignes}


def enregistrer(database_url: str, resultats: list[Resultat], quand: datetime) -> None:
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO controles (verifie_le, nom, valeur, seuil, ok, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [
                (quand, r.controle.nom, r.valeur, r.controle.seuil, r.ok, r.detail)
                for r in resultats
            ],
        )


# --- Métriques ------------------------------------------------------------------------------


def _etiquette(valeur: str) -> str:
    return valeur.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def metriques_prometheus(
    resultats: list[Resultat], compteurs: dict[str, dict[str, int]], quand: datetime
) -> str:
    """Le texte au format d'exposition Prometheus (lisible par le « textfile collector » de
    node_exporter, ou servi tel quel sur un endpoint au TD 8)."""
    lignes = [
        "# HELP gazette_qualite_controle_ok 1 si le fait est vrai, 0 sinon",
        "# TYPE gazette_qualite_controle_ok gauge",
    ]
    lignes += [
        f'gazette_qualite_controle_ok{{controle="{r.controle.nom}"}} {int(r.ok)}' for r in resultats
    ]
    lignes += [
        "# HELP gazette_qualite_controle_valeur Valeur mesurée par le contrôle",
        "# TYPE gazette_qualite_controle_valeur gauge",
    ]
    lignes += [
        f'gazette_qualite_controle_valeur{{controle="{r.controle.nom}"}} {r.valeur:g}'
        for r in resultats
        if r.valeur is not None
    ]
    noms = {
        "par_regle": ("gazette_nettoyage_rejets_24h", "regle", "Rejets des dernières 24 h"),
        "gardes_par_source": ("gazette_nettoyage_gardes_24h", "source", "Articles gardés, 24 h"),
        "rejetes_par_source": ("gazette_nettoyage_rejetes_24h", "source", "Articles rejetés, 24 h"),
    }
    for cle, (metrique, label, aide) in noms.items():
        lignes += [f"# HELP {metrique} {aide}", f"# TYPE {metrique} gauge"]
        lignes += [
            f'{metrique}{{{label}="{_etiquette(k)}"}} {v}'
            for k, v in sorted(compteurs.get(cle, {}).items())
        ]
    lignes += [
        "# HELP gazette_qualite_derniere_verification_timestamp_seconds Heure du dernier contrôle",
        "# TYPE gazette_qualite_derniere_verification_timestamp_seconds gauge",
        f"gazette_qualite_derniere_verification_timestamp_seconds {quand.timestamp():.0f}",
    ]
    return "\n".join(lignes) + "\n"


def compteurs_24h(database_url: str) -> dict[str, dict[str, int]]:
    with psycopg.connect(database_url) as conn:
        par_regle = conn.execute(
            "SELECT regle, count(*) FROM rejets WHERE rejete_le > now() - interval '24 hours' "
            "GROUP BY regle"
        ).fetchall()
        gardes = conn.execute(
            "SELECT source, count(*) FROM articles_propres "
            "WHERE nettoye_le > now() - interval '24 hours' GROUP BY source"
        ).fetchall()
        rejetes = conn.execute(
            "SELECT source, count(*) FROM rejets WHERE rejete_le > now() - interval '24 hours' "
            "GROUP BY source"
        ).fetchall()
    return {
        "par_regle": dict(par_regle),
        "gardes_par_source": dict(gardes),
        "rejetes_par_source": dict(rejetes),
    }


def ecrire_atomique(chemin: Path, texte: str) -> None:
    """Écrit d'abord un fichier temporaire puis le renomme : un lecteur (Prometheus) ne voit
    jamais un fichier à moitié écrit."""
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_suffix(chemin.suffix + ".tmp")
    temporaire.write_text(texte, encoding="utf-8")
    os.replace(temporaire, chemin)


# --- Alerte ---------------------------------------------------------------------------------


def message_alerte(nouveaux_ko: list[Resultat], retablis: list[Resultat]) -> str:
    lignes = []
    if nouveaux_ko:
        lignes.append("🚨 **La gazette : contrôle de qualité en échec**")
        for r in nouveaux_ko:
            sens = "≥" if r.controle.sens == "min" else "≤"
            valeur = "aucune" if r.valeur is None else f"{r.valeur:g}"
            ligne = f"• `{r.controle.nom}` : {r.controle.description}. "
            ligne += f"Mesuré {valeur}, attendu {sens} {r.controle.seuil:g}"
            if r.detail:
                ligne += f" ({r.detail[:150]})"
            lignes.append(ligne)
    if retablis:
        lignes.append("✅ **Rétabli** : " + ", ".join(f"`{r.controle.nom}`" for r in retablis))
    return "\n".join(lignes)[:1900]  # Discord refuse les messages de plus de 2000 caractères


def envoyer_discord(webhook: str, texte: str, client: httpx.Client | None = None) -> None:
    """Poste un message sur un salon Discord via son webhook (une simple requête HTTP POST)."""
    proprietaire = client is None
    client = client or httpx.Client(timeout=10)
    try:
        reponse = client.post(webhook, json={"content": texte, "username": "La gazette"})
        reponse.raise_for_status()
    finally:
        if proprietaire:
            client.close()


def a_signaler(
    resultats: list[Resultat], avant: dict[str, bool]
) -> tuple[list[Resultat], list[Resultat]]:
    """Ce qui a changé depuis le passage précédent : contrôles passés au rouge, et rétablis.
    On n'alerte qu'au changement, pas toutes les 30 minutes tant que le problème dure."""
    nouveaux_ko = [r for r in resultats if not r.ok and avant.get(r.controle.nom, True)]
    retablis = [r for r in resultats if r.ok and avant.get(r.controle.nom) is False]
    return nouveaux_ko, retablis


def executer(
    database_url: str,
    liste: list[Controle],
    fichier_metriques: Path,
    webhook: str | None,
    envoyer: Callable[[str, str], None] = envoyer_discord,
) -> list[Resultat]:
    quand = datetime.now(UTC)
    avant = etats_precedents(database_url)
    resultats = verifier(database_url, liste)
    enregistrer(database_url, resultats, quand)
    ecrire_atomique(
        fichier_metriques, metriques_prometheus(resultats, compteurs_24h(database_url), quand)
    )
    for r in resultats:
        log.log(
            logging.INFO if r.ok else logging.ERROR,
            "controle nom=%s ok=%s valeur=%s seuil=%g%s",
            r.controle.nom,
            r.ok,
            "-" if r.valeur is None else f"{r.valeur:g}",
            r.controle.seuil,
            f' detail="{r.detail[:120]}"' if r.detail and not r.ok else "",
        )
    nouveaux_ko, retablis = a_signaler(resultats, avant)
    if nouveaux_ko or retablis:
        texte = message_alerte(nouveaux_ko, retablis)
        if webhook:
            try:
                envoyer(webhook, texte)
                log.info(
                    "alerte envoyée sur Discord (%d en échec, %d rétablis)",
                    len(nouveaux_ko),
                    len(retablis),
                )
            except httpx.HTTPError as e:
                log.error("alerte NON envoyée : %s", e)
        else:
            log.warning("GAZETTE_DISCORD_WEBHOOK non défini : alerte seulement dans les journaux")
    return resultats
