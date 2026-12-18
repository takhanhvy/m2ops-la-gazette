# Stratégie CI/CD

1. **Une seule forge** : GitHub. CI dans GitHub Actions (`.github/workflows/ci.yml`), images dans GHCR, authentifiées par le `GITHUB_TOKEN` fourni par Actions (aucun secret créé).
2. **Branches** : `main` toujours déployable ; une branche par sujet, une pull request relue, merge en squash (voir [CONTRIBUTING.md](../CONTRIBUTING.md)).
3. **Déclencheurs** : chaque pull request et chaque push sur `main`.
4. **Étapes, dans l'ordre** : lint (`ruff check`, `ruff format --check`, `mypy`), tests (`pytest`, unitaires et intégration sur un vrai PostgreSQL) et **évaluation du modèle** (TD 6 : `gazette evaluer` sur `eval/jeu-hier.jsonl` avec les seuils de `config/evaluation.yaml`, et vérification que `version` est augmentée quand un paramètre change) → build de l'image → test de fumée de l'image (`gazette check-sources`) → push dans GHCR. Une étape rouge arrête la suite.
5. **Ce que la CI garantit** : le code passe le lint et les types, les tests passent, l'image existe et porte un tag qui dit d'où elle vient. Rien de plus, mais toujours.
6. **Tags d'image** : `AAAAMMJJHHMMSS-sha` (heure UTC du build + sha court du commit, par ex. `20261214154702-3f9c2a1`), immuable, et `latest` sur `main`. Les pull requests construisent l'image sans la publier.
7. **Protection de `main`** : merge impossible sans CI verte ni approbation (règle de protection de branche sur GitHub, vérification requise : jobs `lint`, `test`, `evaluation`, `build`). Une configuration du modèle recalée ne peut donc pas être mergée ; une fois mergée, elle est promue par le pipeline (voir [mlops.md](mlops.md#promotion-par-la-ci)).
8. **Reproductibilité** : dépendances figées (`requirements*.txt`), image multi-étapes `python:3.12-slim`, utilisateur non root ; `bin/test` rejoue les contrôles de la CI en local dans Docker.
9. **Hors périmètre au TD 2** : pas de déploiement automatique, pas de matrice de versions, pas de cache exotique (seul le cache pip et le cache Docker de GitHub Actions).
10. **Suite** : déploiement d'un tag précis sur la VM Azure au TD 7 (rollback = redéployer le tag précédent), Terraform via OIDC au TD 9.
