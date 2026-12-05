# ADR-0018 : Import des sorties des workers par copie et parcours par descripteurs

- **Statut** : Acceptée
- **Date** : 2026-12-05
- **Complète** : ADR-0015 (staging)

## Contexte

En Phase 1, l'orchestrateur importait les sorties d'un worker en déplaçant (`rename`) les
fichiers de son staging. Avec l'extraction d'archives, un worker manipule du contenu hostile
et peut être compromis. Le staging est écrit par le worker, donc non fiable : un worker
compromis peut remplacer un fichier ou un répertoire par un lien symbolique entre une
vérification et une utilisation (TOCTOU), pour faire importer à l'orchestrateur un fichier
qu'il peut lire (un secret par exemple). Un `rename` conserverait aussi un inode que le
worker pourrait encore modifier via un hardlink.

## Décision

1. **Parcours par descripteurs** (`flowline.orchestration.staging`) : chaque composant est
   ouvert relativement au descripteur de son parent, avec `O_NOFOLLOW`. Le type est vérifié
   par `fstat` sur le descripteur ouvert, jamais sur le chemin. `O_NONBLOCK` empêche une FIFO
   de bloquer l'orchestrateur. Seuls les fichiers réguliers sont importés ; liens, FIFO,
   sockets, périphériques et noms invalides sont signalés et ignorés, et l'import devient
   partiel.
2. **Copie** : chaque fichier est copié (`LocalStorage.put_fd`) dans un nouvel objet en
   lecture seule (`0440`), haché pendant la copie. L'empreinte enregistrée est celle calculée
   par l'orchestrateur ; une empreinte annoncée différente par le worker est signalée.
3. **Rôles déclarés** : un worker ne peut produire un arbre d'extraction que si son moteur
   déclare `produces: [extraction]` dans `config/engines.yaml`. Un worker compromis d'un autre
   moteur ne peut donc pas injecter un inventaire.
4. **Import en trois étapes**, pour qu'un arrêt brutal ne perde ni ne duplique un résultat :
   1. le résultat est enregistré sur la tentative (`pending_result`) et le message acquitté ;
   2. les fichiers sont copiés hors de toute transaction de base (copie idempotente : un
      objet existant n'est accepté que si son contenu est identique) ;
   3. une transaction enregistre les artefacts, l'extraction, l'inventaire et le statut final.
   Les imports en attente sont repris à chaque boucle. Une tentative en attente d'import n'est
   jamais déclarée perdue par la détection d'absence de heartbeat.
5. Les limites `security.archive` (nombre de fichiers, taille totale) s'appliquent aussi à
   l'import : un worker compromis ne peut pas remplir le stockage au-delà.
6. Le staging importé est supprimé avec `shutil.rmtree(dir_fd=...)`, qui ne suit aucun lien.
   En cas d'erreur de stockage, la tentative échoue (`storage_error`) et le staging est gardé
   pour diagnostic.

## Conséquences

L'import copie les octets au lieu de les déplacer : il coûte une lecture et une écriture
supplémentaires, ce qui est acceptable au regard de l'intégrité gagnée.
