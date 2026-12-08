#!/usr/bin/env bash
# FlowLine installer: checks prerequisites, prepares directories and permissions,
# generates local secrets (never default ones) and validates the configuration.
# Idempotent: existing secrets are never overwritten.
#
# Usage: ./install.sh [--start]
#   --start  also start the stack, wait until it is healthy and create a first
#            admin API token in secrets/admin_token (0600) if there is none.
set -euo pipefail
umask 077

start=0
for arg in "$@"; do
  case "$arg" in
    --start) start=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) printf 'error: unknown option %s\n' "$arg" >&2; exit 2 ;;
  esac
done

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

if [[ ! -f .env ]]; then
  [[ -f .env.example ]] || err ".env.example not found: is this a complete FlowLine checkout?"
  cp .env.example .env
  info "created .env from .env.example (review it: data directory, API address and port)"
fi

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
mkdir -p "${data_dir}/postgres" \
  "${data_dir}/pipeline/store/evidence" "${data_dir}/pipeline/incoming" \
  "${data_dir}/pipeline/staging/worker_core" "${data_dir}/pipeline/staging/worker_ingest" \
  "${data_dir}/pipeline/staging/worker_plaso" "${data_dir}/pipeline/store/extracted"
chmod 700 "${data_dir}" "${data_dir}/postgres" "${data_dir}/pipeline"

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
new_secret_file secrets/valkey_api_password
new_secret_file secrets/valkey_orchestrator_password
new_secret_file secrets/valkey_worker_core_password
new_secret_file secrets/valkey_worker_ingest_password
new_secret_file secrets/valkey_worker_plaso_password

# The ACL file only contains SHA-256 hashes of the passwords, never the passwords.
# One user per component, least privilege (docs/security/threat-model.md):
#   default      - disabled: every client must authenticate
#   api          - PING; creates and deletes single-use archive secrets
#                  (flowline:secret:*), cannot read them back
#   orchestrator - dispatch and result streams, cancellation events
#   worker_core  - reads its own dispatch stream, writes its own result stream,
#                  listens to cancellation events. Cannot read other workers' streams.
#   worker_ingest - same for its own streams, plus GETDEL (consume once) on
#                  flowline:secret:* (archive passwords).
#   worker_plaso - like worker_core, for its own streams only.
acl_hash() { tr -d '\n' < "$1" | sha256sum | cut -d' ' -f1; }
cat > secrets/valkey_users.acl <<ACL
user default off resetchannels -@all
user api on #$(acl_hash secrets/valkey_api_password) resetchannels %W~flowline:secret:* -@all +@connection +set +del -@dangerous
user orchestrator on #$(acl_hash secrets/valkey_orchestrator_password) resetchannels ~flowline:q:* ~flowline:r:* &flowline:events:* -@all +@read +@write +@stream +@keyspace +@connection +publish -@dangerous
user worker_core on #$(acl_hash secrets/valkey_worker_core_password) resetchannels ~flowline:q:worker_core ~flowline:r:worker_core &flowline:events:cancel -@all +@connection +xreadgroup +xack +xadd +subscribe +unsubscribe -@dangerous
user worker_ingest on #$(acl_hash secrets/valkey_worker_ingest_password) resetchannels ~flowline:q:worker_ingest ~flowline:r:worker_ingest ~flowline:secret:* &flowline:events:cancel -@all +@connection +xreadgroup +xack +xadd +subscribe +unsubscribe +getdel -@dangerous
user worker_plaso on #$(acl_hash secrets/valkey_worker_plaso_password) resetchannels ~flowline:q:worker_plaso ~flowline:r:worker_plaso &flowline:events:cancel -@all +@connection +xreadgroup +xack +xadd +subscribe +unsubscribe -@dangerous
ACL
chmod 600 secrets/valkey_users.acl
info "wrote secrets/valkey_users.acl"

# --- validation ------------------------------------------------------------------
info "validating docker-compose configuration"
docker compose config --quiet

info "building the images"
docker compose build --quiet migrate worker-core worker-ingest worker-plaso

info "validating FlowLine configuration"
docker compose run --rm --no-deps migrate flowline config validate

info "installation checks passed."

if (( start == 0 )); then
  info "start:              docker compose up -d --wait   (or ./install.sh --start)"
  info "first admin token:  docker compose exec -T api flowline admin token create --name admin --scope admin"
  exit 0
fi

info "starting the stack (first start: database initialization, may take a minute)"
docker compose up -d --wait --wait-timeout 300

if [[ -s secrets/admin_token ]]; then
  info "keeping existing secrets/admin_token"
else
  token="$(docker compose exec -T api flowline admin token create --name admin --scope admin | tr -d '\r')"
  [[ "$token" == flt_* ]] || err "admin token creation failed"
  printf '%s\n' "$token" > secrets/admin_token
  chmod 600 secrets/admin_token
  unset token
  info "created a first admin API token in secrets/admin_token (0600, never committed)"
fi

port="$(env_value FLOWLINE_API_PORT)"; port="${port:-8000}"
bind_addr="${bind:-127.0.0.1}"
cat <<EOF

FlowLine is running.
  Web UI:      http://${bind_addr}:${port}/ui/   (paste the token from secrets/admin_token)
  API:         http://${bind_addr}:${port}/api/v1/ready
  CLI token:   export FLOWLINE_API_TOKEN_FILE="$PWD/secrets/admin_token"
  Checks:      ./scripts/verify_deployment.sh && ./scripts/e2e.sh
Create less privileged tokens (write, read) for daily use: docs/user-guide/installation.md
EOF
