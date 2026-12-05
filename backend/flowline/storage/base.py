"""Storage abstraction and logical layout (ADR-0006, layout revised by ADR-0015).

Keys are built by FlowLine from UUIDs and fixed segments only. The only part a
tool may influence is the relative path of a file *inside* its own attempt
prefix, and that path is validated. Nothing coming from evidence ever becomes
part of a key. The layout is object-store compatible (flat keys).

Top-level prefixes are separated by nature so that deployments can mount them
independently (evidence read-only for workers):

    evidence/<case_id>/<evidence_id>/original
    inventory/<case_id>/<evidence_id>.json
    results/<case_id>/<job_id>/<engine_id>/<task_id>/attempt-<n>/<relative path>
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from flowline.core.models import is_safe_identifier, validate_storage_key

LAYOUT_VERSION = 2  # ADR-0015


@dataclass(frozen=True)
class StoredObject:
    key: str
    size_bytes: int
    sha256: str


class StorageBackend(ABC):
    """Write-once object storage. Stored objects are immutable."""

    @abstractmethod
    def put_file(
        self, key: str, source: Path, *, move: bool = False, known_sha256: str | None = None
    ) -> StoredObject:
        """Store ``source`` under ``key``. Fails if the key exists.

        ``move`` lets the backend consume the source file (cheap on the same
        filesystem). ``known_sha256`` may only be passed by trusted callers that
        hashed the very bytes they wrote themselves.
        """

    @abstractmethod
    def open_read(self, key: str) -> BinaryIO:
        """Open a stored object for reading."""

    @abstractmethod
    def stat(self, key: str) -> StoredObject:
        """Return size and SHA-256 of a stored object (re-computed)."""

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def list(self, prefix: str) -> Iterator[str]:
        """Iterate over keys under a prefix."""


class Layout:
    """Builds storage keys for the logical layout (version 1)."""

    @staticmethod
    def _key(*parts: str) -> str:
        return validate_storage_key("/".join(parts))

    @classmethod
    def evidence(cls, case_id: UUID, evidence_id: UUID) -> str:
        return cls._key("evidence", str(case_id), str(evidence_id), "original")

    @classmethod
    def inventory(cls, case_id: UUID, evidence_id: UUID) -> str:
        return cls._key("inventory", str(case_id), f"{evidence_id}.json")

    @classmethod
    def attempt_prefix(
        cls, case_id: UUID, job_id: UUID, task_id: UUID, engine_id: str, attempt: int
    ) -> str:
        if not is_safe_identifier(engine_id):
            raise ValueError(f"invalid engine id {engine_id!r}")
        if attempt < 1:
            raise ValueError("attempt numbers start at 1")
        # One prefix per attempt: a retry can never overwrite a previous attempt.
        return cls._key(
            "results", str(case_id), str(job_id), engine_id, str(task_id), f"attempt-{attempt}"
        )

    @classmethod
    def attempt_file(cls, prefix: str, relative_path: str) -> str:
        return cls._key(prefix, relative_path)
