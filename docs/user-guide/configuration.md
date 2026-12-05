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

En Phase 0, tous les moteurs sont `planned`.
