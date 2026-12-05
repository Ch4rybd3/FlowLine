# Guide développeur

## Prérequis

- [uv](https://docs.astral.sh/uv/) (installe Python 3.12 et les dépendances verrouillées).
- Docker Engine et le plugin Docker Compose ≥ 2.24 (déploiement et tests de déploiement).

## Mise en place

```bash
uv sync --all-groups --all-extras   # environnement .venv depuis uv.lock
uv run pytest                       # tests (sans services externes)
./scripts/integration.sh            # tests d'intégration : PostgreSQL et Valkey jetables
./scripts/ci.sh                     # toutes les vérifications de la CI
uv run mkdocs serve -a 127.0.0.1:8001   # documentation en local
```

## Structure du dépôt

| Chemin | Contenu |
|---|---|
| `backend/flowline/` | Package Python `flowline` (ADR-0002) : `core`, `engines`, `security`, `storage`, `database`, `transport`, `orchestration`, `worker`, `auth`, `api`, `cli` |
| `frontend/` | UI légère (HTML, CSS et JavaScript sans dépendance ni étape de build) |
| `config/` | Configuration non sensible versionnée |
| `containers/` | Dockerfiles : `control/` (API, orchestrateur, migrations, CLI) et un dossier par worker (`worker-core/`) |
| `docs/` | Documentation MkDocs (les trois ensembles et les ADR) |
| `tests/` | `unit/`, `security/`, `functional/` (plateforme complète en processus), `integration/`, `fixtures/` (synthétiques) |
| `scripts/` | CI, génération de documentation, vérification du déploiement |
| `requirements/` | Cahier des charges **privé**, exclu de Git |
| `data/`, `secrets/`, `.env` | Données runtime et secrets locaux, exclus de Git |

## Conventions de code

- Code, identifiants, commentaires et messages de commit en **anglais**. Documentation en
  français, une langue par document (la référence de configuration générée est en anglais).
- Typage strict (`mypy --strict`), lint et format via `ruff` (règles de sécurité `S` actives).
- Exceptions typées (`flowline.core.errors`) portant une `ErrorCategory`. Pas d'erreur masquée.
- Aucun appel de processus en dehors de `ProcessRunner`.
- Toute valeur issue d'une preuve est une donnée : elle ne sert jamais à construire un chemin
  ou une commande sans validation.
- Dépendances épinglées dans `uv.lock`. Une nouvelle dépendance lourde doit être justifiée.
- Une modification de la configuration impose de régénérer sa référence :
  `uv run python scripts/gen_config_reference.py` (un test vérifie qu'elle est à jour).
- Une modification de l'API impose de régénérer son schéma :
  `uv run python scripts/gen_openapi.py` (un test vérifie qu'il est à jour).
- Une modification des tables impose une migration Alembic dans
  `backend/flowline/database/migrations/versions/`. Un test compare le schéma migré aux
  modèles, sur SQLite et sur PostgreSQL.
- Dépendances : le paquet de base (workers) reste léger. FastAPI, SQLAlchemy, Alembic et
  psycopg sont dans l'extra `control`, installé seulement dans l'image de contrôle. Les
  imports du plan de contrôle dans la CLI sont différés.
- Une décision structurante impose un ADR dans `docs/decisions/`.

## Ajouter un moteur

1. Adaptateur dérivé de `flowline.engines.contract.EngineAdapter`, dans `flowline.engines`.
2. Enregistrement dans `flowline.worker.registry.WORKER_ADAPTERS` pour son worker.
3. Déclaration dans `config/engines.yaml` avec un `integration_status` honnête.
4. Image `containers/<worker>/Dockerfile`, service Compose sur le réseau `processing`,
   utilisateur ACL Valkey dans `install.sh` et contrôles dans `verify_deployment.sh`.
5. Fiche `docs/engines/<engine_id>.md` et tests de contrat avec le vrai moteur.

Aucun parseur maison (ADR-0014).

## Ne jamais commiter

Le dossier `requirements/`, des secrets, des preuves, des résultats d'analyse. Avant le
premier commit :

```bash
git status --short --ignored
git check-ignore -v requirements/CAHIER_DES_CHARGES.md
```

La CI échoue si un fichier sous `requirements/`, `data/` ou `secrets/` est suivi par Git.
