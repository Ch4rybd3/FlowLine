# API REST : conventions

## Principes

- Versionnée sous `/api/v1/`. Schéma OpenAPI servi sur `/api/v1/openapi.json`.
- Les pages interactives (`/docs`, `/redoc`) sont **désactivées** dans le service.
- En-têtes de sécurité sur toutes les réponses : `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, CSP `default-src 'none'`,
  `Cache-Control: no-store`.
- Publication sur la boucle locale par défaut. TLS assuré par un reverse proxy.
- Aucun endpoint n'accepte de commande ou d'option shell.

## Endpoints disponibles (Phase 0)

### `GET /api/v1/health`

Sonde de vivacité : le processus répond. Ne vérifie pas les dépendances.

```json
{"status": "ok", "version": "0.0.1"}
```

## Prévu en Phase 1

Authentification par token à scopes (`read`, `write`, `admin`), stocké haché et révocable ;
`GET /api/v1/ready` (base et queue) ; ressources `cases`, `evidence`, `jobs`, `tasks`,
`artifacts`, `engines`. Les chemins exacts, les schémas et les codes HTTP seront fixés et
documentés en Phase 1, avec des exemples.
