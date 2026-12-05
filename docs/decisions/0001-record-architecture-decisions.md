# ADR-0001 : Consigner les décisions d'architecture

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Le cahier des charges exige que les choix structurants soient justifiés et non figés
arbitrairement. Plusieurs agents et développeurs interviendront successivement.

## Décision

Toute décision structurante fait l'objet d'un ADR court sous `docs/decisions/NNNN-titre.md`,
avec les sections suivantes : contexte, options examinées, décision, conséquences, risques,
conditions de réévaluation. Une ADR acceptée n'est pas modifiée sur le fond : elle est remplacée
par une nouvelle ADR qui la référence.

## Conséquences

L'historique des choix est lisible dans la documentation publiée. Le coût est faible.

## Réévaluation

Si le volume d'ADR rend l'index illisible, les regrouper par domaine.
