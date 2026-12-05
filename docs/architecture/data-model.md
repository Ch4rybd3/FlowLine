# Modèle de données et états

Le modèle de domaine est défini dans `backend/flowline/core/models.py`. Il ne dépend pas de la
persistance. Le mapping vers PostgreSQL (ADR-0008) se trouve dans
`backend/flowline/database/tables.py`. Les migrations Alembic sont dans
`backend/flowline/database/migrations/` : un test compare le schéma migré aux modèles, sur
SQLite et sur PostgreSQL.

```mermaid
erDiagram
  CASE ||--o{ EVIDENCE : contient
  CASE ||--o{ JOB : regroupe
  JOB }o--|{ EVIDENCE : traite
  JOB ||--o{ TASK : planifie
  TASK ||--o{ TASK_ATTEMPT : "tentatives (ajout seul)"
  TASK_ATTEMPT ||--o{ ARTIFACT : produit
  ARTIFACT }o--o{ ARTIFACT : derive_de
  API_TOKEN ||--o{ AUDIT_EVENT : "acteur"
```

Tables supplémentaires : `api_tokens` (empreinte SHA-256 du token, scopes, expiration,
révocation), `audit_events` (opérations sensibles), `worker_status` (dernier heartbeat,
moteurs disponibles et versions, tentatives en cours) et `job_evidence` (liaison job ↔
preuves).

| Entité | Points clés |
|---|---|
| `Case` | Périmètre de traitement (pas un case manager). Référence validée `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`. |
| `Evidence` | Original immuable : taille, SHA-256, date d'ingestion, format déclaré et détecté, incohérence éventuelle, chiffrement. `original_filename` est conservé pour affichage uniquement. |
| `Job` | Demande de traitement : preuves, profil **et version du profil**, priorité, statut agrégé et sa raison (`status_reason`), **plan d'exécution** (`plan`). |
| `PlanEntry` | Décision du planificateur pour un moteur : `scheduled` (avec la tâche créée), `unavailable` (moteur non intégré ou désactivé) ou `not_applicable`, avec sa raison. |
| `Task` | Exécution d'un moteur. Worker, preuves en entrée, dépendances, paramètres typés, timeout, nombre maximal de tentatives, raison du statut. |
| `TaskAttempt` | Une exécution réelle : worker, version du moteur, code retour, invocation (sans secrets), erreurs typées, troncature de stdout/stderr, sorties. **Ajout seul.** |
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
- **Relance** (`POST /jobs/{id}/retry`, job terminé) : chaque tâche `failed`, `timed_out` ou
  `cancelled` qui n'a pas épuisé `max_attempts` repasse en `pending`. L'orchestrateur crée
  alors une **nouvelle tentative**. Les tentatives précédentes restent intactes et leurs
  sorties sont sous un autre préfixe de stockage. Les tâches qui ne peuvent pas être
  relancées sont listées avec leur raison.
- **Relance automatique** : désactivée par défaut (`pipeline.retry.automatic`). Quand elle
  est activée, elle ne s'applique jamais aux erreurs déterministes (`invalid_input`,
  `integrity_error`, `unsupported_format`, `wrong_secret`, `security_limit`, `cancelled`).
- **Dépendances** : une tâche dont une dépendance se termine sans succès passe en `failed`
  (`dependency_failed`) sans être exécutée.
- **Moteurs indisponibles** : un job dont le profil cite des moteurs non intégrés se termine
  au mieux en `partial`, avec la raison `engines unavailable: …`. Il n'est jamais
  `succeeded`.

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
`partial_result`, `storage_error`, `configuration_error`, `internal_error`,
`integrity_error` (empreinte différente de celle enregistrée), `dependency_failed`,
`interrupted` (worker ou message perdu : redémarrage, crash).
Ces valeurs font partie du contrat public : elles ne sont jamais renommées.
