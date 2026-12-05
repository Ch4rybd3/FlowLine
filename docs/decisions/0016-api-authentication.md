# ADR-0016 : Authentification et autorisation de l'API

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Le cahier des charges (§9.3) demande des clés ou tokens à scopes `read`, `write` et
`admin`, la révocation, un stockage protégé (haché si possible), l'audit des opérations
sensibles, aucun secret dans les logs et un CORS restrictif. L'API est consommée par la CLI,
par l'UI légère et, plus tard, par des intégrations (DFIR-IRIS).

## Options examinées

| Option | Avantages | Inconvénients |
|---|---|---|
| OAuth2/OIDC avec fournisseur externe | Standard, SSO | Dépendance à un service externe, inadaptée à un déploiement autonome hors ligne |
| JWT signés | Sans état | Révocation difficile ; une clé de signature à protéger |
| **Tokens opaques aléatoires, stockés hachés** | Simple, révocation immédiate, pas de clé de signature | Une requête en base par appel (négligeable ici) |

## Décision

- Format : `flt_` suivi de 32 octets aléatoires (`secrets.token_urlsafe`). En base, seul le
  **SHA-256** du token est stocké (index unique). Un hachage lent est inutile : le token a
  256 bits d'entropie et ne peut pas être deviné par dictionnaire.
- Transport : en-tête `Authorization: Bearer <token>`, jamais dans une URL.
- Scopes hiérarchiques : `read` < `write` < `admin`. `write` inclut `read`, et `admin`
  inclut les deux. `admin` gère les tokens et lit l'audit.
- Un token est affiché **une seule fois** à sa création. Il peut expirer
  (`expires_in_days`) et être révoqué. Un token révoqué ou expiré est refusé avec un `401`
  uniforme.
- **Amorçage** : le premier token `admin` est créé par `flowline admin token create`,
  exécutée dans le conteneur `api` (accès direct à la base). Le token n'est écrit que sur
  stdout.
- La CLI lit le token depuis `FLOWLINE_API_TOKEN_FILE` (recommandé) ou
  `FLOWLINE_API_TOKEN`, **jamais depuis un argument** : il serait visible dans `ps` et
  dans l'historique du shell. L'UI le garde dans `sessionStorage`, limité à l'onglet.
- **Audit** (`audit_events`) : création de case, téléversement, création, annulation et
  relance de job, téléchargement d'artefact, création et révocation de token. L'acteur est
  l'identifiant du token, jamais sa valeur.
- Limitation de débit par token (ou par adresse IP sans token) :
  `security.api.rate_limit_per_minute`.

## Conséquences

- Aucune dépendance externe : le mécanisme fonctionne hors ligne.
- Une future intégration DFIR-IRIS utilisera un token `write` dédié et révocable.

## Risques

- La limitation de débit est tenue en mémoire, par processus : elle n'est pas partagée
  entre plusieurs réplicas de l'API. Ce n'est pas un problème avec le déploiement actuel,
  qui n'en compte qu'une.
- Un token volé reste valide jusqu'à sa révocation ou son expiration. Des tokens à durée
  limitée sont recommandés pour les intégrations.

## Réévaluation

Si une authentification des personnes (comptes, SSO) devient nécessaire.
