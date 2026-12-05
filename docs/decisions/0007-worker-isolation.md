# ADR-0007 : Isolation des workers et évolution vers des conteneurs éphémères

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Les moteurs analysent des données hostiles avec des parseurs complexes. L'interdiction de
donner le socket Docker à un worker est absolue (§4.3).

## Options examinées

1. **Workers dédiés long-running durcis** (un service Compose par famille de moteurs).
2. Conteneurs éphémères par tâche, créés par un **lanceur de confiance** distinct, avec une
   interface étroite et des profils prédéfinis.
3. Sandbox supplémentaire dans le conteneur (bubblewrap, nsjail) ou runtime renforcé (gVisor).

## Décision

- **Phases 2 à 5 : option 1**, avec les mesures suivantes appliquées dans le déploiement et
  vérifiées par `scripts/verify_deployment.sh` :
    - utilisateur non-root, **uid distinct par worker** (fiabilité de `RLIMIT_NPROC`) ;
    - `read_only`, `cap_drop: ALL`, `no-new-privileges`, seccomp par défaut ;
    - `mem_limit`, `cpus`, `pids_limit`, taille des `tmpfs` ;
    - réseau `processing` interne : accès à la queue uniquement, avec un utilisateur ACL limité ;
    - preuves montées en **lecture seule**, sortie limitée à un volume par worker ;
    - aucun secret autre que le mot de passe ACL du worker (et, pour `worker-ingest`, l'accès
      aux secrets d'archive) ;
    - répertoire de travail par tentative, supprimé à la fin (ADR-0012).
- Dans chaque worker, l'exécution d'un moteur passe par `ProcessRunner` (rlimits, timeout,
  kill du groupe, environnement vide).
- **Cible : option 2**, quand un worker partagé entre tâches deviendra un risque
  (contamination entre tâches de cases différents). Le lanceur sera un service distinct, seul
  détenteur de l'accès Docker, n'acceptant que des demandes `(profil d'image autorisé, task_id)`
  validées. Il ne relaiera jamais une API Docker générique et ne traitera jamais de preuve.
- Option 3 : bubblewrap (sans setuid, user namespaces) sera évalué par worker en Phase 3.
- **seccomp/AppArmor** : le profil seccomp par défaut de Docker est actif. AppArmor n'est pas
  disponible sur l'hôte de développement actuel. Des profils dédiés seront ajoutés quand la
  plateforme cible les fournira (documenté dans la fiche du worker).

## Conséquences

Une compromission de moteur reste confinée au conteneur du worker. Elle peut toutefois
affecter les tâches suivantes de ce worker tant que l'option 2 n'est pas en place. Ce risque
résiduel est documenté et motive l'option 2.

## Risques

Échappement de conteneur via une vulnérabilité du noyau. Il est mitigé par seccomp,
l'absence de capacités et la mise à jour de l'hôte, sans être éliminé.

## Réévaluation

Avant la V1 (Phase 8) au plus tard, ou dès qu'un déploiement multi-clients est envisagé.
