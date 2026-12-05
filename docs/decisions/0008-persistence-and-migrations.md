# ADR-0008 : Persistance et stratégie de migrations

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Il faut persister les investigations, preuves, jobs, tâches, tentatives et artefacts, avec
transactions, verrouillage pour l'ordonnanceur et reprise après redémarrage.

## Options examinées

| Option | Commentaire |
|---|---|
| **PostgreSQL** | Transactions robustes, `SELECT … FOR UPDATE SKIP LOCKED` pour l'ordonnanceur, JSONB pour les métadonnées extensibles |
| SQLite | Simple, mais concurrence d'écriture limitée entre l'API et l'orchestrateur |

| ORM / accès | Commentaire |
|---|---|
| **SQLAlchemy 2 + Alembic** | Standard, typé, migrations versionnées et revues |
| SQLModel | Couplage Pydantic/ORM pratique mais moins mûr pour les migrations complexes |
| SQL brut | Contrôle total, mais coût de maintenance |

## Décision

- **PostgreSQL 17** (image épinglée par digest), **SQLAlchemy 2** (style typé), **Alembic**.
- Les modèles de domaine Pydantic (`flowline.core.models`) restent la référence. Le mapping
  ORM est séparé (`flowline.database`), avec des tests qui vérifient qu'aucun champ ne se perd.
- Les migrations sont **versionnées dans le dépôt**, jamais générées automatiquement en
  production. Chacune est revue et testée par un aller-retour (upgrade / downgrade) sur une
  base vierge en CI.
- Les tentatives et les artefacts ne sont jamais mis à jour de façon destructive, hormis la
  finalisation d'une tentative en cours.
- Aucun secret d'archive en base (ADR-0009). Les tokens d'API sont stockés hachés.

## Conséquences

Les tests d'intégration ont besoin d'un PostgreSQL : en CI, un service conteneur.

## Réévaluation

Si une volumétrie (tentatives, événements) dépasse ce qu'une instance unique supporte.
