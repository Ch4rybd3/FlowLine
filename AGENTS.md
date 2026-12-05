# AGENTS.md — Instructions permanentes pour les agents de développement

## 1. Rôle de ce fichier et ordre de priorité

Ce fichier définit les règles permanentes de développement du projet. Il doit être lu intégralement avant toute intervention.

Le cahier des charges fonctionnel et technique se trouve dans `requirements/CAHIER_DES_CHARGES.md`. Il constitue la source de vérité pour le périmètre, les exigences, les phases, les contraintes et les critères d'acceptation.

En cas de contradiction :
1. Les exigences de sécurité et de préservation des preuves priment.
2. Le cahier des charges définit le comportement attendu du produit.
3. Ce fichier définit les pratiques de développement et les garde-fous.
4. Les décisions d'architecture documentées (ADR) précisent les choix techniques validés.

Ne jamais considérer une suggestion ponctuelle, un commentaire de code ou une hypothèse comme une modification implicite du cahier des charges.

## 2. Première action obligatoire

Avant de coder :
1. Lire intégralement `AGENTS.md`.
2. Lire intégralement `requirements/CAHIER_DES_CHARGES.md`.
3. Examiner l'état réel du dépôt et les fichiers existants.
4. Identifier la phase et les critères d'acceptation concernés.
5. Présenter un plan court des changements envisagés lorsque la tâche est structurante.
6. Signaler toute ambiguïté, contradiction, dépendance indisponible ou risque de sécurité avant de prendre une décision irréversible.

Ne pas générer l'intégralité du produit en une seule opération. Avancer par phases et incréments vérifiables.

## 3. Principes d'architecture non négociables

- Le pipeline doit rester autonome et indépendant de toute application externe de gestion de cas.
- Une future intégration avec DFIR-IRIS ou une autre application doit passer par l'API documentée, jamais par un couplage interne.
- Séparer clairement Control Plane, Processing Plane et Storage Plane.
- L'API, l'orchestrateur et la file de travaux ne doivent pas contenir de logique spécifique aux outils forensic.
- Chaque moteur est intégré via un adaptateur respectant un contrat commun.
- L'orchestrateur sélectionne les moteurs à partir de l'inventaire d'artefacts, des profils et de la configuration.
- Les workers sont indépendants et ne partagent pas inutilement leurs dépendances.
- Volatility 2.6 et Volatility 3 doivent rester isolés dans des environnements distincts.
- Les outils externes spécialisés doivent être encapsulés derrière des adaptateurs.
- Les sorties natives des moteurs sont toujours conservées. La normalisation ne doit jamais les remplacer.
- Toute décision structurante doit être consignée dans un ADR sous `docs/decisions/`.

## 4. Sécurité et traitement des preuves

Toute preuve est une donnée hostile par défaut, même si elle provient d'un outil de collecte connu.

Interdictions et obligations :
- Aucun worker de parsing ne fonctionne en mode privilégié.
- Aucun worker ne reçoit le socket Docker ou un accès équivalent au daemon.
- Les workers fonctionnent avec un utilisateur non-root.
- Les preuves sources sont accessibles en lecture seule.
- Ne jamais monter une image disque en écriture.
- Ne jamais exécuter un programme, script, macro ou contenu provenant d'une preuve.
- Ne jamais faire confiance aux noms, chemins, liens symboliques, métadonnées ou tailles déclarés dans une archive.
- Protéger l'extraction contre Zip Slip, path traversal, symlinks malveillants, hardlinks, archives imbriquées, bombes de décompression, fichiers spéciaux et noms malformés.
- Appliquer des limites configurables de taille, profondeur, nombre de fichiers, CPU, mémoire, processus, espace disque et durée.
- Utiliser des timeouts sur tous les processus externes et gérer proprement les arrêts forcés.
- Utiliser des appels de processus sans interpolation shell dangereuse. Valider strictement arguments, chemins et identifiants.
- Ne transmettre à chaque worker que les fichiers et secrets nécessaires à sa tâche.
- Isoler le réseau des moteurs. Aucun accès réseau sortant ne doit être accordé par défaut à un moteur de parsing.
- Activer seccomp et AppArmor ou des protections équivalentes lorsque disponibles.
- Ne jamais journaliser un mot de passe d'archive, token, clé API ou secret.
- Ne jamais stocker en clair les mots de passe d'archives dans la base de données.
- Ne jamais placer un secret dans les arguments visibles d'un processus. Utiliser un mécanisme de transmission protégé et des fichiers temporaires à permissions restrictives lorsque nécessaire, puis les supprimer.
- Les résultats d'analyse sont des données non fiables : ne jamais les exécuter ni les interpréter comme du code ou du HTML actif.
- Calculer et conserver les empreintes SHA-256 des éléments pertinents, ainsi que leur provenance et leur chaîne de traitement.
- Toute erreur, interruption, limite atteinte ou analyse partielle doit être traçable.
- Ne pas exposer l'API sur Internet par défaut. Une exposition éventuelle passe par une configuration explicite et un reverse proxy HTTPS correctement configuré.

Les limites de sécurité doivent être appliquées dans le code et dans le déploiement. Une simple mention dans la documentation n'est pas suffisante.

## 5. Règles de code

- Langue du code, des identifiants, des commentaires techniques et des messages de commit : anglais.
- Documentation utilisateur et architecture : français ou anglais cohérent, mais conserver une langue uniforme par document.
- Utiliser des noms explicites, des types lorsque cela améliore la robustesse, et des interfaces clairement définies.
- Favoriser une architecture modulaire, testable et explicite.
- Éviter les abstractions prématurées et les dépendances inutiles.
- Épingler les versions des dépendances et des images lorsqu'un comportement reproductible l'exige.
- Ne pas introduire de dépendance lourde sans justification documentée.
- Ne pas masquer les erreurs. Utiliser des exceptions typées et des logs structurés.
- Ne pas ajouter de secrets, données de preuve, résultats d'analyse ou fichiers locaux au dépôt.
- Ne pas effectuer de réécriture globale sans justification et plan de migration.
- Ne pas inventer une option ou une capacité d'un moteur : vérifier sa version et sa documentation.
- Préserver les codes de retour, stdout, stderr, durée, version et paramètres effectifs des moteurs, en excluant les secrets.
- Ne jamais annoncer une fonctionnalité comme opérationnelle sans test réel correspondant.

## 6. Contrat d'intégration des moteurs

Chaque moteur doit être intégré au moyen d'un adaptateur homogène qui expose au minimum :
- Identifiant et nom du moteur.
- Version détectée et informations de provenance.
- Disponibilité et état de santé.
- Capacités, formats et types d'artefacts pris en charge.
- Prérequis et validation des entrées.
- Construction structurée de la commande ou de l'appel.
- Répertoire de travail et environnement isolés.
- Timeout et limites de ressources.
- Exécution et suivi du processus.
- Code de retour, stdout et stderr nettoyés des secrets.
- Inventaire des fichiers produits.
- État final : success, partial, failed, cancelled ou timeout.
- Métadonnées et erreurs exploitables par l'orchestrateur.

Les spécificités d'un moteur restent dans son adaptateur ou son worker, jamais dans le cœur de l'orchestrateur.

## 7. Preuves, résultats et traçabilité

- Ne jamais modifier la preuve source.
- Distinguer les fichiers originaux, les copies de travail, les extractions et les résultats.
- Enregistrer les empreintes, tailles, dates d'ingestion, provenance, paramètres d'analyse et versions des outils.
- Conserver les sorties natives sans les réécrire.
- Toute normalisation doit être additive, versionnée et traçable jusqu'à la sortie native d'origine.
- Conserver les timestamps bruts, la précision, le fuseau horaire lorsqu'il est connu et la source du timestamp.
- Toute déduplication éventuelle ne concerne que les résultats normalisés et doit conserver les références vers les événements sources.
- Ne pas présenter une analyse partielle comme complète.

## 8. Tests obligatoires

Pour chaque fonctionnalité, ajouter des tests adaptés parmi :
- Tests unitaires.
- Tests d'intégration.
- Tests de contrat des adaptateurs.
- Tests de bout en bout.
- Tests de sécurité.
- Tests de régression.

Tester systématiquement, selon la pertinence :
- Entrées valides et invalides.
- Fichiers vides, volumineux, tronqués ou malformés.
- Archives chiffrées, mauvais mots de passe et archives hostiles.
- Traversées de chemins, liens symboliques et bombes de décompression.
- Timeout, crash, code retour non nul et arrêt utilisateur.
- Résultats partiels et erreurs d'un seul moteur.
- Redémarrage des services et reprise des jobs.
- Permissions et isolation des workers.
- Absence de fuite de secrets dans logs, DB et arguments de processus.

Ne pas fabriquer de résultats de test présentés comme issus d'un moteur réel. Les fixtures synthétiques doivent être identifiées comme telles.

## 9. Documentation obligatoire

Toute modification fonctionnelle ou technique doit mettre à jour la documentation concernée dans le même incrément.

Maintenir au minimum :
- Architecture & Developer Documentation.
- User Documentation.
- Tool Reference.

La documentation est écrite en Markdown et publiée avec MkDocs. La CI doit vérifier sa construction.

Règles :
- Une nouvelle API met à jour OpenAPI et les exemples.
- Un nouveau moteur reçoit sa fiche de référence.
- Une modification d'architecture met à jour les diagrammes et, si nécessaire, un ADR.
- Une nouvelle option de configuration est documentée avec sa valeur par défaut, ses limites et ses implications de sécurité.
- Les procédures d'installation doivent être testées sur un environnement vierge.

## 10. Méthode de travail

Pour chaque tâche :
1. Comprendre la demande et les exigences liées.
2. Identifier la phase et les dépendances.
3. Proposer un plan proportionné.
4. Implémenter un incrément limité.
5. Ajouter ou adapter les tests.
6. Exécuter les tests pertinents et rapporter les résultats exacts.
7. Mettre à jour la documentation.
8. Résumer les fichiers modifiés, décisions, tests, limites et prochaines étapes.

Ne pas commencer une phase ultérieure si les prérequis essentiels de la phase courante ne sont pas validés, sauf décision explicitement documentée.

## 11. Cahier des charges privé

Le dossier `requirements/` est volontairement exclu de Git. Il contient le cahier des charges fourni à l'agent de développement et ne doit jamais être ajouté au dépôt distant.

- Ne pas supprimer, déplacer ou renommer ce dossier.
- Ne pas modifier le cahier des charges sans demande explicite de l'utilisateur.
- Ne pas tenter de contourner son exclusion Git.
- Le contenu du cahier des charges doit guider le développement localement, mais ne doit pas être commité.
- Si le cahier des charges est absent, arrêter les changements structurants et demander à l'utilisateur de le restaurer.

## 12. Définition de terminé

Une tâche n'est terminée que lorsque :
- Le comportement demandé est implémenté.
- Les tests pertinents passent, ou les échecs connus sont explicitement rapportés.
- Les contrôles de sécurité pertinents sont appliqués.
- La documentation est à jour.
- Aucun secret, élément de preuve ou résultat local n'est ajouté au dépôt.
- Les limites et éléments non réalisés sont clairement indiqués.

## 13. Repères pratiques du dépôt

Commandes de référence (détails dans `docs/developer-guide/`) :
- `./scripts/ci.sh` : contrôle qualité complet, identique à la CI (lint, types, tests,
  configuration, documentation).
- `uv run python scripts/gen_config_reference.py` : régénère la référence de configuration
  après toute modification de `backend/flowline/core/config.py`.
- `./scripts/verify_deployment.sh` : vérifie les propriétés de sécurité sur une stack démarrée.
- Exécution de processus externes : uniquement via `flowline.security.process.ProcessRunner`.
- Nouveaux moteurs : adaptateur `flowline.engines.contract.EngineAdapter`, déclaration dans
  `config/engines.yaml` avec un `integration_status` honnête, fiche sous `docs/engines/`.
