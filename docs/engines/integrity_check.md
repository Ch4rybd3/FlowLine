# integrity_check : contrôle d'intégrité des preuves

!!! info "Ce n'est pas un moteur d'analyse forensic"
    `integrity_check` n'interprète **aucun** contenu. Il recalcule l'empreinte SHA-256 d'une
    preuve avec l'outil standard GNU `sha256sum`, puis la compare à l'empreinte enregistrée
    lors du dépôt (chaîne de custody, ADR-0014). Il sert aussi de tâche de test de la
    Phase 1.

| Rubrique | Contenu |
|---|---|
| Nom | Evidence integrity check, `engine_id` : `integrity_check` |
| Source | GNU coreutils, <https://www.gnu.org/software/coreutils/> |
| Licence | GPL-3.0-or-later. Exécuté comme programme séparé, non lié à FlowLine. Il est fourni par le paquet Debian `coreutils` de l'image de base. |
| Version intégrée | Celle de l'image `python:3.12-slim-bookworm` épinglée par digest (vérifiée : `sha256sum (GNU coreutils) 9.1`). La version détectée est enregistrée à chaque tentative. |
| Worker / image | `worker_core`, `containers/worker-core/Dockerfile` |
| Dépendances | Aucune autre |
| Formats et artefacts | Tout type de preuve. C'est une pré-tâche par preuve (`pipeline.pre_tasks`), sans famille d'artefacts. |
| Options utilisées | `sha256sum -- <chemin>` : `--` empêche l'interprétation du chemin comme une option. La version est lue avec `sha256sum --version`. |
| Paramètres FlowLine | Aucun |
| Entrées / sorties | Entrée : la preuve, en lecture seule. Sortie native : stdout de `sha256sum` (`<empreinte>  <chemin>`), conservé comme artefact `log` (`logs/stdout.log`), avec `stderr.log`. |
| Interprétation des statuts | Code retour ≠ 0 : `failed` (`execution_error`). Sortie illisible : `failed` (`execution_error`). Empreinte différente : `failed` (`integrity_error`). Empreinte identique : `success`. |
| Limites connues | Durée proportionnelle à la taille de la preuve (lecture complète). Elle est soumise à `security.process` (timeout, mémoire). |
| Prérequis | `/usr/bin/sha256sum` présent ; vérifié à la construction de l'image (`test -x`). |
| Tests de validation | `tests/functional/test_pipeline.py` exécute le vrai `sha256sum` : succès, preuve altérée (`integrity_error`), relance. `scripts/e2e.sh` reproduit ce scénario sur la stack déployée. |
| Liens amont | <https://www.gnu.org/software/coreutils/manual/html_node/sha2-utilities.html> |

## Place dans un job

Pour chaque preuve d'un job, l'orchestrateur planifie d'abord les pré-tâches
(`pipeline.pre_tasks`, par défaut `[integrity_check, ingest]`). L'extraction et les tâches
des moteurs du profil en **dépendent** : si l'intégrité n'est pas vérifiée, elles ne
s'exécutent pas (`dependency_failed`). Le profil `inventory` se limite aux pré-tâches.
