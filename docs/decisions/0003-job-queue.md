# ADR-0003 : File de travaux - PostgreSQL source de vérité, Valkey Streams comme transport

- **Statut** : Acceptée, partiellement remplacée par [ADR-0015](0015-phase1-runtime-storage-and-messaging.md) (stream de résultats par worker, utilisateur `default` désactivé, gestion des tentatives perdues)
- **Date** : 2026-12-05

## Contexte

Besoins (§6) : priorités, dépendances entre tâches, concurrence globale et par moteur,
annulation, relances traçables sans écrasement, timeouts, progression, reprise après
redémarrage. Contraintes de sécurité : les workers traitent des données hostiles et ne
doivent recevoir que le strict nécessaire. Aucune désérialisation dangereuse.

## Options examinées

| Option | Persistance / reprise | Sécurité | Commentaire |
|---|---|---|---|
| Redis + RQ | Jobs dans Redis ; historique limité | **Pickle** par défaut : un worker compromis qui écrit dans Redis peut faire exécuter du code aux autres consommateurs | Simple, mais le modèle de tâches de RQ ne couvre pas les tentatives, les dépendances persistées et la concurrence par moteur |
| Celery (+ Redis/RabbitMQ) | Bonne, avec `acks_late` | Sérialiseur JSON possible ; les workers ont un accès large au broker | Lourd ; les priorités sur Redis sont émulées ; l'état métier devrait de toute façon être dupliqué en base |
| File 100 % PostgreSQL (`SKIP LOCKED`) | Excellente, transactionnelle | Les workers ont besoin d'un accès à la base, ce qui est inacceptable pour du code exposé aux preuves | Simple à exploiter |
| **PostgreSQL (état) + Valkey Streams (transport)** | État et historique en base ; transport à acquittement (groupes de consommateurs, liste des messages en attente) ; réconciliation au redémarrage | Workers **sans accès DB** ; ACL Valkey par worker limitée à ses clés ; messages JSON validés | Il faut écrire un ordonnanceur, mais il est nécessaire dans tous les cas |

Quelle que soit l'option, l'état métier (tentatives, plan d'exécution, statuts) doit vivre
en base : aucune bibliothèque de queue ne modélise l'ensemble des exigences.

## Décision

- **PostgreSQL est la source de vérité** des jobs, tâches et tentatives. L'orchestrateur
  calcule ce qui est prêt (dépendances satisfaites, priorité, places libres globales et par
  moteur) et dispatche.
- **Valkey** (fork BSD-3 de Redis, mêmes Streams et ACL) assure le **transport** :
  - `flowline:q:<worker>` : un stream par worker, avec un groupe de consommateurs ;
  - `flowline:r:results` : stream des résultats renvoyés par les workers ;
  - `flowline:events:*` : canaux de notification (annulation, progression) ;
  - `flowline:secret:*` : secrets éphémères (ADR-0009), accessibles uniquement à l'API (écriture) et à `worker-ingest` (lecture-suppression).
- **ACL par composant** : l'utilisateur anonyme ne peut que `PING`. Chaque worker aura son
  utilisateur, limité à sa file et au stream de résultats. L'orchestrateur n'a pas accès
  à `flowline:secret:*`.
- **Pas de persistance Valkey** (`save ""`, `appendonly no`) : au redémarrage,
  l'orchestrateur réconcilie depuis PostgreSQL. Une tâche `queued` ou `running` sans
  résultat est redispatchée comme nouvelle tentative, ou marquée en échec selon la
  politique de relance. Les messages sont donc **au moins une fois** : les workers sont
  idempotents par `(task_id, attempt)`.
- Pourquoi Valkey plutôt que Redis : Redis 7.4+ est sous RSALv2/SSPL, et Redis 8 ajoute
  l'AGPLv3. Valkey (BSD-3) évite toute contrainte de redistribution (§16.4).

## Conséquences

- L'ordonnanceur est développé dans FlowLine (Phase 1), avec des tests de reprise.
- Le transport est remplaçable : le format de message (ADR-0004) est indépendant de Valkey.
- L'annulation d'une tâche en cours passe par `flowline:events:*` et l'événement
  d'annulation du contrat (`ExecutionContext.cancel_event`).

## Risques

- Bugs de l'ordonnanceur (double dispatch). Mitigation : transitions validées par la machine
  à états, verrou transactionnel en base, idempotence des workers.
- Perte des messages en vol si Valkey redémarre. C'est accepté : la réconciliation depuis
  la base les recrée.

## Réévaluation

Si l'ordonnanceur devient complexe au point de justifier un moteur de workflow (Temporal…),
ou si plusieurs orchestrateurs concurrents sont nécessaires.
