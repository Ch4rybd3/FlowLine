# ADR-0019 : Intégration de Plaso (Phase 3)

- Statut : Acceptée
- Date : 2026-12-05
- Phase : 3
- Complète : ADR-0005 (contrat des moteurs), ADR-0007 (isolation), ADR-0014 (aucun parseur
  maison), ADR-0017 (planification en deux étapes)

## Contexte

Plaso est le moteur principal de timeline (cahier des charges §3.1). Il faut décider de ce
qu'il reçoit, de la manière de l'exécuter de façon isolée et reproductible, et des sorties à
conserver.

Sur une collecte UAC réelle (Linux), la classification par chemin et signature de FlowLine
reconnaît 469 fichiers sur 21 696. Plaso, lui, sélectionne ses parseurs d'après la signature
et le contenu de chaque fichier. Il reconnaît beaucoup plus d'artefacts (historiques de
shell, bodyfile, journaux, bases SQLite…) que la table de familles de FlowLine.

## Décision

### Ce que Plaso reçoit

1. **Tout l'arbre extrait** de la preuve, ou la preuve elle-même si ce n'est pas une
   archive. Il ne reçoit **pas** seulement les fichiers classés par FlowLine. C'est le choix
   du propriétaire du projet : filtrer en amont ferait perdre des artefacts que Plaso sait
   reconnaître. La classification de FlowLine sert à planifier et à rendre compte, pas à
   restreindre ce que voit un moteur reconnu.
2. Ce choix ne contredit pas ADR-0014 : FlowLine n'interprète toujours aucun fichier
   lui-même. Le libellé « non reconnu » signifie « non classé par FlowLine ». Un fichier non
   classé n'est confié qu'à un moteur reconnu, qui fait sa propre reconnaissance, jamais à
   un traitement de remplacement.
3. Déclaration générique dans `config/engines.yaml` : `accepts_unrecognized: true`. Le
   planificateur planifie un tel moteur dès que l'inventaire contient des familles qu'il
   accepte, **ou** des fichiers non classés. Exception : si le profil se restreint à
   certaines familles (`include_families`, par exemple `browser`), les fichiers non classés
   seuls ne suffisent pas. L'orchestrateur ne contient aucun code propre à Plaso.
4. Une tâche d'analyse reçoit l'arbre `extracted/` produit par la pré-tâche dont elle dépend
   (message `InputDescriptor.kind = "tree"`). Le worker n'accepte un arbre que sous
   `extracted/`, sous forme de répertoire, sans lien symbolique. Si les fichiers extraits ont
   été supprimés (rétention, purge), la tâche échoue avant tout envoi, avec un message
   explicite : il faut créer un nouveau job.
5. Les images disque et mémoire ne sont pas acceptées par Plaso tant que les Phases 5 et 6
   ne les ont pas validées.

### Exécution

6. Image `worker-plaso` construite **à partir de l'image officielle**
   `log2timeline/plaso:20261027`, épinglée par digest. Les outils Plaso
   (`log2timeline.py`, `pinfo.py`, `psort.py`) tournent avec le Python système de cette
   image, sans modification. Le runtime FlowLine tourne dans un environnement virtuel séparé,
   avec un CPython 3.12.16 géré par uv (épinglé) : aucun paquet n'est partagé.
7. Un pilote (`python -I -B -m flowline.plaso.run`) enchaîne les outils officiels, sans
   shell et avec un environnement minimal :
    1. `log2timeline.py` produit le fichier de stockage, ensuite rendu non modifiable
       (`0444`) ;
    2. `pinfo.py` produit `pinfo.json` (session, compteurs, avertissements) ;
    3. `psort.py` produit les exports `json_line` et `dynamic` (CSV), en UTC, avec
       `--include_all` (pas de déduplication, conformément au §7 d'AGENTS.md).

   Le pilote ne lit aucune donnée de preuve. Il écrit `plaso_run.json` : argv, code retour
   et durée de chaque étape, compteurs.
8. Le parseur `filestat` est exclu (`--parsers "!filestat"`). Il daterait les **copies de
   travail** de FlowLine (dates d'extraction et d'import), pas les fichiers d'origine : ces
   événements seraient faux et trompeurs. Les métadonnées d'origine restent disponibles
   dans l'inventaire et, pour UAC, dans le bodyfile, que Plaso analyse.
9. Paramètres de moteur génériques : `engines.yaml` peut porter des `parameters` scalaires,
   copiés dans chaque tâche et enregistrés avec elle. L'adaptateur en vérifie le nom, le
   type et les bornes. Plaso accepte `workers`, `process_memory_limit_bytes`,
   `worker_memory_limit_bytes`, `parsers` (motif restreint, sans espace), `export_jsonl` et
   `export_csv`.
10. Limites : timeout global de 24 h, mémoire du conteneur `FLOWLINE_PLASO_MEMORY`
    (8 GiB par défaut), limites mémoire internes de Plaso, `RLIMIT_AS`, `RLIMIT_FSIZE` et
    `RLIMIT_NOFILE` pour chaque processus. `RLIMIT_NPROC` n'est **pas** appliqué à Plaso :
    cette limite compte tous les processus de l'uid sur l'hôte, et les conteneurs tournent
    avec l'uid du propriétaire de `./data`. Sur un poste de travail, elle empêchait Plaso de
    créer ses workers (constaté en déploiement). Le nombre de processus est borné par le
    `pids_limit` du conteneur (512, cgroup), vérifié par `verify_deployment.sh`.

### Statuts

11. Code retour du pilote :
    - `0` (`success`) : tout a réussi ;
    - `10` (`partial`) : log2timeline a échoué après avoir écrit un fichier de stockage, ou
      un export ou `pinfo` a échoué, ou la session est marquée interrompue ;
    - `20` (`failed`) : aucun fichier de stockage.

    Les avertissements d'extraction enregistrés par Plaso sont signalés dans les erreurs de
    la tentative (`partial_result`, avec leur nombre) sans changer le statut : ils sont
    habituels sur des données réelles et sont détaillés dans `pinfo.json`.

## Conséquences

- Plaso voit tous les fichiers extraits de la preuve qu'il traite, en lecture seule. Le
  montage `store/extracted` donne cependant accès aux extractions de toutes les preuves
  encore présentes, comme le montage `store/evidence` pour les preuves. Le worker n'a ni
  base de données, ni réseau sortant, ni accès aux résultats.
- Les sorties peuvent être volumineuses : l'export JSONL d'une collecte réelle fait souvent
  plusieurs fois la taille du fichier `.plaso`. Les exports peuvent être désactivés dans
  `engines.yaml`.
- Le chemin des événements (`display_name`) contient le chemin de stockage FlowLine
  (`/data/store/extracted/<cas>/<preuve>/<tâche>/attempt-N/…`). La provenance est
  traçable, mais il faut retirer ce préfixe pour retrouver le chemin dans la collecte.
- Une mise à jour de Plaso consiste à changer l'argument `PLASO_IMAGE` (tag et digest) du
  Dockerfile, puis à relancer `e2e.sh` et le test sur une collecte réelle avant de la
  valider.
