# Installation

## Prérequis

- Linux x86_64, avec Docker Engine et le plugin Docker Compose ≥ 2.24.
- Un utilisateur non-root autorisé à utiliser Docker.
- `bash`, `sha256sum` (coreutils).
- `python3` (n'importe quelle version 3) pour les scripts de vérification `verify_deployment.sh`
  et `e2e.sh`. La plateforme elle-même tourne entièrement dans les conteneurs.
- Facultatif, pour la CLI sur l'hôte : [uv](https://docs.astral.sh/uv/) (il installe
  Python 3.12 si besoin).
- Disque : prévoir environ **3 fois la taille des preuves** pendant un traitement (preuve
  conservée, staging du worker d'ingestion, fichiers extraits), sur le disque de
  `FLOWLINE_DATA_DIR`, **plus les résultats de Plaso**, qui restent (stockage `.plaso` et
  exports JSONL et CSV). Exemple mesuré : une collecte UAC de 5,2 Go donne 5,6 Go extraits.
- Mémoire : le worker Plaso est limité à `FLOWLINE_PLASO_MEMORY` (8 GiB par défaut, dans
  `.env`). Sur une machine plus petite, baissez cette valeur et, dans
  `config/engines.yaml`, le nombre de workers Plaso et leurs limites (voir la
  [fiche Plaso](../engines/plaso.md)).
- Réseau à l'installation : les images de base (dont l'image officielle Plaso, environ
  650 Mo) et les dépendances sont téléchargées, toujours par digest ou depuis `uv.lock`.

## Procédure

```bash
git clone <repository-url>
cd FlowLine
./install.sh --start
```

C'est tout : la stack démarre et un premier token administrateur est écrit dans
`secrets/admin_token` (`0600`, jamais commité). Sans `--start`, `install.sh` prépare
seulement l'installation ; on démarre ensuite avec `docker compose up -d --wait`.

Pour changer le répertoire des données, l'adresse ou le port de l'API, créez `.env` depuis
`.env.example` et modifiez-le **avant** le premier `install.sh` (sinon il est créé avec les
valeurs par défaut : données dans `./data`, API sur `127.0.0.1:8000`).

`install.sh` :

1. vérifie Docker, Compose, l'accès au daemon et refuse d'être lancé en root ;
2. crée `.env` depuis `.env.example` s'il n'existe pas, et renseigne `FLOWLINE_UID` /
   `FLOWLINE_GID` s'ils sont vides ;
3. crée `data/` (`0700`) avec `data/postgres/` et
   `data/pipeline/{store/evidence,store/extracted,incoming,staging/worker_core,staging/worker_ingest,staging/worker_plaso}`,
   ainsi que `secrets/` (`0700`) ;
4. génère des secrets aléatoires (`0600`), sans jamais écraser ceux qui existent déjà :
   mot de passe PostgreSQL et un mot de passe Valkey par composant (`api`,
   `orchestrator`, `worker_core`, `worker_ingest`, `worker_plaso`). Il écrit ensuite l'ACL Valkey, qui ne
   contient que leurs empreintes ;
5. valide la configuration Compose, construit les images `flowline-control`,
   `flowline-worker-core`, `flowline-worker-ingest` et `flowline-worker-plaso`, puis valide
   la configuration FlowLine ;
6. avec `--start` : démarre la stack, attend qu'elle soit saine et crée
   `secrets/admin_token` s'il n'existe pas.

Les images partent d'images de base épinglées par digest et des dépendances Python
verrouillées par `uv.lock` : deux machines construisent les mêmes versions. Seul le paquet
Debian `libmagic1` suit les mises à jour de sécurité de Debian 12 ; sa version est
enregistrée à chaque extraction.

Au démarrage, le service `migrate` applique les migrations de la base puis s'arrête. L'API
et l'orchestrateur ne démarrent qu'après sa réussite, et refusent de fonctionner sur un
schéma qui n'est pas à jour.

Il n'existe **aucun mot de passe par défaut**.

## Premier token administrateur

L'API exige un token. `./install.sh --start` en crée un dans `secrets/admin_token`. Pour le
créer à la main, dans le conteneur `api` (il n'est affiché qu'une fois, sur la sortie
standard) :

```bash
mkdir -p ~/.config/flowline && chmod 700 ~/.config/flowline
docker compose exec -T api flowline admin token create --name admin --scope admin \
  > ~/.config/flowline/token
chmod 600 ~/.config/flowline/token
```

Créez ensuite, avec ce token, des tokens moins privilégiés pour l'usage courant (`write`
pour les analystes, `read` pour la consultation). Voir [CLI](cli.md).

## CLI sur l'hôte

La CLI n'a besoin que des dépendances de base (pas de base de données ni de serveur web) :

```bash
uv tool install --from . flowline          # depuis le dépôt cloné ; installe `flowline`
export FLOWLINE_API_TOKEN_FILE="$PWD/secrets/admin_token"
flowline status
```

Sans `uv tool install`, `uvx --from . flowline …` fonctionne aussi, sans rien installer.

## Vérification

```bash
curl http://127.0.0.1:8000/api/v1/ready      # base, schéma, queue, stockage
./scripts/verify_deployment.sh                # propriétés de sécurité de la stack
./scripts/e2e.sh                              # scénario complet (données synthétiques)
```

`scripts/e2e.sh` crée un token admin nommé `e2e-<horodatage>` et une investigation de test.
Il arrête puis redémarre `worker-core`, puis **redémarre tous les services**. Ne le lancez
pas sur une instance en production.

## Mise à jour

Après un `git pull`, relancez `./install.sh --start` : il crée les nouveaux répertoires et
secrets sans toucher aux existants, régénère l'ACL Valkey, reconstruit les images et
redémarre la stack. Les migrations de la base sont appliquées au démarrage.

## Arrêt et démarrage

```bash
docker compose stop        # arrêt
docker compose up -d       # redémarrage
docker compose down        # suppression des conteneurs (data/ est conservé)
```

`docker compose down -v` ne supprime pas `data/` (montage de répertoire). Supprimer `data/`
efface la base de données **et les preuves**.

## Messages d'erreur fréquents

| Message | Cause | Action |
|---|---|---|
| `.env.example not found` | Copie incomplète du dépôt | Recloner le dépôt |
| `cannot reach the Docker daemon` | Daemon arrêté ou droits insuffisants | Démarrer Docker, ajouter l'utilisateur au groupe adéquat |
| `do not run install.sh as root` | Lancement via `sudo` | Relancer en utilisateur normal |
| `FLOWLINE_UID ... differs from your uid` | `.env` recopié depuis un autre utilisateur | Vider `FLOWLINE_UID`/`FLOWLINE_GID` et relancer |
| `run ./install.sh first` (Compose) | `FLOWLINE_UID`/`FLOWLINE_GID` vides | Lancer `./install.sh` |
| `/ready` répond `503 not ready: schema` | Migrations non appliquées | `docker compose run --rm migrate` |
| `/ready` répond `503 not ready: queue` | Valkey arrêté ou ACL absente | `docker compose ps queue` ; relancer `./install.sh` si `secrets/valkey_users.acl` manque |
| Le worker journalise `queue unavailable, retrying` | Valkey redémarre, ou l'orchestrateur n'a pas encore créé les files | Attendre : le worker réessaie seul |
