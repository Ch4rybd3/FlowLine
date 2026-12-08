# Utilisation

## Concepts

| Terme | Signification |
|---|---|
| Investigation (case) | Périmètre de traitement, identifié par une référence unique (`CASE-2026-001`). FlowLine n'est pas un gestionnaire de cas. |
| Preuve | Fichier déposé, conservé tel quel, **en lecture seule**, avec sa taille et son SHA-256. Le nom d'origine n'est conservé que pour l'affichage. |
| Profil | Liste versionnée de moteurs à appliquer (`config/profiles.yaml`). La version utilisée est enregistrée dans le job. |
| Job | Application d'un profil à une ou plusieurs preuves d'une investigation |
| Plan | Décision de l'orchestrateur pour chaque moteur : planifié, non applicable (aucun artefact concerné dans l'inventaire) ou indisponible, avec la raison |
| Inventaire | Liste des fichiers d'une preuve (entrées d'archive), avec empreinte, famille d'artefacts et statut. Voir [Archives et inventaire](archives.md). |
| Tâche / tentative | Exécution d'un moteur sur une preuve. Chaque (re)lancement est une nouvelle tentative ; les précédentes restent consultables. |
| Artefact | Objet produit et conservé : sortie native, log. Il porte son SHA-256 et sa provenance (tâche, tentative, moteur, version). |

## Déroulé

1. Créer une investigation.
2. Téléverser les preuves. Le SHA-256 est calculé à la réception ; la CLI le compare à
   celui calculé localement. Le type de preuve peut être déclaré (facultatif).
3. Créer un job avec un profil, et le mot de passe des archives chiffrées s'il y en a.
4. Suivre son état : `pending` → `queued` → `running` → état final.
5. Consulter le plan, les tentatives et leurs erreurs ; télécharger les artefacts.

Pour chaque preuve, le job commence par deux **pré-tâches** enchaînées :

1. la **vérification d'intégrité** (`integrity_check`) : si la preuve a été altérée depuis
   son dépôt, la suite n'est pas exécutée (`integrity_error`) ;
2. l'**identification et l'extraction** (`ingest`) : le format est détecté depuis le
   contenu, les archives sont extraites de façon sûre et l'inventaire est dressé.

Les moteurs du profil sont ensuite planifiés **d'après l'inventaire** : un moteur n'est
lancé que si la preuve contient des artefacts qu'il sait traiter. Plaso fait sa propre
reconnaissance : il est lancé dès que l'inventaire contient des fichiers, classés ou non par
FlowLine, et il reçoit **tout** l'arbre extrait (ADR-0019).

## Profils disponibles

| Profil | Effet actuel |
|---|---|
| `inventory` | Pré-tâches seules : intégrité, identification, extraction et inventaire. Le job peut être `succeeded`. |
| `timeline` | Pré-tâches, puis **Plaso** sur tout l'arbre extrait (ou la preuve si ce n'est pas une archive). Le job peut être `succeeded`. |
| `standard`, `windows_full`, `browser` | Pré-tâches, Plaso, puis des moteurs encore non intégrés (Phase 4). Si l'inventaire contient des artefacts que ces derniers auraient traités, le job se termine en `partial` (« engine disabled », avec les familles concernées) ; sinon ils sont `not_applicable`. Avec `browser`, Plaso n'est lancé que si l'inventaire contient des historiques de navigateur. |
| `memory` | Volatility, pas encore intégré (Phase 5) |

## Résultats de Plaso

Pour chaque preuve, la tâche `plaso` conserve, avec leur SHA-256 :

| Fichier | Contenu |
|---|---|
| `timeline.plaso` | Stockage Plaso natif, à rouvrir avec `psort.py` ou `pinfo.py` |
| `timeline.jsonl` | Tous les événements, un objet JSON par ligne, en UTC, sans déduplication |
| `timeline.csv` | Tous les événements au format CSV `dynamic` de psort, en UTC |
| `pinfo.json` | Description du stockage : session, nombre d'événements par parseur, avertissements |
| `plaso_run.json` | Commandes exécutées, codes retour, durées, compteurs |
| `log2timeline.log.gz` | Journal de Plaso |

```bash
flowline artifact list <job_id>                        # liste, avec les SHA-256
flowline artifact download <artifact_id> -o timeline.jsonl
```

Les avertissements de Plaso (fichiers ou enregistrements qu'un parseur n'a pas pu lire)
apparaissent dans les erreurs de la tentative avec leur nombre ; le détail est dans
`pinfo.json`. Le chemin d'un événement (`display_name`) commence par le chemin de stockage
de FlowLine (`/data/store/extracted/<cas>/<preuve>/<tâche>/attempt-N/`), suivi du chemin
dans la collecte. Voir la [fiche Plaso](../engines/plaso.md).

## États finaux

| État | Signification |
|---|---|
| `succeeded` | Tout ce qui était prévu a été exécuté avec succès |
| `partial` | Une partie seulement : échec d'un moteur, moteurs indisponibles pour des artefacts présents, entrée d'archive refusée ou limite atteinte. La raison est indiquée. |
| `failed` | Aucun résultat exploitable. Les tentatives portent l'erreur typée. |
| `cancelled` | Annulé à la demande |
| `timed_out` | Délai dépassé |

Un résultat partiel n'est **jamais** présenté comme complet.

## Annuler et relancer

- **Annuler** : les tâches pas encore envoyées sont annulées immédiatement. Celles qui sont
  en file ou en cours reçoivent une demande d'annulation (`cancel_requested`) : le moteur
  est arrêté. Si un moteur a déjà terminé, son résultat réel est conservé.
- **Relancer** (job terminé) : les tâches en échec, expirées ou annulées repartent avec une
  **nouvelle tentative**, jusqu'à `pipeline.retry.default_max_attempts`. Les résultats des
  tentatives précédentes sont conservés.
- Après un redémarrage, une tentative interrompue est marquée `failed`, catégorie
  `interrupted`. Relancez le job pour la reprendre.

## Erreurs fréquentes

| Catégorie | Signification | Action |
|---|---|---|
| `integrity_error` | Le SHA-256 recalculé diffère de celui du dépôt | Examiner le stockage : la preuve a été modifiée hors de FlowLine |
| `interrupted` | Worker ou message perdu (redémarrage, crash) | Relancer le job |
| `dependency_failed` | Une tâche préalable (par exemple l'intégrité) a échoué | Corriger la cause, puis relancer |
| `timeout` | Délai `security.process.default_timeout_seconds` dépassé | Augmenter le délai du moteur si c'est justifié |
| `security_limit` | Une limite de sécurité a été atteinte (taille, ratio de compression, nombre d'entrées, chemin refusé, fichier non régulier dans les sorties…) | Voir le message ; ne pas désactiver la limite sans analyse |
| `missing_secret` | Archive chiffrée sans mot de passe, ou mot de passe expiré dans la file | Relancer le job en fournissant le mot de passe |
| `wrong_secret` | Mot de passe d'archive erroné | Relancer le job avec le bon mot de passe |
| `unsupported_format` | Format reconnu mais non pris en charge par l'extraction | Voir [Archives et inventaire](archives.md) |
