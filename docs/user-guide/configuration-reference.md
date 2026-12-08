# Configuration reference

<!-- GENERATED FILE - do not edit. Run: uv run python scripts/gen_config_reference.py -->

This page is generated from the configuration schema (`backend/flowline/core/config.py`).
Every parameter lists its type, default value, accepted range and, when relevant, its
security impact. Unknown keys are rejected. Secrets are never configured in these files.

## `config/pipeline.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `concurrency.global_max_running_tasks` | int | `4` | >= 1, <= 256 | Maximum number of tasks running at once, all engines. |  |
| `concurrency.default_engine_max_running_tasks` | int | `1` | >= 1, <= 64 | Per-engine limit applied when an engine does not set max_concurrency. |  |
| `retry.default_max_attempts` | int | `3` | >= 1, <= 10 | Total attempts allowed per task, automatic and operator retries included. |  |
| `retry.automatic` | bool | `false` |  | Retry failed, timed out or interrupted tasks automatically. Off by default: operators retry explicitly. |  |
| `retry.backoff_seconds` | int | `60` | >= 0, <= 86400 | Delay before an automatic retry is dispatched. |  |
| `default_priority` | int | `50` | >= 0, <= 100 | Default job priority. |  |
| `pre_tasks` | list | `["integrity_check", "ingest"]` |  | Engines run on every evidence item, one after the other in this order, before the profile engines. Analysis of an evidence item is planned once they are finished, from the inventory they produced. |  |
| `poll_interval_seconds` | float | `1.0` | >= 0.1, <= 60 | Orchestrator scheduling loop interval. |  |
| `worker_heartbeat_seconds` | int | `10` | >= 1, <= 300 | Interval between two worker heartbeats. |  |
| `worker_lost_after_seconds` | int | `60` | >= 5, <= 3600 | A running attempt whose worker has not reported it for this long is marked interrupted. |  |
| `log_format` | "json" or "console" | `"json"` |  | Structured log output format. |  |
| `log_level` | "DEBUG" or "INFO" or "WARNING" or "ERROR" | `"INFO"` |  | Minimum log level. | DEBUG may log file paths from evidence; secrets are redacted at every level. |

## `config/security.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `archive.max_entries` | int | `250000` | >= 1, <= 10000000 | Maximum number of entries in one archive (all nesting levels). | Protects against entry-count exhaustion. |
| `archive.max_total_uncompressed_bytes` | int | `53687091200` | >= 1048576 | Maximum total extracted size of one evidence item. | Decompression bomb protection; enforced while extracting. |
| `archive.max_entry_uncompressed_bytes` | int | `21474836480` | >= 1024 | Maximum extracted size of a single entry. | Enforced on bytes actually written, not on declared sizes. |
| `archive.max_compression_ratio` | int | `250` | >= 10, <= 100000 | Maximum ratio uncompressed/compressed for one entry. | Decompression bomb protection. |
| `archive.max_nesting_depth` | int | `2` | >= 0, <= 5 | How many levels of nested archives are extracted (0: none). | Prevents uncontrolled recursion. |
| `archive.max_path_bytes` | int | `1024` | >= 64, <= 4096 | Maximum length of an extracted relative path. |  |
| `archive.max_name_bytes` | int | `255` | >= 16, <= 255 | Maximum length of one path component. |  |
| `process.default_timeout_seconds` | int | `14400` | >= 10, <= 604800 | Wall-clock timeout of an engine process when the engine sets none. | Every external process has a timeout; there is no 'unlimited'. |
| `process.kill_grace_seconds` | int | `10` | >= 1, <= 300 | Delay between SIGTERM and SIGKILL on timeout or cancel. |  |
| `process.max_memory_bytes` | int | `8589934592` | >= 67108864 | Address-space limit (RLIMIT_AS) of an engine process. | Container memory limits apply in addition. |
| `process.max_processes` | int | `256` | >= 8, <= 65536 | Process limit (RLIMIT_NPROC) of an engine process. | Fork bomb protection; container pids_limit applies too. |
| `process.max_output_file_bytes` | int | `107374182400` | >= 1048576 | Largest file an engine process may write (RLIMIT_FSIZE). |  |
| `process.max_captured_stream_bytes` | int | `16777216` | >= 65536, <= 1073741824 | stdout/stderr bytes kept per stream; the rest is truncated and flagged. |  |
| `api.bind_address` | str | `"127.0.0.1"` |  | Address the API publishes on the host. | Loopback by default. Any other value requires a HTTPS reverse proxy (see docs). |
| `api.max_upload_bytes` | int | `21474836480` | >= 1048576 | Maximum size of one upload through the API. | Larger evidence should be imported through the CLI. |
| `api.rate_limit_per_minute` | int | `600` | >= 10, <= 100000 | Requests allowed per minute and per token (or per client address when unauthenticated). | Limits brute force and accidental overload. |
| `api.max_page_size` | int | `200` | >= 10, <= 1000 | Largest page of a list. |  |
| `api.cors_allowed_origins` | list | `[]` |  | Allowed CORS origins. Empty: no cross-origin access. | Never use '*'. |
| `secrets.archive_secret_ttl_seconds` | int | `3600` | >= 60, <= 86400 | Lifetime of an archive password handed to the ingestion worker. | Secrets are deleted after use or when this TTL expires. |

## `config/storage.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `backend` | "local" | `"local"` |  | Storage backend. Only 'local' exists in this version. |  |
| `layout_version` | 2 | `2` |  | Version of the logical storage layout (ADR-0015). |  |
| `local.root` | str | `"/data"` |  | Root directory of local storage (path inside the containers). | Must not be shared with other applications. |
| `retention.work_cleanup` | "on_job_completion" or "on_job_success" or "manual" | `"on_job_success"` |  | When temporary work areas (extractions, scratch) are removed. Work areas of failed jobs are kept for diagnosis by default. |  |
| `retention.results_retention_days` | int \| None | `null` | >= 1 | Days before results of a closed case may be purged. Null: never purged automatically. | Evidence and native outputs are never purged implicitly. |

## `config/engines.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `engines` | list | `[]` |  | Declared engines. |  |

Each entry of `engines`:

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `id` | str | **required** | pattern `^[a-z][a-z0-9_]{0,63}$` | Stable engine identifier. |  |
| `name` | str | **required** | min length 1 | Display name. |  |
| `integration_status` | "planned" or "experimental" or "integrated" | **required** |  | Honest integration level. Only experimental/integrated engines can be enabled. |  |
| `enabled` | bool | `false` |  | Whether the orchestrator may dispatch to it. |  |
| `worker` | str | **required** | pattern `^[a-z][a-z0-9_]{0,63}$` | Worker (queue) that runs this engine. |  |
| `accepted_families` | list | `[]` |  | Artifact families the engine may receive. |  |
| `max_concurrency` | int \| None | `null` | >= 1, <= 64 | Per-engine concurrent tasks. |  |
| `timeout_seconds` | int \| None | `null` | >= 10, <= 604800 | Engine timeout; overrides the default. |  |
| `produces` | list | `["native"]` |  | Output roles the engine may produce. 'extraction' (files extracted from evidence, stored under extracted/) is accepted only from engines declaring it. | Output trees of an undeclared role are refused by the orchestrator. |
| `accepts_unrecognized` | bool | `false` |  | The engine recognizes its inputs itself (e.g. Plaso parser signatures): it is also scheduled when the inventory holds files FlowLine did not classify, and it receives the whole extracted tree (ADR-0019). |  |
| `parameters` | dict | `{}` |  | Engine parameters copied into every task of the engine (recorded with each attempt). Names and types are checked by the engine adapter. | Only scalar values; adapters refuse unknown names. Never free-form command lines. |
| `accepts_secrets` | bool | `false` |  | Whether the engine receives the archive password given for an evidence item (single-use, through a private temporary file). | Only the engine that opens archives needs it; no other engine ever receives it. |
| `network_access` | false | `false` |  | Engines never get outbound network access in this version. | Fixed to false; a future change requires an ADR. |

## `config/artifact_mapping.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `families` | list | `[]` |  | Family rules. |  |

Each entry of `families`:

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `id` | str | **required** | pattern `^[a-z][a-z0-9_]{0,63}$` | Artifact family identifier. |  |
| `description` | str | **required** | min length 1 | What it covers. |  |
| `evidence_kinds` | list | `[]` |  | Evidence kinds that are this family as a whole. |  |
| `path_globs` | list | `[]` |  | Case-insensitive globs matched against inventory paths ('/' separated). |  |
| `magic_hex` | str \| None | `null` | pattern `^([0-9a-f]{2}){1,32}$` | Optional file signature (hex) at offset 0 confirming the match. |  |

## `config/profiles.yaml`

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `schema_version` | 1 | `1` |  | Configuration schema version. |  |
| `profiles` | list | `[]` |  | Profiles. |  |

Each entry of `profiles`:

| Key | Type | Default | Constraints | Description | Security |
|---|---|---|---|---|---|
| `id` | str | **required** | pattern `^[a-z][a-z0-9_]{0,63}$` | Profile identifier. |  |
| `version` | str | **required** | min length 1 | Profile version, recorded with each job. |  |
| `description` | str | **required** | min length 1 | Purpose. |  |
| `engines` | list | `[]` |  | Engines the profile may use (if enabled). |  |
| `include_families` | list | `[]` |  | Restrict to these families. Empty: all. |  |
| `exclude_families` | list | `[]` |  | Families never processed by this profile. |  |
