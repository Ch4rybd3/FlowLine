"""Evidence format detection from content (cahier des charges §2.1, §5.1).

The container (ZIP, 7z, TAR) is distinguished from the compression layer (GZIP,
BZIP2, XZ): a lone ``.gz`` is a compressed stream of one file, not an archive.
Detection relies on well-known, documented signatures (magic numbers) and is
compared with the declared extension and declared evidence kind. It identifies
formats; it does not parse their content. libmagic adds a MIME type and a
description for information.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal

from flowline.core.inventory import Detection
from flowline.core.models import EvidenceKind

Container = Literal["zip", "7z", "tar"]
Compression = Literal["gzip", "bzip2", "xz"]

# (offset, signature, format, kind)
_SIGNATURES: tuple[tuple[int, bytes, str, EvidenceKind], ...] = (
    (0, b"PK\x03\x04", "zip", EvidenceKind.ARCHIVE),
    (0, b"PK\x05\x06", "zip", EvidenceKind.ARCHIVE),
    (0, b"PK\x07\x08", "zip", EvidenceKind.ARCHIVE),
    (0, b"7z\xbc\xaf\x27\x1c", "7z", EvidenceKind.ARCHIVE),
    (0, b"\x1f\x8b", "gzip", EvidenceKind.COMPRESSED_STREAM),
    (0, b"\xfd7zXZ\x00", "xz", EvidenceKind.COMPRESSED_STREAM),
    (257, b"ustar", "tar", EvidenceKind.ARCHIVE),
    # Disk images (identified only: processed from Phase 6)
    (0, b"EVF\x09\x0d\x0a\xff\x00", "ewf", EvidenceKind.DISK_IMAGE),
    (0, b"EVF2\x0d\x0a\x81\x00", "ewf2", EvidenceKind.DISK_IMAGE),
    (0, b"vhdxfile", "vhdx", EvidenceKind.DISK_IMAGE),
    (0, b"conectix", "vhd", EvidenceKind.DISK_IMAGE),
    (0, b"KDMV", "vmdk", EvidenceKind.DISK_IMAGE),
    (0, b"QFI\xfb", "qcow", EvidenceKind.DISK_IMAGE),
    (512, b"EFI PART", "raw_disk_gpt", EvidenceKind.DISK_IMAGE),
    # Memory images (identified only: processed from Phase 5)
    (0, b"EMiL", "lime", EvidenceKind.MEMORY_IMAGE),
    (0, b"PAGEDU64", "windows_crash_dump_64", EvidenceKind.MEMORY_IMAGE),
    (0, b"PAGEDUMP", "windows_crash_dump_32", EvidenceKind.MEMORY_IMAGE),
    (0, b"hibr", "windows_hibernation", EvidenceKind.MEMORY_IMAGE),
    (0, b"HIBR", "windows_hibernation", EvidenceKind.MEMORY_IMAGE),
)
_BZIP2 = (b"BZh1", b"BZh2", b"BZh3", b"BZh4", b"BZh5", b"BZh6", b"BZh7", b"BZh8", b"BZh9")
HEADER_BYTES = 4096

# Extension -> expected format(s). Ambiguous extensions (.raw, .img, .bin) imply nothing.
_EXTENSIONS: dict[str, set[str]] = {
    ".zip": {"zip"},
    ".7z": {"7z"},
    ".tar": {"tar"},
    ".tar.gz": {"tar+gzip"},
    ".tgz": {"tar+gzip"},
    ".tar.bz2": {"tar+bzip2"},
    ".tbz2": {"tar+bzip2"},
    ".tbz": {"tar+bzip2"},
    ".tar.xz": {"tar+xz"},
    ".txz": {"tar+xz"},
    ".gz": {"gzip", "tar+gzip"},
    ".bz2": {"bzip2", "tar+bzip2"},
    ".xz": {"xz", "tar+xz"},
    ".e01": {"ewf"},
    ".ex01": {"ewf2"},
    ".vhdx": {"vhdx"},
    ".vhd": {"vhd"},
    ".vmdk": {"vmdk"},
    ".qcow2": {"qcow"},
    ".lime": {"lime"},
}
# Extensions that indicate a kind without a verifiable signature (raw images).
_KIND_EXTENSIONS: dict[str, EvidenceKind] = {
    ".mem": EvidenceKind.MEMORY_IMAGE,
    ".vmem": EvidenceKind.MEMORY_IMAGE,
    ".dmp": EvidenceKind.MEMORY_IMAGE,
    ".lime": EvidenceKind.MEMORY_IMAGE,
    ".dd": EvidenceKind.DISK_IMAGE,
    ".e01": EvidenceKind.DISK_IMAGE,
    ".ex01": EvidenceKind.DISK_IMAGE,
}
ARCHIVE_EXTENSIONS = frozenset(
    {".zip", ".7z", ".tar", ".tgz", ".tbz", ".tbz2", ".txz", ".gz", ".bz2", ".xz"}
)


@dataclass(frozen=True)
class Format:
    name: str  # e.g. "zip", "tar+gzip", "gzip", "ewf", "unknown"
    kind: EvidenceKind
    container: Container | None = None
    compression: Compression | None = None


def declared_extension(name: str) -> str | None:
    """Longest known extension of a display name (``.tar.gz`` before ``.gz``)."""
    suffixes = [s.lower() for s in PurePosixPath(name.lower()).suffixes][-2:]
    for count in (2, 1):
        candidate = "".join(suffixes[-count:])
        if len(suffixes) >= count and (candidate in _EXTENSIONS or candidate in _KIND_EXTENSIONS):
            return candidate
    return suffixes[-1] if suffixes and len(suffixes[-1]) <= 16 else None


def _open_compressed(handle: BinaryIO, compression: Compression) -> BinaryIO:
    if compression == "gzip":
        return gzip.GzipFile(fileobj=handle)  # type: ignore[return-value]
    if compression == "bzip2":
        return bz2.BZ2File(handle)  # type: ignore[return-value]
    return lzma.LZMAFile(handle)  # type: ignore[return-value]


def _is_tar(header: bytes) -> bool:
    return len(header) >= 262 and header[257:262] == b"ustar"


def sniff(path: Path) -> Format:
    """Identify the format of a file from its first bytes (and, for compressed
    streams, the first decompressed block)."""
    with path.open("rb") as handle:
        header = handle.read(HEADER_BYTES)
        compression: Compression | None = None
        if header.startswith(b"\x1f\x8b"):
            compression = "gzip"
        elif header.startswith(_BZIP2):
            compression = "bzip2"
        elif header.startswith(b"\xfd7zXZ\x00"):
            compression = "xz"
        if compression is not None:
            handle.seek(0)
            try:
                inner = _open_compressed(handle, compression).read(512)
            except (OSError, EOFError, lzma.LZMAError, ValueError):
                inner = b""  # corrupted stream: still a compressed stream
            if _is_tar(inner):
                return Format(f"tar+{compression}", EvidenceKind.ARCHIVE, "tar", compression)
            return Format(compression, EvidenceKind.COMPRESSED_STREAM, None, compression)
    for offset, signature, name, kind in _SIGNATURES:
        if header[offset : offset + len(signature)] == signature:
            container: Container | None = name if name in ("zip", "7z", "tar") else None  # type: ignore[assignment]
            return Format(name, kind, container, None)
    if len(header) >= 512 and header[510:512] == b"\x55\xaa":
        return Format("raw_disk_mbr", EvidenceKind.DISK_IMAGE)
    return Format("unknown", EvidenceKind.UNKNOWN)


def describe(
    path: Path,
    fmt: Format,
    original_name: str,
    declared_kind: EvidenceKind | None,
    magic_info: tuple[str | None, str | None],
    encrypted: bool | None,
) -> Detection:
    """Compare detected format with declared extension and kind."""
    extension = declared_extension(original_name)
    problems: list[str] = []
    kind = fmt.kind
    name = fmt.name
    expected = _EXTENSIONS.get(extension or "")
    if expected is not None and name != "unknown" and name not in expected:
        problems.append(f"extension {extension} does not match detected format {name}")
    if expected is not None and name == "unknown":
        problems.append(f"extension {extension} but no matching signature")
    if kind == EvidenceKind.UNKNOWN:
        # No verifiable signature (raw memory or disk images): rely on declarations.
        if declared_kind is not None:
            kind = declared_kind
            name = "raw"
        elif extension in _KIND_EXTENSIONS:
            kind = _KIND_EXTENSIONS[extension]
            name = "raw"
    elif declared_kind is not None and declared_kind != kind:
        problems.append(f"declared kind {declared_kind.value} but content is {kind.value}")
    return Detection(
        declared_extension=extension,
        declared_kind=declared_kind,
        container=fmt.container,
        compression=fmt.compression,
        detected_format=name,
        kind=kind,
        mime=magic_info[0],
        description=magic_info[1],
        encrypted=encrypted,
        format_mismatch=bool(problems),
        mismatch_detail="; ".join(problems)[:1024],
    )


def looks_like_nested_archive(name: str, head: bytes) -> bool:
    """A nested file is unpacked only if both its extension and signature say so."""
    extension = declared_extension(name)
    if extension not in ARCHIVE_EXTENSIONS:
        return False
    return (
        head.startswith((b"PK\x03\x04", b"7z\xbc\xaf\x27\x1c", b"\x1f\x8b", b"\xfd7zXZ\x00"))
        or head.startswith(_BZIP2)
        or extension == ".tar"
    )
