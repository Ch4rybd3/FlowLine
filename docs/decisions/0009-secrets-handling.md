# ADR-0009 : Gestion des secrets transmis aux workers

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Les archives peuvent être protégées par mot de passe (§5.3). Le secret ne doit jamais
apparaître en base, dans les logs, les traces, les rapports, les événements ou les arguments
de processus. Il doit avoir une durée de vie courte et une portée limitée.

## Options examinées

1. Stocker le secret chiffré en base : il persiste, et sa clé de chiffrement doit être gérée
   par l'orchestrateur. Rejeté (§5.3 : « jamais dans les métadonnées du job »).
2. Passer le secret dans le message de tâche : il transite par le stream, en clair, et reste
   visible dans l'historique du stream. Rejeté.
3. **Référence opaque à usage unique** vers une entrée éphémère en mémoire, accessible
   seulement à l'émetteur et au consommateur légitimes.

## Décision

1. Saisie : la CLI lit le mot de passe sur l'entrée standard sans écho (`getpass`) ou depuis
   un fichier `0600` ; **jamais en argument**. L'API le reçoit dans le corps d'une requête
   (HTTPS ou boucle locale), sur un endpoint dont le corps n'est jamais journalisé.
2. L'API génère `secret_ref = "sec_" + 256 bits aléatoires (base64url)` et écrit le secret
   dans Valkey sous `flowline:secret:<ref>`, avec TTL `security.secrets.archive_secret_ttl_seconds`
   (1 h par défaut). Valkey ne persiste rien sur disque (ADR-0003).
3. L'ACL Valkey limite `flowline:secret:*` à l'API (écriture) et à `worker-ingest`
   (`GETDEL` uniquement). L'orchestrateur et les autres workers n'y ont pas accès. Ce point
   est vérifié par `scripts/verify_deployment.sh` dès la Phase 0 pour l'orchestrateur.
4. Seule la référence circule dans `task.dispatch`. En base, le job enregistre uniquement
   `encrypted: true` et l'existence d'un secret fourni, jamais sa valeur ni sa référence
   après usage.
5. `worker-ingest` récupère le secret par `GETDEL` (usage unique) et le garde en mémoire.
   Il le passe aux bibliothèques d'extraction **en interne au processus** (pas de binaire
   `7z -p…`). Si un outil externe est indispensable, le secret passe par un fichier `0600`
   sur un `tmpfs` privé, supprimé dans un bloc `finally`, ou par stdin. Il est toujours
   déclaré dans `Invocation.secret_values`, ce qui fait refuser par construction tout argv
   ou environnement qui le contiendrait.
6. Un mot de passe erroné donne l'erreur `wrong_secret`. Une nouvelle tentative exige un
   nouveau secret, donc une nouvelle référence.
7. Les secrets d'infrastructure (mots de passe PostgreSQL et Valkey) sont des fichiers sous
   `secrets/`, montés via les `secrets` Compose, et jamais placés dans `.env`.

## Conséquences

Si le TTL expire avant le traitement, la tâche échoue en `missing_secret` et l'opérateur doit
refournir le mot de passe. C'est un choix assumé.

## Risques

Une compromission de l'API ou de `worker-ingest` expose les secrets en transit. Une compromission
de Valkey (contrôle plan) également. Mitigation : surface minimale, réseau interne, TTL court.

## Réévaluation

Si Valkey devait être persistant (les secrets devraient alors être chiffrés au repos avec une
clé partagée uniquement par l'API et `worker-ingest`), ou en cas d'intégration d'un coffre de
secrets externe.
