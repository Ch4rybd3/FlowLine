# ADR-0013 : Versions des moteurs, mode offline et symboles Volatility

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

La reproductibilité (§11.3) exige des versions maîtrisées. Les moteurs n'ont pas d'accès
réseau (§4.3). Volatility 3 peut télécharger des tables de symboles, ce qui est interdit
implicitement (§3.3).

## Décision

### Versions et images

- Chaque worker a son Dockerfile sous `containers/<worker>/`, avec une image de base épinglée
  par digest et des outils téléchargés depuis leur **source officielle**, à une version
  précise. Leur SHA-256 est vérifié **dans le Dockerfile** et le build échoue s'il ne
  correspond pas.
- La version effective de chaque moteur est **détectée à l'exécution**
  (`EngineAdapter.detect_version`) et enregistrée dans chaque tentative, avec le digest de
  l'image du worker.
- Les parseurs Plaso personnalisés et les règles (Hayabusa, Chainsaw, Sigma) sont versionnés
  dans le dépôt ou épinglés par commit et empreinte. Leur version est enregistrée par
  tentative.
- Mise à jour d'un moteur : changement explicite (PR), exécution des tests de contrat et des
  jeux de référence du moteur, mise à jour de sa fiche et du CHANGELOG.

### Mode offline

- **Aucun téléchargement au moment de l'analyse.** Tout est intégré à l'image ou prépositionné
  dans un volume en lecture seule.
- Les images peuvent être exportées et importées (`docker save` / `docker load`) pour une
  installation sans réseau. La procédure sera documentée en Phase 8.

### Symboles Volatility 3 et profils Volatility 2

- Les symbol tables sont fournies dans un volume `symbols/` monté **en lecture seule**,
  accompagné d'un manifeste (fichier, SHA-256, source, date).
- Volatility 3 est lancé en mode hors-ligne (options vérifiées sur la version retenue en
  Phase 5). Le worker n'a de toute façon aucun accès réseau.
- Un symbole manquant produit un résultat `failed` ou `partial` explicite (« symboles absents
  pour ce noyau / ce build »), jamais un téléchargement.
- Les profils Volatility 2 suivent la même règle (profils intégrés ou volume en lecture seule).

## Conséquences

L'opérateur doit maintenir son dépôt de symboles. Un outil de vérification du manifeste sera
fourni en Phase 5.

## Réévaluation

Si un mode « récupération de symboles » contrôlé devient nécessaire. Il prendrait la forme d'un
service séparé, à la demande de l'administrateur, avec vérification d'empreinte, et jamais
pendant une analyse.
