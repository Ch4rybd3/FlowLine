"""Local filesystem storage backend (write-once).

Guarantees:
- keys are validated, and the resolved destination must stay under the root;
- no symlink is followed, neither in parent directories nor for the object;
- an existing object is never replaced (hard link creation fails if it exists);
- objects are made read-only (0440 by default) and synced to disk.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from flowline.core.errors import StorageError
from flowline.core.models import validate_storage_key
from flowline.storage.base import StorageBackend, StoredObject

_CHUNK = 1024 * 1024
OBJECT_MODE = 0o440
DIR_MODE = 0o750


def _sha256_of(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


class LocalStorage(StorageBackend):
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        if not self.root.is_dir():
            raise StorageError(f"storage root does not exist: {self.root}")

    # ---- path safety -----------------------------------------------------------------

    def _path(self, key: str) -> Path:
        try:
            validate_storage_key(key)
        except ValueError as exc:
            raise StorageError(f"invalid storage key: {exc}") from exc
        path = self.root.joinpath(*key.split("/"))
        # Refuse symlinks anywhere between the root and the object.
        current = self.root
        for part in key.split("/")[:-1]:
            current = current / part
            if current.is_symlink():
                raise StorageError(f"symlink in storage path: {key}")
        if path.is_symlink():
            raise StorageError(f"storage object is a symlink: {key}")
        if not path.parent.resolve().is_relative_to(self.root):
            raise StorageError(f"storage key escapes the root: {key}")
        return path

    def _mkdirs(self, directory: Path) -> None:
        relative = directory.relative_to(self.root)
        current = self.root
        for part in relative.parts:
            current = current / part
            try:
                current.mkdir(mode=DIR_MODE)
            except FileExistsError:
                if current.is_symlink() or not current.is_dir():
                    raise StorageError(f"not a directory: {current}") from None

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # ---- interface -------------------------------------------------------------------

    def put_file(
        self, key: str, source: Path, *, move: bool = False, known_sha256: str | None = None
    ) -> StoredObject:
        dest = self._path(key)
        src_stat = source.lstat()
        if not stat.S_ISREG(src_stat.st_mode):
            raise StorageError("source must be a regular file")
        self._mkdirs(dest.parent)
        if dest.exists():
            raise StorageError(f"object already exists: {key}")
        tmp = dest.parent / f".tmp-{uuid4().hex}"
        try:
            if move:
                try:
                    os.link(source, tmp, follow_symlinks=False)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    self._copy(source, tmp)
            else:
                self._copy(source, tmp)
            tmp.chmod(OBJECT_MODE)
            if known_sha256 is None:
                size, digest = _sha256_of(tmp)
            else:
                size, digest = tmp.stat().st_size, known_sha256
            try:
                # link() never replaces an existing destination: write-once guarantee.
                os.link(tmp, dest, follow_symlinks=False)
            except FileExistsError as exc:
                raise StorageError(f"object already exists: {key}") from exc
            self._fsync_dir(dest.parent)
        except OSError as exc:
            raise StorageError(f"cannot store {key}: {exc.strerror or exc}") from exc
        finally:
            tmp.unlink(missing_ok=True)
        if move:
            source.unlink(missing_ok=True)
        return StoredObject(key=key, size_bytes=size, sha256=digest)

    @staticmethod
    def _copy(source: Path, target: Path) -> None:
        src_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
        dst_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(src_fd, "rb") as src, os.fdopen(dst_fd, "wb") as dst:
            while chunk := src.read(_CHUNK):
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())

    def open_read(self, key: str) -> BinaryIO:
        path = self._path(key)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError as exc:
            raise StorageError(f"object not found: {key}") from exc
        except OSError as exc:
            raise StorageError(f"cannot open {key}: {exc.strerror or exc}") from exc
        return os.fdopen(fd, "rb")

    def stat(self, key: str) -> StoredObject:
        path = self._path(key)
        if not path.is_file():
            raise StorageError(f"object not found: {key}")
        size, digest = _sha256_of(path)
        return StoredObject(key=key, size_bytes=size, sha256=digest)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def local_path(self, key: str) -> Path:
        """Filesystem path of an object (local deployments: read-only mounts for workers)."""
        return self._path(key)

    def list(self, prefix: str) -> Iterator[str]:
        base = self._path(prefix) if prefix else self.root
        if not base.is_dir():
            return
        for directory, dirs, files in os.walk(base, followlinks=False):
            dirs.sort()
            for name in sorted(files):
                if name.startswith(".tmp-"):
                    continue
                path = Path(directory) / name
                if stat.S_ISREG(path.lstat().st_mode):
                    yield path.relative_to(self.root).as_posix()
