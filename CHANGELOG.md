# Changelog

All notable changes are documented here. Format: [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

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

- Persistence, orchestrator, API authentication (Phase 1); ingestion (Phase 2); every forensic
  engine (Phases 3-6); normalization (Phase 7).
