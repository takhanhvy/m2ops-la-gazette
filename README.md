# La gazette

Pipeline MLOps/DataOps qui lit chaque matin les flux RSS de la presse régionale et nationale, regroupe les articles par thèmes et publie l'édition du jour à 7 h sans intervention humaine.

Projet M2Ops · M2 Data Engineering & IA (Efrei) · groupe M2-DE3.

Équipe : Khanh Vy TA et  Alice Colombe Madoungou Moundoubi.

## Ce que couvre le projet

**Objectif fonctionnel :**  
Chaque matin à 7 h, publier automatiquement une édition qui résume les thèmes abordés par la presse française (PQR et PQN) : les sujets du jour, les sources qui en parlent et le lien vers chaque article. Seuls les titres, extraits, liens et dates sont utilisés, dans le respect des conditions des éditeurs.

**Objectifs techniques**
- **DataOps** : collecte planifiée et polie des flux, stockage brut sans doublon avec sa provenance, nettoyage par règles documentées et testées, rapport de qualité à chaque passage.
- **MLOps** : regroupement thématique reproductible, chaque run tracé (données, paramètres, métriques, artefacts), évaluation automatique avec seuils, registre de versions et retour arrière testé.
- **CI/CD et conteneurs** : chaque push déclenche lint, tests et build, puis publie une image Docker ; le déploiement se fait à partir de ces images.
- **Orchestration et livraison** : la chaîne du matin tourne seule, avec des contrôles en sortie et une archive des éditions.
- **Observabilité et exploitation** : tableau de bord, alertes, journaux, runbook d'incident, sauvegardes restaurées et journal de bord.
- **Infrastructure en code** : toute l'infrastructure est décrite et versionnée, les secrets restent hors du dépôt, et une reconstruction de zéro est démontrée.

## Documentation

- [Note de cadrage](docs/cadrage.md)
- [Architecture](docs/architecture.md)
- [Veille technologique](docs/veille.md)
- [Sources de presse](sources.csv)

## Lancer le projet

À venir au TD 2 : deux commandes suffiront.
