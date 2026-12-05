# Interface web

Une interface légère est servie par l'API sur `/ui/`
(par défaut <http://127.0.0.1:8000/ui/>). Elle n'utilise que l'API REST, avec un token,
et n'a aucun accès direct à la base (ADR-0010).

## Connexion

Saisissez un token API dans le champ « Token API », puis cliquez sur « Connexion ». Le
token est conservé dans le `sessionStorage` du navigateur : il est oublié à la fermeture de
l'onglet, et « Déconnexion » l'efface. Il n'apparaît jamais dans une URL.

## Fonctions

| Vue | Contenu |
|---|---|
| Investigations | Liste et création |
| Investigation | Preuves (téléversement avec type déclaré facultatif, taille, SHA-256, type et format détectés, ⚠ en cas d'incohérence), mot de passe d'archive par preuve, lancement d'un job sur les preuves cochées avec un profil, liste des jobs |
| Inventaire | Résumé de la dernière extraction (statut, fichiers, non reconnus, problèmes, disponibilité des fichiers extraits), entrées filtrables par famille ou « non reconnus », téléchargement d'un fichier extrait tant qu'il est conservé |
| Job | Statut et raison, plan d'exécution par étape (pré-traitement, analyse) et par preuve, tâches et tentatives (erreurs, version du moteur, invocation), artefacts téléchargeables. Annulation et relance, avec un mot de passe d'archive facultatif. Rafraîchissement automatique toutes les 2 s tant que le job est actif. |
| Moteurs et workers | Moteurs déclarés, niveau d'intégration, état rapporté par les workers, workers en ligne |
| Paramètres | Limites et paramètres non secrets |

## Sécurité

- Les valeurs reçues de l'API, dont les résultats d'analyse, sont affichées comme du
  **texte** (`textContent`), jamais interprétées comme du HTML.
- Les artefacts et fichiers extraits sont téléchargés en pièce jointe. Ils ne sont jamais
  ouverts dans la page.
- Les mots de passe d'archive sont saisis dans des champs masqués, envoyés une seule fois
  avec la requête, puis effacés du formulaire. Ils ne sont jamais conservés par le
  navigateur (`autocomplete="off"`, aucun stockage).
- Politique de sécurité du contenu stricte : scripts et styles servis par FlowLine
  uniquement, aucun script en ligne, aucune ressource externe, pas d'affichage dans un
  cadre.

Le téléversement depuis le navigateur convient aux fichiers de taille raisonnable. Pour
les images volumineuses, préférez la CLI.
