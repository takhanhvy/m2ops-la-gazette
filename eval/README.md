# Jeu d'évaluation de la CI

`jeu-hier.jsonl` : les articles propres d'une journée (un article JSON par ligne), exportés de la
base. À chaque PR, le job `evaluation` de la CI regroupe ces articles avec la configuration de la
PR et applique les seuils de `config/evaluation.yaml` : une configuration recalée bloque le merge.

Le rafraîchir avant une PR qui change un paramètre (le dépôt est privé : les titres de presse ne
sont pas publiés) :

```bash
docker compose exec airflow-scheduler /opt/gazette/venv/bin/gazette exporter-jeu
# -> eval/jeu-hier.jsonl (hier, en UTC) ; --jour AAAA-MM-JJ pour une autre journée
```
