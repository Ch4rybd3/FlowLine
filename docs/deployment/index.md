# Déploiement

## Services (Phase 3)

| Service | Image | Rôle | Réseaux | Données montées |
|---|---|---|---|---|
| `database` | `postgres:17-bookworm` (digest épinglé) | Source de vérité | `control` | `data/postgres` |
| `queue` | `valkey/valkey:8-alpine` (digest épinglé) | Transport des messages, sans persistance | `control`, `processing` | aucune (tmpfs) |
| `migrate` | `flowline-control` | Applique les migrations puis s'arrête | `control` | aucune |
| `api` | `flowline-control` | API REST et UI (`/ui/`) | `edge`, `control` | `data/pipeline` → `/data` |
| `orchestrator` | `flowline-control` | Planification, dispatch, import des résultats, reprise | `control` | `data/pipeline` → `/data` |
| `worker-core` | `flowline-worker-core` | Vérification d'intégrité (`sha256sum`) | `processing` | `store/evidence` en **lecture seule**, `staging/worker_core` |
| `worker-ingest` | `flowline-worker-ingest` | Identification et extraction sûre des archives (ADR-0017) | `processing` | `store/evidence` en **lecture seule**, `staging/worker_ingest`, `tmpfs` privé `/run/flowline-secrets` (`0700`, `noexec`) pour les mots de passe d'archive |

| `worker-plaso` | `flowline-worker-plaso` (à partir de `log2timeline/plaso:20261027`, digest épinglé) | Plaso : timeline, exports JSONL et CSV (ADR-0019) | `processing` | `store/evidence` et `store/extracted` en **lecture seule**, `staging/worker_plaso` ; mémoire `FLOWLINE_PLASO_MEMORY` (8g par défaut), `pids_limit` 512 |

Les workers des autres moteurs (un par famille de dépendances, Phases 4 et 5) suivront le
même modèle.

## Réseaux

- `edge` : seul réseau avec un port publié (l'API), sur **127.0.0.1** par défaut.
- `control` : réseau **interne**, sans route vers l'extérieur. API, orchestrateur, base,
  queue.
- `processing` : réseau **interne** réservé aux workers. Ils n'y joignent **que la queue**,
  avec un utilisateur ACL restreint à leur propre file. La base n'est pas joignable.

## Données

```text
data/
├── postgres/                    base de données (service database uniquement)
└── pipeline/                    monté sur /data (storage.local.root)
    ├── store/                   écriture unique, disposition v2 (ADR-0015)
    │   ├── evidence/<case>/<evidence>/original        0440
    │   ├── results/<case>/<job>/<engine>/<task>/attempt-<n>/{native,logs}/
    │   └── extracted/<case>/<evidence>/<task>/attempt-<n>/  fichiers extraits (rétention)
    ├── incoming/                téléversements en cours (API)
    └── staging/<worker>/        espace de travail de chaque worker
```

L'API et l'orchestrateur montent tout `pipeline/`. L'API déplace un téléversement de
`incoming/` vers `store/` sans copie. L'orchestrateur **copie** les sorties d'un worker
depuis son staging, sans suivre de lien (ADR-0018). Un worker ne voit que les preuves, en
lecture seule, et son propre staging ; il ne voit jamais `results/`. Seul `worker-plaso`
voit aussi `extracted/`, en lecture seule, car il analyse les fichiers extraits (ADR-0019).

## Durcissement appliqué à tous les services

| Mesure | Paramètre compose |
|---|---|
| Utilisateur non-root (identité de l'hôte qui possède `secrets/` et `data/`) | `user: ${FLOWLINE_UID}:${FLOWLINE_GID}` |
| Système de fichiers racine en lecture seule, `tmpfs` pour les zones d'écriture | `read_only: true`, `tmpfs` |
| Aucune capacité Linux | `cap_drop: [ALL]` |
| Pas d'élévation de privilèges | `security_opt: no-new-privileges:true` |
| Limites mémoire et nombre de processus | `mem_limit`, `pids_limit` |
| seccomp | profil Docker par défaut (actif implicitement) |
| Rotation des logs | `logging.options` |

Ces propriétés sont vérifiées sur une stack démarrée par `scripts/verify_deployment.sh`.

## Secrets

Générés par `install.sh` dans `secrets/` (`0700`, fichiers `0600`, ignorés par Git), puis
transmis aux conteneurs via les `secrets` Compose (montés sous `/run/secrets/`) :

| Fichier | Usage |
|---|---|
| `postgres_password` | Mot de passe du rôle `flowline` (SCRAM-SHA-256). Monté dans `database`, `migrate`, `api`, `orchestrator`, **jamais dans un worker**. |
| `valkey_api_password` | Utilisateur Valkey `api` : `PING` (préparation, healthcheck de la queue), et `SET`/`DEL` des mots de passe d'archive sous `flowline:secret:*`, **sans pouvoir les relire** (`%W~`) |
| `valkey_orchestrator_password` | Utilisateur `orchestrator` : flux `flowline:q:*` et `flowline:r:*`, publication des annulations. Aucun accès à `flowline:secret:*`. |
| `valkey_worker_core_password` | Utilisateur `worker_core` : lecture de `flowline:q:worker_core`, écriture de `flowline:r:worker_core`, écoute de `flowline:events:cancel`. Aucune autre clé, aucune commande d'administration. |
| `valkey_worker_ingest_password` | Utilisateur `worker_ingest` : ses propres flux, l'écoute des annulations, et `GETDEL` (lecture unique) sur `flowline:secret:*`. Pas de `GET`, pas de `KEYS`. |
| `valkey_worker_plaso_password` | Utilisateur `worker_plaso` : ses propres flux et l'écoute des annulations, comme `worker_core`. Aucun accès aux secrets d'archive. |
| `valkey_users.acl` | ACL Valkey : contient seulement des **empreintes SHA-256** des mots de passe. L'utilisateur `default` est **désactivé**. |

Les composants lisent leurs mots de passe dans des fichiers (`*_PASSWORD_FILE`), jamais
dans des variables d'environnement.

## Variables d'environnement des services

| Variable | Services | Rôle |
|---|---|---|
| `FLOWLINE_CONFIG_DIR` | tous | Répertoire de configuration (`/etc/flowline`) |
| `FLOWLINE_DATA_ROOT` | (optionnel) | Remplace `storage.local.root` |
| `FLOWLINE_DATABASE_HOST`, `_PORT`, `_NAME`, `_USER`, `_PASSWORD_FILE` | contrôle | Connexion PostgreSQL |
| `FLOWLINE_QUEUE_HOST`, `_PORT`, `_USER`, `_PASSWORD_FILE` | contrôle, workers | Connexion Valkey |
| `FLOWLINE_WORKER_ID` | workers | Identité du worker (`worker_core`, `worker_ingest`, `worker_plaso`) : détermine ses adaptateurs et sa file |
| `FLOWLINE_PLASO_IMAGE` | `worker-plaso` | Référence de l'image Plaso officielle (tag et digest), fixée à la construction et enregistrée avec la version du moteur |
| `FLOWLINE_SECRET_DIR` | `worker-ingest` | Répertoire privé (`tmpfs`, `0700`, propriété du worker) où un secret est écrit le temps d'une tentative. Le worker refuse de démarrer si le répertoire ne respecte pas ces conditions. |
| `FLOWLINE_FRONTEND_DIR` | api | Fichiers de l'UI |

## Exposition au-delà de l'hôte

Ne modifiez `FLOWLINE_API_BIND` que derrière un reverse proxy HTTPS correctement configuré
(TLS, limitation de taille et de débit, en-têtes). L'API exige un token pour tout endpoint
autre que `health`, `ready` et `openapi.json`. Le reverse proxy doit accepter des corps de
requête aussi gros que `security.api.max_upload_bytes`, et transmettre le flux sans le
mettre entièrement en mémoire tampon (`proxy_request_buffering off` avec nginx).

## Vérifications

| Script | Contrôle |
|---|---|
| `scripts/verify_deployment.sh` | Propriétés de sécurité de la stack démarrée : non-root, rootfs en lecture seule, capacités, réseaux internes, isolation des workers (pas de base, pas d'egress, preuves en lecture seule, pas d'accès aux résultats ; fichiers extraits visibles en lecture seule par `worker-plaso` seulement), `tmpfs` privé des secrets, ACL Valkey par composant (dont la lecture unique des mots de passe d'archive), authentification de l'API |
| `scripts/e2e.sh` | Critères de sortie des Phases 1 à 3, sur la stack démarrée, avec des données synthétiques (archive avec entrée hostile, archive chiffrée AES sans puis avec mot de passe, collecte Linux au contenu connu traitée par le vrai Plaso et vérification des événements attendus) |

Les deux sont exécutés par la CI (job `deployment`) après une installation vierge.

## Rootless Docker / user namespaces

Les permissions supposent un Docker standard, où l'uid du conteneur correspond à l'uid de
l'hôte. Avec Docker rootless ou `userns-remap`, ajustez la propriété de `secrets/` et
`data/`. Ce cas n'est pas encore testé.
