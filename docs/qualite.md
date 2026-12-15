# Qualité des données brutes

À remplir avant le TD 4 : en parcourant `articles_bruts/`, noter au moins dix items qui n'ont rien à faire dans une gazette (publi-reportage, horoscope, programme TV, jeu, titre vide…). Ils serviront à écrire les règles d'exclusion du nettoyage.

Pour parcourir les items :

```bash
docker compose exec postgres psql -U gazette -d gazette -c "SELECT source, rubrique, titre FROM articles_bruts ORDER BY recupere_le DESC LIMIT 100"
```

| # | Source | Titre (ou extrait) | Lien | Pourquoi l'exclure | Règle possible |
|---|---|---|---|---|---|
| 1 | | | | | |
| 2 | | | | | |
| 3 | | | | | |
| 4 | | | | | |
| 5 | | | | | |
| 6 | | | | | |
| 7 | | | | | |
| 8 | | | | | |
| 9 | | | | | |
| 10 | | | | | |
