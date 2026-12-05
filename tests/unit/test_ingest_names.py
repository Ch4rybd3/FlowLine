"""Unit tests of entry-name sanitization, collisions and format detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from flowline.core.models import EvidenceKind
from flowline.ingest.detect import declared_extension, sniff
from flowline.ingest.names import Namespace, escape_name, sanitize


def _s(name: str, backslash: bool = True) -> tuple[str, ...] | None:
    return sanitize(
        name, backslash_is_separator=backslash, max_name_bytes=255, max_path_bytes=1024
    ).components


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a/b.txt", ("a", "b.txt")),
        ("./a//b", ("a", "b")),
        ("/abs/x", ("abs", "x")),
        ("C:\\Users\\x", ("Users", "x")),
        ("c:/x", ("x",)),
        (" lead/trail ", ("_lead", "trail_")),
        ("tab\there", ("tab_here",)),
        ("\udcff.bin", ("_.bin",)),
        ("\u200bzero", ("_zero",)),
    ],
)
def test_sanitize(name: str, expected: tuple[str, ...]) -> None:
    assert _s(name) == expected


@pytest.mark.parametrize("name", ["../x", "a/../../x", "..", "x\x00y", "", "/", "./.", "a\\..\\b"])
def test_refused(name: str) -> None:
    assert _s(name) is None


def test_backslash_kept_as_character_for_tar() -> None:
    assert _s("a\\..\\b", backslash=False) == ("a_.._b",)


def test_escape_name_is_printable() -> None:
    assert escape_name("a\x07\u202e\udcfe\\") == "a\\x07\\u202e\\xfe\\\\"


def test_namespace_case_and_normalization() -> None:
    ns = Namespace(255)
    assert ns.claim(("Dir", "f.txt")) == (("Dir", "f.txt"), False)
    assert ns.claim(("dir", "F.TXT")) == (("Dir", "F~2.TXT"), True)
    assert ns.claim(("DIR", "f.txt")) == (("Dir", "f~3.txt"), True)
    assert ns.claim(("Dir", "f.txt", "x")) == (("Dir", "f~4.txt", "x"), True)  # file vs dir
    assert ns.claim(("Caf\u00e9",)) == (("Caf\u00e9",), False)
    assert ns.claim(("Cafe\u0301",)) == (("Cafe\u0301~2",), True)


def test_renamed_name_respects_length() -> None:
    ns = Namespace(20)
    ns.claim(("a" * 16 + ".txt",))
    renamed, flag = ns.claim(("A" * 16 + ".txt",))
    assert flag and len(renamed[0].encode()) <= 20 and renamed[0].endswith("~2.txt")


@pytest.mark.parametrize(
    ("name", "ext"),
    [
        ("x.tar.gz", ".tar.gz"),
        ("X.ZIP", ".zip"),
        ("a.b.7z", ".7z"),
        ("mem.vmem", ".vmem"),
        ("noext", None),
        ("log.gz", ".gz"),
    ],
)
def test_declared_extension(name: str, ext: str | None) -> None:
    assert declared_extension(name) == ext


@pytest.mark.parametrize(
    ("data", "fmt", "kind"),
    [
        (b"PK\x03\x04" + b"\x00" * 100, "zip", EvidenceKind.ARCHIVE),
        (b"7z\xbc\xaf\x27\x1c" + b"\x00" * 100, "7z", EvidenceKind.ARCHIVE),
        (b"vhdxfile" + b"\x00" * 100, "vhdx", EvidenceKind.DISK_IMAGE),
        (b"EVF\x09\x0d\x0a\xff\x00" + b"\x00" * 100, "ewf", EvidenceKind.DISK_IMAGE),
        (b"EMiL" + b"\x00" * 100, "lime", EvidenceKind.MEMORY_IMAGE),
        (b"\x00" * 510 + b"\x55\xaa", "raw_disk_mbr", EvidenceKind.DISK_IMAGE),
        (b"hello world", "unknown", EvidenceKind.UNKNOWN),
        (b"\x1f\x8b\x08junk", "gzip", EvidenceKind.COMPRESSED_STREAM),
    ],
)
def test_sniff(tmp_path: Path, data: bytes, fmt: str, kind: EvidenceKind) -> None:
    path = tmp_path / "f"
    path.write_bytes(data)
    result = sniff(path)
    assert (result.name, result.kind) == (fmt, kind)
