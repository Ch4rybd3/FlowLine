# ADR-0010 : Frontend minimal et distribution

- **Statut** : Acceptée
- **Date** : 2026-12-05

## Contexte

Une interface très légère (§10.2) qui consomme exclusivement l'API, sans timeline interactive.

## Options examinées

| Option | Pour | Contre |
|---|---|---|
| SPA (React/Vue) avec chaîne de build | Riche | Chaîne npm lourde, surface de dépendances importante |
| Rendu serveur (Jinja) dans FastAPI | Simple | Risque de contourner l'API (accès direct à la base) |
| **HTML + JavaScript natif statique, servi par le service API sous `/ui/`** | Aucune chaîne de build, aucune dépendance npm, consomme l'API comme un client tiers | Ergonomie limitée, ce qui suffit au périmètre |

## Décision

- Fichiers statiques dans `frontend/`, servis en lecture seule sous `/ui/`. Aucune
  dépendance tierce chargée depuis un CDN.
- L'interface n'appelle que `/api/v1/` avec un token. Elle ne connaît pas la base.
- CSP stricte spécifique à `/ui/` (`script-src 'self'`, pas d'inline). Les données
  d'analyse sont affichées via `textContent`, jamais `innerHTML` : les résultats sont des
  données non fiables.
- Le mot de passe d'archive est saisi dans un champ `password` et envoyé une seule fois. Il
  n'est conservé ni en `localStorage` ni dans l'URL.

## Conséquences

L'interface peut être désactivée sans impact. Elle pourra être extraite dans un conteneur
statique séparé si nécessaire.

## Réévaluation

Si les besoins d'interface dépassent le suivi et le téléchargement.
