# Stratégie de tests

| Catégorie | Dossier | Contenu | Exécution |
|---|---|---|---|
| Unitaires | `tests/unit/` | Modèle, états, configuration, messages, disposition du stockage, API, CLI | `uv run pytest` |
| Sécurité | `tests/security/` (marqueur `security`) | Exécuteur de processus, contrat des adaptateurs, configuration hostile | `uv run pytest -m security` |
| Contrat des adaptateurs | `tests/security/test_engine_contract.py` puis un fichier par moteur | Comportement commun : succès, partiel, timeout, annulation, entrées invalides | `uv run pytest` |
| Intégration | `tests/integration/` (marqueur `integration`) | Base, queue, workers réels (Phase 1+) | CI, job dédié |
| Déploiement | `scripts/verify_deployment.sh` | Propriétés de sécurité vérifiées sur la stack démarrée | CI, job `deployment` |
| Bout en bout | `tests/e2e/` (Phase 3+) | Jeux de données de test documentés | CI |

## Règles

- **Pas de faux résultats de moteur.** Les fixtures de `tests/fixtures/` sont synthétiques
  et annoncées comme telles. Une sortie réelle de moteur sera stockée avec sa provenance
  (moteur, version, commande).
- Les tests de contrat utilisent un **adaptateur synthétique** (`SyntheticAdapter`) qui lance
  de courts scripts Python. Il valide le contrat, pas un moteur réel.
- Chaque fonctionnalité couvre, quand c'est pertinent : entrées valides, invalides, vides,
  volumineuses, tronquées et hostiles ; timeout ; code retour non nul ; annulation ; résultat
  partiel ; absence de fuite de secrets.
- Un critère d'acceptation n'est jamais déclaré satisfait sans test ou vérification
  reproductible.

## Couverture actuelle (Phase 0)

Les tests couvrent les modules implémentés. La commande `uv run pytest --cov=flowline`
affiche la couverture. Aucun seuil n'est imposé tant que le code est essentiellement
structurel.
