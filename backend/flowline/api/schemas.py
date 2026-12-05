"""Request and response schemas of the REST API (v1)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from flowline.auth.tokens import Scope
from flowline.core.models import (
    CASE_REFERENCE_PATTERN,
    IDENTIFIER_PATTERN,
    Artifact,
    Case,
    Evidence,
    Job,
    Task,
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(BaseModel):
    category: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class CaseCreate(Strict):
    reference: Annotated[str, StringConstraints(pattern=CASE_REFERENCE_PATTERN)]
    title: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    description: Annotated[str, StringConstraints(max_length=4096)] = ""


# Never logged, stored or echoed: sent once to the queue under a single-use reference.
ArchivePassword = Annotated[SecretStr, Field(min_length=1, max_length=1024)]
ArchivePasswords = Annotated[
    dict[UUID, ArchivePassword],
    Field(
        max_length=100,
        description="Archive password per evidence id. Kept in the queue for a short time "
        "(security.secrets.archive_secret_ttl_seconds), used once by the extraction, never "
        "stored in the database, logs or job metadata.",
    ),
]


class JobCreate(Strict):
    evidence_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    profile: Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN)]
    priority: Annotated[int, Field(ge=0, le=100)] | None = None
    archive_passwords: ArchivePasswords = Field(default_factory=dict)


class RetryRequest(Strict):
    archive_passwords: ArchivePasswords = Field(default_factory=dict)


class JobDetail(BaseModel):
    job: Job
    tasks: list[Task]


class RetryResponse(BaseModel):
    job: Job
    retried_task_ids: list[UUID]
    refused: list[str]


class ExtractionInfo(BaseModel):
    id: UUID
    evidence_id: UUID
    job_id: UUID
    task_id: UUID
    attempt_number: int
    status: str
    detected_format: str | None
    encrypted: bool | None
    entries: int
    files_stored: int
    bytes_stored: int
    unrecognized_files: int = Field(
        description="Extracted files matching no artifact family: reported, never processed."
    )
    family_counts: dict[str, int]
    problems: int
    tools: dict[str, str]
    created_at: datetime
    cleaned_at: datetime | None = Field(
        description="When the extracted files were removed by the retention policy."
    )
    content_available: bool


class InventoryItem(BaseModel):
    id: int
    path: str | None = Field(
        description="Sanitized path in the extracted tree (None: not written)."
    )
    original_name: str = Field(description="Name as stored in the archive, escaped. Display only.")
    entry_type: str
    status: str
    reason: str
    size_bytes: int | None
    declared_size: int | None
    sha256: str | None = Field(description="Computed by FlowLine when the file was stored.")
    link_target: str | None
    mtime: datetime | None
    mtime_raw: str | None
    mtime_source: str
    mime: str | None
    description: str | None
    depth: int
    nested_in: str | None
    renamed: bool
    sanitized: bool
    families: list[str]
    unrecognized: bool
    note: str
    content_available: bool


class InventoryPage(BaseModel):
    extraction: ExtractionInfo | None
    items: list[InventoryItem]
    total: int
    limit: int
    offset: int


class TokenCreate(Strict):
    name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    scopes: Annotated[list[Scope], Field(min_length=1)]
    expires_in_days: Annotated[int, Field(ge=1, le=3650)] | None = None


class TokenInfo(BaseModel):
    id: UUID
    name: str
    scopes: list[str]
    created_at: datetime
    created_by: str | None
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


class TokenCreated(TokenInfo):
    token: str = Field(description="Shown once. Store it securely: it cannot be retrieved later.")


class AuditEvent(BaseModel):
    id: UUID
    at: datetime
    actor: str
    action: str
    resource_type: str
    resource_id: str | None
    details: dict[str, Any]


class WorkerInfo(BaseModel):
    worker_id: str
    last_seen: datetime
    online: bool
    engines: list[dict[str, Any]]
    running: list[dict[str, Any]]


class EngineInfo(BaseModel):
    id: str
    name: str
    integration_status: str
    enabled: bool
    worker: str
    accepted_families: list[str]
    reported: list[dict[str, Any]] = Field(
        description="Health reported by online workers hosting this engine."
    )


class EnginesResponse(BaseModel):
    engines: list[EngineInfo]
    workers: list[WorkerInfo]


class ProfileInfo(BaseModel):
    id: str
    version: str
    description: str
    engines: list[str]


class ReadyResponse(BaseModel):
    status: str
    checks: dict[str, bool]


class Whoami(BaseModel):
    token_id: UUID
    name: str
    scopes: list[str]


__all__ = ["Artifact", "Case", "Evidence", "Job", "Task"]
