# Contrat des moteurs

Défini dans `backend/flowline/engines/contract.py` (ADR-0005). Tout moteur est intégré par un
adaptateur qui hérite de `EngineAdapter`. L'orchestrateur ne connaît que ce contrat et les
capacités déclarées.

## Ce qu'un adaptateur implémente

| Méthode / attribut | Rôle |
|---|---|
| `engine_id`, `name` | Identifiant stable (`^[a-z][a-z0-9_]{0,63}$`, vérifié à la définition de la classe) et nom. |
| `provenance` | Source officielle, licence, image (par digest) et/ou empreinte du binaire. |
| `detect_version()` | Version **réellement** installée, ou `None` si le moteur est absent. |
| `capabilities()` | Familles d'artefacts acceptées, formats, paramètres autorisés **et leur type**. |
| `validate_inputs(ctx)` | Contrôles propres au moteur (optionnel). |
| `build_invocation(ctx)` | Construit une `Invocation` structurée : argv (exécutable absolu), cwd, env, timeout, limites, secrets à masquer. |
| `interpret(ctx, result, outputs)` | Traduit le résultat du processus en statut final (optionnel ; par défaut : code 0 donne `success`, sinon `partial` si des sorties existent, `failed` sinon). |

## Ce que le contrat garantit (`EngineAdapter.execute`)

1. Version détectée, sinon `failed` / `engine_unavailable`.
2. Contexte vérifié : répertoires présents, entrées existantes, **ni lien symbolique ni
   fichier spécial**.
3. Paramètres refusés s'ils ne sont pas déclarés ou s'ils sont mal typés : aucune option libre.
4. Annulation vérifiée avant le démarrage.
5. Exécution par `ProcessRunner` : timeout, annulation, limites, capture plafonnée, masquage.
6. Inventaire des sorties : fichiers réguliers uniquement (les liens sont ignorés), taille
   et SHA-256.
7. Statut final parmi `success`, `partial`, `failed`, `cancelled`, `timeout`. Une capture
   tronquée est signalée par une erreur `partial_result`.
8. `EngineResult` complet : version, code retour, durée, invocation masquée, paramètres
   effectifs, sorties, chemins de stdout/stderr, erreurs typées.

## Contexte d'exécution

`ExecutionContext` fournit les entrées (lecture seule), un répertoire de travail, un
répertoire de sorties **propre à la tentative**, un répertoire de logs, le timeout, les
paramètres validés, les **chemins** des fichiers secrets (jamais leur valeur) et un
événement d'annulation.

## Exécution des processus

`flowline.security.process.ProcessRunner` :

- refuse un argv vide, un exécutable non absolu ou non exécutable, des octets NUL ;
- **refuse toute invocation dont argv ou l'environnement contient un secret déclaré** ;
- n'hérite pas de l'environnement du worker (seuls `PATH`, `LC_ALL` et les variables fournies) ;
- démarre l'enfant dans une nouvelle session ; au timeout ou à l'annulation, envoie SIGTERM au
  **groupe**, puis SIGKILL après le délai de grâce ;
- applique `RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_FSIZE`, `RLIMIT_NOFILE` et désactive les core
  dumps (qui pourraient contenir des données de preuve) ;
- écrit stdout/stderr dans des fichiers `0600`, plafonnés, puis masque les secrets.

!!! note "RLIMIT_NPROC"
    Cette limite est comptée par utilisateur. Elle n'est fiable que si chaque worker utilise
    un uid dédié, ce que prévoit l'ADR-0007.

## Ajouter un moteur (à partir de la Phase 3)

1. Vérifier la source, la licence, la version et les options réellement supportées.
2. Écrire l'adaptateur dans le worker concerné.
3. Ajouter les tests de contrat, d'entrée invalide, de timeout et d'erreur.
4. Déclarer le moteur dans `config/engines.yaml` avec le bon `integration_status`.
5. Rédiger sa fiche dans la Référence des outils.
