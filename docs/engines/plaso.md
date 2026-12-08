# plaso : Plaso / log2timeline

Moteur principal de timeline (cahier des charges §3.1). FlowLine exécute les outils
officiels de Plaso sans les modifier et n'ajoute aucun parseur (ADR-0014, ADR-0019).

| Rubrique | Contenu |
|---|---|
| Nom | Plaso / log2timeline, `engine_id` : `plaso` |
| Source | <https://github.com/log2timeline/plaso>. Image officielle `docker.io/log2timeline/plaso` |
| Licence | Apache-2.0 |
| Version intégrée | `20261027`, image `log2timeline/plaso:20261027@sha256:3de91dfa0dd6885bf76f8a0c14ba4ce48e174e2acab97157aa0bbabe5a2d108e` (Ubuntu 26.04, Python 3.14). La version est lue dans le paquet installé (`plaso/__init__.py`, sans l'exécuter) et enregistrée avec l'image à chaque tentative (`engine_version`). La version réellement utilisée est aussi dans `pinfo.json` (`product_version`). |
| Worker / image | `worker_plaso`, `containers/worker-plaso/Dockerfile` (`FROM` l'image officielle ; runtime FlowLine dans `/opt/venv`, CPython 3.12.16 séparé) |
| Entrées | L'arbre des fichiers extraits de la preuve (`extracted/…`, lecture seule) ou, si la preuve n'est pas une archive, le fichier de preuve. **Tout** l'arbre est transmis : Plaso choisit ses parseurs d'après les signatures (ADR-0019). |
| Familles (planification) | `windows_evtx`, `windows_prefetch`, `windows_registry_hive`, `windows_mft`, `windows_amcache`, `browser_chromium_history`, `browser_firefox_history`, `linux_logs`, et tout fichier non classé par FlowLine (`accepts_unrecognized: true`). Pas `disk_image` ni `memory_image` (Phases 5-6). |
| Commandes exécutées | Voir [ci-dessous](#commandes). Toujours sans shell. L'environnement se limite à `PATH`, `LC_ALL`, `LANG`, `HOME` et `TMPDIR` (dans le répertoire de la tentative). |
| Paramètres FlowLine | `config/engines.yaml`, `plaso.parameters`, enregistrés avec chaque tâche. Voir [Paramètres](#parametres). |
| Secrets | Aucun. L'adaptateur refuse toute tâche qui en porte un. |
| Sorties natives | `timeline.plaso` (stockage Plaso, SQLite, rendu non modifiable `0444` après log2timeline), `timeline.jsonl` (psort `json_line`), `timeline.csv` (psort `dynamic`), `pinfo.json`, `log2timeline.log.gz`, `psort_*.log.gz` (s'ils sont produits), `plaso_run.json` (rapport du pilote), `stdout.log` et `stderr.log`. Tous sont conservés avec leur SHA-256 sous `results/<cas>/<job>/plaso/<tâche>/attempt-N/`. |
| Statuts | `success` : toutes les étapes ont réussi. `partial` : log2timeline a échoué après avoir écrit le stockage, un export ou `pinfo` a échoué, ou la session est interrompue. `failed` : pas de fichier de stockage. `timeout` ou `cancelled` : tout le groupe de processus est arrêté. Les avertissements d'extraction de Plaso sont signalés (`partial_result`, avec leur nombre) sans changer le statut. |
| Timeout et ressources | `timeout_seconds: 86400` (24 h, toutes étapes comprises). Mémoire du conteneur : `FLOWLINE_PLASO_MEMORY` (8 GiB par défaut). Pour chaque processus : `RLIMIT_AS`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE`. Nombre de processus borné par le `pids_limit` du conteneur (512). `max_concurrency: 1`. |
| Réseau | Aucun (réseau interne `processing`, pas de sortie). |
| Limites connues | Voir [Limites](#limites). |
| Tests de validation | `scripts/e2e.sh` (stack déployée, vrai Plaso, jeu de données connu, événements attendus vérifiés). Test sur une collecte UAC réelle (voir [Validation](#validation)). `tests/security/test_plaso_adapter.py` et `tests/functional/test_plaso_pipeline.py` (adaptateur, pilote, pipeline, avec des outils Plaso **synthétiques** : `tests/fixtures/fake_plaso`). |
| Liens amont | <https://plaso.readthedocs.io/>, <https://plaso.readthedocs.io/en/latest/sources/user/Parsers-and-plugins.html>, <https://hub.docker.com/r/log2timeline/plaso> |

## Commandes

Le pilote `python -I -B -m flowline.plaso.run <spec.json>` exécute, dans l'ordre :

```text
/usr/bin/log2timeline.py --unattended --status_view none
    --logfile <out>/log2timeline.log.gz --storage_file <out>/timeline.plaso
    --temporary_directory <work>/tmp --workers 4
    --process_memory_limit 4294967296 --worker_memory_limit 2147483648
    --parsers '!filestat' <entrée>
/usr/bin/pinfo.py --output_format json --sections sessions,events,warnings
    -w <out>/pinfo.json <out>/timeline.plaso
/usr/bin/psort.py --unattended --status_view none --logfile <out>/psort_jsonl.log.gz
    --temporary_directory <work>/tmp --output_time_zone UTC --include_all
    -o json_line -w <out>/timeline.jsonl <out>/timeline.plaso
/usr/bin/psort.py … -o dynamic -w <out>/timeline.csv <out>/timeline.plaso
```

Les options ont été vérifiées sur la version intégrée (`--help` de chaque outil). Les argv
réellement exécutés, les codes retour et les durées sont dans `plaso_run.json`.

## Paramètres

| Paramètre | Défaut | Option Plaso | Rôle |
|---|---|---|---|
| `workers` | `4` (1 à 64) | `--workers` | Processus d'extraction |
| `process_memory_limit_bytes` | 4 GiB | `--process_memory_limit` | Limite du processus principal |
| `worker_memory_limit_bytes` | 2 GiB | `--worker_memory_limit` | Limite par worker Plaso |
| `parsers` | `!filestat` | `--parsers` | Expression de parseurs ou de presets. Caractères autorisés : lettres, chiffres, `_ / , ! *` |
| `export_jsonl` | `true` | `psort -o json_line` | Export JSONL |
| `export_csv` | `true` | `psort -o dynamic` | Export CSV |

`FLOWLINE_PLASO_MEMORY` doit rester supérieure à
`process_memory_limit + workers × worker_memory_limit` pour que les limites de Plaso
s'appliquent avant celle du conteneur.

## Événements et fuseaux horaires

- Les exports sont en UTC (`--output_time_zone UTC`) ; le JSONL contient aussi le
  `timestamp` brut (microsecondes depuis l'époque), la description du timestamp
  (`timestamp_desc`), le parseur et le `data_type`.
- Les dates sans fuseau dans la source (syslog traditionnel, par exemple) sont interprétées
  en UTC, le fuseau par défaut de Plaso (`preferred_time_zone` dans `pinfo.json`).
- psort ne déduplique rien (`--include_all`) : toute déduplication éventuelle viendra de la
  normalisation (Phase 7), avec des références vers les événements sources.

## Limites

- `filestat` est exclu : sur les copies de travail, il produirait des dates d'extraction et
  d'import, pas les dates d'origine (ADR-0019). Les dates d'origine des fichiers sont dans
  l'inventaire et, pour UAC, dans le bodyfile, que Plaso analyse.
- `display_name` contient le chemin de stockage FlowLine
  (`/data/store/extracted/<cas>/<preuve>/<tâche>/attempt-N/…`) : retirez ce préfixe pour
  retrouver le chemin dans la collecte.
- Images disque et mémoire : non traitées par Plaso avant les Phases 5 et 6.
- Le module d'export OpenSearch/Timesketch de l'image est désactivé (dépendance absente) ;
  il n'est pas utilisé.
- Les exports peuvent occuper plusieurs fois la taille du fichier `.plaso` : désactivez-les
  dans `engines.yaml` si l'espace manque. `psort` peut les produire plus tard à partir du
  fichier conservé.
- La relance d'une tâche Plaso après la suppression des fichiers extraits (rétention ou
  purge) échoue avec un message explicite : créez un nouveau job.

## Validation

- **Jeu de données connu** (`scripts/e2e.sh`, synthétique, généré à chaque exécution) : un
  historique bash horodaté (2 commandes), un historique zsh étendu (2), une ligne d'auth.log
  avec fuseau (1), une ligne de bodyfile SleuthKit 3 (4 horodatages) et un fichier texte
  qu'aucun parseur ne traite. Résultat attendu et vérifié sur la stack déployée : exactement
  9 événements, `text/bash_history` 2, `text/zsh_extended_history` 2, `text/syslog` 1,
  `bodyfile` 4. La commande `cat /etc/passwd` doit être datée de 1700000060 s.
- **Collecte réelle** : voir le tableau d'état de la documentation (`docs/index.md`).

## Mettre à jour Plaso

1. Choisir un tag publié et relever son digest :
   `docker buildx imagetools inspect log2timeline/plaso:<tag>`.
2. Changer l'argument `PLASO_IMAGE` de `containers/worker-plaso/Dockerfile`.
3. Vérifier que les options utilisées existent toujours (`--help` de chaque outil).
4. Reconstruire (`./install.sh --start`), puis lancer `scripts/e2e.sh` et un test sur une
   collecte réelle.
5. Mettre à jour cette fiche et le CHANGELOG.
