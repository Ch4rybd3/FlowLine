"""SYNTHETIC archive fixtures, generated at test time (never real evidence).

Each builder writes a small archive exercising one behaviour: valid formats,
encryption, and hostile constructions (traversal, links, special files, bombs,
collisions, malformed names, truncation, nesting).
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path

PASSWORD = "synthetic-Pa55word"


def zip_files(path: Path, files: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2024, 1, 2, 3, 4, 6))
            info.compress_type = compression
            archive.writestr(info, data)
    return path


def zip_symlink(path: Path, name: str, target: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        archive.writestr(info, target)
        archive.writestr("regular.txt", b"regular")
    return path


def tar_files(
    path: Path,
    files: dict[str, bytes],
    mode: str = "w",
    specials: list[tarfile.TarInfo] | None = None,
) -> Path:
    with tarfile.open(path, mode) as archive:  # type: ignore[call-overload]
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 1_700_000_000
            archive.addfile(info, io.BytesIO(data))
        for special in specials or []:
            archive.addfile(special)
    return path


def tar_special(name: str, kind: bytes, linkname: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    return info


def sevenzip_files(
    path: Path, files: dict[str, bytes], password: str | None = None, encrypt_headers: bool = False
) -> Path:
    import py7zr

    with py7zr.SevenZipFile(path, "w", password=password) as archive:
        if encrypt_headers:
            archive.set_encrypted_header(True)
        for name, data in files.items():
            archive.writestr(data, name)
    return path


def aes_zip(path: Path, files: dict[str, bytes], password: str = PASSWORD) -> Path:
    import pyzipper  # type: ignore[import-untyped]

    with pyzipper.AESZipFile(
        path, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES
    ) as archive:
        archive.setpassword(password.encode())
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def compressed_stream(path: Path, data: bytes, kind: str) -> Path:
    opener = {"gzip": gzip.compress, "bzip2": bz2.compress, "xz": lzma.compress}[kind]
    path.write_bytes(opener(data))
    return path


# ---- traditional PKWARE (ZipCrypto) encryption, for test fixtures only ------------------


def _crc_update(crc: int, byte: int) -> int:
    return (zlib.crc32(bytes([byte]), crc ^ 0xFFFFFFFF) ^ 0xFFFFFFFF) & 0xFFFFFFFF


class _ZipCrypto:
    def __init__(self, password: bytes) -> None:
        self.keys = [0x12345678, 0x23456789, 0x34567890]
        for byte in password:
            self._update(byte)

    def _update(self, byte: int) -> None:
        k0, k1, k2 = self.keys
        k0 = _crc_update(k0, byte)
        k1 = ((k1 + (k0 & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
        k2 = _crc_update(k2, (k1 >> 24) & 0xFF)
        self.keys = [k0, k1, k2]

    def encrypt(self, data: bytes) -> bytes:
        out = bytearray()
        for byte in data:
            temp = (self.keys[2] | 2) & 0xFFFF
            key_byte = ((temp * (temp ^ 1)) >> 8) & 0xFF
            out.append(byte ^ key_byte)
            self._update(byte)
        return bytes(out)


def zipcrypto_zip(path: Path, name: str, data: bytes, password: str = PASSWORD) -> Path:
    """One stored entry encrypted with traditional PKWARE encryption."""
    crc = zlib.crc32(data) & 0xFFFFFFFF
    cipher = _ZipCrypto(password.encode())
    header = bytes(range(11)) + bytes([crc >> 24])
    payload = cipher.encrypt(header) + cipher.encrypt(data)
    raw_name = name.encode()
    local = (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            20,
            0x1,
            0,
            0,
            0x21,
            crc,
            len(payload),
            len(data),
            len(raw_name),
            0,
        )
        + raw_name
    )
    central = (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            20,
            20,
            0x1,
            0,
            0,
            0x21,
            crc,
            len(payload),
            len(data),
            len(raw_name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + raw_name
    )
    end = struct.pack(
        "<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, len(central), len(local) + len(payload), 0
    )
    path.write_bytes(local + payload + central + end)
    return path
