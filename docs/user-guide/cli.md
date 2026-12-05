# CLI

La CLI `flowline` est disponible dans l'environnement de développement (`uv run flowline`)
et dans l'image de contrôle (`docker compose exec api flowline`).

## Connexion à l'API

| Variable | Rôle | Défaut |
|---|---|---|
| `FLOWLINE_API_URL` | Adresse de l'API | `http://127.0.0.1:8000` |
| `FLOWLINE_API_TOKEN_FILE` | Fichier contenant le token (**recommandé**, `0600`) | — |
| `FLOWLINE_API_TOKEN` | Token en variable d'environnement (repli) | — |

Le token n'est **jamais** accepté en argument : il serait visible dans la liste des
processus et dans l'historique du shell.

```bash
export FLOWLINE_API_TOKEN_FILE=~/.config/flowline/token
flowline status
```

## Commandes

| Commande | Effet |
|---|---|
| `flowline status` | Vivacité et état de préparation (base, schéma, queue, stockage) |
| `flowline case create REF --title T [--description D]` | Créer une investigation |
| `flowline case list` / `case show CASE_ID` | Lister, ou afficher une investigation avec ses preuves et ses jobs |
| `flowline evidence upload CASE_ID FICHIER` | Téléverser une preuve. Le SHA-256 calculé localement est comparé à celui du serveur. |
| `flowline evidence list CASE_ID` | Lister les preuves |
| `flowline job create CASE_ID --evidence ID [--evidence ID…] [--profile P] [--priority N]` | Créer un job (profil `standard` par défaut) |
| `flowline job list CASE_ID` / `job show JOB_ID` | Lister, ou afficher plan, tâches, tentatives et erreurs |
| `flowline job watch JOB_ID [--interval S]` | Suivre jusqu'à l'état final. Code retour 0 seulement si `succeeded`. |
| `flowline job cancel JOB_ID` | Demander l'annulation |
| `flowline job retry JOB_ID` | Relancer les tâches en échec (nouvelles tentatives) |
| `flowline artifact list JOB_ID` | Lister les artefacts |
| `flowline artifact download ARTIFACT_ID -o FICHIER` | Télécharger, vérifier le SHA-256, ne jamais écraser un fichier existant |
| `flowline engines status` | Moteurs déclarés et état rapporté par les workers en ligne |
| `flowline engines list` | Moteurs déclarés dans la configuration locale (sans API) |
| `flowline config validate [--config-dir DIR]` | Valider la configuration (code retour 1 si invalide) |
| `flowline version` | Version |

L'option `--json` (sur la plupart des commandes de consultation) produit une sortie JSON
exploitable par des scripts.

## Administration (dans le conteneur `api`)

Ces commandes accèdent directement à la base. Elles servent à l'amorçage et au dépannage :

| Commande | Effet |
|---|---|
| `flowline admin migrate` | Appliquer les migrations (idempotent, exécuté par le service `migrate`) |
| `flowline admin token create --name N --scope S [--scope S…] [--expires-in-days D]` | Créer un token. Il est affiché une seule fois, sur stdout. |
| `flowline admin token list` | Lister les tokens (jamais leur valeur) |
| `flowline admin token revoke TOKEN_ID` | Révoquer un token |

## Exemple complet

```bash
flowline case create CASE-2026-001 --title "Poste comptable"
flowline evidence upload <case_id> ./collecte.zip
flowline job create <case_id> --evidence <evidence_id> --profile integrity
flowline job watch <job_id>
flowline artifact list <job_id>
flowline artifact download <artifact_id> -o sha256.txt
```

La saisie non exposée d'un mot de passe d'archive arrivera avec l'ingestion (Phase 2).
