# Stratégie de tests

| Catégorie | Dossier | Contenu | Exécution |
|---|---|---|---|
| Unitaires | `tests/unit/` | Modèle, états, configuration, messages, disposition du stockage, réglages, API, CLI, documentation générée à jour | `uv run pytest` |
| Sécurité | `tests/security/` (marqueur `security`) | Exécuteur de processus, contrat des adaptateurs, configuration hostile, stockage local, API (authentification de chaque route, scopes, téléversements hostiles, débit, fuites de secrets), journaux | `uv run pytest -m security` |
| Fonctionnels | `tests/functional/` | API, orchestrateur et worker **réels** dans un même processus (`tests/platform.py`), sur SQLite et un transport en mémoire. Le vrai `sha256sum` est exécuté. Succès, preuve altérée, profils avec moteurs indisponibles, annulation (avant planification, en file, en cours), relance, redémarrage, message perdu, crash du worker, résultat forgé, erreurs de queue, CLI de bout en bout. | `uv run pytest` |
| Contrat des adaptateurs | `tests/security/test_engine_contract.py` puis un fichier par moteur | Comportement commun : succès, partiel, timeout, annulation, entrées invalides | `uv run pytest` |
| Intégration | `tests/integration/` (marqueur `integration`) | Valkey réel (cycle de vie des messages, retrait, messages supprimés en attente, pub/sub, erreurs sans secret) et PostgreSQL réel (migrations aller-retour, schéma identique aux modèles, pipeline complet) | `./scripts/integration.sh` (conteneurs jetables), inclus dans `scripts/ci.sh` |
| Plaso (adaptateur et pipeline) | `tests/security/test_plaso_adapter.py`, `tests/functional/test_plaso_pipeline.py` | Vrai adaptateur et vrai pilote (`flowline.plaso.run`) avec des outils Plaso **synthétiques** (`tests/fixtures/fake_plaso`, qui ne font que lister les fichiers reçus) : arbre extrait complet transmis, sortie natives, `filestat` exclu, pas de déduplication, échecs, export manquant, avertissements, timeout, environnement minimal, paramètres refusés, entrées hors de `extracted/` refusées, relance après purge. | `uv run pytest` |
| Plaso réel | `scripts/e2e.sh` | Vrai Plaso 20261027 sur la stack déployée, avec un jeu de données synthétique au contenu connu : les 9 événements attendus sont vérifiés dans l'export JSONL téléchargé, avec son SHA-256. | `./scripts/e2e.sh` (stack démarrée) |
| Collectes réelles (facultatif) | `tests/functional/test_real_archives.py` | Extraction d'une vraie collecte (UAC, KAPE…) avec les limites par défaut : statut, statistiques, problèmes. Ignoré sans `FLOWLINE_TEST_ARCHIVES_DIR`. Les preuves restent **hors du dépôt** ; le test refuse un chemin dans le dépôt. Validé sur une collecte UAC réelle (tar de 5,2 Go). | `FLOWLINE_TEST_ARCHIVES_DIR=<dossier ou archive> uv run pytest tests/functional/test_real_archives.py -s --basetemp=<disque avec de la place>` |
| Déploiement | `scripts/verify_deployment.sh` | Propriétés de sécurité vérifiées sur la stack démarrée | CI, job `deployment` |
| Bout en bout | `scripts/e2e.sh` | Critères de sortie de la Phase 1 sur la stack déployée (données synthétiques). Jeux de données de référence des moteurs : Phase 3+. | CI, job `deployment` |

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

## Couverture

La commande `uv run pytest --cov=flowline` affiche la couverture. Aucun seuil n'est imposé
pour l'instant. Les chemins non couverts par les tests en processus (connexion Valkey et
PostgreSQL réelle, points d'entrée des services) le sont par les tests d'intégration et
par `scripts/e2e.sh`.

## Limites connues des tests

- L'UI n'a pas de test navigateur automatisé : sa CSP et son service par l'API sont
  testés, et son code est relu (affichage par `textContent` uniquement).
- La plateforme en processus utilise un transport mémoire. La sémantique propre à Valkey
  est couverte par `tests/integration/`.
