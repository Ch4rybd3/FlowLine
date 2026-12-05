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
    WI[worker-ingest]
    WP[worker-plaso]
    WS[worker-specialized]
    WV2[worker-volatility2]
    WV3[worker-volatility3]
    WW[worker-webhistory]
  end
  subgraph SP[Storage Plane]
    EV[(Preuves originales\nlecture seule)]
    WK[(Espaces de travail\npar tentative)]
    RS[(Résultats natifs\nimmuables)]
  end
  Q -. file par worker .-> PP
  PP -. résultats .-> Q
  PP -- lecture seule --> EV
  PP -- écriture --> WK
  PP -- écriture --> RS
```

!!! note "État"
    En Phase 0 seuls PostgreSQL, Valkey et une API squelette sont déployés. Les workers
    figurent ici comme **cible** et seront ajoutés phase par phase.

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
aussi dans un worker dédié (`worker-ingest`), jamais dans l'API.

### Storage Plane

Stockage d'objets en écriture unique, organisé par une disposition logique versionnée
(ADR-0006). Les preuves originales sont montées en lecture seule dans les workers. Chaque
tentative écrit sous son propre préfixe : une relance ne peut pas écraser une tentative
précédente.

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
| `flowline.storage.base` | Interface de stockage et disposition logique |
| `flowline.api` / `flowline.cli` | Interfaces |
