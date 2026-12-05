# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Added - Phase 1 (core pipeline)

- PostgreSQL persistence (SQLAlchemy 2, Alembic migrations, one-shot `migrate` service).
- REST API v1: cases, streamed evidence upload (SHA-256 on the fly, size limit, write-once
  read-only storage), jobs (plan, tasks, append-only attempts), cancel, retry, artifacts
  and download, engines and worker health, profiles, settings, health and readiness.
- API authentication: hashed bearer tokens with `read`/`write`/`admin` scopes, expiry,
  revocation; audit log; per-token rate limiting; strict validation; security headers;
  committed OpenAPI document (`docs/api/openapi.json`) checked by a test.
- Orchestrator: plan from profile and pre-tasks (unavailable engines recorded, job
  `partial`), dependencies, priorities, global and per-engine concurrency, cancellation
  (withdrawal of undelivered messages, notification otherwise), explicit retry with new
  attempts, lost-attempt detection (`interrupted`), trusted import of worker outputs.
- Valkey Streams transport with one result stream per worker and per-component ACL users;
  the `default` user is disabled.
- `worker-core` worker and `integrity_check` (GNU coreutils `sha256sum`, not a parser).
- CLI client (`case`, `evidence`, `job`, `artifact`, `engines status`, `status`) and
  administration commands (`admin migrate`, `admin token`).
- Light web UI at `/ui/` (vanilla JS, `textContent` only, strict CSP).
- `scripts/e2e.sh` (Phase 1 exit criteria on a deployed stack), `scripts/integration.sh`
  (real PostgreSQL and Valkey), both run by the CI.
- ADR-0015 (storage layout v2, staging, per-worker result streams), ADR-0016 (API
  authentication).

### Changed

- Storage layout v2 (`evidence/`, `inventory/`, `results/` top-level prefixes); workers
  write to a staging area imported by the orchestrator (supersedes parts of ADR-0003 and
  ADR-0006).
- Data root comes from `storage.local.root` (`FLOWLINE_DATA_ROOT` overrides it).
- Logs: the whole serialized line is scrubbed of token-like values, in JSON and text format.

### Fixed

- Valkey read with `block_ms=0` blocked forever instead of returning immediately.

### Added - Phase 0 (foundations)

- Repository layout, `.gitignore` excluding the private specification, runtime data and secrets.
- Architecture documentation (three planes, data flow, threat model, deployment) and 13 ADRs.
- Domain model: cases, evidence, jobs, tasks, append-only attempts, artifacts with provenance.
- Job/task state machine and job status aggregation (partial results).
- Validated YAML configuration (pipeline, security, storage, engines, artifact mapping,
  profiles) with a generated reference.
- Engine adapter contract and a safe process runner (no shell, secret-free argv and env,
  timeout and process-group kill, rlimits, capped and redacted output capture).
- Versioned JSON queue message schemas (`task.dispatch` v1, `task.result` v1).
- Storage interface and logical layout v1 (write-once, per-attempt prefixes).
- Hardened Docker Compose base: PostgreSQL 17, Valkey 8, API skeleton (`/api/v1/health`).
- `install.sh` (no default secrets), `scripts/verify_deployment.sh`, `scripts/ci.sh`,
  GitHub Actions workflow, MkDocs documentation.
- License: PolyForm Shield 1.0.0.
- ADR-0014: no custom parsers; unrecognized files are reported, never processed.

### Not yet implemented

- Ingestion, safe extraction, inventory and format detection (Phase 2); every forensic
  engine (Phases 3-6); normalization and reports (Phase 7).
