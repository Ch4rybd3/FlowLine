# Décisions d'architecture (ADR)

Chaque décision structurante est consignée ici (format : ADR-0001).

| ADR | Sujet | Statut | Mise en œuvre |
|---|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Consignation des décisions | Acceptée | Phase 0 |
| [0002](0002-stack-and-repository-layout.md) | Stack applicative et structure du dépôt | Acceptée | Phase 0 |
| [0003](0003-job-queue.md) | File de travaux : PostgreSQL + Valkey Streams | Acceptée, partiellement remplacée par 0015 | Phase 1 |
| [0004](0004-queue-message-format.md) | Format des messages de queue et versionnement | Acceptée | Phase 0 (schéma), Phase 1 (transport) |
| [0005](0005-engine-adapter-contract.md) | Contrat des adaptateurs de moteurs | Acceptée | Phase 0 |
| [0006](0006-storage.md) | Stockage local et abstraction multi-backend | Acceptée, disposition remplacée par 0015 | Phase 0 (interface), Phase 1 (local) |
| [0007](0007-worker-isolation.md) | Isolation des workers, conteneurs éphémères | Acceptée | Phase 0 (base), Phases 2-5 |
| [0008](0008-persistence-and-migrations.md) | Persistance et migrations | Acceptée | Phase 1 |
| [0009](0009-secrets-handling.md) | Secrets transmis aux workers | Acceptée | Phase 2 |
| [0010](0010-frontend.md) | Frontend minimal | Acceptée | Phase 1 |
| [0011](0011-ingestion-limits.md) | Limites d'ingestion par défaut | Acceptée | Phase 0 (config), Phase 2 |
| [0012](0012-retention-and-cleanup.md) | Rétention et nettoyage | Acceptée | Phase 0 (config), Phase 1-2 |
| [0013](0013-engine-versions-offline-symbols.md) | Versions des moteurs, mode offline, symboles Volatility | Acceptée | Phases 3-5 |
| [0014](0014-no-custom-parsers.md) | Aucun parseur maison | Acceptée | Toutes phases |
| [0015](0015-phase1-runtime-storage-and-messaging.md) | Disposition v2, staging, flux de résultats par worker | Acceptée | Phase 1 |
| [0016](0016-api-authentication.md) | Authentification et autorisation de l'API | Acceptée | Phase 1 |
| [0017](0017-ingestion-and-two-stage-planning.md) | Ingestion des preuves et planification en deux étapes | Acceptée | Phase 2 |
| [0018](0018-trusted-import-from-staging.md) | Import des sorties par copie et parcours par descripteurs | Acceptée | Phase 2 |
| [0019](0019-plaso-integration.md) | Intégration de Plaso : arbre extrait complet, image officielle, pilote | Acceptée | Phase 3 |

Une ADR acceptée n'est pas réécrite : une nouvelle ADR la remplace (statut « Remplacée par »).
