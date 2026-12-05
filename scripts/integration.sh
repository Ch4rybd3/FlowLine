#!/usr/bin/env bash
# Runs the integration tests against throwaway PostgreSQL and Valkey containers
# (same pinned images as the deployment). Containers are removed on exit.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

pg_image="$(grep -oE 'postgres:[^ ]+@sha256:[0-9a-f]+' docker-compose.yml | head -n1)"
valkey_image="$(grep -oE 'valkey/valkey:[^ ]+@sha256:[0-9a-f]+' docker-compose.yml | head -n1)"
suffix="flowline-it-$$"
password="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"

cleanup() { docker rm -f "pg-$suffix" "vk-$suffix" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker run -d --name "pg-$suffix" -e POSTGRES_USER=flowline -e POSTGRES_DB=flowline \
  -e POSTGRES_PASSWORD="$password" -p 127.0.0.1::5432 "$pg_image" >/dev/null
docker run -d --name "vk-$suffix" -p 127.0.0.1::6379 "$valkey_image" \
  valkey-server --save "" --appendonly no >/dev/null

for _ in $(seq 60); do
  docker exec "pg-$suffix" pg_isready -U flowline -d flowline -h 127.0.0.1 >/dev/null 2>&1 && break
  sleep 1
done
pg_port="$(docker port "pg-$suffix" 5432 | head -n1 | cut -d: -f2)"
vk_port="$(docker port "vk-$suffix" 6379 | head -n1 | cut -d: -f2)"

export FLOWLINE_TEST_DATABASE_URL="postgresql+psycopg://flowline:${password}@127.0.0.1:${pg_port}/flowline"
export FLOWLINE_TEST_VALKEY_URL="redis://127.0.0.1:${vk_port}/0"
uv run pytest -m integration -rs tests/integration "$@"
