# Vue d'ensemble de l'architecture

## Principes

1. **Intégrité et traçabilité des preuves** : la preuve source n'est jamais modifiée. Les
   empreintes SHA-256, la provenance et la chaîne de traitement sont enregistrées.
2. **Toute preuve est hostile** : son contenu n'est traité que par des workers isolés.
3. **Trois plans séparés** : contrôle, traitement, stockage.
4. **Adaptateurs homogènes** : l'orchestrateur ne connaît aucun outil forensic.
5. **Sorties natives conservées** : la normalisation est additive, jamais substitutive.

## Les trois plans

```mermaid
flowchart LR
  subgraph CP[Control Plane - confiance]
    CLI[CLI] --> API
    UI[UI légère] --> API
    API[API REST /api/v1] --> DB[(PostgreSQL\nsource de vérité)]
    ORCH[Orchestrateur] --> DB
    API -. messages JSON .-> Q[(Valkey Streams\ntransport)]
    ORCH -. messages JSON .-> Q
  end
  subgraph PP[Processing Plane - données hostiles]
    WC[worker-core]
    WI[worker-ingest]
    WP[worker-plaso]
    WS[worker-specialized]
    WV2[worker-volatility2]
    WV3[worker-volatility3]
    WW[worker-webhistory]
  end
  subgraph SP[Storage Plane]
    EV[(Preuves originales\nlecture seule)]
    WK[(Staging par worker\net par tentative)]
    RS[(Résultats natifs\nimmuables)]
  end
  Q -. file par worker .-> PP
  PP -. résultats, stream par worker .-> Q
  PP -- lecture seule --> EV
  PP -- écriture --> WK
  ORCH -- import de confiance --> RS
  ORCH -- relecture --> WK
```

!!! note "État (Phase 3)"
    Sont déployés : PostgreSQL, Valkey, l'API, l'orchestrateur, `worker-core` (vérification
    d'intégrité, `sha256sum`), `worker-ingest` (extraction sûre, inventaire) et
    `worker-plaso` (Plaso, ADR-0019). Les autres workers sont la **cible** et seront ajoutés
    phase par phase.

### Control Plane

Interfaces et coordination : API REST, CLI, UI légère (qui ne consomme que l'API),
authentification, base de données, orchestrateur. Le Control Plane **n'importe aucune
bibliothèque de moteur forensic** et ne lit jamais le contenu des preuves. Il manipule des
identifiants, des métadonnées et des clés de stockage.

### Processing Plane

Un worker par famille de dépendances compatibles. Chaque worker contient le code commun
(contrat d'adaptateur, exécuteur de processus) et les adaptateurs de ses moteurs. Les
workers n'ont **pas accès à PostgreSQL** : ils ne reçoivent que des messages de tâche et
ne renvoient que des messages de résultat (ADR-0003). L'extraction des archives se fait
aussi dans un worker dédié (`worker-ingest`), jamais dans l'API. Les moteurs d'analyse
reçoivent l'arbre des fichiers extraits, en lecture seule (`store/extracted`), ou la preuve
elle-même quand ce n'est pas une archive (ADR-0019).

### Storage Plane

Stockage d'objets en écriture unique, organisé par une disposition logique versionnée
(ADR-0006, disposition v2 : ADR-0015). Les preuves originales sont montées en lecture seule
dans les workers. Un worker écrit uniquement dans **son** staging. L'orchestrateur relit ce
staging sans suivre de lien, **copie** les fichiers, calcule les empreintes et les range
sous le préfixe propre à la tentative : une relance ne peut pas écraser une tentative
précédente (ADR-0018).

## Flux de la Phase 1 : pipeline de base

```mermaid
sequenceDiagram
  participant C as CLI / UI
  participant A as API
  participant DB as PostgreSQL
  participant O as Orchestrateur
  participant Q as Valkey
  participant W as worker-core
  participant S as Stockage
  C->>A: POST /cases/{id}/evidence (flux brut)
  A->>S: incoming/ puis store/evidence (SHA-256 au fil de l'eau, 0440)
  A->>DB: preuve + audit
  C->>A: POST /cases/{id}/jobs (profil)
  A->>DB: job pending
  O->>DB: plan (pré-tâches + moteurs du profil ; moteurs indisponibles notés)
  O->>DB: tentative queued (validée avant envoi)
  O->>Q: task.dispatch v1 → flowline:q:worker_core
  W->>Q: task.started v1 → flowline:r:worker_core
  W->>W: sha256sum (ProcessRunner, timeout, rlimits)
  W->>Q: task.result v1 (chemins relatifs)
  O->>S: relecture du staging, empreintes, déplacement vers results/
  O->>DB: artefacts, statut tentative / tâche / job
  C->>A: GET /jobs/{id} (suivi asynchrone)
```

## Flux de la Phase 2 : ingestion et planification en deux étapes

```mermaid
sequenceDiagram
  participant C as CLI / UI
  participant A as API
  participant DB as PostgreSQL
  participant O as Orchestrateur
  participant Q as Valkey
  participant WC as worker-core
  participant WI as worker-ingest
  participant S as Stockage
  C->>A: POST /cases/{id}/jobs (profil, mots de passe d'archive)
  A->>Q: SET NX EX flowline:secret:<ref> (usage unique)
  A->>DB: job pending + référence (jamais la valeur)
  O->>DB: étape 1 : chaîne integrity_check → ingest par preuve
  O->>Q: dispatch integrity_check → worker_core
  WC->>Q: result (sha256sum)
  O->>Q: dispatch ingest (+ référence du secret) → worker_ingest
  WI->>Q: GETDEL flowline:secret:<ref>
  WI->>WI: tmpfs 0600 → sous-processus python -I : identification, extraction sûre
  WI->>Q: result (ingest.json, inventory.jsonl, arbre extracted/)
  O->>DB: résultat en attente sur la tentative (ack)
  O->>S: copie sans suivre de lien, empreintes (hors transaction)
  O->>DB: extraction, inventaire, familles, statut
  O->>DB: étape 2 : moteurs du profil selon les familles de l'inventaire
  O->>S: rétention : suppression de extracted/ si le job réussit
```

Les moteurs d'analyse ne sont planifiés que sur les familles d'artefacts présentes. Un
moteur indisponible rend le job `partial` seulement s'il aurait eu des artefacts à traiter
(ADR-0017). Un fichier non reconnu est signalé, jamais traité (ADR-0014).

**Annulation** : une tâche encore `pending` est annulée immédiatement. Si son message n'a
pas encore été remis, il est retiré de la file (`XDEL`) et la tâche est annulée. Si le
worker l'a déjà reçu, un événement est publié sur `flowline:events:cancel` : le worker tue
le groupe de processus du moteur et renvoie un résultat `cancelled`.

**Reprise** : PostgreSQL est la source de vérité. Après le redémarrage d'un service, ou de
Valkey qui n'est pas persistant, une tentative dont le message ou le worker a disparu passe
en `failed` (`interrupted`). Elle n'est jamais présentée comme réussie. Sa relance est
explicite (ADR-0015).

## Flux de traitement cible

```mermaid
sequenceDiagram
  participant U as CLI / API
  participant O as Orchestrateur
  participant I as worker-ingest
  participant W as worker moteur
  participant S as Stockage
  U->>S: dépôt de la preuve (SHA-256, écriture unique)
  U->>O: création du job (profil)
  O->>I: tâche d'ingestion (+ secret_ref éventuel)
  I->>S: extraction sûre + inventaire
  I-->>O: résultat (inventaire, familles d'artefacts)
  O->>O: plan d'exécution (inventaire x capacités x profil)
  O->>W: tâches moteurs (une par moteur et entrée)
  W->>S: sorties natives (préfixe par tentative)
  W-->>O: résultat (statut, sorties, erreurs typées)
  O->>O: agrégation (succeeded / partial / failed...)
```

1. Identification et validation du type d'entrée, cohérence extension / signature.
2. Calcul des empreintes.
3. Extraction sûre si nécessaire (Phase 2).
4. Inventaire des fichiers, chemins, tailles, types.
5. Identification des familles d'artefacts (`config/artifact_mapping.yaml`).
6. Comparaison avec les capacités déclarées des moteurs (`config/engines.yaml`).
7. Application du profil (`config/profiles.yaml`).
8. Construction d'un plan d'exécution traçable.
9. Exécution selon les dépendances, priorités et limites de concurrence.
10. Agrégation des statuts. Un moteur en échec n'efface jamais les résultats des autres :
    le job est alors `partial`.

## Responsabilités des composants

| Composant | Responsabilité | Ne fait jamais |
|---|---|---|
| API | Validation stricte des entrées, authentification, création des ressources, upload contrôlé | Lire le contenu d'une preuve, exécuter une commande |
| Orchestrateur | Planification, dépendances, priorités, concurrence, relances, agrégation | Contenir une logique propre à un moteur |
| Valkey | Transport des messages (Streams) | Servir de source de vérité |
| PostgreSQL | État des cases, preuves, jobs, tâches, tentatives, artefacts | Stocker un secret d'archive |
| Workers | Exécuter un moteur via son adaptateur sur des entrées en lecture seule | Accéder à la base, au socket Docker ou au réseau externe |
| Stockage | Conserver les objets de façon immuable | Dériver une clé d'un nom provenant d'une preuve |

## Code source

| Module | Rôle |
|---|---|
| `flowline.core.models` | Modèle de domaine |
| `flowline.core.states` | Machine à états et agrégation des statuts |
| `flowline.core.config` | Schéma et chargement de la configuration |
| `flowline.core.messages` | Messages de queue versionnés |
| `flowline.engines.contract` | Contrat commun des adaptateurs |
| `flowline.security.process` | Exécution sûre des processus externes |
| `flowline.core.settings` | Paramètres d'exécution (variables d'environnement, fichiers secrets) |
| `flowline.storage.base` / `.local` | Interface de stockage, disposition logique, backend local en écriture unique |
| `flowline.database` | Tables SQLAlchemy, migrations Alembic, `Repository` |
| `flowline.transport` | Interface de transport, Valkey Streams, implémentation mémoire (tests) |
| `flowline.orchestration` | Planificateur (`planner`) et orchestrateur (`service`) |
| `flowline.worker` | Boucle d'un worker et registre des adaptateurs par worker |
| `flowline.engines.integrity` | Adaptateur `integrity_check` (`sha256sum`) |
| `flowline.auth` | Tokens d'API (génération, hachage, scopes) |
| `flowline.api` / `flowline.cli` | Interfaces |
| `frontend/` | UI légère (HTML et JavaScript sans dépendance) |
