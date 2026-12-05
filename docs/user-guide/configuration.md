# Configuration

## Séparation des configurations

| Type | Emplacement | Versionné |
|---|---|---|
| Configuration non sensible | `config/*.yaml` | Oui |
| Paramètres de déploiement | `.env` (modèle : `.env.example`) | Non |
| Secrets | `secrets/` (générés par `install.sh`) | **Jamais** |
| Données runtime | `data/` | **Jamais** |

## Fichiers

| Fichier | Contenu |
|---|---|
| `pipeline.yaml` | Concurrence, relances, priorité par défaut, logs |
| `security.yaml` | Limites d'archives, limites de processus, API, durée de vie des secrets |
| `storage.yaml` | Backend (local), disposition, rétention et nettoyage |
| `engines.yaml` | Moteurs déclarés, avec leur **niveau d'intégration réel** |
| `artifact_mapping.yaml` | Règles inventaire → familles d'artefacts |
| `profiles.yaml` | Profils d'analyse déclaratifs |

Chaque paramètre a un type, une valeur par défaut, une plage et, le cas échéant, un impact
sécurité : voir la [référence de configuration](configuration-reference.md).

## Validation

```bash
uv run flowline config validate                  # depuis le dépôt
docker compose run --rm --no-deps api flowline config validate   # dans l'image
```

La validation refuse les clés inconnues, les valeurs hors plage, les références croisées
invalides (profil vers moteur, moteur vers famille), les identifiants dupliqués, l'activation
d'un moteur `planned`, un accès réseau pour un moteur, une origine CORS `*` et les tags YAML
non sûrs. Le conteneur `api` lit `config/` en lecture seule : redémarrez-le après une
modification.

## Niveaux d'intégration des moteurs

| Valeur | Signification | Activable |
|---|---|---|
| `planned` | Déclaré pour la planification, aucun adaptateur | Non |
| `experimental` | Adaptateur présent, non validé sur données de référence | Oui |
| `integrated` | Adaptateur et tests réels présents | Oui |

Aujourd'hui, seul `integrity_check` (vérification d'intégrité par `sha256sum`, pas un
moteur d'analyse) est `integrated`. Tous les moteurs forensic sont `planned`.

## Paramètres ajoutés en Phase 1

| Fichier | Clé | Rôle |
|---|---|---|
| `pipeline.yaml` | `pre_tasks` | Tâches exécutées sur chaque preuve avant les moteurs du profil (défaut `[integrity_check]`) |
| `pipeline.yaml` | `retry.automatic` | Relance automatique des échecs non déterministes (défaut `false` : relance explicite) |
| `pipeline.yaml` | `poll_interval_seconds`, `worker_heartbeat_seconds`, `worker_lost_after_seconds` | Cadence de l'orchestrateur, heartbeat des workers, délai au-delà duquel un worker silencieux est considéré perdu |
| `security.yaml` | `api.rate_limit_per_minute`, `api.max_page_size` | Limitation de débit par token, taille maximale d'une page |
| `storage.yaml` | `layout_version: 2` | Disposition du stockage (ADR-0015) |

Valeurs par défaut, limites et implications de sécurité : voir la
[référence complète](configuration-reference.md).
