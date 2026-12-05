# Modèle de données et états

Le modèle de domaine est défini dans `backend/flowline/core/models.py`. Il ne dépend pas de la
persistance. Le mapping vers PostgreSQL (Phase 1, ADR-0008) devra préserver tous ses champs.

```mermaid
erDiagram
  CASE ||--o{ EVIDENCE : contient
  CASE ||--o{ JOB : regroupe
  JOB }o--|{ EVIDENCE : traite
  JOB ||--o{ TASK : planifie
  TASK ||--o{ TASK_ATTEMPT : "tentatives (ajout seul)"
  TASK_ATTEMPT ||--o{ ARTIFACT : produit
  ARTIFACT }o--o{ ARTIFACT : derive_de
```

| Entité | Points clés |
|---|---|
| `Case` | Périmètre de traitement (pas un case manager). Référence validée `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. |
| `Evidence` | Original immuable : taille, SHA-256, date d'ingestion, format déclaré et détecté, incohérence éventuelle, chiffrement. `original_filename` est conservé pour affichage uniquement. |
| `Job` | Demande de traitement : preuves, profil **et version du profil**, priorité, statut agrégé. |
| `Task` | Exécution d'un moteur. Dépendances, paramètres typés, nombre maximal de tentatives. |
| `TaskAttempt` | Une exécution réelle : worker, version du moteur, code retour, invocation (sans secrets), erreur typée, sorties. **Ajout seul.** |
| `Artifact` | Tout objet stocké : original, extraction, inventaire, sortie native, normalisé, rapport, log, métadonnées. Provenance complète. |

Règles imposées par le code :

- Les clés de stockage sont relatives, sans `..`, `.` ni segment vide, avec un jeu de
  caractères restreint. Elles sont **générées par FlowLine** à partir d'UUID.
- Une sortie native ou normalisée doit référencer tâche, tentative et moteur.
- Un artefact normalisé doit référencer au moins une source (`derived_from`).
- Champs inconnus refusés (`extra="forbid"`) : impossible d'y glisser un mot de passe.

## Statuts

Vocabulaire commun aux jobs, tâches et tentatives : `pending`, `queued`, `running`,
`succeeded`, `partial`, `failed`, `cancel_requested`, `cancelled`, `timed_out`.

```mermaid
stateDiagram-v2
  [*] --> pending
  pending --> queued
  pending --> cancelled
  pending --> failed
  queued --> running
  queued --> cancel_requested
  queued --> cancelled
  queued --> failed
  running --> succeeded
  running --> partial
  running --> failed
  running --> timed_out
  running --> cancel_requested
  cancel_requested --> cancelled
  cancel_requested --> succeeded
  cancel_requested --> partial
  cancel_requested --> failed
  cancel_requested --> timed_out
  succeeded --> [*]
  partial --> [*]
  failed --> [*]
  cancelled --> [*]
  timed_out --> [*]
```

- Les statuts terminaux sont définitifs.
- `cancel_requested` peut aboutir à un autre statut que `cancelled` : si le moteur a terminé
  avant la prise en compte de l'annulation, son résultat réel est enregistré.
- **Relance** : depuis `failed`, `timed_out`, `cancelled` ou `partial`, `Task.retry()` ajoute
  une nouvelle tentative et repasse la tâche en `queued`. Les tentatives précédentes restent
  intactes, et leurs sorties sont sous un autre préfixe de stockage.

## Statut d'un job

`aggregate_job_status()` dérive le statut du job de celui de ses tâches :

| Tâches | Job |
|---|---|
| aucune, ou toutes `pending` | `pending` |
| au moins une `cancel_requested` | `cancel_requested` |
| au moins une `running`, ou un mélange de tâches terminées et en attente | `running` |
| toutes `queued`/`pending` | `queued` |
| toutes `succeeded` | `succeeded` |
| au moins une `succeeded`/`partial` et au moins un échec | `partial` |
| uniquement `failed`/`timed_out` | `failed` (`timed_out` si toutes le sont) |
| uniquement des échecs, dont au moins une `cancelled` | `cancelled` |

## Catégories d'erreurs

`flowline.core.errors.ErrorCategory` : `invalid_input`, `unsupported_format`,
`encrypted_archive`, `missing_secret`, `wrong_secret`, `security_limit`,
`engine_unavailable`, `execution_error`, `timeout`, `cancelled`, `disk_full`,
`partial_result`, `storage_error`, `configuration_error`, `internal_error`.
Ces valeurs font partie du contrat public : elles ne sont jamais renommées.
