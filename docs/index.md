# FlowLine

FlowLine est un pipeline de traitement forensic numérique (DFIR) **autonome**, modulaire et
sécurisé. Il reçoit des collectes et des supports (archives, images disque, images mémoire),
les inventorie, sélectionne les moteurs d'analyse adaptés, exécute les analyses de façon
asynchrone et conserve les sorties natives avec leur provenance.

FlowLine fonctionne seul. Une intégration avec un outil de gestion de cas (par exemple
DFIR-IRIS) passera uniquement par son API REST documentée.

## État du projet

!!! warning "Phase 0 : fondations"
    Le projet est en **Phase 0**. **Aucun moteur forensic n'est intégré** et aucune preuve
    ne peut encore être traitée. Ce tableau indique honnêtement ce qui existe.

| Élément | État | Vérification |
|---|---|---|
| Architecture, ADR, modèle de menace | Rédigés | Revue humaine |
| Modèle de domaine (cases, preuves, jobs, tâches, tentatives, artefacts) | Implémenté, sans persistance | Tests unitaires |
| Machine à états des jobs et tâches | Implémentée | Tests unitaires |
| Configuration YAML validée | Implémentée | Tests unitaires et de sécurité |
| Contrat des adaptateurs de moteurs | Implémenté | Tests de contrat (adaptateur synthétique) |
| Exécution sûre des processus externes | Implémentée | Tests de sécurité |
| Format des messages de queue (v1) | Implémenté, sans transport | Tests unitaires |
| Docker Compose (base, queue, API squelette) | Implémenté | `scripts/verify_deployment.sh` |
| API REST : endpoint `health` uniquement | Squelette | Tests unitaires |
| CLI : `config validate`, `engines list`, `version` | Implémentée | Tests unitaires |
| Persistance, orchestrateur, authentification API | **Phase 1** | — |
| Ingestion, extraction sûre, inventaire | **Phase 2** | — |
| Plaso, outils spécialisés, Volatility, images disque | **Phases 3 à 6** | — |
| Normalisation, rapports | **Phase 7** | — |

## Trois ensembles documentaires

- **Architecture & développement** : fonctionnement interne, décisions, contrats, sécurité.
- **Documentation utilisateur** : installation, configuration, utilisation.
- **Référence des outils** : une fiche par moteur intégré (aucun pour l'instant).
