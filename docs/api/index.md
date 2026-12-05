# API REST v1

## Principes

- Versionnée sous `/api/v1/`. Le schéma OpenAPI est servi sur `/api/v1/openapi.json` et
  versionné dans le dépôt : [`openapi.json`](openapi.json), régénéré par
  `uv run python scripts/gen_openapi.py`. Un test échoue s'il n'est pas à jour.
- Les pages interactives (`/docs`, `/redoc`) sont **désactivées**.
- Publiée sur la boucle locale par défaut. Le TLS est assuré par un reverse proxy.
- Aucun endpoint n'accepte de commande ou d'option shell. Les corps JSON refusent tout champ
  inconnu.
- En-têtes sur toutes les réponses : `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`,
  `Cross-Origin-Opener-Policy` et `Cross-Origin-Resource-Policy: same-origin`. CSP
  `default-src 'none'` pour l'API ; CSP stricte, sans script en ligne, pour l'UI (`/ui/`).
- CORS désactivé, sauf si des origines explicites sont configurées
  (`security.api.cors_allowed_origins`, `*` refusé).

## Authentification

```http
Authorization: Bearer flt_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

| Scope | Droits |
|---|---|
| `read` | Consultation : cases, preuves, jobs, artefacts, téléchargement, moteurs, profils, paramètres |
| `write` | `read`, plus la création de cases, le téléversement de preuves, la création, l'annulation et la relance de jobs |
| `admin` | `write`, plus la gestion des tokens et l'audit |

Tokens stockés hachés, révocables et à expiration optionnelle (ADR-0016). Premier token :
voir [Installation](../user-guide/installation.md#premier-token-administrateur).

## Erreurs

Corps uniforme :

```json
{"error": {"category": "not_found", "message": "job 3f0c… not found"}}
```

| Code | Cas |
|---|---|
| `401` | Token absent, mal formé, inconnu, révoqué ou expiré (`WWW-Authenticate: Bearer`) |
| `403` | Scope insuffisant |
| `404` | Ressource inexistante |
| `409` | Conflit d'état : référence de case déjà utilisée, annulation d'un job terminé, relance d'un job en cours |
| `413` | Téléversement au-delà de `security.api.max_upload_bytes` |
| `422` | Entrée invalide. Les valeurs soumises ne sont **jamais** renvoyées dans le message. |
| `429` | Limite `security.api.rate_limit_per_minute` atteinte |
| `503` | `/ready` : une dépendance n'est pas prête |

Les erreurs internes renvoient un message générique. Le détail est dans les logs, sans
secret.

## Endpoints

| Méthode et chemin | Scope | Effet |
|---|---|---|
| `GET /health` | aucun | Vivacité du processus |
| `GET /ready` | aucun | Base joignable, schéma à jour, queue joignable, stockage présent |
| `GET /whoami` | read | Token courant et scopes |
| `GET /settings` | read | Limites et paramètres **non secrets** |
| `POST /cases` | write | Créer une investigation |
| `GET /cases` | read | Lister (paginé) |
| `GET /cases/{case_id}` | read | Détail |
| `POST /cases/{case_id}/evidence?filename=…[&kind=…]` | write | Téléverser une preuve (corps brut `application/octet-stream`), type déclaré facultatif |
| `GET /cases/{case_id}/evidence` | read | Lister les preuves |
| `GET /evidence/{evidence_id}` | read | Détail d'une preuve |
| `POST /cases/{case_id}/jobs` | write | Créer un job (preuves, profil, mots de passe d'archive facultatifs) |
| `GET /cases/{case_id}/jobs` | read | Lister les jobs |
| `GET /jobs/{job_id}` | read | Job, plan, tâches et tentatives |
| `POST /jobs/{job_id}/cancel` | write | Demander l'annulation |
| `POST /jobs/{job_id}/retry` | write | Relancer les tâches en échec d'un job terminé (corps facultatif : `archive_passwords`) |
| `GET /jobs/{job_id}/artifacts` | read | Artefacts produits (sorties natives, logs) |
| `GET /artifacts/{artifact_id}` | read | Métadonnées et provenance |
| `GET /artifacts/{artifact_id}/content` | read | Téléchargement, toujours en pièce jointe |
| `GET /evidence/{evidence_id}/extractions` | read | Extractions de la preuve (une par tentative de `ingest`), la plus récente d'abord |
| `GET /evidence/{evidence_id}/inventory` | read | Inventaire de la dernière extraction (ou `?extraction_id=`), filtres `family`, `status`, `unrecognized`, paginé |
| `POST /extractions/{extraction_id}/purge` | admin | Supprimer les fichiers extraits d'un job terminé (`409` sinon) ; inventaire et empreintes conservés ; tracé dans l'audit |
| `GET /inventory/{item_id}/content` | read | Téléchargement d'un fichier extrait, toujours en pièce jointe ; `404` s'il a été supprimé par la rétention |
| `GET /engines` | read | Moteurs déclarés, état rapporté par les workers en ligne, workers |
| `GET /profiles` | read | Profils d'analyse et leur version |
| `POST /tokens`, `GET /tokens`, `POST /tokens/{id}/revoke` | admin | Gestion des tokens |
| `GET /audit` | admin | Journal d'audit |

Pagination : `?limit=` (plafonné à `security.api.max_page_size`) et `?offset=`. Réponse :
`{"items": [...], "total": n, "limit": l, "offset": o}`.

Le code `503` est aussi renvoyé quand la file est indisponible lors de l'enregistrement d'un
mot de passe d'archive : le job n'est alors pas créé.

## Exemples

Les exemples lisent le token depuis un fichier d'en-tête, pour qu'il n'apparaisse pas dans
la liste des processus :

```bash
printf 'Authorization: Bearer %s\n' "$(cat ~/.config/flowline/token)" > ~/.config/flowline/auth.hdr
chmod 600 ~/.config/flowline/auth.hdr
API=http://127.0.0.1:8000/api/v1
H=(-H @"$HOME/.config/flowline/auth.hdr")
```

### Créer une investigation

```bash
curl -sS "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"reference": "CASE-2026-001", "title": "Poste comptable"}' "$API/cases"
```

```json
{"id": "5b0e…", "reference": "CASE-2026-001", "title": "Poste comptable", "description": "",
 "created_at": "2026-12-05T15:22:11Z", "created_by": "token:analyste:9c1d…"}
```

### Téléverser une preuve

Le corps de la requête est le contenu brut du fichier. Il est lu en flux, son SHA-256 est
calculé au fil de l'eau et la taille est vérifiée pendant la réception. Le nom transmis
n'est conservé que pour l'affichage ; il ne sert jamais à construire un chemin.

```bash
curl -sS "${H[@]}" -H 'Content-Type: application/octet-stream' \
  --data-binary @collecte.zip "$API/cases/5b0e…/evidence?filename=collecte.zip"
```

```json
{"id": "e41a…", "case_id": "5b0e…", "original_filename": "collecte.zip",
 "kind": "unknown", "declared_extension": ".zip", "size_bytes": 52428800,
 "sha256": "9f86d081…", "storage_key": "evidence/5b0e…/e41a…/original", "...": "..."}
```

`kind` (type détecté) vaut `unknown` jusqu'à l'exécution de la pré-tâche `ingest`, qui le
détermine depuis le contenu, avec `detected_format`, `encrypted` et `format_mismatch`.
`declared_kind` reprend le paramètre `kind` du téléversement, s'il a été donné.

### Archive chiffrée

Le mot de passe est donné par preuve dans le corps de la requête, jamais dans l'URL. Il est
remplacé immédiatement par une référence à usage unique ; il n'est jamais enregistré ni
renvoyé (voir [Archives et inventaire](../user-guide/archives.md)).

```bash
umask 077
python3 -c 'import getpass, json, sys; json.dump({"evidence_ids": [sys.argv[1]], "profile": "inventory",
  "archive_passwords": {sys.argv[1]: getpass.getpass()}}, open("job.json", "w"))' e41a…
curl -sS "${H[@]}" -H 'Content-Type: application/json' --data-binary @job.json "$API/cases/5b0e…/jobs"
rm -f job.json
```

### Inventaire

```bash
curl -sS "${H[@]}" "$API/evidence/e41a…/inventory?unrecognized=true&limit=50"
```

```json
{"extraction": {"status": "success", "detected_format": "zip", "files_stored": 1842,
  "unrecognized_files": 311, "family_counts": {"windows_evtx": 143, "windows_registry_hive": 12},
  "content_available": true, "...": "..."},
 "items": [{"id": 9, "path": "C/Users/u/notes.txt", "status": "extracted", "families": [],
   "unrecognized": true, "sha256": "…", "...": "..."}],
 "total": 311, "limit": 50, "offset": 0}
```

### Lancer un job et suivre son état

```bash
curl -sS "${H[@]}" -H 'Content-Type: application/json' \
  -d '{"evidence_ids": ["e41a…"], "profile": "inventory"}' "$API/cases/5b0e…/jobs"
curl -sS "${H[@]}" "$API/jobs/<job_id>"
```

```json
{
  "job": {"id": "…", "status": "succeeded", "status_reason": "", "profile": "inventory",
          "profile_version": "1",
          "plan": [{"engine_id": "integrity_check", "status": "scheduled",
                    "evidence_id": "e41a…", "task_id": "…", "reason": ""}]},
  "tasks": [{"engine_id": "integrity_check", "status": "succeeded", "attempts": [
    {"number": 1, "status": "succeeded", "worker_id": "worker_core-…",
     "engine_version": "sha256sum (GNU coreutils) 9.1",
     "invocation": ["/usr/bin/sha256sum", "--", "/data/store/evidence/…/original"],
     "exit_code": 0, "errors": [], "...": "..."}]}]
}
```

Avec le profil `standard`, les moteurs non encore intégrés apparaissent dans `plan` avec
`"status": "unavailable"` et `"reason": "engine disabled (integration_status: planned)"`,
et le job se termine en `partial`
(`"status_reason": "engines unavailable: plaso, evtxecmd, webhistory"`).

### Annuler, relancer

```bash
curl -sS -X POST "${H[@]}" "$API/jobs/<job_id>/cancel"   # → status cancel_requested ou cancelled
curl -sS -X POST "${H[@]}" "$API/jobs/<job_id>/retry"    # → {"retried_task_ids": [...], "refused": [...]}
```

### Télécharger une sortie native

```bash
curl -sS "${H[@]}" -o stdout.log "$API/artifacts/<artifact_id>/content"
```

La réponse est toujours `application/octet-stream`, en `Content-Disposition: attachment`.
L'en-tête `X-FlowLine-SHA256` porte l'empreinte enregistrée, à comparer après
téléchargement (la CLI le fait automatiquement).
