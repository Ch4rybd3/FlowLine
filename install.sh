#!/usr/bin/env bash
# FlowLine installer: checks prerequisites, prepares directories and permissions,
# generates local secrets (never default ones) and validates the configuration.
# Idempotent: existing secrets are never overwritten.
set -euo pipefail
umask 077

cd "$(dirname "$(readlink -f "$0")")"

err() { printf 'error: %s\n' "$*" >&2; exit 1; }
info() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }

# --- prerequisites -----------------------------------------------------------
command -v docker >/dev/null 2>&1 || err "docker is not installed (https://docs.docker.com/engine/install/)"
docker info >/dev/null 2>&1 || err "cannot reach the Docker daemon (is it running? is your user allowed to use it?)"
docker compose version >/dev/null 2>&1 || err "Docker Compose v2 plugin is required ('docker compose')"
compose_version="$(docker compose version --short | sed 's/^v//')"
compose_major="${compose_version%%.*}"
rest="${compose_version#*.}"; compose_minor="${rest%%.*}"
if (( compose_major < 2 || (compose_major == 2 && compose_minor < 24) )); then
  err "Docker Compose >= 2.24 required (found ${compose_version})"
fi
command -v sha256sum >/dev/null 2>&1 || err "sha256sum is required (coreutils)"

if [[ "$(id -u)" -eq 0 && "${FLOWLINE_ALLOW_ROOT:-0}" != "1" ]]; then
  err "do not run install.sh as root: containers run as the invoking user (set FLOWLINE_ALLOW_ROOT=1 to override)"
fi

[[ -f .env ]] || err ".env not found: run 'cp .env.example .env' and review it first"

# --- .env: identity ----------------------------------------------------------
set_env() {  # set_env KEY VALUE (only when the key is present and empty)
  if grep -qE "^$1=$" .env; then
    sed -i "s|^$1=$|$1=$2|" .env
    info "set $1=$2 in .env"
  fi
}
set_env FLOWLINE_UID "$(id -u)"
set_env FLOWLINE_GID "$(id -g)"

env_value() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2-; }
uid="$(env_value FLOWLINE_UID)"; gid="$(env_value FLOWLINE_GID)"
[[ "$uid" =~ ^[0-9]+$ && "$gid" =~ ^[0-9]+$ ]] || err "FLOWLINE_UID/FLOWLINE_GID in .env must be numeric"
(( uid != 0 )) || err "FLOWLINE_UID must not be 0 (root)"
[[ "$uid" == "$(id -u)" ]] || warn "FLOWLINE_UID ($uid) differs from your uid ($(id -u)): secrets may be unreadable by containers"

bind="$(env_value FLOWLINE_API_BIND)"
if [[ -n "$bind" && "$bind" != "127.0.0.1" && "$bind" != "::1" ]]; then
  warn "FLOWLINE_API_BIND=$bind exposes the API beyond loopback: put it behind an HTTPS reverse proxy (docs/deployment)"
fi

# --- directories ---------------------------------------------------------------
data_dir="$(env_value FLOWLINE_DATA_DIR)"; data_dir="${data_dir:-./data}"
info "preparing data directory ${data_dir}"
mkdir -p "${data_dir}/postgres"
chmod 700 "${data_dir}" "${data_dir}/postgres"

info "preparing secrets directory"
mkdir -p secrets
chmod 700 secrets

# --- secrets -------------------------------------------------------------------
random_secret() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 40; }

new_secret_file() {  # new_secret_file PATH
  if [[ -s "$1" ]]; then
    info "keeping existing $1"
  else
    random_secret > "$1"
    chmod 600 "$1"
    info "generated $1"
  fi
}

new_secret_file secrets/postgres_password
new_secret_file secrets/valkey_orchestrator_password

# The ACL file only contains SHA-256 hashes of the passwords, never the passwords.
orchestrator_hash="$(tr -d '\n' < secrets/valkey_orchestrator_password | sha256sum | cut -d' ' -f1)"
cat > secrets/valkey_users.acl <<ACL
user default on nopass resetchannels -@all +ping
user orchestrator on #${orchestrator_hash} resetchannels ~flowline:q:* ~flowline:r:* &flowline:events:* -@all +@read +@write +@stream +@keyspace +@connection -@dangerous
ACL
chmod 600 secrets/valkey_users.acl
info "wrote secrets/valkey_users.acl"

# --- validation ------------------------------------------------------------------
info "validating docker-compose configuration"
docker compose config --quiet

info "building the control-plane image"
docker compose build --quiet api

info "validating FlowLine configuration"
docker compose run --rm --no-deps api flowline config validate

info "installation checks passed. Start with: docker compose up -d"
