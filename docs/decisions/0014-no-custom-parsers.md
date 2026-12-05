# ADR-0014 : Aucun parseur maison

- **Statut** : Acceptée
- **Date** : 2026-12-05
- **Origine** : décision du propriétaire du projet

## Contexte

Le cahier des charges (§3.1) prévoit la possibilité de parseurs Plaso personnalisés « si
nécessaire ». Le propriétaire du projet souhaite que la plateforme reste aussi conforme que
possible aux outils reconnus et qu'aucun traitement ne soit inventé.

## Décision

1. FlowLine **n'implémente aucun parseur d'artefact forensic**. Seuls les moteurs listés
   dans le cahier des charges (§3) sont utilisés, dans leurs versions officielles : Plaso,
   Volatility 2.6 et 3, forensic-webhistory, et les outils spécialisés Windows du §3.6.
2. **Aucun parseur Plaso personnalisé** n'est développé. Seuls les parseurs natifs de la
   version de Plaso retenue sont utilisés.
3. **Un fichier non reconnu n'est pas traité.** Il figure dans l'inventaire et dans le
   rapport du job avec le statut `unrecognized` (chemin, taille, SHA-256, signature
   observée). Aucun traitement de repli n'est tenté.
4. Un fichier reconnu dont aucun moteur activé ne prend en charge la famille apparaît
   comme `no_engine_available`, avec la liste des moteurs qui le traiteraient s'ils étaient
   activés.

Ce que FlowLine fait lui-même, et qui **n'est pas** de l'analyse forensic :

- calcul et vérification d'empreintes (SHA-256), avec l'outil standard `sha256sum` ;
- extraction sûre des archives de collecte (Phase 2), avec des bibliothèques reconnues ;
- **identification** des fichiers pour l'inventaire : chemin et signature en début de fichier
  (`config/artifact_mapping.yaml`). L'identification sert uniquement à choisir un moteur :
  le contenu n'est jamais interprété ;
- orchestration de Volatility (inventaire des plugins, exécution parallèle, §3.4), qui ne
  parse rien elle-même et appelle Volatility ;
- normalisation (Phase 7) des **sorties des moteurs officiels**, jamais des preuves. Elle est
  additive et traçable jusqu'à la sortie native.

## Conséquences

- La couverture d'artefacts est exactement celle des moteurs officiels. Un artefact non
  couvert reste visible comme `unrecognized` ou `no_engine_available`, au lieu d'être
  traité approximativement.
- Le §3.1 « parseurs personnalisés » est hors périmètre tant que cette ADR n'est pas
  remplacée.

## Réévaluation

Uniquement sur décision explicite du propriétaire du projet.
