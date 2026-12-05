# ADR-0005 : Contrat des adaptateurs de moteurs

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

L'orchestrateur ne doit contenir aucune branche propre à un outil (§4.4). Les moteurs sont
hétérogènes : binaires .NET, Rust, Python 3, Python 2.7.

## Options examinées

1. Interface minimale (`run(inputs) -> outputs`) : chaque adaptateur réimplémente timeout,
   capture et masquage, avec un risque d'incohérence et d'oubli de sécurité.
2. **Classe de base avec méthode-patron** : l'adaptateur fournit les points spécifiques
   (version, capacités, construction de l'invocation, interprétation) et la base impose la
   séquence et les contrôles.
3. Description déclarative pure (YAML de commandes) : rejetée, car proche des « commandes
   shell arbitraires » interdites dans les profils.

## Décision

Option 2, implémentée dans `flowline.engines.contract` (voir
[Contrat des moteurs](../architecture/engine-contract.md)). Points structurants :

- Les paramètres d'un moteur sont **déclarés avec leur type** dans ses capacités. Tout autre
  paramètre est refusé.
- L'exécution passe obligatoirement par `ProcessRunner` (pas de shell, timeout, kill du
  groupe, rlimits, capture plafonnée, masquage). Un moteur appelé en bibliothèque (par
  exemple Volatility 3) le sera quand même via un **processus enfant**, pour conserver timeout
  et isolation.
- Statut final selon le vocabulaire d'AGENTS.md : `success`, `partial`, `failed`,
  `cancelled`, `timeout`. Correspondance explicite avec les statuts de tâche.
- `config/engines.yaml` déclare les moteurs côté orchestrateur. Au démarrage, chaque worker
  publiera les capacités et la version réelles de ses adaptateurs (Phase 3). Une divergence
  avec la configuration rend le moteur indisponible.

## Conséquences

Ajouter un moteur ne touche ni l'orchestrateur ni l'API. Les tests de contrat sont
réutilisables pour chaque adaptateur.

## Risques

Un moteur dont la sémantique de code retour est atypique (par exemple 1 = « détections
trouvées »). Mitigation : `interpret()` surchargeable, documenté dans la fiche du moteur.

## Réévaluation

Au premier moteur dont le cycle de vie ne tient pas dans un processus (service persistant).
