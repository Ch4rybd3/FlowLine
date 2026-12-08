# Versions et reproductibilité

## Dépendances Python

Verrouillées dans `uv.lock` (construction avec `uv sync --frozen`). Python 3.12.

## Images de base épinglées

| Image | Tag | Version observée | Digest |
|---|---|---|---|
| PostgreSQL | `postgres:17-bookworm` | 17.12 | `sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7` |
| Valkey | `valkey/valkey:8-alpine` | 8.1.12 | `sha256:c3b7a10e8080c9de0c61791a78c791b293fa440e791d7b67bcd2be968f3446a7` |
| Python (control plane) | `python:3.12-slim-bookworm` | 3.12.16 | `sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` |
| uv (construction) | `ghcr.io/astral-sh/uv:0.13.7` | 0.13.7 | `sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490` |
| Plaso (worker-plaso) | `log2timeline/plaso:20261027` | Plaso 20261027, Ubuntu 26.04.1, Python 3.14.4 | `sha256:3de91dfa0dd6885bf76f8a0c14ba4ce48e174e2acab97157aa0bbabe5a2d108e` |

Dans `worker-plaso`, le runtime FlowLine utilise un CPython 3.12.16 installé par uv 0.13.7
(`uv python install 3.12.16`), distinct du Python de Plaso.

Relevé le 2026-12-05. La mise à jour d'un digest est un changement explicite et revu.

## Licences des composants de base

| Composant | Licence |
|---|---|
| PostgreSQL | PostgreSQL License |
| Valkey | BSD-3-Clause |
| FastAPI, Pydantic, Typer, Uvicorn, PyYAML | MIT / BSD |
| Plaso | Apache-2.0 |

## Moteurs

Plaso 20261027 est intégré (fiche : [Plaso](../engines/plaso.md)). La politique de
versions, d'images et de symboles est définie par l'ADR-0013. Chaque tentative enregistre la
version détectée du moteur et l'image (`engine_version`), et chaque tâche ses paramètres
effectifs.

## Points de vigilance

- **MkDocs Material** annonce sa fin de vie au 5 mai 2027 (correctifs de sécurité jusqu'à
  cette date). Son successeur, Zensical, se veut compatible avec `mkdocs.yml`. Une migration
  devra être évaluée avant cette date.
