"""Rapport de qualité du jour : rapports/qualite-AAAA-MM-JJ.md (+ .json pour les machines).

Réécrit après chaque passage : il couvre tout ce qui a été nettoyé ce jour-là (jour UTC).
Il répond à : combien d'items entrés, gardés, rejetés ; combien de rejets par règle et par
source ; quels sont les cinq rejets les plus fréquents, avec un exemple. C'est ce qui permet
de repérer une règle trop gourmande (une règle qui rejette d'un coup 40 % d'une source).
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from gazette.controles import ecrire_atomique


@dataclass
class Rapport:
    jour: date
    genere_le: datetime
    par_source: list[dict[str, Any]] = field(default_factory=list)  # source, entres, gardes…
    par_regle: list[dict[str, Any]] = field(default_factory=list)  # regle, rejetes, part…
    top5: list[dict[str, Any]] = field(default_factory=list)  # regle, source, rejetes, exemple
    controles: list[dict[str, Any]] = field(default_factory=list)
    descriptions: dict[str, str] = field(default_factory=dict)

    @property
    def entres(self) -> int:
        return sum(int(s["entres"]) for s in self.par_source)

    @property
    def gardes(self) -> int:
        return sum(int(s["gardes"]) for s in self.par_source)

    @property
    def rejetes(self) -> int:
        return sum(int(s["rejetes"]) for s in self.par_source)

    def en_json(self) -> dict[str, Any]:
        return {
            "jour": self.jour.isoformat(),
            "genere_le": self.genere_le.isoformat(timespec="seconds"),
            "entres": self.entres,
            "gardes": self.gardes,
            "rejetes": self.rejetes,
            "par_source": self.par_source,
            "par_regle": self.par_regle,
            "top5": self.top5,
            "controles": self.controles,
        }


def _pct(n: int, total: int) -> str:
    return f"{n / total:.0%}" if total else "-"


def en_markdown(r: Rapport) -> str:
    lignes = [
        f"# Rapport de qualité du {r.jour:%d/%m/%Y}",
        "",
        f"Généré le {r.genere_le:%d/%m/%Y à %H:%M} UTC, sur tout ce qui a été nettoyé ce jour-là "
        "(jour UTC). Règles : `src/gazette/regles.toml`, expliquées dans `docs/qualite.md`.",
        "",
        "## En bref",
        "",
        "| Entrés | Gardés | Rejetés | Taux de rejet |",
        "|---:|---:|---:|---:|",
        f"| {r.entres} | {r.gardes} | {r.rejetes} | {_pct(r.rejetes, r.entres)} |",
        "",
        "## Rejets par règle",
        "",
        "| Règle | Ce qu'elle écarte | Rejetés | Part des entrés |",
        "|---|---|---:|---:|",
    ]
    for x in r.par_regle:
        desc = r.descriptions.get(x["regle"], "")
        lignes.append(
            f"| `{x['regle']}` | {desc} | {x['rejetes']} | {_pct(x['rejetes'], r.entres)} |"
        )
    if not r.par_regle:
        lignes.append("| aucune | | 0 | |")
    lignes += [
        "",
        "## Par source",
        "",
        "| Source | Entrés | Gardés | Rejetés | Taux de rejet | Règle la plus active |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for s in r.par_source:
        taux = _pct(s["rejetes"], s["entres"])
        principale = s["regle_principale"] or "-"
        lignes.append(
            f"| {s['source']} | {s['entres']} | {s['gardes']} | {s['rejetes']} | {taux} "
            f"| {principale} |"
        )
    lignes += [
        "",
        "## Les cinq rejets les plus fréquents",
        "",
        "Couple (règle, source) qui a écarté le plus d'items, avec un exemple pour juger si la "
        "règle a eu raison.",
        "",
        "| # | Règle | Source | Rejetés | Exemple | Déclencheur |",
        "|---:|---|---|---:|---|---|",
    ]
    for i, t in enumerate(r.top5, 1):
        exemple = str(t["exemple"]).replace("|", "/")
        detail = str(t["detail"] or "").replace("|", "/")
        lignes.append(
            f"| {i} | `{t['regle']}` | {t['source']} | {t['rejetes']} | {exemple} | {detail} |"
        )
    if r.controles:
        lignes += [
            "",
            "## Contrôles de qualité (dernier passage)",
            "",
            "| Contrôle | Résultat | Valeur | Seuil |",
            "|---|---|---:|---:|",
        ]
        for c in r.controles:
            etat = "ok" if c["ok"] else "**ÉCHEC**"
            valeur = "-" if c["valeur"] is None else f"{c['valeur']:g}"
            lignes.append(f"| `{c['nom']}` | {etat} | {valeur} | {c['seuil']:g} |")
    return "\n".join(lignes) + "\n"


def construire(database_url: str, jour: date, descriptions: dict[str, str]) -> Rapport:
    debut = datetime(jour.year, jour.month, jour.day, tzinfo=UTC)
    fin = debut + timedelta(days=1)
    rapport = Rapport(jour=jour, genere_le=datetime.now(UTC), descriptions=descriptions)
    with psycopg.connect(database_url) as conn:
        lignes = conn.execute(
            """
            WITH g AS (SELECT source, count(*) AS n FROM articles_propres
                       WHERE nettoye_le >= %(d)s AND nettoye_le < %(f)s GROUP BY source),
                 r AS (SELECT source, count(*) AS n FROM rejets
                       WHERE rejete_le >= %(d)s AND rejete_le < %(f)s GROUP BY source),
                 p AS (SELECT DISTINCT ON (source) source, regle FROM (
                          SELECT source, regle, count(*) AS n FROM rejets
                          WHERE rejete_le >= %(d)s AND rejete_le < %(f)s
                          GROUP BY source, regle) x
                       ORDER BY source, n DESC, regle)
            SELECT s.nom, coalesce(g.n, 0), coalesce(r.n, 0), p.regle
            FROM sources s LEFT JOIN g ON g.source = s.nom LEFT JOIN r ON r.source = s.nom
                 LEFT JOIN p ON p.source = s.nom
            WHERE s.actif OR g.n IS NOT NULL OR r.n IS NOT NULL
            ORDER BY s.nom
            """,
            {"d": debut, "f": fin},
        ).fetchall()
        rapport.par_source = [
            {
                "source": nom,
                "entres": gardes + rejetes,
                "gardes": gardes,
                "rejetes": rejetes,
                "regle_principale": principale,
            }
            for nom, gardes, rejetes, principale in lignes
        ]
        rapport.par_regle = [
            {"regle": regle, "rejetes": n}
            for regle, n in conn.execute(
                "SELECT regle, count(*) FROM rejets WHERE rejete_le >= %s AND rejete_le < %s "
                "GROUP BY regle ORDER BY count(*) DESC, regle",
                (debut, fin),
            ).fetchall()
        ]
        rapport.top5 = [
            {"regle": regle, "source": source, "rejetes": n, "exemple": titre, "detail": detail}
            for regle, source, n, titre, detail in conn.execute(
                """
                SELECT r.regle, r.source, count(*) AS n,
                       (array_agg(b.titre ORDER BY r.id))[1] AS exemple,
                       (array_agg(r.detail ORDER BY r.id))[1] AS detail
                FROM rejets r JOIN articles_bruts b ON b.id = r.id
                WHERE r.rejete_le >= %s AND r.rejete_le < %s
                GROUP BY r.regle, r.source ORDER BY n DESC, r.regle, r.source LIMIT 5
                """,
                (debut, fin),
            ).fetchall()
        ]
        rapport.controles = [
            {"nom": nom, "ok": ok, "valeur": valeur, "seuil": seuil}
            for nom, ok, valeur, seuil in conn.execute(
                "SELECT DISTINCT ON (nom) nom, ok, valeur, seuil FROM controles "
                "ORDER BY nom, verifie_le DESC"
            ).fetchall()
        ]
    return rapport


def ecrire(rapport: Rapport, dossier: Path) -> Path:
    """Écrit qualite-AAAA-MM-JJ.md et .json ; renvoie le chemin du markdown."""
    base = dossier / f"qualite-{rapport.jour.isoformat()}"
    ecrire_atomique(base.with_suffix(".md"), en_markdown(rapport))
    texte_json = json.dumps(rapport.en_json(), ensure_ascii=False, indent=2, default=str)
    ecrire_atomique(base.with_suffix(".json"), texte_json + "\n")
    return base.with_suffix(".md")
