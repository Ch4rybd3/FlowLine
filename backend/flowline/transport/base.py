"""Transport interface and key naming (ADR-0003).

Valkey key namespaces:
    flowline:q:<worker>        dispatch stream of one worker (orchestrator -> worker)
    flowline:r:<worker>        result stream of one worker (worker -> orchestrator)
    flowline:events:cancel     cancellation notifications (pub/sub)
    flowline:secret:<ref>      single-use archive secrets: written by the API, consumed
                               (GETDEL) by worker_ingest only, never by the orchestrator

One result stream per worker lets the orchestrator know which worker sent a
message: a worker can only write its own result stream (ACL), so it cannot
forge results for tasks dispatched to another worker.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from flowline.core.errors import FlowLineError
from flowline.core.models import is_safe_identifier

GROUP = "flowline"
CANCEL_CHANNEL = "flowline:events:cancel"


class TransportError(FlowLineError):
    """The queue is unreachable or refused an operation."""


SECRET_REF_PATTERN = re.compile(r"^sec_[A-Za-z0-9_-]{32,64}$")
MAX_SECRET_BYTES = 1024


def secret_key(ref: str) -> str:
    if not SECRET_REF_PATTERN.fullmatch(ref):
        raise ValueError("invalid secret reference")
    return f"flowline:secret:{ref}"


def dispatch_stream(worker: str) -> str:
    if not is_safe_identifier(worker):
        raise ValueError(f"invalid worker id {worker!r}")
    return f"flowline:q:{worker}"


def result_stream(worker: str) -> str:
    if not is_safe_identifier(worker):
        raise ValueError(f"invalid worker id {worker!r}")
    return f"flowline:r:{worker}"


@dataclass(frozen=True)
class Delivery:
    stream: str
    entry_id: str
    payload: bytes


class Subscription(ABC):
    @abstractmethod
    def poll(self) -> bytes | None:
        """Return one pending notification without blocking, or None."""

    @abstractmethod
    def close(self) -> None: ...


class Transport(ABC):
    @abstractmethod
    def ping(self) -> bool: ...

    @abstractmethod
    def ensure_group(self, stream: str) -> None:
        """Create the consumer group (and the stream) if missing."""

    @abstractmethod
    def send(self, stream: str, payload: bytes) -> str:
        """Append a message; return its entry id."""

    @abstractmethod
    def exists(self, stream: str, entry_id: str) -> bool:
        """Whether an entry is still in the stream."""

    @abstractmethod
    def delete(self, stream: str, entry_id: str) -> bool:
        """Delete an entry. True if it existed."""

    @abstractmethod
    def is_delivered(self, stream: str, entry_id: str) -> bool:
        """Whether an entry has already been read by a consumer of the group."""

    @abstractmethod
    def read(self, streams: list[str], consumer: str, count: int, block_ms: int) -> list[Delivery]:
        """Read new entries for ``consumer`` in the group.

        Waits up to ``block_ms`` milliseconds for entries; 0 returns immediately.
        """

    @abstractmethod
    def claim_pending(self, stream: str, consumer: str) -> list[Delivery]:
        """Entries delivered to ``consumer`` and never acknowledged (crash recovery)."""

    @abstractmethod
    def ack(self, stream: str, entry_id: str) -> None: ...

    @abstractmethod
    def publish(self, channel: str, payload: bytes) -> None: ...

    @abstractmethod
    def subscribe(self, channel: str) -> Subscription: ...

    # ---- single-use secrets (ADR-0009) -----------------------------------------------

    @abstractmethod
    def put_secret(self, ref: str, value: bytes, ttl_seconds: int) -> None:
        """Store a secret under a new reference, with a lifetime. Never overwrites."""

    @abstractmethod
    def take_secret(self, ref: str) -> bytes | None:
        """Read and delete a secret atomically. None if expired or already used."""

    @abstractmethod
    def drop_secret(self, ref: str) -> None:
        """Delete a secret that will not be used."""
