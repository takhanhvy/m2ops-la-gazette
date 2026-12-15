# Contribuer à La gazette

Conventions de l'équipe (Vy et Alice). Elles s'appliquent à tout le monde, y compris pour un petit changement.

## Branches

- `main` est **toujours déployable** : on n'y pousse jamais directement, tout passe par une pull request (PR).
- Une branche par sujet, créée depuis `main` à jour, nommée `type/sujet-court` :
  - `feat/collecte-etag`, `fix/date-utc-sud-ouest`, `docs/runbook`, `ci/scan-image`, `infra/terraform-vm`, `chore/maj-dependances`.
- Une branche vit peu de temps (quelques jours au plus) ; on la supprime après le merge.

## Commits

Format [Conventional Commits](https://www.conventionalcommits.org/fr/), en français, à l'impératif :

```
<type>(<zone>): <ce que fait le commit>

feat(collecte): lire les flux Atom
fix(sources): protéger la virgule dans les notes du Monde
test(collecte): ajouter une fixture Sud Ouest
docs(readme): décrire bin/test
ci: publier l'image avec le tag horodaté
```

Types : `feat`, `fix`, `test`, `docs`, `ci`, `infra`, `refactor`, `chore`. Un commit = un changement cohérent. Jamais de secret, de `.env` ni de données collectées (`data/`) dans un commit.

## Avant d'ouvrir une pull request

1. `bin/test` passe en local (lint, types, tests).
2. Tout nouveau code a son test ; un bug corrigé a un test qui l'aurait détecté.
3. Si le comportement change : README ou `docs/` mis à jour.

## Revue et merge

- Chaque PR est relue par **l'autre membre de l'équipe**, même rapidement (lire le diff, poser les questions, approuver).
- Merge seulement si la **CI est verte** et la PR **approuvée** ; la protection de la branche `main` sur GitHub l'impose.
- **Qui merge :** l'auteur·e de la PR, une fois l'approbation obtenue. Merge en *squash* : un commit propre par PR sur `main`.
- Une PR qui casse `main` est annulée (`git revert`) avant d'être corrigée.

## Dépendances

Version exacte dans `requirements.txt` (application) ou `requirements-dev.txt` (outils), version libre dans `pyproject.toml`. Une mise à jour de dépendance = une PR à part.
