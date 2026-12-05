# ADR-0017 : Ingestion des preuves et planification en deux étapes

- **Statut** : Acceptée
- **Date** : 2026-12-05
- **Complète** : ADR-0009 (secrets), ADR-0011 (limites), ADR-0012 (rétention), ADR-0014

## Contexte

La Phase 2 doit identifier chaque preuve, extraire les archives de collecte de façon sûre,
dresser un inventaire et ne planifier les moteurs que sur les artefacts réellement présents.
Les archives sont hostiles (Zip Slip, liens, bombes, noms malformés, archives tronquées ou
chiffrées). Aucun parseur maison n'est autorisé (ADR-0014) : l'extraction et
l'identification ne sont pas de l'analyse forensic, mais elles touchent du contenu hostile.

## Décisions

### 1. Un moteur `ingest`, dans son propre worker

L'ingestion est un moteur comme les autres (`config/engines.yaml`, adaptateur
`flowline.engines.ingest.IngestAdapter`), hébergé par le worker `worker_ingest`. Ce worker a
les mêmes restrictions que `worker_core` : utilisateur non-root, système de fichiers en
lecture seule, aucune capacité, réseau `processing` sans sortie ni base, preuves en lecture
seule, son seul staging.

### 2. Bibliothèques reconnues plutôt que le binaire `7z`

Formats : zip (dont ZipCrypto et AES), 7z (dont en-têtes chiffrés), tar et tar compressés,
flux gzip, xz et bzip2. Bibliothèques : `zipfile` et `tarfile` (bibliothèque standard),
`pyzipper` (AES), `py7zr`, `python-magic` (libmagic de Debian), versions verrouillées par
`uv.lock` et enregistrées comme provenance à chaque tentative.

Le binaire `7z` a été écarté : il crée lui-même les fichiers (contrôle insuffisant sur les
liens, les chemins et les tailles réellement écrites), et son mot de passe passe par argv
(`-p`). Avec les bibliothèques, FlowLine écrit chaque octet lui-même (`O_NOFOLLOW|O_EXCL`
relativement à des descripteurs de répertoire), compte les octets réellement écrits et
n'utilise jamais un chemin fourni par l'archive sans l'avoir assaini.

### 3. Extraction dans un sous-processus isolé

L'adaptateur lance `python -I -B -m flowline.ingest.run SPEC.json` via `ProcessRunner`
(timeout, limites mémoire, processus et taille de fichier, groupe de processus tué à
l'expiration). Un plantage ou une exception d'une bibliothèque sur une entrée hostile
n'atteint pas le worker. Le sous-processus écrit toujours un rapport (`ingest.json`) et un
inventaire (`inventory.jsonl`), conservés comme sorties natives. Codes retour : `0` succès,
`10` partiel, `20` échec, `2` spécification invalide.

Le mot de passe d'archive arrive par un fichier `0600` sur un `tmpfs` privé du worker
(ADR-0009, point 5), lu puis supprimé par le sous-processus. Il n'apparaît jamais dans argv,
l'environnement, la spécification ni les logs. Les archives imbriquées ne reçoivent pas de
mot de passe.

### 4. Inventaire et familles d'artefacts

L'arbre extrait est importé par l'orchestrateur (ADR-0018), qui recalcule les empreintes et
classe chaque fichier dans des familles d'après `config/artifact_mapping.yaml` : un motif de
chemin doit correspondre **et**, si la famille déclare une signature, le début du fichier
doit la porter. Un fichier qui ne correspond à aucune famille est **non reconnu** : il est
listé dans l'inventaire et le rapport, jamais traité (ADR-0014). Une preuve qui n'est pas
une archive forme une seule entrée d'inventaire, classée d'après son type détecté.

Le type **déclaré** par l'analyste au dépôt (`kind`) est conservé à côté du type **détecté**
depuis le contenu. Une différence avec le type déclaré ou l'extension est signalée
(`format_mismatch`), jamais résolue en faveur de la déclaration.

### 5. Planification en deux étapes

1. À la création du job : la chaîne des pré-tâches (`pipeline.pre_tasks`, par défaut
   `integrity_check` puis `ingest`) est planifiée pour chaque preuve, chaque pré-tâche
   dépendant de la précédente.
2. Quand les pré-tâches d'une preuve sont terminées : les moteurs du profil sont comparés aux
   familles présentes dans son inventaire, après les filtres `include_families` et
   `exclude_families`. Un moteur n'est planifié que s'il accepte au moins une famille
   présente. Un moteur indisponible ne rend le job `partial` que si l'inventaire contient des
   artefacts qu'il aurait traités ; sinon il est `not_applicable`.

Un job ne peut pas être terminé tant que l'analyse d'une de ses preuves n'a pas été planifiée.

### 6. Dépendances partielles

Une pré-tâche `partial` (par exemple une archive dont une entrée a été refusée) satisfait les
tâches qui en dépendent : les fichiers extraits sont utilisables, et le statut partiel reste
visible sur la tâche et sur le job. Seuls `failed`, `timed_out` et `cancelled` font échouer
les dépendants (`dependency_failed`).

### 7. Pas de réutilisation d'extraction entre jobs

Chaque job ré-extrait ses preuves. C'est plus coûteux, mais chaque job porte sa propre chaîne
de traitement (versions des bibliothèques, limites, mot de passe) sans dépendre d'un état
laissé par un autre job. Une réutilisation pourra être étudiée plus tard dans une nouvelle ADR.

### 8. Rétention des fichiers extraits

Les fichiers extraits sont stockés sous `extracted/<case>/<evidence>/<task>/attempt-<n>/`.
Selon `storage.retention.work_cleanup` (par défaut `on_job_success`), ils sont supprimés quand
le job se termine. L'inventaire, les empreintes et les sorties natives sont conservés. Les
extractions des jobs non réussis sont gardées pour diagnostic (`on_job_success`). La
suppression refuse tout préfixe hors de `extracted/` et ne suit aucun lien.

### 9. Erreurs non relancées automatiquement

`missing_secret`, `wrong_secret` et `security_limit` sont déterministes : une relance
automatique échouerait de la même manière. L'opérateur relance explicitement, avec un mot de
passe (nouvelle référence à usage unique) ou une configuration ajustée.

## Conséquences

- Les volumes extraits occupent le stockage jusqu'à la fin du job.
- Les images disque issues d'une collecte (par exemple les VHDX de KAPE) sont des artefacts
  `disk_image`. Elles sont inventoriées mais leur analyse relève de la Phase 6.
- Les limites d'ADR-0011 s'appliquent à l'extraction **et** à l'import par l'orchestrateur.
