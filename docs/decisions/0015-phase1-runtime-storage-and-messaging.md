# ADR-0015 : Exécution de la Phase 1 - disposition v2, staging et flux de résultats par worker

- **Statut** : Acceptée
- **Date** : 2026-12-05
- **Remplace partiellement** : ADR-0003 (stream de résultats unique, utilisateur anonyme),
  ADR-0006 (disposition v1)

## Contexte

La mise en œuvre de la Phase 1 a montré trois problèmes dans les décisions de la Phase 0.

1. **Disposition v1** (`cases/<case>/evidence/...` et `cases/<case>/results/...` sous un même
   préfixe) : pour monter les preuves **en lecture seule** dans un worker sans lui exposer
   les résultats des autres tâches, il faut un préfixe de premier niveau propre aux preuves.
   Docker ne sait pas monter « toutes les preuves de tous les cases » si elles sont
   dispersées sous `cases/*/evidence`.
2. **Écriture directe des résultats par les workers** (ADR-0006) : un worker compromis
   pourrait écrire n'importe où sous `results/`, déclarer de fausses empreintes, ou créer
   des liens symboliques et des fichiers spéciaux.
3. **Stream de résultats unique** `flowline:r:results` (ADR-0003) : tous les workers y
   écrivent. Un worker compromis pourrait donc publier un faux résultat pour une tâche
   confiée à un autre worker. Par ailleurs, Valkey refuse les connexions réseau en
   « protected mode » tant que l'utilisateur `default` est actif sans mot de passe.

## Décision

**Disposition v2** (`storage.layout_version: 2`), générée uniquement à partir d'UUID :

```text
evidence/<case_id>/<evidence_id>/original
inventory/<case_id>/<evidence_id>.json                       (Phase 2)
results/<case_id>/<job_id>/<engine_id>/<task_id>/attempt-<n>/native/<chemin relatif>
results/<case_id>/<job_id>/<engine_id>/<task_id>/attempt-<n>/logs/{stdout,stderr}.log
```

**Arborescence de données** (`storage.local.root`, `/data` dans les conteneurs) :

```text
/data/store/        stockage en écriture unique (disposition v2)
/data/incoming/     téléversements en cours (API)
/data/staging/<worker>/<task_id>/attempt-<n>/{work,out,logs}
```

**Staging et import de confiance** :

- un worker monte `store/evidence` en **lecture seule** et seulement **son**
  `staging/<worker>` en écriture. Il ne voit ni les résultats, ni les autres workers, ni
  les téléversements ;
- il écrit ses sorties dans le staging de la tentative et ne renvoie que des **chemins
  relatifs** ;
- l'orchestrateur, composant de confiance, **reparcourt lui-même** le staging, ignore et
  signale tout ce qui n'est pas un fichier régulier ou porte un nom non sûr
  (`security_limit`), calcule les empreintes, déplace les fichiers dans le stockage en
  écriture unique et crée les artefacts. Les tailles et empreintes déclarées par le worker
  ne sont pas crues : un écart est consigné comme erreur de la tentative.

**Messagerie** :

- un stream de résultats **par worker** : `flowline:r:<worker>`. L'ACL d'un worker ne
  l'autorise qu'à lire `flowline:q:<worker>` et à écrire `flowline:r:<worker>`.
  L'orchestrateur sait donc quel worker a émis un message. Un résultat portant sur une
  tâche confiée à un autre worker, ou sur une tentative qui n'est pas la tentative
  courante, est ignoré ;
- messages workers → orchestrateur : `task.started` v1, `task.result` v1 et
  `worker.heartbeat` v1 (moteurs disponibles et versions, tentatives en cours) ;
- l'utilisateur Valkey `default` est **désactivé**. L'API (`PING` seulement),
  l'orchestrateur et chaque worker ont leur propre utilisateur ;
- **tentative perdue** : un message dispatché qui a disparu de la file (redémarrage de
  Valkey), une tentative démarrée absente du heartbeat du worker, ou un worker silencieux
  au-delà de `pipeline.worker_lost_after_seconds` rendent la tentative `failed`, catégorie
  `interrupted`. Elle n'est **pas** relancée automatiquement par défaut
  (`pipeline.retry.automatic: false`) : la relance est une action explicite, tracée dans
  l'audit, qui crée une nouvelle tentative.

## Conséquences

- Le déplacement staging → stockage se fait par `link`/`rename` sur un même système de
  fichiers (l'API et l'orchestrateur montent tout `/data`). Il n'y a donc pas de copie,
  même pour des sorties volumineuses.
- Le worker reste sans accès à la base, et le transfert vers un futur backend distant
  reste le fait d'un composant de confiance.
- La disposition v1 n'a jamais été utilisée pour des données : aucune migration n'est
  nécessaire.

## Risques

- Un worker compromis peut encore remplir son propre staging. Ce risque est borné par
  `RLIMIT_FSIZE` sur les processus des moteurs. Un quota de staging par worker est prévu
  avec les premiers moteurs volumineux (Phase 3).
- Une seule instance d'orchestrateur est supportée. Plusieurs instances simultanées
  nécessiteraient un verrouillage par ligne (`SELECT ... FOR UPDATE SKIP LOCKED`), non
  mis en œuvre.

## Réévaluation

À l'arrivée d'un backend de stockage distant, ou si plusieurs orchestrateurs deviennent
nécessaires.
