# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Added - Phase 3 (Plaso)

- `plaso` engine (Plaso 20261027) and `worker-plaso` worker, built from the official
  `log2timeline/plaso` image pinned by digest; FlowLine runtime in a separate uv-managed
  CPython 3.12.16 virtual environment (ADR-0019).
- Run driver `flowline.plaso.run`: `log2timeline.py`, then `pinfo.py` and `psort.py`
  exports (`json_line`, `dynamic` CSV, UTC, `--include_all`: no deduplication), without
  shell and with a minimal environment; report `plaso_run.json` (argv, exit codes,
  durations, counters). The `.plaso` storage file is made read-only after log2timeline.
- Analysis tasks receive the whole extracted tree of their evidence item (read-only
  `extracted/` input, `InputDescriptor.kind = "tree"`), or the evidence file when nothing
  was extracted; a task whose extracted files were removed fails before dispatch with an
  explicit message.
- Engines may declare `accepts_unrecognized` (they recognize inputs themselves) and scalar
  `parameters` in `engines.yaml`, copied into each task and checked by the adapter.
- Plaso statuses: `partial` when an export or pinfo fails or the session is aborted;
  Plaso extraction warnings reported with their count.
- Deployment: `worker-plaso` service (evidence and extracted files read-only, own staging,
  `FLOWLINE_PLASO_MEMORY`, pids limit 512), Valkey user `worker_plaso`, checks in
  `verify_deployment.sh`; `e2e.sh` runs the real Plaso on a known synthetic dataset and
  checks the expected events.
- Tests with SYNTHETIC Plaso stand-ins (`tests/fixtures/fake_plaso`) for the adapter,
  driver and pipeline; Plaso tool reference; ADR-0019.

### Changed - Phase 3

- Plaso is `integrated` and enabled; the `timeline` profile can now succeed.
- Plaso receives every extracted file, including files FlowLine does not classify (owner
  decision, ADR-0019); the `filestat` parser is excluded because it would date FlowLine's
  working copies, not the original files.
- `RLIMIT_NPROC` is not applied to the Plaso process: it counts every process of the host
  uid and prevented Plaso from starting its workers in deployment; the container pids
  limit bounds Plaso instead.

### Added - Phase 2 (ingestion and inventory)

- `ingest` engine and `worker-ingest` worker: format identification from content
  (signatures, libmagic), safe extraction of zip (ZipCrypto, AES), 7z (including encrypted
  headers), tar and compressed tar, gzip, xz and bzip2 streams, with py7zr, pyzipper and the
  standard library, in an isolated `python -I -B` subprocess (ADR-0017).
- Extraction hardening: sanitized or refused names (traversal, absolute paths, NUL, control
  and bidi characters), descriptor-relative `O_NOFOLLOW|O_EXCL` writes, collision renaming,
  links and special files never created, size, ratio, entry-count and nesting limits on
  bytes actually written, truncated and corrupted archive detection, `partial` status.
- Archive passwords: single-use queue secrets (`SET NX EX` / `GETDEL`), private tmpfs file
  in the worker, never in the database, logs, audit, argv or job metadata; API
  `archive_passwords` on job creation and retry; CLI `--password-for` (hidden prompt) and
  `--password-file` (0600 file); UI password fields; `missing_secret` and `wrong_secret`
  errors, never retried automatically.
- Inventory: `extractions` and `inventory_items` tables (migration 0002), artifact family
  classification (path glob and signature), unrecognized files reported and never processed;
  API `GET /evidence/{id}/extractions`, `GET /evidence/{id}/inventory`,
  `GET /inventory/{id}/content`; CLI `evidence show`, `evidence inventory`; UI inventory view.
- Declared evidence kind at upload (`?kind=`, `--kind`), kept next to the detected kind;
  `format_mismatch` reported.
- Two-stage planning: pre-task chain per evidence, then profile engines selected from the
  inventory families; unavailable engines make a job `partial` only when matching artifacts
  exist.
- Trusted import of worker outputs (ADR-0018): descriptor walk without following links,
  copy into new inodes, recomputed hashes, roles declared per engine (`produces`), import in
  three crash-safe steps.
- Retention of extracted trees (`storage.retention.work_cleanup`), inventory kept.
- Opt-in tests on real collections (`FLOWLINE_TEST_ARCHIVES_DIR`, a directory or a single
  archive outside the repository). Validated on a real UAC collection (tar, 5.2 GB,
  22,741 entries, 222 nested compressed files) through the deployed pipeline.
- Purge of the extracted files of a finished job: `POST /extractions/{id}/purge` (admin,
  audited) and `flowline evidence purge-extracted`.
- `./install.sh --start`: creates `.env` from the template when missing, builds, starts,
  waits for health and writes a first admin token to `secrets/admin_token` (0600).

### Changed - Phase 2

- `linux_logs` family matches files below `var/log/` subdirectories too (systemd journal,
  `apt/`...): found on a real UAC collection, where they were reported as unrecognized.
- Profile `integrity` renamed `inventory`; `pipeline.pre_tasks` defaults to
  `[integrity_check, ingest]`.
- A `partial` dependency satisfies the tasks that depend on it (its status stays visible).
- Valkey ACLs: `api` may create and delete archive secrets without reading them back;
  `worker_ingest` may only consume them (`GETDEL`).
- Queue unavailability returns `503` instead of `500`.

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
