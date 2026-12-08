"""Versioned queue messages between the orchestrator and workers (ADR-0004).

Messages are JSON only (never pickle), validated strictly on both sides, size
capped, and never contain secret values: an archive password travels as an
opaque, single-use ``secret_ref`` resolved by the ingestion worker only.

Workers write their outputs to their staging area and report them as relative
paths. The orchestrator (trusted) re-inventories and hashes them itself before
storing them: the paths and hashes in a result message are claims, not facts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
)

from flowline.core.errors import InvalidInputError
from flowline.core.models import (
    AttemptError,
    Identifier,
    Sha256,
    StorageKey,
    utcnow,
    validate_storage_key,
)

MAX_MESSAGE_BYTES = 256 * 1024

SecretRef = Annotated[str, StringConstraints(pattern=r"^sec_[A-Za-z0-9_-]{32,64}$")]
WorkerId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,128}$")]


def validate_relative_path(value: str) -> str:
    """Relative output path: same rules as a storage key (no traversal, safe components)."""
    try:
        return validate_storage_key(value)
    except ValueError as exc:
        raise ValueError(f"invalid relative output path: {exc}") from exc


RelativePath = Annotated[str, AfterValidator(validate_relative_path)]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: UUID = Field(default_factory=uuid4)
    issued_at: datetime = Field(default_factory=utcnow)


class InputDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    storage_key: StorageKey
    # "file": an evidence object. "tree": the files extracted from an evidence item
    # (a directory under extracted/); sha256 is then the evidence hash (provenance)
    # and size_bytes the total size of the extracted files.
    kind: Literal["file", "tree"] = "file"
    sha256: Sha256
    size_bytes: Annotated[int, Field(ge=0)]
    # Generic evidence metadata (never used as a path).
    display_name: Annotated[str, StringConstraints(max_length=1024)] | None = None
    declared_kind: Literal["archive", "compressed_stream", "disk_image", "memory_image"] | None = (
        None
    )


class TaskDispatchV1(Message):
    """Orchestrator -> worker: run one attempt of one task."""

    type: Literal["task.dispatch"] = "task.dispatch"
    schema_version: Literal[1] = 1
    case_id: UUID
    job_id: UUID
    task_id: UUID
    attempt: Annotated[int, Field(ge=1, le=10)]
    engine_id: Identifier
    inputs: Annotated[list[InputDescriptor], Field(min_length=1, max_length=10_000)]
    parameters: dict[Identifier, str | int | float | bool] = Field(default_factory=dict)
    timeout_seconds: Annotated[int, Field(ge=10, le=7 * 86400)]
    secret_ref: SecretRef | None = None


class TaskStartedV1(Message):
    """Worker -> orchestrator: the attempt has started on this worker."""

    type: Literal["task.started"] = "task.started"
    schema_version: Literal[1] = 1
    task_id: UUID
    attempt: Annotated[int, Field(ge=1, le=10)]
    engine_id: Identifier
    engine_version: str | None
    worker_id: WorkerId


OutputRole = Literal["native", "extraction"]


class OutputDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: RelativePath
    size_bytes: Annotated[int, Field(ge=0)]
    sha256: Sha256
    role: OutputRole = "native"


class OutputTreeDescriptor(BaseModel):
    """A directory of outputs (extracted files) walked and hashed by the orchestrator."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_dir: RelativePath
    role: OutputRole
    file_count: Annotated[int, Field(ge=0)]
    total_bytes: Annotated[int, Field(ge=0)]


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
    invocation: Annotated[list[str], Field(max_length=4096)]  # redacted by the worker
    outputs: Annotated[list[OutputDescriptor], Field(max_length=10_000)] = Field(
        default_factory=list
    )
    output_trees: Annotated[list[OutputTreeDescriptor], Field(max_length=16)] = Field(
        default_factory=list
    )
    errors: Annotated[list[AttemptError], Field(max_length=100)] = Field(default_factory=list)
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    worker_id: WorkerId


class EngineHealthV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_id: Identifier
    available: bool
    version: Annotated[str, StringConstraints(max_length=256)] | None
    detail: Annotated[str, StringConstraints(max_length=1024)] = ""


class RunningAttemptV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: UUID
    attempt: Annotated[int, Field(ge=1, le=10)]


class WorkerHeartbeatV1(Message):
    """Worker -> orchestrator: liveness, engine health and attempts in progress."""

    type: Literal["worker.heartbeat"] = "worker.heartbeat"
    schema_version: Literal[1] = 1
    worker_id: WorkerId
    engines: Annotated[list[EngineHealthV1], Field(max_length=64)]
    running: Annotated[list[RunningAttemptV1], Field(max_length=64)] = Field(default_factory=list)


WorkerMessage = Annotated[
    TaskStartedV1 | TaskResultV1 | WorkerHeartbeatV1, Field(discriminator="type")
]
_WORKER_MESSAGE_ADAPTER: TypeAdapter[TaskStartedV1 | TaskResultV1 | WorkerHeartbeatV1] = (
    TypeAdapter(WorkerMessage)  # type: ignore[arg-type]
)


def decode_message[M: Message](raw: bytes, model: type[M]) -> M:
    """Decode a message received from the queue. Raises InvalidInputError."""
    if len(raw) > MAX_MESSAGE_BYTES:
        raise InvalidInputError(f"message too large ({len(raw)} bytes)")
    try:
        return model.model_validate_json(raw)
    except ValueError as exc:
        raise InvalidInputError(f"invalid {model.__name__} message: {exc}") from exc


def decode_worker_message(raw: bytes) -> TaskStartedV1 | TaskResultV1 | WorkerHeartbeatV1:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise InvalidInputError(f"message too large ({len(raw)} bytes)")
    try:
        return _WORKER_MESSAGE_ADAPTER.validate_json(raw)
    except ValueError as exc:
        raise InvalidInputError(f"invalid worker message: {exc}") from exc


def encode_message(message: Message) -> bytes:
    data = message.model_dump_json().encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise InvalidInputError(f"message too large ({len(data)} bytes)")
    return data
