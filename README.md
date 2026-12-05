# FlowLine

Pipeline de traitement forensic numérique (DFIR) autonome, modulaire et sécurisé : ingestion de
collectes, d'images disque et d'images mémoire, inventaire, sélection des moteurs, exécution
asynchrone isolée et conservation des sorties natives avec leur provenance. Utilisable seul,
via CLI et API REST. Une intégration à un outil de gestion de cas passera uniquement par l'API.

> **État : Phase 1 (core pipeline).** API authentifiée, persistance, orchestrateur, worker,
> CLI et UI légère : investigations, dépôt de preuves, vérification d'intégrité, jobs
> asynchrones, annulation, relance. **Aucun moteur d'analyse forensic n'est encore
> intégré** (Phases 3 à 6), et l'extraction des archives arrive en Phase 2. Voir
> `docs/index.md` pour l'état détaillé.

## Démarrage rapide

```bash
git clone <repository-url>
cd FlowLine
cp .env.example .env
./install.sh
docker compose up -d --wait
curl http://127.0.0.1:8000/api/v1/ready
./scripts/verify_deployment.sh
# premier token administrateur (affiché une seule fois)
docker compose exec -T api flowline admin token create --name admin --scope admin
```

Interface web : <http://127.0.0.1:8000/ui/>. Documentation : `docs/user-guide/`.

## Développement

```bash
uv sync --all-groups --all-extras
./scripts/ci.sh            # lint, types, tests, configuration, documentation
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
