# ADR-0004 : Format des messages de queue et versionnement

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Les messages franchissent la frontière entre zone de confiance et zone hostile. Un worker
compromis peut émettre des messages arbitraires.

## Options examinées

Pickle (refusé : exécution de code), MessagePack (binaire, pas de bénéfice ici), Protobuf
(schéma fort mais outillage supplémentaire), **JSON validé par Pydantic**.

## Décision

- **JSON uniquement**, validé strictement à l'émission et à la réception
  (`flowline.core.messages`) : champs inconnus refusés, types et motifs vérifiés, taille
  maximale de 256 KiB.
- Chaque message porte `type`, `schema_version`, `message_id` (UUID) et `issued_at`.
- `task.dispatch` v1 (orchestrateur → worker) : identifiants case/job/tâche, numéro de
  tentative, moteur, **clés de stockage** des entrées (jamais de chemins libres),
  paramètres typés, timeout, `secret_ref` optionnel.
- `task.result` v1 (worker → orchestrateur) : statut final, version du moteur, code retour,
  horodatages, invocation déjà masquée, sorties (clé, taille, SHA-256), erreurs typées,
  identifiant du worker.
- **Aucun secret dans un message** : uniquement une référence opaque `sec_…` à usage unique.
- Versionnement : un changement incompatible crée une nouvelle classe (`TaskDispatchV2`).
  Pendant une migration, le récepteur accepte les deux versions ; l'émetteur n'en produit
  qu'une.
- L'orchestrateur **ne fait pas confiance** à un résultat : il vérifie que le moteur et la
  tentative correspondent à ce qu'il a dispatché, et que les clés de sortie sont sous le
  préfixe de la tentative.

## Conséquences

Un message invalide est rejeté et journalisé, sans plantage. Les schémas sont testés.

## Réévaluation

Si des messages volumineux (inventaires) doivent transiter, ils passeront par le stockage,
avec une référence dans le message.
