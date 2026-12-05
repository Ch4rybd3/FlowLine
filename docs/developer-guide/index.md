# Guide développeur

## Prérequis

- [uv](https://docs.astral.sh/uv/) (installe Python 3.12 et les dépendances verrouillées).
- Docker Engine et le plugin Docker Compose ≥ 2.24 (déploiement et tests de déploiement).

## Mise en place

```bash
uv sync --all-groups          # environnement .venv depuis uv.lock
uv run pytest                 # tests
./scripts/ci.sh               # toutes les vérifications de la CI
uv run mkdocs serve -a 127.0.0.1:8001   # documentation en local
```

## Structure du dépôt

| Chemin | Contenu |
|---|---|
| `backend/flowline/` | Package Python `flowline` (ADR-0002) : `core`, `engines`, `security`, `storage`, `api`, `cli` |
| `config/` | Configuration non sensible versionnée |
| `containers/` | Dockerfiles : `control/` aujourd'hui, un dossier par worker ensuite |
| `docs/` | Documentation MkDocs (les trois ensembles et les ADR) |
| `tests/` | `unit/`, `security/`, `integration/`, `fixtures/` (synthétiques) |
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
- Une décision structurante impose un ADR dans `docs/decisions/`.

## Ne jamais commiter

Le dossier `requirements/`, des secrets, des preuves, des résultats d'analyse. Avant le
premier commit :

```bash
git status --short --ignored
git check-ignore -v requirements/CAHIER_DES_CHARGES.md
```

La CI échoue si un fichier sous `requirements/`, `data/` ou `secrets/` est suivi par Git.
