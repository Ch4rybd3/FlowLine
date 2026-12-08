# Sécurité et modèle de menace

## Hypothèses

- **Toute preuve est hostile**, même issue d'un outil de collecte connu : archives piégées,
  fichiers forgés pour exploiter un parseur, noms et métadonnées mensongers.
- Un moteur forensic peut être compromis par une preuve (exécution de code dans le parseur).
- Le réseau local n'est pas de confiance. L'API n'est pas exposée sur Internet par défaut.
- L'hôte Docker et ses administrateurs sont de confiance.

## Frontières de confiance

```mermaid
flowchart TB
  subgraph T1[Zone de confiance : Control Plane]
    API & ORCH[Orchestrateur] & DB[(PostgreSQL)]
  end
  subgraph T2[Zone semi-fiable : transport]
    Q[(Valkey, ACL par composant)]
  end
  subgraph T3[Zone hostile : Processing Plane]
    W[Workers + moteurs]
  end
  OP[Opérateur / intégration] -- HTTPS via reverse proxy, token à scopes --> API
  API --> DB
  ORCH --> DB
  API -- PING --> Q
  ORCH --> Q
  Q -- sa file uniquement --> W
  W -- son flux de résultats uniquement --> Q
  W -- lecture seule --> EV[(Preuves)]
  W -- écriture --> ST[(Son staging)]
  ORCH -- relecture, empreintes --> ST
  ORCH -- import --> RS[(Résultats immuables)]
```

Un worker compromis ne doit pas pouvoir : lire ou modifier la base, lire les secrets d'autres
tâches, modifier une preuve ou les résultats d'autres tâches, piloter Docker, joindre Internet,
ni épuiser durablement les ressources de l'hôte.

## Menaces et contrôles

État : **Appliqué** (dans le code ou le déploiement, et testé), **Prévu** (phase indiquée).

| Menace | Contrôle | Où | État |
|---|---|---|---|
| Injection de commande via paramètres ou noms de fichiers | Pas de shell, argv structuré, exécutable absolu, paramètres déclarés et typés | `security/process.py`, `engines/contract.py` | Appliqué (tests) |
| Secret visible dans `ps` ou dans l'environnement | Invocation refusée si argv ou env contient un secret | `security/process.py` | Appliqué (tests) |
| Secret dans les logs ou les sorties capturées | Masquage de stdout/stderr, de l'invocation et des messages d'erreur | `security/process.py`, `engines/contract.py` | Appliqué (tests) |
| Fuite des variables d'environnement du worker vers le moteur | Environnement non hérité | `security/process.py` | Appliqué (tests) |
| Moteur qui ne termine jamais, processus orphelins | Timeout obligatoire, kill du groupe de processus, SIGKILL après délai de grâce | `security/process.py` | Appliqué (tests) |
| Épuisement mémoire, fork bomb, fichiers géants | rlimits par processus ; limites mémoire et pids des conteneurs. Plaso, multiprocessus, n'a pas `RLIMIT_NPROC` (compté par uid sur l'hôte) : le `pids_limit` du conteneur (512) le borne | code + compose | Appliqué (tests et `verify_deployment.sh`) |
| Parseur Plaso compromis par une preuve hostile | Image officielle épinglée, non-root, rootfs en lecture seule, sans capacité ni réseau sortant, sans base ni secret d'archive ; preuves et fichiers extraits en lecture seule ; écrit seulement son staging, importé par copie (ADR-0018) | compose, `engines/plaso.py` | Appliqué (`verify_deployment.sh`, tests) |
| Lecture par Plaso des extractions d'autres preuves | Montage `store/extracted` en lecture seule, commun à toutes les extractions présentes (comme `store/evidence`) ; rétention `on_job_success` et purge réduisent ce qui reste | compose | Accepté (ADR-0019) |
| Core dump contenant des données de preuve | `RLIMIT_CORE=0` | `security/process.py` | Appliqué (tests) |
| Lien symbolique en entrée ou en sortie d'un moteur | Entrées symlink refusées, sorties symlink ignorées | `engines/contract.py` | Appliqué (tests) |
| Traversée de chemin via une clé de stockage | Clés générées à partir d'UUID, validation stricte | `core/models.py`, `storage/base.py` | Appliqué (tests) |
| Écrasement des résultats d'une tentative précédente | Préfixe de stockage par tentative, tentatives en ajout seul | `storage/base.py`, `core/models.py` | Appliqué (tests) |
| Désérialisation dangereuse dans la queue | JSON uniquement, schéma strict, taille plafonnée | `core/messages.py` | Appliqué (tests) |
| Configuration malveillante (tags YAML, commandes dans un profil) | `yaml.safe_load`, `extra="forbid"`, aucun champ commande | `core/config.py` | Appliqué (tests) |
| Moteur activé sans adaptateur ou avec accès réseau | `planned` non activable, `network_access` fixé à `false` | `core/config.py` | Appliqué (tests) |
| CORS permissif | `*` refusé | `core/config.py` | Appliqué (tests) |
| Conteneur privilégié, root, capacités | non-root, `cap_drop: ALL`, `no-new-privileges`, rootfs en lecture seule | `docker-compose.yml` | Appliqué (`verify_deployment.sh`) |
| Accès au daemon Docker | Socket jamais monté | `docker-compose.yml` | Appliqué (`verify_deployment.sh`) |
| Exfiltration réseau | Réseau `control` interne, sans sortie | `docker-compose.yml` | Appliqué (`verify_deployment.sh`) |
| Accès non autorisé à la queue | ACL Valkey : utilisateur `default` désactivé ; un utilisateur par composant, restreint à ses clés et commandes, sans commande `@dangerous` | `install.sh` | Appliqué (`verify_deployment.sh`) |
| Worker compromis qui forge le résultat d'une tâche d'un autre worker | Flux de résultats par worker (ACL) ; un résultat n'est accepté que de son worker et pour la tentative courante | `install.sh`, `orchestration/service.py` | Appliqué (tests, `verify_deployment.sh`) |
| Worker compromis qui déclare de fausses sorties (empreinte, taille, liens, fichiers spéciaux, chemins hors staging) | L'orchestrateur relit lui-même le staging, calcule les empreintes, refuse les fichiers non réguliers et les noms non sûrs (`security_limit`) ; chemins relatifs validés | `orchestration/service.py`, `core/messages.py` | Appliqué (tests) |
| Worker compromis qui lit les résultats d'autres tâches, les téléversements ou la base | Montages limités (preuves en lecture seule et son staging), réseau `processing` sans base, aucun secret de base | `docker-compose.yml` | Appliqué (`verify_deployment.sh`) |
| Preuve modifiée après dépôt | Écriture unique (`0440`, lien sans remplacement) ; recalcul du SHA-256 par `integrity_check` avant toute analyse | `storage/local.py`, `engines/integrity.py` | Appliqué (tests, `e2e.sh`) |
| Tentative perdue présentée comme réussie | Détection des messages et workers perdus, catégorie `interrupted`, pas de relance silencieuse | `orchestration/service.py` | Appliqué (tests) |
| Mot de passe par défaut connu | Secrets aléatoires générés localement, jamais écrasés | `install.sh` | Appliqué |
| API exposée sur Internet | Publication sur `127.0.0.1` par défaut, avertissement sinon | compose, `install.sh` | Appliqué (`verify_deployment.sh`) |
| Accès API non authentifié | Tokens à scopes, hachés (SHA-256) en base, expiration, révocation ; `401` uniforme ; tous les endpoints sauf `health`, `ready` et `openapi.json` | `api/auth.py`, `database/repository.py` | Appliqué (tests : chaque route est vérifiée) |
| Token exposé (argv, logs, base, URL) | CLI : token lu dans un fichier ou l'environnement, jamais en argument ; jamais dans une URL ; journaux nettoyés des motifs `flt_…` ; audit par identifiant | `cli/main.py`, `core/logging.py` | Appliqué (tests, vérification manuelle de la stack) |
| Abus de l'API (volume) | Limitation de débit par token ou par IP ; pagination plafonnée | `api/ratelimit.py` | Appliqué (tests) |
| Téléversement hostile (taille, nom, traversée) | Limite vérifiée pendant le flux (`413`) ; nom conservé pour l'affichage seulement ; clés à partir d'UUID ; fichier temporaire `0600` en `O_EXCL`, `O_NOFOLLOW` | `api/routes.py` | Appliqué (tests) |
| Contenu actif dans les résultats (XSS) | Téléchargement toujours en `application/octet-stream` et pièce jointe ; l'UI n'utilise que `textContent` ; CSP stricte | `api/routes.py`, `frontend/` | Appliqué (tests pour l'API et la CSP ; l'UI est relue, sans test navigateur automatisé) |
| Écho de données sensibles dans les erreurs | Les erreurs de validation ne renvoient pas les valeurs soumises ; message générique pour les erreurs internes | `api/app.py` | Appliqué (tests) |
| Actions sensibles non tracées | Journal d'audit : cases, preuves, jobs, annulations, relances, téléchargements, tokens | `api/routes.py` | Appliqué (tests) |
| Zip Slip, chemins absolus, `..`, noms malformés ou bidi | Noms assainis ou refusés ; écriture relative à des descripteurs de répertoire, `O_NOFOLLOW|O_EXCL` ; entrées refusées listées | `ingest/names.py`, `ingest/writer.py` | Appliqué (tests sur archives hostiles synthétiques) |
| Liens symboliques, hardlinks, fichiers spéciaux dans une archive | Jamais créés, inventoriés avec leur cible | `ingest/extract.py` | Appliqué (tests) |
| Bombes de décompression, archives géantes ou trop imbriquées | Taille par entrée et totale, ratio par entrée et global, nombre d'entrées, profondeur, comptés sur les octets réellement écrits ; disque plein fatal | `ingest/writer.py`, `ingest/extract.py` | Appliqué (tests) |
| Archive tronquée ou corrompue présentée comme complète | Fin d'archive tar vérifiée, erreurs de décodage par entrée : extraction `partial` | `ingest/extract.py` | Appliqué (tests) |
| Bibliothèque de décodage qui plante ou boucle sur une entrée hostile | Extraction dans un sous-processus `python -I -B` avec timeout et rlimits ; rapport toujours écrit | `engines/ingest.py`, `ingest/run.py` | Appliqué (tests) |
| Contenu extrait exécuté | Aucun fichier extrait n'est exécuté ; fichiers `0640` puis `0440` en stockage ; téléchargement en pièce jointe | `ingest/`, `storage/local.py`, `api/routes.py` | Appliqué (tests) |
| Secret d'archive stocké en base, en log ou dans argv | Référence opaque à usage unique (`GETDEL`), TTL ; fichier `0600` sur `tmpfs` privé `noexec`, supprimé ; jamais en argv, environnement, spécification, audit ou base | `api/routes.py`, `worker/runtime.py`, `ingest/run.py`, compose | Appliqué (tests : recherche du mot de passe dans la base, les logs, le stockage et l'audit ; `e2e.sh`) |
| Secret d'archive relu par un autre composant | ACL : l'API écrit sans pouvoir relire (`%W~`), seul `worker_ingest` consomme (`GETDEL`), sans `GET` ni `KEYS` ; secrets d'un job annulé supprimés | `install.sh`, `api/routes.py` | Appliqué (`verify_deployment.sh`, tests) |
| Worker d'ingestion compromis qui crée une clé `flowline:secret:*` pour bloquer un job futur | Références de 256 bits aléatoires, imprévisibles ; au pire refus `503` du job concerné | `api/routes.py` | Risque résiduel accepté |
| Worker compromis qui fait importer un fichier hors de son staging (lien, TOCTOU) ou une FIFO bloquante | Parcours par descripteurs, `O_NOFOLLOW` sur chaque composant, `fstat` sur le descripteur, `O_NONBLOCK` ; copie dans un nouvel inode, jamais de déplacement (ADR-0018) | `orchestration/staging.py`, `storage/local.py` | Appliqué (tests) |
| Worker compromis qui injecte un faux inventaire | Arbre d'extraction accepté seulement des moteurs qui déclarent `produces: [extraction]` ; empreintes recalculées ; limites `security.archive` à l'import | `orchestration/service.py` | Appliqué (tests) |
| Résultat perdu ou dupliqué si l'orchestrateur s'arrête pendant l'import | Import en trois étapes avec résultat en attente sur la tentative, copie idempotente, reprise à chaque boucle | `orchestration/service.py` | Appliqué (tests) |
| Analyse partielle présentée comme complète | Inventaire incomplet, entrée refusée ou fichier manquant : tâche et job `partial` ; un job n'est terminé qu'une fois l'analyse de chaque preuve planifiée | `orchestration/service.py`, `database/repository.py` | Appliqué (tests) |
| Type de preuve déclaré trompeur | Type détecté depuis le contenu ; différence signalée (`format_mismatch`), le contenu prime | `ingest/detect.py` | Appliqué (tests) |
| Parseur compromis qui lit des secrets d'un autre composant | Workers sans accès DB ni secret de base, ACL par worker ; secret d'archive seulement pour `worker_ingest` et seulement pendant la tentative | compose, `install.sh` | Appliqué (`verify_deployment.sh`) |
| Remplissage du disque par un worker via son staging | `RLIMIT_FSIZE` par fichier ; quota de staging par worker | Phase 3 (ADR-0015) | Partiel |
| Profils seccomp/AppArmor spécifiques | Profil seccomp Docker par défaut actif ; profils dédiés par worker | Phase 3+ (ADR-0007) | Partiel |

!!! warning "AppArmor"
    L'hôte de développement actuel n'expose pas AppArmor (seul seccomp est actif). Les
    profils AppArmor ne sont donc pas encore exigés. Voir ADR-0007.

## Signaler une vulnérabilité

Voir `SECURITY.md` à la racine du dépôt.
