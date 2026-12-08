# FlowLine

FlowLine est un pipeline de traitement forensic numérique (DFIR) **autonome**, modulaire et
sécurisé. Il reçoit des collectes et des supports (archives, images disque, images mémoire),
les inventorie, sélectionne les moteurs d'analyse adaptés, exécute les analyses de façon
asynchrone et conserve les sorties natives avec leur provenance.

FlowLine fonctionne seul. Une intégration avec un outil de gestion de cas (par exemple
DFIR-IRIS) passera uniquement par son API REST documentée.

## État du projet

!!! warning "Phase 2 : ingestion et inventaire"
    La plateforme gère des investigations, reçoit des preuves, vérifie leur intégrité,
    identifie leur format, extrait les archives de façon sûre (dont chiffrées) et dresse
    l'inventaire des artefacts. **Aucun moteur d'analyse forensic n'est encore intégré.** Un
    profil qui en demande produit un job `partial` si l'inventaire contient des artefacts
    qu'ils auraient traités. Ce tableau indique honnêtement ce qui existe.

| Élément | État | Vérification |
|---|---|---|
| Architecture, ADR (0001 à 0019), modèle de menace | Rédigés | Revue humaine |
| Modèle de domaine, machine à états | Implémentés | Tests unitaires |
| Persistance PostgreSQL et migrations Alembic | Implémentées | Tests d'intégration (PostgreSQL réel) |
| API REST v1 authentifiée (tokens à scopes, audit, limites) | Implémentée | Tests de sécurité et fonctionnels, `e2e.sh` |
| Dépôt de preuves (flux, SHA-256, écriture unique en lecture seule) | Implémenté | Tests, `e2e.sh` |
| Orchestrateur (plan, dépendances, priorités, concurrence, annulation, relance, reprise) | Implémenté, instance unique | Tests fonctionnels, `e2e.sh` |
| Transport Valkey Streams, ACL par composant | Implémenté | Tests d'intégration, `verify_deployment.sh` |
| Worker `worker-core` : contrôle d'intégrité `sha256sum` | Implémenté | Tests (vrai `sha256sum`), `e2e.sh` |
| CLI client et administration | Implémentée | Tests fonctionnels |
| UI légère (`/ui/`) | Implémentée | CSP testée ; pas de test navigateur automatisé |
| Health / readiness | Implémentés | Tests, `verify_deployment.sh` |
| Ingestion : détection de format, extraction sûre (zip, 7z, tar, gzip, xz, bzip2), archives chiffrées, inventaire, familles d'artefacts, fichiers non reconnus signalés | Implémentée (`worker-ingest`) | Tests sur archives hostiles synthétiques, tests fonctionnels, `e2e.sh` ; collecte UAC réelle (tar de 5,2 Go, 22 741 entrées) ; pas encore de collecte KAPE |
| Planification en deux étapes selon l'inventaire, rétention des fichiers extraits | Implémentée | Tests fonctionnels |
| Plaso 20261027 (`worker-plaso`) : arbre extrait complet, stockage `.plaso`, exports JSONL et CSV | Intégré (ADR-0019) | Tests avec outils synthétiques ; vrai Plaso sur un jeu de données connu dans `e2e.sh` (événements attendus vérifiés) ; UAC_RESULT |
| Outils spécialisés, Volatility, images disque | **Phases 4 à 6** | — |
| Normalisation, rapports | **Phase 7** | — |

## Trois ensembles documentaires

- **Architecture & développement** : fonctionnement interne, décisions, contrats, sécurité.
- **Documentation utilisateur** : installation, configuration, utilisation.
- **Référence des outils** : une fiche par outil intégré (`sha256sum` pour l'intégrité, `ingest` pour l'extraction, Plaso).
