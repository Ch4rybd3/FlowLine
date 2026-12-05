"""Versioned queue messages between the orchestrator and workers (ADR-0004).

Messages are JSON only (never pickle), validated strictly on both sides, size
capped, and never contain secret values: an archive password travels as an
opaque, single-use ``secret_ref`` resolved by the ingestion worker only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from flowline.core.errors import InvalidInputError
from flowline.core.models import AttemptError, Identifier, Sha256, StorageKey, utcnow

MAX_MESSAGE_BYTES = 256 * 1024

SecretRef = Annotated[str, StringConstraints(pattern=r"^sec_[A-Za-z0-9_-]{32,64}$")]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: UUID = Field(default_factory=uuid4)
    issued_at: datetime = Field(default_factory=utcnow)


class TaskDispatchV1(Message):
    """Orchestrator -> worker: run one attempt of one task."""

    type: Literal["task.dispatch"] = "task.dispatch"
    schema_version: Literal[1] = 1
    case_id: UUID
    job_id: UUID
    task_id: UUID
    attempt: Annotated[int, Field(ge=1, le=10)]
    engine_id: Identifier
    input_keys: Annotated[list[StorageKey], Field(min_length=1, max_length=10_000)]
    parameters: dict[Identifier, str | int | float | bool] = Field(default_factory=dict)
    timeout_seconds: Annotated[int, Field(ge=10, le=7 * 86400)]
    secret_ref: SecretRef | None = None


class OutputDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    storage_key: StorageKey
    size_bytes: Annotated[int, Field(ge=0)]
    sha256: Sha256


class TaskResultV1(Message):
    """Worker -> orchestrator: final outcome of one attempt."""

    type: Literal["task.result"] = "task.result"
    schema_version: Literal[1] = 1
    task_id: UUID
    attempt: Annotated[int, Field(ge=1, le=10)]
    engine_id: Identifier
    engine_version: str | None
    status: Literal["success", "partial", "failed", "cancelled", "timeout"]
    exit_code: int | None
    started_at: datetime
    finished_at: datetime
    invocation: list[str]  # redacted by the worker before sending
    outputs: list[OutputDescriptor] = Field(default_factory=list)
    errors: list[AttemptError] = Field(default_factory=list)
    worker_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,128}$")]


def decode_message[M: Message](raw: bytes, model: type[M]) -> M:
    """Decode a message received from the queue. Raises InvalidInputError."""
    if len(raw) > MAX_MESSAGE_BYTES:
        raise InvalidInputError(f"message too large ({len(raw)} bytes)")
    try:
        return model.model_validate_json(raw)
    except ValueError as exc:
        raise InvalidInputError(f"invalid {model.__name__} message: {exc}") from exc


def encode_message(message: Message) -> bytes:
    data = message.model_dump_json().encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise InvalidInputError(f"message too large ({len(data)} bytes)")
    return data
