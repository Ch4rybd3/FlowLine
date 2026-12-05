# ingest : identification et extraction sûre des preuves

!!! info "Ce n'est pas un moteur d'analyse forensic"
    `ingest` identifie le format d'une preuve et extrait les archives de collecte de façon
    sûre. Il **n'interprète aucun artefact** (ADR-0014) : l'inventaire qu'il produit sert
    uniquement à choisir les moteurs d'analyse. Un fichier non reconnu est signalé, jamais
    traité.

| Rubrique | Contenu |
|---|---|
| Nom | Evidence identification and safe archive extraction, `engine_id` : `ingest` |
| Source | Code FlowLine (`backend/flowline/ingest/`) qui s'appuie sur des bibliothèques reconnues : `zipfile`, `tarfile`, `gzip`, `lzma`, `bz2` (bibliothèque standard Python 3.12), [py7zr](https://github.com/miurahr/py7zr), [pyzipper](https://github.com/danifus/pyzipper), [python-magic](https://github.com/ahupp/python-magic) et libmagic (paquet Debian `libmagic1`) |
| Licences | py7zr : LGPL-2.1-or-later ; pyzipper : MIT ; python-magic : MIT ; libmagic : BSD-2-Clause |
| Versions intégrées | Verrouillées par `uv.lock` : py7zr 1.1.4, pyzipper 0.4.0, python-magic 0.4.27. libmagic vient de l'image `python:3.12-slim-bookworm` épinglée. Les versions réellement chargées sont enregistrées à chaque tentative (`engine_version` et `tools` du rapport). |
| Worker / image | `worker_ingest`, `containers/worker-ingest/Dockerfile` |
| Formats | zip (dont ZipCrypto et AES), 7z (dont en-têtes chiffrés), tar, tar.gz, tar.xz, tar.bz2, flux gzip, xz et bzip2. Les autres formats (images disque, dumps mémoire, fichiers isolés) sont identifiés mais pas extraits. |
| Options utilisées | Aucun binaire externe : `python -I -B -m flowline.ingest.run <spec.json>` (mode isolé, pas de bytecode écrit). La spécification (`0600`) contient le chemin de la preuve, les limites `security.archive` et, s'il y a lieu, le chemin du fichier de mot de passe, jamais le mot de passe. |
| Paramètres FlowLine | Aucun paramètre de job. Limites : `security.archive.*` (référence de configuration). Timeout : `timeout_seconds: 21600` (6 h) dans `config/engines.yaml`. |
| Secrets | `archive_password` uniquement (ADR-0009). Pris une seule fois dans la file (`GETDEL`), écrit dans un fichier `0600` sur un `tmpfs` privé, lu puis supprimé par le sous-processus. Il n'est jamais dans argv, l'environnement, les logs ou la base. |
| Entrées | Une seule preuve, en lecture seule, fichier régulier. |
| Sorties natives | `ingest.json` (rapport : détection, statistiques, problèmes, limites, versions) et `inventory.jsonl` (une ligne par entrée d'archive), conservés comme artefacts. Les fichiers extraits forment l'arbre `extracted/`, importé par l'orchestrateur (ADR-0018). |
| Interprétation des statuts | Code `0` : `success`. Code `10` : `partial` (entrée refusée, limite atteinte, archive tronquée ou corrompue, mot de passe erroné pour une entrée). Code `20` : `failed` (`missing_secret`, `wrong_secret`, archive illisible, limite globale). Code `2` : spécification invalide. Un code incohérent avec le rapport rend la tentative `failed`. |
| Limites connues | Archives multi-volumes non prises en charge. Les archives imbriquées (profondeur ≤ `max_nesting_depth`) sont extraites sans mot de passe. Les images disque (VHDX de KAPE par exemple) ne sont pas montées : Phase 6. |
| Prérequis | libmagic présent dans l'image ; les modules sont vérifiés par `detect_version` (moteur indisponible sinon). |
| Tests de validation | `tests/security/test_ingest_extraction.py` (archives hostiles synthétiques), `tests/security/test_ingest_subprocess.py`, `tests/security/test_ingest_adapter.py` (contrat), `tests/functional/test_ingest_pipeline.py` (pipeline complet), `scripts/e2e.sh` (stack déployée). `tests/functional/test_real_archives.py` vérifie des collectes réelles quand `FLOWLINE_TEST_ARCHIVES_DIR` est défini. |
| Liens amont | <https://py7zr.readthedocs.io/>, <https://github.com/danifus/pyzipper>, <https://docs.python.org/3.12/library/zipfile.html>, <https://docs.python.org/3.12/library/tarfile.html>, <https://www.darwinsys.com/file/> |

## Protections appliquées

Toutes les règles d'ADR-0011 sont appliquées dans le code et testées :

- chaque fichier est créé par FlowLine relativement à un descripteur de répertoire, avec
  `O_NOFOLLOW | O_EXCL`, mode `0640` ; aucun chemin de l'archive n'est utilisé tel quel ;
- `..`, octets NUL, noms vides ou trop longs : entrée refusée ; chemins absolus et lettres de
  lecteur : neutralisés ; caractères de contrôle, de format (dont bidi) et espaces de bord :
  remplacés par `_` ; `\` : séparateur dans zip et 7z, remplacé dans tar ;
- collisions (casse, normalisation Unicode) : pas d'écrasement, l'entrée suivante devient
  `nom~N.ext` ;
- liens symboliques, hardlinks, périphériques, FIFO : jamais créés, inventoriés avec leur
  cible ;
- tailles comptées sur les octets réellement écrits : taille par entrée, taille totale,
  ratio par entrée et ratio global (au-delà de 1 MiB), nombre d'entrées, profondeur ;
- disque plein : arrêt immédiat, extraction `failed` ;
- archive tar tronquée détectée (fin d'archive manquante), zip ou 7z corrompu : `partial` ;
- ZipCrypto : un faux mot de passe accepté par la vérification d'en-tête est détecté par le
  contrôle CRC.

## Place dans un job

`ingest` est la deuxième pré-tâche (`pipeline.pre_tasks`) : il dépend de `integrity_check`.
Les moteurs du profil sont planifiés ensuite, d'après les familles de l'inventaire
(ADR-0017). Le profil `inventory` s'arrête là.
