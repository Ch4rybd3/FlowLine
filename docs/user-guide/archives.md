# Archives, mots de passe et inventaire

## Ce que fait FlowLine avec une preuve

Chaque preuve passe par la pré-tâche `ingest` (fiche [ingest](../engines/ingest.md)) :

1. **Identification** depuis le contenu (signature, libmagic), jamais depuis le nom seul.
   Le résultat est le **type détecté** (`archive`, `disk_image`, `memory_image`, `file`…)
   et le format (`zip`, `7z`, `tar.gz`, `ewf`, `vhdx`…).
2. **Extraction sûre** si c'est une archive prise en charge : zip (dont chiffré ZipCrypto ou
   AES), 7z (dont en-têtes chiffrés), tar, tar.gz, tar.xz, tar.bz2, gzip, xz, bzip2.
3. **Inventaire** : une entrée par élément de l'archive, avec son chemin, sa taille, son
   SHA-256 (calculé par FlowLine), sa date de modification brute et sa source, et son
   statut.
4. **Classement en familles d'artefacts** (`config/artifact_mapping.yaml`) : le chemin doit
   correspondre à un motif **et** le fichier doit porter la signature attendue. Par exemple,
   un fichier `Security.evtx` qui ne commence pas par `ElfFile\0` n'est pas classé
   `windows_evtx`, et une remarque l'indique.

Une preuve qui n'est pas une archive (image disque, dump mémoire, fichier isolé) forme une
seule entrée d'inventaire, classée d'après son type détecté.

## Fichiers non reconnus

Un fichier qui ne correspond à aucune famille est **non reconnu**. Il figure dans
l'inventaire (filtre « non reconnus ») et dans le décompte de l'extraction, avec son chemin,
sa taille et son empreinte. **Aucun traitement de remplacement n'est tenté** : FlowLine
n'invente pas de parseur (ADR-0014).

## Type déclaré

Au dépôt, l'analyste peut déclarer le type attendu (`kind`). Il est conservé à côté du type
détecté. Si le contenu ne correspond pas au type déclaré ou à l'extension du nom, la preuve
porte l'indicateur `format_mismatch` (⚠ dans l'interface, `FORMAT MISMATCH` dans la CLI).
Le contenu prime toujours.

## Archives chiffrées

Le mot de passe se donne **à la création du job** (ou à la relance), pour chaque preuve
concernée :

- interface web : champ « Mot de passe d'archive » de la ligne de la preuve ;
- CLI : `--password-for <evidence_id>` (saisie masquée) ou
  `--password-file <evidence_id>=<fichier>` (fichier lisible par son seul propriétaire,
  `chmod 600`) ; jamais en argument ;
- API : `archive_passwords` dans le corps de `POST /cases/{id}/jobs` ou
  `POST /jobs/{id}/retry`.

Le mot de passe n'est **jamais** enregistré en base, dans les logs, l'audit ou les
métadonnées du job. Il est conservé en mémoire dans la file pendant au plus
`security.secrets.archive_secret_ttl_seconds` (1 h par défaut) et consommé une seule fois par
l'extraction. L'audit enregistre seulement les preuves pour lesquelles un mot de passe a été
fourni.

| Situation | Résultat | Action |
|---|---|---|
| Archive chiffrée sans mot de passe | extraction `failed`, `missing_secret` | Relancer le job avec le mot de passe |
| Mot de passe erroné | extraction `failed`, `wrong_secret` | Relancer avec le bon mot de passe |
| Mot de passe expiré avant le traitement | `missing_secret` | Relancer avec le mot de passe |

Ces erreurs ne sont jamais relancées automatiquement. Les archives imbriquées dans une
archive chiffrée sont extraites sans mot de passe.

## Archives hostiles ou abîmées

Les limites `security.archive` (ADR-0011) s'appliquent pendant l'extraction. Une entrée
dangereuse (chemin `..`, nom invalide) est **refusée** et listée avec la raison ; un lien
symbolique, un hardlink ou un fichier spécial n'est **jamais créé** et apparaît avec sa
cible. Une limite atteinte, une archive tronquée ou corrompue rend l'extraction `partial` :
le job n'est alors jamais `succeeded`.

## Consulter l'inventaire

- Interface web : bouton « Inventaire » sur la ligne d'une preuve.
- CLI : `flowline evidence show <id>` (résumé, familles, extractions) et
  `flowline evidence inventory <id> [--family F] [--unrecognized] [--status S]`.
- API : `GET /evidence/{id}/extractions`, `GET /evidence/{id}/inventory`
  (filtres `family`, `status`, `unrecognized`, `extraction_id`),
  `GET /inventory/{item_id}/content` (téléchargement, toujours en pièce jointe).

## Conservation des fichiers extraits

Selon `storage.retention.work_cleanup` (par défaut `on_job_success`), les fichiers extraits
sont supprimés quand le job réussit. L'inventaire, les empreintes, le rapport `ingest.json`
et la preuve d'origine sont conservés ; seul le téléchargement des fichiers extraits n'est
plus possible (`content_available: false`). Chaque job ré-extrait ses preuves.

Les extractions des jobs non réussis (`partial`, `failed`…) sont gardées pour diagnostic.
Tant que les moteurs d'analyse ne sont pas intégrés, un profil autre que `inventory` se
termine en `partial` : pensez à libérer la place une fois l'inventaire consulté (token
`admin`) :

```bash
flowline evidence purge-extracted <evidence_id>            # toutes les extractions terminées
flowline evidence purge-extracted <evidence_id> --keep-latest
```

La purge est refusée tant que le job de l'extraction n'est pas terminé, et elle est
tracée dans l'audit. API : `POST /extractions/{extraction_id}/purge`.

## Collectes KAPE et UAC

Une collecte UAC (`.tar.gz`) ou KAPE (`.zip`) est extraite et inventoriée. Les artefacts
Windows et Linux sont classés en familles, mais **aucun moteur d'analyse n'est encore
intégré** : les profils autres que `inventory` se terminent en `partial` en indiquant les
moteurs qui les traiteraient (Phases 3 à 5). Un conteneur VHDX produit par KAPE est
identifié comme image disque ; son analyse relève de la Phase 6.
