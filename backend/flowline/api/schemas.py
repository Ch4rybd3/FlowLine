"""Request and response schemas of the REST API (v1)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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


class JobCreate(Strict):
    evidence_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    profile: Annotated[str, StringConstraints(pattern=IDENTIFIER_PATTERN)]
    priority: Annotated[int, Field(ge=0, le=100)] | None = None


class JobDetail(BaseModel):
    job: Job
    tasks: list[Task]


class RetryResponse(BaseModel):
    job: Job
    retried_task_ids: list[UUID]
    refused: list[str]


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
