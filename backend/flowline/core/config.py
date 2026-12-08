"""Configuration schema, loading and cross-validation.

Non-sensitive configuration lives in ``config/*.yaml`` (versioned). Secrets are
never read from these files: they come from files under ``secrets/`` mounted at
runtime (see docs/user-guide/configuration.md).

Every field declares a description and, where relevant, its security impact
(``json_schema_extra={"security": ...}``). ``scripts/gen_config_reference.py``
turns this into the configuration reference; a test keeps it in sync.
"""

from __future__ import annotations

import fnmatch
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from flowline.core.errors import ConfigurationError
from flowline.core.models import IDENTIFIER_PATTERN

CONFIG_SCHEMA_VERSION = 1
MAX_CONFIG_FILE_BYTES = 1024 * 1024

KiB = 1024
MiB = 1024 * KiB
GiB = 1024 * MiB


def _sec(text: str) -> dict[str, Any]:
    return {"security": text}


EngineId = Annotated[str, Field(pattern=IDENTIFIER_PATTERN)]
FamilyId = Annotated[str, Field(pattern=IDENTIFIER_PATTERN)]


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- pipeline.yaml


class LogFormat(StrEnum):
    JSON = "json"
    CONSOLE = "console"


class ConcurrencyConfig(ConfigModel):
    global_max_running_tasks: int = Field(
        4, ge=1, le=256, description="Maximum number of tasks running at once, all engines."
    )
    default_engine_max_running_tasks: int = Field(
        1,
        ge=1,
        le=64,
        description="Per-engine limit applied when an engine does not set max_concurrency.",
    )


class RetryConfig(ConfigModel):
    default_max_attempts: int = Field(
        3,
        ge=1,
        le=10,
        description="Total attempts allowed per task, automatic and operator retries included.",
    )
    automatic: bool = Field(
        False,
        description="Retry failed, timed out or interrupted tasks automatically. Off by "
        "default: operators retry explicitly.",
    )
    backoff_seconds: int = Field(
        60, ge=0, le=86400, description="Delay before an automatic retry is dispatched."
    )


class PipelineConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    concurrency: ConcurrencyConfig = Field(default_factory=ConcurrencyConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    default_priority: int = Field(50, ge=0, le=100, description="Default job priority.")
    pre_tasks: list[EngineId] = Field(
        default_factory=lambda: ["integrity_check", "ingest"],
        description="Engines run on every evidence item, one after the other in this order, "
        "before the profile engines. Analysis of an evidence item is planned once they are "
        "finished, from the inventory they produced.",
    )
    poll_interval_seconds: float = Field(
        1.0, ge=0.1, le=60, description="Orchestrator scheduling loop interval."
    )
    worker_heartbeat_seconds: int = Field(
        10, ge=1, le=300, description="Interval between two worker heartbeats."
    )
    worker_lost_after_seconds: int = Field(
        60,
        ge=5,
        le=3600,
        description="A running attempt whose worker has not reported it for this long is "
        "marked interrupted.",
    )
    log_format: LogFormat = Field(LogFormat.JSON, description="Structured log output format.")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        "INFO",
        description="Minimum log level.",
        json_schema_extra=_sec(
            "DEBUG may log file paths from evidence; secrets are redacted at every level."
        ),
    )


# --------------------------------------------------------------------------- security.yaml


class ArchiveLimits(ConfigModel):
    max_entries: int = Field(
        250_000,
        ge=1,
        le=10_000_000,
        description="Maximum number of entries in one archive (all nesting levels).",
        json_schema_extra=_sec("Protects against entry-count exhaustion."),
    )
    max_total_uncompressed_bytes: int = Field(
        50 * GiB,
        ge=1 * MiB,
        description="Maximum total extracted size of one evidence item.",
        json_schema_extra=_sec("Decompression bomb protection; enforced while extracting."),
    )
    max_entry_uncompressed_bytes: int = Field(
        20 * GiB,
        ge=1 * KiB,
        description="Maximum extracted size of a single entry.",
        json_schema_extra=_sec("Enforced on bytes actually written, not on declared sizes."),
    )
    max_compression_ratio: int = Field(
        250,
        ge=10,
        le=100_000,
        description="Maximum ratio uncompressed/compressed for one entry.",
        json_schema_extra=_sec("Decompression bomb protection."),
    )
    max_nesting_depth: int = Field(
        2,
        ge=0,
        le=5,
        description="How many levels of nested archives are extracted (0: none).",
        json_schema_extra=_sec("Prevents uncontrolled recursion."),
    )
    max_path_bytes: int = Field(
        1024, ge=64, le=4096, description="Maximum length of an extracted relative path."
    )
    max_name_bytes: int = Field(
        255, ge=16, le=255, description="Maximum length of one path component."
    )


class ProcessLimits(ConfigModel):
    default_timeout_seconds: int = Field(
        4 * 3600,
        ge=10,
        le=7 * 86400,
        description="Wall-clock timeout of an engine process when the engine sets none.",
        json_schema_extra=_sec("Every external process has a timeout; there is no 'unlimited'."),
    )
    kill_grace_seconds: int = Field(
        10, ge=1, le=300, description="Delay between SIGTERM and SIGKILL on timeout or cancel."
    )
    max_memory_bytes: int = Field(
        8 * GiB,
        ge=64 * MiB,
        description="Address-space limit (RLIMIT_AS) of an engine process.",
        json_schema_extra=_sec("Container memory limits apply in addition."),
    )
    max_processes: int = Field(
        256,
        ge=8,
        le=65536,
        description="Process limit (RLIMIT_NPROC) of an engine process.",
        json_schema_extra=_sec("Fork bomb protection; container pids_limit applies too."),
    )
    max_output_file_bytes: int = Field(
        100 * GiB,
        ge=1 * MiB,
        description="Largest file an engine process may write (RLIMIT_FSIZE).",
    )
    max_captured_stream_bytes: int = Field(
        16 * MiB,
        ge=64 * KiB,
        le=1 * GiB,
        description="stdout/stderr bytes kept per stream; the rest is truncated and flagged.",
    )


class ApiSecurityConfig(ConfigModel):
    bind_address: str = Field(
        "127.0.0.1",
        description="Address the API publishes on the host.",
        json_schema_extra=_sec(
            "Loopback by default. Any other value requires a HTTPS reverse proxy (see docs)."
        ),
    )
    max_upload_bytes: int = Field(
        20 * GiB,
        ge=1 * MiB,
        description="Maximum size of one upload through the API.",
        json_schema_extra=_sec("Larger evidence should be imported through the CLI."),
    )
    rate_limit_per_minute: int = Field(
        600,
        ge=10,
        le=100_000,
        description="Requests allowed per minute and per token (or per client address when "
        "unauthenticated).",
        json_schema_extra=_sec("Limits brute force and accidental overload."),
    )
    max_page_size: int = Field(200, ge=10, le=1000, description="Largest page of a list.")
    cors_allowed_origins: list[str] = Field(
        default_factory=list,
        description="Allowed CORS origins. Empty: no cross-origin access.",
        json_schema_extra=_sec("Never use '*'."),
    )

    @model_validator(mode="after")
    def _no_wildcard_cors(self) -> ApiSecurityConfig:
        if "*" in self.cors_allowed_origins:
            raise ValueError("cors_allowed_origins must not contain '*'")
        return self


class SecretsConfig(ConfigModel):
    archive_secret_ttl_seconds: int = Field(
        3600,
        ge=60,
        le=86400,
        description="Lifetime of an archive password handed to the ingestion worker.",
        json_schema_extra=_sec("Secrets are deleted after use or when this TTL expires."),
    )


class SecurityConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    archive: ArchiveLimits = Field(default_factory=ArchiveLimits)
    process: ProcessLimits = Field(default_factory=ProcessLimits)
    api: ApiSecurityConfig = Field(default_factory=ApiSecurityConfig)
    secrets: SecretsConfig = Field(default_factory=SecretsConfig)


# --------------------------------------------------------------------------- storage.yaml


class CleanupPolicy(StrEnum):
    ON_JOB_COMPLETION = "on_job_completion"
    ON_JOB_SUCCESS = "on_job_success"
    MANUAL = "manual"


class LocalStorageConfig(ConfigModel):
    root: str = Field(
        "/data",
        description="Root directory of local storage (path inside the containers).",
        json_schema_extra=_sec("Must not be shared with other applications."),
    )


class RetentionConfig(ConfigModel):
    work_cleanup: CleanupPolicy = Field(
        CleanupPolicy.ON_JOB_SUCCESS,
        description="When temporary work areas (extractions, scratch) are removed. Work areas "
        "of failed jobs are kept for diagnosis by default.",
    )
    results_retention_days: int | None = Field(
        None,
        ge=1,
        description="Days before results of a closed case may be purged. Null: never purged "
        "automatically.",
        json_schema_extra=_sec("Evidence and native outputs are never purged implicitly."),
    )


class StorageConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    backend: Literal["local"] = Field(
        "local", description="Storage backend. Only 'local' exists in this version."
    )
    layout_version: Literal[2] = Field(
        2, description="Version of the logical storage layout (ADR-0015)."
    )
    local: LocalStorageConfig = Field(default_factory=LocalStorageConfig)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)


# --------------------------------------------------------------------------- engines.yaml


OutputRole = Literal["native", "extraction"]


class IntegrationStatus(StrEnum):
    PLANNED = "planned"  # declared for planning only, no adapter
    EXPERIMENTAL = "experimental"  # adapter exists, not validated on reference data
    INTEGRATED = "integrated"  # adapter and real tests exist


EngineParameter = (
    Annotated[int, Field(ge=-(2**53), le=2**53)]
    | bool
    | Annotated[str, StringConstraints(max_length=256, pattern=r"^[A-Za-z0-9_.,:!/+-]*$")]
)


class EngineConfig(ConfigModel):
    id: EngineId = Field(description="Stable engine identifier.")
    name: str = Field(min_length=1, max_length=128, description="Display name.")
    integration_status: IntegrationStatus = Field(
        description="Honest integration level. Only experimental/integrated engines can be enabled."
    )
    enabled: bool = Field(False, description="Whether the orchestrator may dispatch to it.")
    worker: EngineId = Field(description="Worker (queue) that runs this engine.")
    accepted_families: list[FamilyId] = Field(
        default_factory=list, description="Artifact families the engine may receive."
    )
    max_concurrency: int | None = Field(
        None, ge=1, le=64, description="Per-engine concurrent tasks."
    )
    timeout_seconds: int | None = Field(
        None, ge=10, le=7 * 86400, description="Engine timeout; overrides the default."
    )
    produces: list[OutputRole] = Field(
        default_factory=lambda: list[OutputRole](["native"]),
        description="Output roles the engine may produce. 'extraction' (files extracted from "
        "evidence, stored under extracted/) is accepted only from engines declaring it.",
        json_schema_extra=_sec(
            "Output trees of an undeclared role are refused by the orchestrator."
        ),
    )
    accepts_unrecognized: bool = Field(
        False,
        description="The engine recognizes its inputs itself (e.g. Plaso parser signatures): "
        "it is also scheduled when the inventory holds files FlowLine did not classify, and it "
        "receives the whole extracted tree (ADR-0019).",
    )
    parameters: dict[str, EngineParameter] = Field(
        default_factory=dict,
        description="Engine parameters copied into every task of the engine (recorded with "
        "each attempt). Names and types are checked by the engine adapter.",
        json_schema_extra=_sec(
            "Only scalar values; adapters refuse unknown names. Never free-form command lines."
        ),
    )
    accepts_secrets: bool = Field(
        False,
        description="Whether the engine receives the archive password given for an evidence "
        "item (single-use, through a private temporary file).",
        json_schema_extra=_sec(
            "Only the engine that opens archives needs it; no other engine ever receives it."
        ),
    )
    network_access: Literal[False] = Field(
        False,
        description="Engines never get outbound network access in this version.",
        json_schema_extra=_sec("Fixed to false; a future change requires an ADR."),
    )

    @model_validator(mode="after")
    def _planned_cannot_be_enabled(self) -> EngineConfig:
        if self.enabled and self.integration_status == IntegrationStatus.PLANNED:
            raise ValueError(f"engine {self.id!r} is only planned and cannot be enabled")
        return self


class EnginesConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    engines: list[EngineConfig] = Field(default_factory=list, description="Declared engines.")

    def get(self, engine_id: str) -> EngineConfig | None:
        return next((e for e in self.engines if e.id == engine_id), None)

    @model_validator(mode="after")
    def _unique_ids(self) -> EnginesConfig:
        ids = [e.id for e in self.engines]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate engine ids: {sorted(duplicates)}")
        return self


# --------------------------------------------------------------------------- artifact_mapping.yaml


class FamilyRule(ConfigModel):
    id: FamilyId = Field(description="Artifact family identifier.")
    description: str = Field(min_length=1, max_length=512, description="What it covers.")
    evidence_kinds: list[Literal["archive", "compressed_stream", "disk_image", "memory_image"]] = (
        Field(default_factory=list, description="Evidence kinds that are this family as a whole.")
    )
    path_globs: list[str] = Field(
        default_factory=list,
        description="Case-insensitive globs matched against inventory paths ('/' separated).",
    )
    magic_hex: str | None = Field(
        None,
        pattern=r"^([0-9a-f]{2}){1,32}$",
        description="Optional file signature (hex) at offset 0 confirming the match.",
    )

    @model_validator(mode="after")
    def _has_matcher(self) -> FamilyRule:
        if not self.path_globs and not self.evidence_kinds:
            raise ValueError(f"family {self.id!r} needs path_globs or evidence_kinds")
        for glob in self.path_globs:
            if glob.startswith("/") or ".." in glob.split("/"):
                raise ValueError(f"family {self.id!r}: glob {glob!r} must be relative")
            fnmatch.translate(glob)
        return self


class ArtifactMappingConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    families: list[FamilyRule] = Field(default_factory=list, description="Family rules.")


# --------------------------------------------------------------------------- profiles.yaml


class ProfileConfig(ConfigModel):
    id: EngineId = Field(description="Profile identifier.")
    version: str = Field(
        min_length=1, max_length=32, description="Profile version, recorded with each job."
    )
    description: str = Field(min_length=1, max_length=512, description="Purpose.")
    engines: list[EngineId] = Field(
        default_factory=list, description="Engines the profile may use (if enabled)."
    )
    include_families: list[FamilyId] = Field(
        default_factory=list, description="Restrict to these families. Empty: all."
    )
    exclude_families: list[FamilyId] = Field(
        default_factory=list, description="Families never processed by this profile."
    )


class ProfilesConfig(ConfigModel):
    schema_version: Literal[1] = Field(1, description="Configuration schema version.")
    profiles: list[ProfileConfig] = Field(default_factory=list, description="Profiles.")

    def get(self, profile_id: str) -> ProfileConfig | None:
        return next((p for p in self.profiles if p.id == profile_id), None)


# --------------------------------------------------------------------------- aggregate


CONFIG_FILES: dict[str, type[ConfigModel]] = {
    "pipeline.yaml": PipelineConfig,
    "security.yaml": SecurityConfig,
    "storage.yaml": StorageConfig,
    "engines.yaml": EnginesConfig,
    "artifact_mapping.yaml": ArtifactMappingConfig,
    "profiles.yaml": ProfilesConfig,
}


class FlowLineConfig(ConfigModel):
    pipeline: PipelineConfig
    security: SecurityConfig
    storage: StorageConfig
    engines: EnginesConfig
    artifact_mapping: ArtifactMappingConfig
    profiles: ProfilesConfig

    @model_validator(mode="after")
    def _cross_references(self) -> FlowLineConfig:
        errors: list[str] = []
        engine_ids = {e.id for e in self.engines.engines}
        family_ids = [f.id for f in self.artifact_mapping.families]
        dup_families = {f for f in family_ids if family_ids.count(f) > 1}
        if dup_families:
            errors.append(f"duplicate artifact families: {sorted(dup_families)}")
        known_families = set(family_ids)
        for engine in self.engines.engines:
            for family in engine.accepted_families:
                if family not in known_families:
                    errors.append(f"engine {engine.id!r}: unknown family {family!r}")
        for engine_id in self.pipeline.pre_tasks:
            if engine_id not in engine_ids:
                errors.append(f"pipeline.pre_tasks: unknown engine {engine_id!r}")
        profile_ids = [p.id for p in self.profiles.profiles]
        dup_profiles = {p for p in profile_ids if profile_ids.count(p) > 1}
        if dup_profiles:
            errors.append(f"duplicate profiles: {sorted(dup_profiles)}")
        for profile in self.profiles.profiles:
            for engine_id in profile.engines:
                if engine_id not in engine_ids:
                    errors.append(f"profile {profile.id!r}: unknown engine {engine_id!r}")
            for family in [*profile.include_families, *profile.exclude_families]:
                if family not in known_families:
                    errors.append(f"profile {profile.id!r}: unknown family {family!r}")
        if errors:
            raise ValueError("; ".join(errors))
        return self


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise ConfigurationError(f"missing configuration file: {path.name}") from exc
    if size > MAX_CONFIG_FILE_BYTES:
        raise ConfigurationError(f"{path.name}: file too large ({size} bytes)")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ConfigurationError(f"{path.name}: invalid YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigurationError(f"{path.name}: top level must be a mapping")
    return data


def load_config(config_dir: Path) -> FlowLineConfig:
    """Load and validate every configuration file. Errors name the faulty file."""
    sections: dict[str, ConfigModel] = {}
    errors: list[str] = []
    for filename, model in CONFIG_FILES.items():
        try:
            sections[filename.removesuffix(".yaml")] = model.model_validate(
                _read_yaml(config_dir / filename)
            )
        except ConfigurationError as exc:
            errors.append(str(exc))
        except ValidationError as exc:
            for err in exc.errors():
                location = ".".join(str(p) for p in err["loc"]) or "<root>"
                errors.append(f"{filename}: {location}: {err['msg']}")
    if errors:
        raise ConfigurationError("invalid configuration:\n  - " + "\n  - ".join(errors))
    try:
        return FlowLineConfig.model_validate(sections)
    except ValidationError as exc:
        messages = [str(err["msg"]) for err in exc.errors()]
        raise ConfigurationError("invalid configuration:\n  - " + "\n  - ".join(messages)) from exc
