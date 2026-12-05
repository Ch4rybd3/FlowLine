"""Safe writing of the extracted tree and resource budget (ADR-0011, ADR-0017).

Every directory and file is created by FlowLine through directory file
descriptors (``openat``): ``O_NOFOLLOW`` on every component, ``O_EXCL`` on files,
so nothing can be written outside the tree, through a link, or over an existing
file. Sizes that count are the bytes actually written, never the sizes declared
by the archive.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from flowline.core.errors import ErrorCategory, FlowLineError

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
HEAD_BYTES = 64
RATIO_MIN_BYTES = 1024 * 1024  # ratios of small outputs are not meaningful


_NO_SPACE = (errno.ENOSPC, errno.EDQUOT)


class DiskFullError(FlowLineError):
    """No space left in the staging area: extraction stops (fatal)."""

    category = ErrorCategory.DISK_FULL


@contextlib.contextmanager
def _disk_errors() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        if exc.errno in _NO_SPACE:
            raise DiskFullError("no space left in the staging area") from exc
        raise


class LimitExceededError(FlowLineError):
    category = ErrorCategory.SECURITY_LIMIT

    def __init__(self, message: str, *, fatal: bool) -> None:
        super().__init__(message)
        self.fatal = fatal  # True: stop the whole extraction; False: only this entry


@dataclass(frozen=True)
class Limits:
    max_entries: int
    max_total_bytes: int
    max_entry_bytes: int
    max_ratio: int
    max_depth: int
    max_path_bytes: int
    max_name_bytes: int


@dataclass
class Budget:
    limits: Limits
    entries: int = 0
    total_bytes: int = 0

    def count_entry(self) -> None:
        self.entries += 1
        if self.entries > self.limits.max_entries:
            raise LimitExceededError(
                f"more than {self.limits.max_entries} entries (archive.max_entries)", fatal=True
            )


@dataclass
class WrittenFile:
    components: tuple[str, ...]
    size: int
    sha256: str
    head: bytes


@dataclass
class FileSink:
    """One file being written. Enforces entry, total and ratio limits on real bytes."""

    tree: SafeTree
    components: tuple[str, ...]
    fd: int
    parent_fd: int
    compressed_size: int | None = None
    size: int = 0
    digest: hashlib._Hash = field(default_factory=hashlib.sha256)
    head: bytes = b""
    closed: bool = False

    def write(self, data: bytes | bytearray | memoryview) -> int:
        chunk = bytes(data)
        if not chunk:
            return 0
        limits = self.tree.budget.limits
        new_size = self.size + len(chunk)
        if new_size > limits.max_entry_bytes:
            raise LimitExceededError(
                f"entry larger than {limits.max_entry_bytes} bytes "
                "(archive.max_entry_uncompressed_bytes)",
                fatal=False,
            )
        if self.tree.budget.total_bytes + len(chunk) > limits.max_total_bytes:
            raise LimitExceededError(
                f"extraction larger than {limits.max_total_bytes} bytes "
                "(archive.max_total_uncompressed_bytes)",
                fatal=True,
            )
        if (
            self.compressed_size is not None
            and new_size > RATIO_MIN_BYTES
            and new_size > limits.max_ratio * max(self.compressed_size, 1)
        ):
            raise LimitExceededError(
                f"compression ratio above {limits.max_ratio} (archive.max_compression_ratio)",
                fatal=False,
            )
        view = memoryview(chunk)
        with _disk_errors():
            while view:
                written = os.write(self.fd, view)
                view = view[written:]
        self.tree.budget.total_bytes += len(chunk)
        self.tree.check_global_ratio()
        self.size = new_size
        self.digest.update(chunk)
        if len(self.head) < HEAD_BYTES:
            self.head = (self.head + chunk)[:HEAD_BYTES]
        return len(chunk)

    def close(self) -> WrittenFile:
        if not self.closed:
            os.close(self.fd)
            os.close(self.parent_fd)
            self.closed = True
        return WrittenFile(self.components, self.size, self.digest.hexdigest(), self.head)

    def abort(self) -> None:
        """Remove a partially written file (its bytes stay counted in the budget)."""
        if self.closed:
            return
        os.close(self.fd)
        try:
            os.unlink(self.components[-1], dir_fd=self.parent_fd)
        except FileNotFoundError:
            pass
        finally:
            os.close(self.parent_fd)
            self.closed = True


class SafeTree:
    """The extracted tree rooted at ``root`` (created empty by this class)."""

    MAX_CACHED_DIRS = 64

    def __init__(self, root: Path, budget: Budget, source_size: int) -> None:
        root.mkdir(mode=0o750)
        self.root = root
        self.budget = budget
        self.source_size = max(source_size, 1)
        self._root_fd = os.open(root, _DIR_FLAGS)
        self._dirs: OrderedDict[tuple[str, ...], int] = OrderedDict()

    def close(self) -> None:
        for fd in self._dirs.values():
            os.close(fd)
        self._dirs.clear()
        os.close(self._root_fd)

    def check_global_ratio(self) -> None:
        total = self.budget.total_bytes
        limit = self.budget.limits.max_ratio
        if total > RATIO_MIN_BYTES and total > limit * self.source_size:
            raise LimitExceededError(
                f"overall expansion ratio above {limit} (archive.max_compression_ratio)",
                fatal=True,
            )

    def _dir_fd(self, components: tuple[str, ...]) -> int:
        """Open (creating if needed) a directory of the tree, without following links."""
        if not components:
            return self._root_fd
        cached = self._dirs.get(components)
        if cached is not None:
            self._dirs.move_to_end(components)
            return cached
        parent = self._dir_fd(components[:-1])
        name = components[-1]
        with contextlib.suppress(FileExistsError), _disk_errors():
            os.mkdir(name, 0o750, dir_fd=parent)
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
        self._dirs[components] = fd
        if len(self._dirs) > self.MAX_CACHED_DIRS:
            _, old = self._dirs.popitem(last=False)
            os.close(old)  # children opened from it keep their own descriptors
        return fd

    def create(self, components: tuple[str, ...], compressed_size: int | None = None) -> FileSink:
        # The sink keeps its own duplicate of the parent descriptor: the cached one may
        # be evicted (closed) while the file is still being written.
        parent = os.dup(self._dir_fd(components[:-1]))
        try:
            with _disk_errors():
                fd = os.open(components[-1], _FILE_FLAGS, 0o640, dir_fd=parent)
        except BaseException:
            os.close(parent)
            raise
        return FileSink(self, components, fd, parent, compressed_size)

    def path(self, components: tuple[str, ...]) -> Path:
        return self.root.joinpath(*components)
