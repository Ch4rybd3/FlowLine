# ADR-0002 : Stack applicative et structure du dépôt

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Le Control Plane et le code commun des workers ont besoin d'un langage bien outillé pour
la validation stricte, l'API REST et l'appel de processus. Les adaptateurs autour de
Volatility doivent être écrits en Python (§3.4). Le cahier des charges suggère FastAPI.

## Options examinées

| Option | Pour | Contre |
|---|---|---|
| Python 3.12 + FastAPI + Pydantic v2 | Écosystème DFIR Python, validation stricte, OpenAPI généré, adaptateurs Volatility natifs | Performance brute moindre (sans impact : le travail lourd est dans les moteurs) |
| Go | Binaire statique, performances | Réécriture des intégrations Volatility, écosystème DFIR moins riche |
| Python + Django | Admin intégré | Plus lourd, ORM et admin couplés, moins adapté à une API pure |

## Décision

- **Python 3.12**, **FastAPI**, **Pydantic v2**, **Typer** (CLI), **PyYAML** (`safe_load`
  uniquement), **uv** pour la gestion et le verrouillage des dépendances (`uv.lock`).
- Qualité : `ruff` (dont les règles de sécurité `S`), `mypy --strict`, `pytest`.
- Package unique `flowline`, situé dans `backend/flowline/` : ce découpage respecte
  l'arborescence cible (`backend/api`, `backend/core`, …) et garde des imports propres
  (`flowline.core`, …). Les sous-packages `queue`, `orchestration`, `ingestion`,
  `inventory`, `normalization` et `reporting` seront créés à leur phase.
- Les workers embarquent le package `flowline` **sans** les dépendances du Control Plane
  (FastAPI, base de données). Cette séparation par groupes de dépendances sera faite en
  Phase 3. Un worker Volatility 2 exécute Volatility (Python 2.7) comme **processus externe**
  depuis un runtime Python 3 : les deux interpréteurs ne partagent aucune dépendance.

## Conséquences

Une seule base de code pour le contrat, les messages et le modèle, garantissant la
cohérence entre plans. Python 3.12 est imposé dans les images ; Python 3.13+ sera évalué
plus tard.

## Risques

Une dépendance du Control Plane qui fuirait vers une image de worker. Mitigation : groupes
de dépendances séparés, et test d'import dans chaque image de worker.

## Réévaluation

Fin de support de Python 3.12 (octobre 2028), ou besoin de performances non couvert.
