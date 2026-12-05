# ADR-0012 : Stratégie de rétention et de nettoyage

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Les espaces de travail (extractions, scratch) consomment beaucoup de disque. Les preuves et
sorties natives ont une valeur probante. Les secrets temporaires doivent disparaître au plus
vite.

## Décision

| Catégorie | Politique |
|---|---|
| Secrets temporaires | Supprimés dès l'usage (`finally`), y compris en erreur et à l'annulation ; TTL côté Valkey |
| Répertoire de travail d'une tentative | Supprimé à la fin de la tentative |
| Extractions d'ingestion | `storage.retention.work_cleanup` : `on_job_success` par défaut (conservées pour diagnostic en cas d'échec), `on_job_completion`, ou `manual` |
| Preuves originales, sorties natives, inventaires, métadonnées | **Jamais purgés implicitement**. Purge explicite par un administrateur, auditée, au niveau du case entier |
| Résultats après clôture d'un case | `results_retention_days` : `null` par défaut (pas de purge automatique) |

- Chaque nettoyage est journalisé (quoi, quand, pourquoi, quel volume).
- La purge d'un case sera une opération `admin` de l'API, avec confirmation, et laissera une
  trace d'audit (empreintes des objets supprimés).

## Conséquences

L'espace disque doit être surveillé par l'opérateur. Un indicateur sera exposé en Phase 8.

## Réévaluation

À la mise en place du monitoring (Phase 8) ou d'exigences légales de conservation.
