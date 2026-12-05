# Déploiement

## Services (Phase 0)

| Service | Image | Rôle | Réseaux |
|---|---|---|---|
| `database` | `postgres:17-bookworm` (digest épinglé) | Source de vérité (utilisée à partir de la Phase 1) | `control` |
| `queue` | `valkey/valkey:8-alpine` (digest épinglé) | Transport des messages, sans persistance | `control` |
| `api` | `flowline-control` (construite localement) | API REST (endpoint `health` uniquement) | `edge`, `control` |

Aucun worker n'est défini : les moteurs ne sont pas intégrés. Le service `orchestrator`
arrive en Phase 1, `worker-ingest` en Phase 2, puis un worker par famille de moteurs.

## Réseaux

- `edge` : seul réseau avec un port publié (l'API), sur **127.0.0.1** par défaut.
- `control` : réseau **interne**, sans route vers l'extérieur.
- `processing` (à partir de la Phase 2) : réseau interne réservé aux workers. Ils y joignent
  uniquement la queue, avec un utilisateur ACL restreint à leur propre file.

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
| `postgres_password` | Mot de passe du rôle `flowline` (SCRAM-SHA-256) |
| `valkey_orchestrator_password` | Mot de passe de l'utilisateur Valkey `orchestrator` (Phase 1) |
| `valkey_users.acl` | ACL Valkey : contient seulement des **empreintes SHA-256** des mots de passe |

## Exposition au-delà de l'hôte

Ne modifiez `FLOWLINE_API_BIND` que derrière un reverse proxy HTTPS correctement configuré
(TLS, limitation de taille et de débit, en-têtes). L'API n'a pas encore d'authentification :
**ne l'exposez pas avant la Phase 1.**

## Rootless Docker / user namespaces

Les permissions supposent un Docker standard, où l'uid du conteneur correspond à l'uid de
l'hôte. Avec Docker rootless ou `userns-remap`, ajustez la propriété de `secrets/` et
`data/`. Ce cas n'est pas encore testé.
