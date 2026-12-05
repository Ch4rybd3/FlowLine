#!/usr/bin/env bash
# Quality gate run by the CI and locally (./scripts/ci.sh). Fails on the first error.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

step() { printf '\n==> %s\n' "$*"; }

step "private and runtime files are not tracked"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  tracked="$(git ls-files -- requirements data secrets .env)"
  if [[ -n "$tracked" ]]; then
    printf 'forbidden tracked files:\n%s\n' "$tracked" >&2
    exit 1
  fi
  git check-ignore -q requirements/CAHIER_DES_CHARGES.md \
    || { echo "requirements/ is not ignored by git" >&2; exit 1; }
else
  echo "not a git work tree: skipped"
fi

step "dependencies (locked)"
uv sync --frozen --all-groups --all-extras --quiet

step "format"
uv run ruff format --check backend tests scripts

step "lint"
uv run ruff check backend tests scripts

step "types"
uv run mypy

step "tests"
uv run pytest --cov=flowline --cov-report=term-missing:skip-covered

step "shipped configuration"
uv run flowline config validate --config-dir config

step "documentation"
NO_MKDOCS_2_WARNING=1 uv run mkdocs build --strict --quiet

step "shell scripts"
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck install.sh scripts/*.sh
else
  echo "shellcheck not installed: skipped (run in CI)"
fi

step "compose file"
if command -v docker >/dev/null 2>&1; then
  FLOWLINE_UID=1000 FLOWLINE_GID=1000 docker compose -f docker-compose.yml config --quiet
else
  echo "docker not installed: skipped"
fi

step "integration tests (PostgreSQL, Valkey)"
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  ./scripts/integration.sh -q
else
  echo "docker not available: skipped (run in CI)"
fi

printf '\nall checks passed\n'
