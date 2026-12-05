"""SQLAlchemy table mapping of the domain model (ADR-0008).

The domain models in ``flowline.core.models`` stay the reference; this module
must persist every field. Archive secrets are never stored (only opaque,
single-use references to a secret held in the queue for a short time). API
tokens are stored as SHA-256 hashes only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

JsonType = JSON().with_variant(JSONB(), "postgresql")
# Python None stored as SQL NULL (not JSON 'null'), so that IS NULL filters work.
NullableJsonType = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
TZDateTime = DateTime(timezone=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class CaseRow(Base):
    __tablename__ = "cases"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    reference: Mapped[str] = mapped_column(String(64), unique=True)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime)
    created_by: Mapped[str | None] = mapped_column(String(128))


class EvidenceRow(Base):
    __tablename__ = "evidence"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    original_filename: Mapped[str] = mapped_column(String(1024))
    kind: Mapped[str] = mapped_column(String(32))
    declared_kind: Mapped[str | None] = mapped_column(String(32))
    declared_extension: Mapped[str | None] = mapped_column(String(64))
    detected_format: Mapped[str | None] = mapped_column(String(64))
    format_mismatch: Mapped[bool] = mapped_column(Boolean, default=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    encrypted: Mapped[bool | None] = mapped_column(Boolean)
    storage_key: Mapped[str] = mapped_column(String(1024), unique=True)
    ingested_at: Mapped[datetime] = mapped_column(TZDateTime)
    submitted_by: Mapped[str | None] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(64))


class JobRow(Base):
    __tablename__ = "jobs"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    profile: Mapped[str] = mapped_column(String(64))
    profile_version: Mapped[str] = mapped_column(String(32))
    priority: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), index=True)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    plan: Mapped[list[dict[str, Any]]] = mapped_column(JsonType, default=list)
    planned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TZDateTime)
    started_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    requested_by: Mapped[str | None] = mapped_column(String(128))

    evidence_links: Mapped[list[JobEvidenceRow]] = relationship(
        cascade="all, delete-orphan", order_by="JobEvidenceRow.position"
    )
    tasks: Mapped[list[TaskRow]] = relationship(back_populates="job", order_by="TaskRow.created_at")


class JobEvidenceRow(Base):
    __tablename__ = "job_evidence"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    evidence_id: Mapped[UUID] = mapped_column(ForeignKey("evidence.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    # Analysis (profile engines) is planned once the pre-tasks of this evidence are done.
    analysis_planned: Mapped[bool] = mapped_column(Boolean, default=False)
    # Single-use reference to an archive password held in the queue (never the value).
    secret_ref: Mapped[str | None] = mapped_column(String(80))


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), index=True)
    engine_id: Mapped[str] = mapped_column(String(64), index=True)
    worker: Mapped[str] = mapped_column(String(64))
    depends_on: Mapped[list[str]] = mapped_column(JsonType, default=list)
    priority: Mapped[int] = mapped_column(Integer)
    input_evidence_ids: Mapped[list[str]] = mapped_column(JsonType, default=list)
    input_artifact_ids: Mapped[list[str]] = mapped_column(JsonType, default=list)
    parameters: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    max_attempts: Mapped[int] = mapped_column(Integer)
    timeout_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), index=True)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime)
    not_before: Mapped[datetime | None] = mapped_column(TZDateTime)  # automatic retry backoff
    secret_ref: Mapped[str | None] = mapped_column(String(80))  # cleared once dispatched

    job: Mapped[JobRow] = relationship(back_populates="tasks")
    attempts: Mapped[list[TaskAttemptRow]] = relationship(
        back_populates="task", order_by="TaskAttemptRow.number"
    )


class TaskAttemptRow(Base):
    __tablename__ = "task_attempts"
    __table_args__ = (UniqueConstraint("task_id", "number", name="uq_task_attempts_task_number"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), index=True)
    queued_at: Mapped[datetime] = mapped_column(TZDateTime)
    started_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    engine_version: Mapped[str | None] = mapped_column(String(256))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    invocation: Mapped[list[str]] = mapped_column(JsonType, default=list)
    error_category: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    errors: Mapped[list[dict[str, str]]] = mapped_column(JsonType, default=list)
    stdout_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    stderr_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    transport_message_id: Mapped[str | None] = mapped_column(String(64))
    cancel_signalled_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    # Result received but outputs not yet imported (resumed after a restart).
    pending_result: Mapped[dict[str, Any] | None] = mapped_column(NullableJsonType)

    task: Mapped[TaskRow] = relationship(back_populates="attempts")


class ArtifactRow(Base):
    __tablename__ = "artifacts"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    storage_key: Mapped[str] = mapped_column(String(1024), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    media_type: Mapped[str] = mapped_column(String(128))
    job_id: Mapped[UUID | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("tasks.id"), index=True)
    attempt_number: Mapped[int | None] = mapped_column(Integer)
    produced_by_engine: Mapped[str | None] = mapped_column(String(64))
    produced_by_engine_version: Mapped[str | None] = mapped_column(String(256))
    derived_from: Mapped[list[str]] = mapped_column(JsonType, default=list)
    immutable: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime)


class ExtractionRow(Base):
    """One extraction of an evidence item by one ingest attempt (ADR-0017)."""

    __tablename__ = "extractions"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    evidence_id: Mapped[UUID] = mapped_column(ForeignKey("evidence.id"), index=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), index=True)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("tasks.id"), index=True)
    attempt_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))  # success / partial / failed
    storage_prefix: Mapped[str | None] = mapped_column(String(1024))  # None: nothing extracted
    detected_format: Mapped[str | None] = mapped_column(String(64))
    encrypted: Mapped[bool | None] = mapped_column(Boolean)
    entries: Mapped[int] = mapped_column(BigInteger, default=0)
    files_stored: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_stored: Mapped[int] = mapped_column(BigInteger, default=0)
    unrecognized_files: Mapped[int] = mapped_column(BigInteger, default=0)
    family_counts: Mapped[dict[str, int]] = mapped_column(JsonType, default=dict)
    problems: Mapped[int] = mapped_column(Integer, default=0)
    tools: Mapped[dict[str, str]] = mapped_column(JsonType, default=dict)
    created_at: Mapped[datetime] = mapped_column(TZDateTime)
    cleaned_at: Mapped[datetime | None] = mapped_column(TZDateTime)  # tree removed (retention)


class InventoryItemRow(Base):
    """One entry of an evidence item: archive entry, extracted file or the evidence itself."""

    __tablename__ = "inventory_items"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True
    )
    extraction_id: Mapped[UUID] = mapped_column(ForeignKey("extractions.id"), index=True)
    evidence_id: Mapped[UUID] = mapped_column(ForeignKey("evidence.id"), index=True)
    path: Mapped[str | None] = mapped_column(Text)  # None: not written (up to 4096 bytes)
    original_name: Mapped[str] = mapped_column(Text)  # escaped, never used as a path
    entry_type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # extracted / skipped / failed
    reason: Mapped[str] = mapped_column(Text, default="")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    declared_size: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)  # computed on import
    storage_key: Mapped[str | None] = mapped_column(Text)
    link_target: Mapped[str | None] = mapped_column(Text)
    mtime: Mapped[datetime | None] = mapped_column(TZDateTime)
    mtime_raw: Mapped[str | None] = mapped_column(String(64))
    mtime_source: Mapped[str] = mapped_column(String(32))
    mime: Mapped[str | None] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    nested_in: Mapped[str | None] = mapped_column(Text)
    renamed: Mapped[bool] = mapped_column(Boolean, default=False)
    sanitized: Mapped[bool] = mapped_column(Boolean, default=False)
    families: Mapped[list[str]] = mapped_column(JsonType, default=list)
    # "|family1|family2|" for portable filtering (LIKE), "" when none.
    family_tags: Mapped[str] = mapped_column(String(1024), default="")
    # An extracted file (or whole evidence item) that matches no artifact family:
    # reported, never processed (ADR-0014).
    unrecognized: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    note: Mapped[str] = mapped_column(Text, default="")  # orchestrator observations


class ApiTokenRow(Base):
    __tablename__ = "api_tokens"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    secret_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(TZDateTime)
    created_by: Mapped[str | None] = mapped_column(String(128))
    expires_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(TZDateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(TZDateTime)


class AuditEventRow(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_resource", "resource_type", "resource_id"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    at: Mapped[datetime] = mapped_column(TZDateTime, index=True)
    actor: Mapped[str] = mapped_column(String(160))
    action: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class WorkerStatusRow(Base):
    __tablename__ = "worker_status"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_seen: Mapped[datetime] = mapped_column(TZDateTime)
    engines: Mapped[list[dict[str, Any]]] = mapped_column(JsonType, default=list)
    running: Mapped[list[dict[str, Any]]] = mapped_column(JsonType, default=list)
