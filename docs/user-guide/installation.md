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
3. crée `data/` (`0700`) et `secrets/` (`0700`) ;
4. génère des secrets aléatoires (`0600`), sans jamais écraser ceux qui existent déjà ;
5. valide la configuration Compose, construit l'image et valide la configuration FlowLine.

Il n'existe **aucun mot de passe par défaut**.

## Vérification

```bash
curl http://127.0.0.1:8000/api/v1/health
./scripts/verify_deployment.sh    # contrôle les propriétés de sécurité de la stack
```

## Arrêt et démarrage

```bash
docker compose stop        # arrêt
docker compose up -d       # redémarrage
docker compose down        # suppression des conteneurs (data/ est conservé)
```

`docker compose down -v` ne supprime pas `data/` (montage de répertoire). Supprimer `data/`
efface la base de données.

## Messages d'erreur fréquents

| Message | Cause | Action |
|---|---|---|
| `.env not found` | Fichier `.env` absent | `cp .env.example .env` |
| `cannot reach the Docker daemon` | Daemon arrêté ou droits insuffisants | Démarrer Docker, ajouter l'utilisateur au groupe adéquat |
| `do not run install.sh as root` | Lancement via `sudo` | Relancer en utilisateur normal |
| `FLOWLINE_UID ... differs from your uid` | `.env` recopié depuis un autre utilisateur | Vider `FLOWLINE_UID`/`FLOWLINE_GID` et relancer |
| `run ./install.sh first` (Compose) | `FLOWLINE_UID`/`FLOWLINE_GID` vides | Lancer `./install.sh` |
