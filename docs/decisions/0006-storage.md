# ADR-0006 : Stockage local et abstraction multi-backend

- **Statut** : Acceptée, disposition v1 et écriture directe par les workers remplacées par [ADR-0015](0015-phase1-runtime-storage-and-messaging.md)
- **Date** : 2026-12-05

## Contexte

Stockage local par défaut, extensible vers S3, SFTP ou NFS (§7.1). La disposition logique ne
doit pas être incompatible avec un stockage objet (§7.2). Les sorties natives sont
immuables (§7.3).

## Options examinées

Accès direct au système de fichiers partout (simple, mais couplé et difficile à migrer) ;
bibliothèque d'abstraction générique (fsspec : lourde, surface large) ; **interface
FlowLine minimale** limitée aux opérations nécessaires.

## Décision

- Interface `StorageBackend` (`flowline.storage.base`) en **écriture unique** : `put_file`
  échoue si la clé existe, plus `open_read`, `stat`, `exists` et `list`. Pas de mise à
  jour ni de suppression dans l'interface courante. La purge passera par un composant de
  rétention dédié (ADR-0012).
- Clés plates, relatives, générées **exclusivement** à partir d'UUID et de segments fixes
  (`Layout`). Disposition v1 :

```text
cases/<case_id>/metadata.json
cases/<case_id>/evidence/<evidence_id>/original
cases/<case_id>/inventory/<evidence_id>.json
cases/<case_id>/results/<job_id>/<engine_id>/<task_id>/attempt-<n>/...
```

- Les noms d'origine ne font jamais partie d'une clé. Ils sont enregistrés comme métadonnées.
- Les workers ne passent **pas** par l'interface : ils reçoivent des montages (preuves en
  lecture seule, répertoire de sortie de la tentative en écriture). Leurs sorties sont
  ensuite enregistrées par un composant de confiance, qui calcule les empreintes. Avec un
  backend distant, un composant de confiance transfère les fichiers : les workers n'ont pas
  d'identifiants de stockage.
- Backend `local` : implémenté et validé en Phase 1 (permissions `0640`/`0750`, preuves en
  `0440` après dépôt, écriture atomique via fichier temporaire + `rename`, `fsync`).

## Conséquences

La structure physique locale reproduit les clés. Un futur backend S3 pourra reprendre la
même disposition.

## Risques

Le volume des preuves : copier une image disque de plusieurs centaines de Go double l'espace
occupé. L'import par référence (lecture seule, sans copie) sera étudié en Phase 6, avec
vérification d'empreinte.

## Réévaluation

Au premier besoin réel d'un backend distant, ou si l'import sans copie devient nécessaire.
