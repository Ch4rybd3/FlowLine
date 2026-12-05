"""Storage abstraction and logical layout (ADR-0006).

Keys are built by FlowLine from UUIDs and fixed segments only: nothing coming
from evidence (file names, archive paths) ever becomes part of a key. The
layout is object-store compatible (flat keys, no reliance on directories).

Only the interface and layout exist in Phase 0; the local backend is
implemented and validated in Phase 1.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from flowline.core.models import is_safe_identifier, validate_storage_key

LAYOUT_VERSION = 1


@dataclass(frozen=True)
class StoredObject:
    key: str
    size_bytes: int
    sha256: str


class StorageBackend(ABC):
    """Write-once object storage. Stored objects are immutable."""

    @abstractmethod
    def put_file(self, key: str, source: Path) -> StoredObject:
        """Store a copy of ``source`` under ``key``. Fails if the key exists."""

    @abstractmethod
    def open_read(self, key: str) -> BinaryIO:
        """Open a stored object for reading."""

    @abstractmethod
    def stat(self, key: str) -> StoredObject:
        """Return size and SHA-256 of a stored object."""

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def list(self, prefix: str) -> Iterator[str]:
        """Iterate over keys under a prefix."""


class Layout:
    """Builds storage keys for the logical case layout (version 1)."""

    @staticmethod
    def _key(*parts: str) -> str:
        return validate_storage_key("/".join(parts))

    @classmethod
    def evidence(cls, case_id: UUID, evidence_id: UUID) -> str:
        return cls._key("cases", str(case_id), "evidence", str(evidence_id), "original")

    @classmethod
    def inventory(cls, case_id: UUID, evidence_id: UUID) -> str:
        return cls._key("cases", str(case_id), "inventory", f"{evidence_id}.json")

    @classmethod
    def native_output_prefix(
        cls, case_id: UUID, job_id: UUID, task_id: UUID, engine_id: str, attempt: int
    ) -> str:
        if not is_safe_identifier(engine_id):
            raise ValueError(f"invalid engine id {engine_id!r}")
        if attempt < 1:
            raise ValueError("attempt numbers start at 1")
        # One prefix per attempt: a retry can never overwrite a previous attempt.
        return cls._key(
            "cases",
            str(case_id),
            "results",
            str(job_id),
            engine_id,
            str(task_id),
            f"attempt-{attempt}",
        )

    @classmethod
    def metadata(cls, case_id: UUID) -> str:
        return cls._key("cases", str(case_id), "metadata.json")
