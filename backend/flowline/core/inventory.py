"""Ingestion report and inventory formats (worker-ingest -> orchestrator, ADR-0017).

The ingestion worker writes, in its output directory:

- ``ingest.json``      one :class:`IngestReportV1` (detection, statistics, outcome);
- ``inventory.jsonl``  one :class:`InventoryEntryV1` per archive entry, extracted
                       or not (skipped links and special files are metadata too);
- ``extracted/``       the extracted tree (regular files and directories only).

These files are produced from hostile data by the hostile zone: the
orchestrator validates them strictly, never trusts their hashes or sizes (it
re-hashes the tree itself) and never interprets them as code.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from flowline.core.errors import ErrorCategory
from flowline.core.models import EvidenceKind, Sha256

REPORT_FILE = "ingest.json"
INVENTORY_FILE = "inventory.jsonl"
TREE_DIR = "extracted"
NESTED_SUFFIX = ".extracted"
MAX_REPORT_BYTES = 4 * 1024 * 1024
MAX_INVENTORY_LINE_BYTES = 64 * 1024

ShortText = Annotated[str, StringConstraints(max_length=1024)]
LongText = Annotated[str, StringConstraints(max_length=4096)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EntryStatus(StrEnum):
    EXTRACTED = "extracted"
    SKIPPED = "skipped"  # not written, recorded as metadata (link, special file, limit...)
    FAILED = "failed"  # could not be extracted completely (corrupted, wrong password...)


class EntryType(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"
    SYMLINK = "symlink"
    HARDLINK = "hardlink"
    DEVICE = "device"
    FIFO = "fifo"
    SOCKET = "socket"
    OTHER = "other"


class Detection(Strict):
    """What the evidence is, from its content, compared with what was declared."""

    declared_extension: Annotated[str, StringConstraints(max_length=32)] | None = None
    declared_kind: EvidenceKind | None = None
    container: Literal["zip", "7z", "tar"] | None = None
    compression: Literal["gzip", "bzip2", "xz"] | None = None
    detected_format: Annotated[str, StringConstraints(max_length=64)]
    kind: EvidenceKind
    mime: ShortText | None = None
    description: ShortText | None = None
    encrypted: bool | None = None
    format_mismatch: bool = False
    mismatch_detail: ShortText = ""


class IngestStats(Strict):
    entries_seen: Annotated[int, Field(ge=0)] = 0
    files_extracted: Annotated[int, Field(ge=0)] = 0
    bytes_written: Annotated[int, Field(ge=0)] = 0
    entries_skipped: Annotated[int, Field(ge=0)] = 0
    entries_failed: Annotated[int, Field(ge=0)] = 0
    nested_archives_extracted: Annotated[int, Field(ge=0)] = 0
    renamed_on_collision: Annotated[int, Field(ge=0)] = 0
    names_sanitized: Annotated[int, Field(ge=0)] = 0


class IngestProblem(Strict):
    category: ErrorCategory
    message: LongText


class IngestReportV1(Strict):
    type: Literal["ingest.report"] = "ingest.report"
    schema_version: Literal[1] = 1
    status: Literal["success", "partial", "failed"]
    detection: Detection
    stats: IngestStats = Field(default_factory=IngestStats)
    problems: Annotated[list[IngestProblem], Field(max_length=1000)] = Field(default_factory=list)
    problems_truncated: Annotated[int, Field(ge=0)] = 0
    limits: dict[Annotated[str, StringConstraints(max_length=64)], int] = Field(
        default_factory=dict
    )
    tools: dict[
        Annotated[str, StringConstraints(max_length=64)],
        Annotated[str, StringConstraints(max_length=256)],
    ] = Field(default_factory=dict)
    extracted: bool = False  # True when the evidence was unpacked into TREE_DIR


class InventoryEntryV1(Strict):
    """One archive entry. ``path`` is the sanitized path inside ``extracted/``."""

    type: Literal["inventory.entry"] = "inventory.entry"
    schema_version: Literal[1] = 1
    path: LongText | None  # None when the entry name was rejected
    original_name: LongText  # as stored in the archive, escaped (repr of undecodable bytes)
    entry_type: EntryType
    status: EntryStatus
    reason: ShortText = ""  # why skipped / failed / renamed
    size_bytes: Annotated[int, Field(ge=0)] | None = None  # bytes actually written
    declared_size: Annotated[int, Field(ge=0)] | None = None  # as claimed by the archive
    sha256: Sha256 | None = None
    link_target: LongText | None = None
    mtime: datetime | None = None
    mtime_raw: ShortText | None = None
    mtime_source: Literal["zip_dos_local", "tar_epoch_utc", "7z_filetime_utc", "none"] = "none"
    mode: Annotated[int, Field(ge=0, le=0o177777)] | None = None
    mime: ShortText | None = None
    description: ShortText | None = None
    depth: Annotated[int, Field(ge=0, le=16)] = 0
    nested_in: LongText | None = None  # path of the nested archive this entry comes from
    renamed: bool = False
    sanitized: bool = False
