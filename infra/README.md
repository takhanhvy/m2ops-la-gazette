# infra/

L'infrastructure de La gazette est décrite en code : rien de ce qui tourne n'est cliqué ni installé à la main.

| Quoi | Où | Depuis |
|---|---|---|
| Environnement de dev (PostgreSQL, jobs) | `docker-compose.yml` à la racine | TD 2 |
| Ordonnancement (Airflow) | `docker-compose.yml` | TD 3 |
| Déploiement sur la VM (cloud-init + Compose) | `infra/` | TD 7 |
| Supervision (Prometheus, Grafana, Loki) | `infra/` | TD 8 |
| Azure (réseau, VM, stockage Blob, budget) avec Terraform | `infra/terraform/` | TD 9 |
