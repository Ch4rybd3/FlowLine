#!/usr/bin/env bash
# Verifies, on a RUNNING FlowLine stack, that the security properties declared in
# the architecture are effectively applied. Run after `docker compose up -d --wait`.
# Exit code is non-zero if any check fails.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")/.." || exit 2

failures=0
pass() { printf '  [PASS] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*"; failures=$((failures + 1)); }
check() { local desc="$1"; shift; if "$@" >/dev/null 2>&1; then pass "$desc"; else fail "$desc"; fi; }
check_not() { local desc="$1"; shift; if "$@" >/dev/null 2>&1; then fail "$desc"; else pass "$desc"; fi; }
# expect DESC PATTERN CMD...: passes when the command output matches PATTERN.
expect() {
  local desc="$1" pattern="$2" out; shift 2
  out="$("$@" 2>&1)"
  if grep -qE "$pattern" <<<"$out"; then pass "$desc"; else fail "$desc (got: ${out:0:80})"; fi
}
cond() { local desc="$1"; shift; if "$@"; then pass "$desc"; else fail "$desc"; fi; }

services=(database queue api orchestrator worker-core worker-ingest worker-plaso)
workers=(worker-core worker-ingest worker-plaso)

for svc in "${services[@]}"; do
  cid="$(docker compose ps -q "$svc")"
  if [[ -z "$cid" ]]; then fail "$svc: container running"; continue; fi
  echo "service $svc"
  uid="$(docker compose exec -T "$svc" id -u 2>/dev/null | tr -d '\r')"
  cond "runs as non-root (uid '${uid}')" test -n "$uid" -a "$uid" != "0"
  expect "read-only root filesystem" '^true$' docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$cid"
  expect "not privileged" '^false$' docker inspect -f '{{.HostConfig.Privileged}}' "$cid"
  capeff="$(docker compose exec -T "$svc" sh -c "grep CapEff /proc/self/status | awk '{print \$2}'" 2>/dev/null | tr -d '\r')"
  cond "no effective capabilities ($capeff)" test "$capeff" = "0000000000000000"
  expect "no-new-privileges" 'no-new-privileges:true' docker inspect -f '{{json .HostConfig.SecurityOpt}}' "$cid"
  mounts="$(docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' "$cid")"
  cond "Docker socket not mounted" test "${mounts/docker.sock/}" = "$mounts"
  expect "pids limit set" '^[1-9][0-9]*$' docker inspect -f '{{.HostConfig.PidsLimit}}' "$cid"
  expect "memory limit set" '^[1-9][0-9]*$' docker inspect -f '{{.HostConfig.Memory}}' "$cid"
done

echo "network"
project="$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
expect "control network is internal (no egress)" '^true$' docker network inspect -f '{{.Internal}}' "${project}_control"
check_not "database has no outbound network access" \
  docker compose exec -T database sh -c 'timeout 5 bash -c "</dev/tcp/1.1.1.1/443"'
published="$(docker compose port api 8000 2>/dev/null)"
case "$published" in
  127.0.0.1:*|"[::1]":*) pass "API published on loopback only ($published)" ;;
  *) fail "API published on loopback only ($published)" ;;
esac

for w in "${workers[@]}"; do
  check_not "$w has no outbound network access" \
    docker compose exec -T "$w" python -c 'import socket; socket.create_connection(("1.1.1.1", 443), timeout=5)'
  check_not "$w cannot reach the database" \
    docker compose exec -T "$w" python -c 'import socket; socket.create_connection(("database", 5432), timeout=5)'
  check "$w reaches the queue" \
    docker compose exec -T "$w" python -c 'import socket; socket.create_connection(("queue", 6379), timeout=5)'
done

for w in "${workers[@]}"; do
  echo "worker isolation ($w)"
  worker_cid="$(docker compose ps -q "$w")"
  expect "sees evidence read-only" 'evidence:false' \
    docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data/store/evidence"}}evidence:{{.RW}}{{end}}{{end}}' "$worker_cid"
  check_not "cannot write evidence" \
    docker compose exec -T "$w" sh -c 'touch /data/store/evidence/probe'
  check_not "does not see results, uploads or the database files" \
    docker compose exec -T "$w" sh -c 'ls /data/store/results || ls /data/incoming || ls /data/postgres'
  if [[ "$w" == worker-plaso ]]; then
    expect "sees extracted files read-only" 'extracted:false' \
      docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data/store/extracted"}}extracted:{{.RW}}{{end}}{{end}}' "$worker_cid"
    check_not "cannot write extracted files" \
      docker compose exec -T "$w" sh -c 'touch /data/store/extracted/probe'
    check_not "does not see other staging areas" \
      docker compose exec -T "$w" sh -c 'ls /data/staging/worker_ingest || ls /data/staging/worker_core'
  else
    check_not "does not see extracted files or the Plaso staging area" \
      docker compose exec -T "$w" sh -c 'ls /data/store/extracted || ls /data/staging/worker_plaso'
  fi
  check_not "has no database secret" \
    docker compose exec -T "$w" sh -c 'ls /run/secrets/postgres_password'
done
check_not "worker-core cannot see the ingest staging area" \
  docker compose exec -T worker-core sh -c 'ls /data/staging/worker_ingest'
expect "ingest secret directory is a private tmpfs" '^tmpfs 700$' \
  docker compose exec -T worker-ingest sh -c 'printf "%s %s\n" "$(stat -f -c %T /run/flowline-secrets)" "$(stat -c %a /run/flowline-secrets)"'
check_not "ingest secret directory is not executable" \
  docker compose exec -T worker-ingest sh -c 'cp /bin/true /run/flowline-secrets/x && /run/flowline-secrets/x; s=$?; rm -f /run/flowline-secrets/x; exit $s'

echo "queue access control"
expect "unauthenticated client cannot write" 'NOAUTH|NOPERM' \
  docker compose exec -T queue valkey-cli SET flowline:q:probe 1
expect "unauthenticated client cannot read keys" 'NOAUTH|NOPERM' \
  docker compose exec -T queue valkey-cli GET flowline:q:probe
if [[ -r secrets/valkey_orchestrator_password ]]; then
  check "orchestrator user can write in its namespace" sh -c \
    'docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_orchestrator_password)" queue valkey-cli --user orchestrator SET flowline:q:probe 1 | grep -q OK'
  expect "orchestrator user cannot write outside its namespace" 'NOPERM' sh -c \
    'docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_orchestrator_password)" queue valkey-cli --user orchestrator SET other:probe 1'
  expect "orchestrator user cannot read the secrets namespace" 'NOPERM' sh -c \
    'docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_orchestrator_password)" queue valkey-cli --user orchestrator GET flowline:secret:probe'
  expect "orchestrator user cannot run dangerous commands" 'NOPERM' sh -c \
    'docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_orchestrator_password)" queue valkey-cli --user orchestrator FLUSHALL'
  docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_orchestrator_password)" queue \
    valkey-cli --user orchestrator DEL flowline:q:probe >/dev/null 2>&1
fi

if [[ -r secrets/valkey_worker_core_password ]]; then
  wcli() { docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_worker_core_password)" queue valkey-cli --user worker_core "$@"; }
  expect "worker user cannot read another worker's stream" 'NOPERM' wcli XRANGE flowline:q:worker_plaso - +
  expect "worker user cannot forge another worker's results" 'NOPERM' wcli XADD flowline:r:worker_plaso '*' m x
  expect "worker user cannot publish events" 'NOPERM' wcli PUBLISH flowline:events:cancel x
  expect "worker user cannot kill client connections" 'NOPERM' wcli CLIENT KILL TYPE normal
  expect "worker user cannot read keys" 'NOPERM' wcli GET flowline:secret:probe
  expect "worker_core user cannot consume archive secrets" 'NOPERM' wcli GETDEL flowline:secret:probe
fi

if [[ -r secrets/valkey_worker_plaso_password ]]; then
  pcli() { docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_worker_plaso_password)" queue valkey-cli --user worker_plaso "$@"; }
  expect "worker_plaso user cannot consume archive secrets" 'NOPERM' pcli GETDEL flowline:secret:probe
  expect "worker_plaso user cannot read another worker's stream" 'NOPERM' pcli XRANGE flowline:q:worker_ingest - +
fi

if [[ -r secrets/valkey_api_password && -r secrets/valkey_worker_ingest_password ]]; then
  acli() { docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_api_password)" queue valkey-cli --user api "$@"; }
  icli() { docker compose exec -T -e REDISCLI_AUTH="$(cat secrets/valkey_worker_ingest_password)" queue valkey-cli --user worker_ingest "$@"; }
  probe="flowline:secret:sec_verify_deployment_probe_0000000000000"
  expect "api user can store a secret" '^OK$' acli SET "$probe" x EX 60 NX
  expect "api user cannot read a secret back" 'NOPERM' acli GET "$probe"
  expect "api user cannot write outside the secrets namespace" 'NOPERM' acli SET flowline:q:worker_ingest x
  expect "ingest user cannot read a secret without consuming it" 'NOPERM' icli GET "$probe"
  expect "ingest user consumes a secret once" '^x$' icli GETDEL "$probe"
  expect "a consumed secret is gone" '^$' icli GETDEL "$probe"
  expect "ingest user cannot list keys" 'NOPERM' icli KEYS 'flowline:secret:*'
  expect "ingest user cannot read another worker's stream" 'NOPERM' icli XRANGE flowline:q:worker_core - +
fi

echo "api"
check "health endpoint responds" sh -c "curl -fsS http://${published}/api/v1/health | grep -q '\"ok\"'"
check "readiness endpoint reports all checks ok" sh -c "curl -fsS http://${published}/api/v1/ready | grep -q '\"ready\"'"
expect "API requires authentication" '^401$' curl -s -o /dev/null -w '%{http_code}' "http://${published}/api/v1/cases"

echo
if (( failures > 0 )); then echo "$failures check(s) FAILED"; exit 1; fi
echo "all checks passed"
