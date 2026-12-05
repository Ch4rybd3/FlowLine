# ADR-0011 : Limites d'ingestion par défaut

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Les limites doivent être prudentes, configurables et appliquées avant et pendant l'extraction
(§5.2). Les collectes réelles (KAPE, Velociraptor, UAC) contiennent souvent des dizaines de
milliers de fichiers et des fichiers de plusieurs Go ($MFT, EVTX, hives). Aucune mesure sur des
jeux représentatifs n'existe encore.

## Décision

Valeurs par défaut (`config/security.yaml`, détaillées dans la référence de configuration) :

| Limite | Défaut | Justification |
|---|---|---|
| Entrées par archive (tous niveaux) | 250 000 | Au-delà des grosses collectes Velociraptor observées couramment |
| Taille totale extraite | 50 GiB | Collecte triage volumineuse |
| Taille d'une entrée | 20 GiB | $MFT ou pagefile volumineux |
| Ratio de compression par entrée | 250 | Les bombes dépassent typiquement 1000 ; certains fichiers creux légitimes peuvent dépasser 250, d'où une limite configurable et une erreur explicite |
| Profondeur d'archives imbriquées | 2 | Collectes contenant des archives ; pas de récursion libre |
| Longueur d'un chemin / d'un composant | 1024 / 255 octets | Limites usuelles des systèmes de fichiers |
| Upload API | 20 GiB | Les images plus grosses passent par la CLI (import local) |
| Timeout par défaut d'un moteur | 4 h | Toujours fini ; surchargeable par moteur |
| Mémoire / processus par moteur | 8 GiB / 256 | À ajuster après mesures |

Règles non configurables (invariants, Phase 2) :

- Les tailles **réellement écrites** font foi, jamais les tailles déclarées par l'archive.
- Liens symboliques, hardlinks, fichiers spéciaux (périphériques, FIFO, sockets) : jamais
  créés, enregistrés comme métadonnées dans l'inventaire.
- Chemins absolus, `..`, lettres de lecteur, séparateurs `\` et octets NUL : neutralisés ou
  refusés, avec trace. Le chemin final est résolu et vérifié sous la racine avant création
  (`O_NOFOLLOW`, `O_EXCL`).
- Collisions de noms (y compris par casse ou normalisation Unicode) : pas d'écrasement ; la
  seconde entrée est renommée de façon déterministe et tracée.
- Le dépassement d'une limite produit l'erreur `security_limit`. L'extraction est marquée
  partielle ou refusée, jamais silencieusement tronquée.

## Conséquences

Certaines collectes légitimes très volumineuses demanderont un ajustement explicite de la
configuration.

## Réévaluation

Après les premières mesures sur des jeux de données représentatifs (Phase 2 / Phase 8).
