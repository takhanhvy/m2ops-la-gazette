"""Configuration lue dans les variables d'environnement (jamais de secret dans le code)."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    sources_csv: Path
    # --- Collecte (TD 3) ---
    dossier_bruts: Path = Path("articles_bruts")  # items bruts en JSON
    user_agent: str | None = None  # None = celui de gazette.collecte (LaGazette/<version> ...)
    timeout_s: float = 20.0
    # Fenêtre de fraîcheur : plus large que les 24 h de l'édition, pour ne rien perdre si une
    # collecte saute ; le filtre strict à 24 h se fera au nettoyage (TD 4).
    fenetre_heures: int = 48
    tentatives: int = 3  # essais par source en cas d'erreur transitoire (backoff)
    attente_s: float = 2.0  # première attente du backoff, doublée à chaque essai
    seuil_sommeil: int = 3  # échecs consécutifs avant la mise en sommeil
    sommeil_heures: int = 6
    # --- Nettoyage et qualité (TD 4) ---
    dossier_rapports: Path = Path("rapports")  # rapports/qualite-AAAA-MM-JJ.md
    fichier_metriques: Path = Path("metriques/qualite.prom")  # lu par Prometheus au TD 8
    discord_webhook: str | None = None  # secret : seulement dans .env
    seuil_taux_rejet: float = 0.8  # contrôle : part maximale de rejets d'une source sur 24 h
    volume_min_24h: int = 30  # contrôle : articles propres attendus au minimum sur 24 h
    fraicheur_heures: float = 2  # contrôle : âge maximal de la dernière collecte réussie
    retention_jours: int = 90  # items bruts (table et fichiers) supprimés au-delà
    # --- Thèmes du jour (TD 5) ---
    config_themes: Path = Path("config/clustering.yaml")  # modèle et paramètres du regroupement
    # --- Évaluation et registre (TD 6) ---
    config_evaluation: Path = Path("config/evaluation.yaml")  # seuils, dérive, relecture
    jeu_evaluation: Path = Path("eval/jeu-hier.jsonl")  # articles d'hier, évalués par la CI
    dossier_relectures: Path = Path("relectures")  # échantillons à relire (CSV)
    operateur: str = "inconnu"  # qui lance une commande du registre (tracé dans le journal)


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        database_url=env("DATABASE_URL"),
        sources_csv=Path(env("GAZETTE_SOURCES_CSV", "sources.csv")),
        dossier_bruts=Path(env("GAZETTE_DOSSIER_BRUTS", "articles_bruts")),
        user_agent=env("GAZETTE_USER_AGENT") or None,
        timeout_s=float(env("GAZETTE_TIMEOUT_S", "20")),
        fenetre_heures=int(env("GAZETTE_FENETRE_HEURES", "48")),
        tentatives=int(env("GAZETTE_TENTATIVES", "3")),
        attente_s=float(env("GAZETTE_ATTENTE_S", "2")),
        seuil_sommeil=int(env("GAZETTE_SEUIL_SOMMEIL", "3")),
        sommeil_heures=int(env("GAZETTE_SOMMEIL_HEURES", "6")),
        dossier_rapports=Path(env("GAZETTE_DOSSIER_RAPPORTS", "rapports")),
        fichier_metriques=Path(env("GAZETTE_FICHIER_METRIQUES", "metriques/qualite.prom")),
        discord_webhook=env("GAZETTE_DISCORD_WEBHOOK") or None,
        seuil_taux_rejet=float(env("GAZETTE_SEUIL_TAUX_REJET", "0.8")),
        volume_min_24h=int(env("GAZETTE_VOLUME_MIN_24H", "30")),
        fraicheur_heures=float(env("GAZETTE_FRAICHEUR_HEURES", "2")),
        retention_jours=int(env("GAZETTE_RETENTION_JOURS", "90")),
        config_themes=Path(env("GAZETTE_CONFIG_THEMES", "config/clustering.yaml")),
        config_evaluation=Path(env("GAZETTE_CONFIG_EVALUATION", "config/evaluation.yaml")),
        jeu_evaluation=Path(env("GAZETTE_JEU_EVALUATION", "eval/jeu-hier.jsonl")),
        dossier_relectures=Path(env("GAZETTE_DOSSIER_RELECTURES", "relectures")),
        operateur=env("GAZETTE_OPERATEUR") or env("USERNAME") or env("USER") or "inconnu",
    )
