# Modèle de fiche moteur

Copier cette structure pour chaque moteur intégré (`docs/engines/<engine_id>.md`).

| Rubrique | Contenu attendu |
|---|---|
| Nom | Nom officiel et identifiant FlowLine (`engine_id`) |
| Source | Dépôt ou site officiel |
| Licence | Licence et obligations de redistribution |
| Version intégrée | Version exacte, digest de l'image et/ou SHA-256 du binaire |
| Worker / image | Worker et Dockerfile |
| Dépendances | Runtime, bibliothèques, symboles ou règles |
| Formats et artefacts | Familles d'artefacts acceptées et formats d'entrée |
| Options utilisées | Options effectivement passées, vérifiées dans la documentation de la version |
| Paramètres FlowLine | Paramètres autorisés par l'adaptateur et leur type |
| Entrées / sorties | Ce qui est lu, ce qui est produit (sorties natives conservées) |
| Interprétation des statuts | Correspondance entre codes retour et `success` / `partial` / `failed` |
| Limites connues | Formats non pris en charge, cas d'échec, performances observées |
| Prérequis | Symboles, profils, ressources minimales |
| Tests de validation | Tests de contrat, jeux de données de référence et résultats attendus |
| Liens amont | Documentation officielle |
