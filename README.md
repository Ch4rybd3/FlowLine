# FlowLine

Pipeline de traitement forensic numérique (DFIR) autonome, modulaire et sécurisé : ingestion de
collectes, d'images disque et d'images mémoire, inventaire, sélection des moteurs, exécution
asynchrone isolée et conservation des sorties natives avec leur provenance. Utilisable seul,
via CLI et API REST. Une intégration à un outil de gestion de cas passera uniquement par l'API.

> **État : Phase 3 (Plaso).** API authentifiée, persistance, orchestrateur, workers, CLI et
> UI légère : investigations, dépôt de preuves, vérification d'intégrité, détection de
> format, extraction sûre des archives (dont chiffrées), inventaire et familles d'artefacts,
> jobs asynchrones, annulation, relance, et **timeline Plaso** (stockage `.plaso`, exports
> JSONL et CSV). Les outils spécialisés, Volatility et les images disque arrivent en
> Phases 4 à 6. Voir `docs/index.md` pour l'état détaillé.

## Démarrage rapide

Prérequis : Linux, Docker Engine avec Compose ≥ 2.24, un utilisateur non-root membre du
groupe `docker`, `python3` pour les scripts de vérification, environ 8 Go de RAM pour
Plaso (réglable : `FLOWLINE_PLASO_MEMORY`).

```bash
git clone <repository-url>
cd FlowLine
./install.sh --start                 # prépare, construit, démarre, crée secrets/admin_token
./scripts/verify_deployment.sh       # propriétés de sécurité de la stack
```

Interface web : <http://127.0.0.1:8000/ui/> (collez le token de `secrets/admin_token`).
CLI sur l'hôte (avec [uv](https://docs.astral.sh/uv/)) :

```bash
uv tool install --from . flowline
export FLOWLINE_API_TOKEN_FILE="$PWD/secrets/admin_token"
flowline case create CASE-001 --title "Premier cas"
flowline evidence upload <case_id> ./collecte.tar.gz
flowline job create <case_id> --evidence <evidence_id> --profile timeline
flowline job watch <job_id> && flowline artifact list <job_id>   # timeline.plaso, .jsonl, .csv
```

Documentation : `docs/user-guide/` (installation, utilisation, archives et inventaire).

## Développement

```bash
uv sync --all-groups --all-extras
./scripts/ci.sh            # lint, types, tests, configuration, documentation, intégration
# test facultatif sur une vraie collecte, gardée HORS du dépôt :
FLOWLINE_TEST_ARCHIVES_DIR=/chemin/collecte.tar uv run pytest tests/functional/test_real_archives.py -s \
  --basetemp=/un/disque/avec/de/la/place
uv run mkdocs serve -a 127.0.0.1:8001   # documentation locale
```

Avant toute contribution, lire `AGENTS.md` et `CONTRIBUTING.md`.

## Documentation

Publiée avec MkDocs depuis `docs/` :

- **Architecture & développement** : vue d'ensemble, modèle de données, contrat des moteurs,
  modèle de menace, déploiement, ADR (`docs/decisions/`).
- **Documentation utilisateur** : installation, configuration, CLI.
- **Référence des outils** : une fiche par moteur intégré.

## Fichiers privés et données

- `requirements/` contient le cahier des charges **privé**. Il est exclu de Git et ne doit
  jamais être poussé (`git add -f` interdit). Vérification avant le premier commit :

  ```bash
  git status --short --ignored
  git check-ignore -v requirements/CAHIER_DES_CHARGES.md
  ```

- `data/`, `secrets/` et `.env` sont locaux et ignorés. La CI échoue si l'un d'eux est suivi.

## Licence

FlowLine est distribué sous **PolyForm Shield 1.0.0** (voir `LICENSE`). C'est une licence
*source-available* et non open source au sens de l'OSI : le code est public, et chacun peut le
copier, le modifier, le redistribuer et l'utiliser, y compris dans un cadre professionnel
(investigations facturées comprises). Il est en revanche **interdit d'en tirer un produit
concurrent** (vendre ou fournir une version de FlowLine ou un produit qui lui fait concurrence).

Les moteurs forensic tiers conservent leur propre licence. Ils sont exécutés comme
programmes séparés et leur licence est indiquée dans leur fiche de la Référence des outils.
