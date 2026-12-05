# CLI

La CLI `flowline` est disponible dans l'environnement de développement (`uv run flowline`)
et dans l'image (`docker compose run --rm --no-deps api flowline`).

| Commande | Effet |
|---|---|
| `flowline version` | Affiche la version |
| `flowline config validate [--config-dir DIR]` | Valide la configuration ; code retour 1 si elle est invalide |
| `flowline engines list [--config-dir DIR]` | Liste les moteurs déclarés, leur niveau d'intégration et s'ils sont activés |

Le répertoire de configuration vaut par défaut `./config`, ou `FLOWLINE_CONFIG_DIR`
(`/etc/flowline` dans l'image).

`engines list` reflète la **configuration**, pas un contrôle de santé des workers. Ce
contrôle arrivera avec les premiers workers.

Prévu : gestion des investigations, import de preuves, saisie non exposée d'un mot de passe
d'archive (jamais en argument), lancement, suivi, annulation et relance des jobs, export
des résultats.
