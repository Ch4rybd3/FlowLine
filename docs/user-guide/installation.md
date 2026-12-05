# Installation

## Prérequis

- Linux x86_64, avec Docker Engine et le plugin Docker Compose ≥ 2.24.
- Un utilisateur non-root autorisé à utiliser Docker.
- `bash`, `sha256sum` (coreutils).

## Procédure

```bash
git clone <repository-url>
cd FlowLine
cp .env.example .env      # relisez les valeurs
./install.sh
docker compose up -d --wait
```

`install.sh` :

1. vérifie Docker, Compose, l'accès au daemon et refuse d'être lancé en root ;
2. renseigne `FLOWLINE_UID` / `FLOWLINE_GID` dans `.env` s'ils sont vides ;
3. crée `data/` (`0700`) avec `data/postgres/` et `data/pipeline/{store/evidence,incoming,staging/worker_core}`,
   ainsi que `secrets/` (`0700`) ;
4. génère des secrets aléatoires (`0600`), sans jamais écraser ceux qui existent déjà :
   mot de passe PostgreSQL et un mot de passe Valkey par composant (`api`,
   `orchestrator`, `worker_core`). Il écrit ensuite l'ACL Valkey, qui ne contient que leurs
   empreintes ;
5. valide la configuration Compose, construit les images `flowline-control` et
   `flowline-worker-core`, puis valide la configuration FlowLine.

Au démarrage, le service `migrate` applique les migrations de la base puis s'arrête. L'API
et l'orchestrateur ne démarrent qu'après sa réussite, et refusent de fonctionner sur un
schéma qui n'est pas à jour.

Il n'existe **aucun mot de passe par défaut**.

## Premier token administrateur

L'API exige un token. Le premier est créé dans le conteneur `api`. Il n'est affiché
qu'une fois, sur la sortie standard :

```bash
mkdir -p ~/.config/flowline && chmod 700 ~/.config/flowline
docker compose exec -T api flowline admin token create --name admin --scope admin \
  > ~/.config/flowline/token
chmod 600 ~/.config/flowline/token
```

Créez ensuite, avec ce token, des tokens moins privilégiés pour l'usage courant (`write`
pour les analystes, `read` pour la consultation). Voir [CLI](cli.md).

## Vérification

```bash
curl http://127.0.0.1:8000/api/v1/ready      # base, schéma, queue, stockage
./scripts/verify_deployment.sh                # propriétés de sécurité de la stack
./scripts/e2e.sh                              # scénario complet (données synthétiques)
```

`scripts/e2e.sh` crée un token admin nommé `e2e-<horodatage>` et une investigation de test.
Il arrête puis redémarre `worker-core`, puis **redémarre tous les services**. Ne le lancez
pas sur une instance en production.

## Mise à jour depuis la Phase 0

Relancez `./install.sh` : il crée les nouveaux répertoires et secrets sans toucher aux
existants, puis régénère l'ACL Valkey. Ensuite : `docker compose up -d --wait`.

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
| `.env not found` | Fichier `.env` absent | `cp .env.example .env` |
| `cannot reach the Docker daemon` | Daemon arrêté ou droits insuffisants | Démarrer Docker, ajouter l'utilisateur au groupe adéquat |
| `do not run install.sh as root` | Lancement via `sudo` | Relancer en utilisateur normal |
| `FLOWLINE_UID ... differs from your uid` | `.env` recopié depuis un autre utilisateur | Vider `FLOWLINE_UID`/`FLOWLINE_GID` et relancer |
| `run ./install.sh first` (Compose) | `FLOWLINE_UID`/`FLOWLINE_GID` vides | Lancer `./install.sh` |
| `/ready` répond `503 not ready: schema` | Migrations non appliquées | `docker compose run --rm migrate` |
| `/ready` répond `503 not ready: queue` | Valkey arrêté ou ACL absente | `docker compose ps queue` ; relancer `./install.sh` si `secrets/valkey_users.acl` manque |
| Le worker journalise `queue unavailable, retrying` | Valkey redémarre, ou l'orchestrateur n'a pas encore créé les files | Attendre : le worker réessaie seul |
