"""Safe reading of a worker's staging area by the orchestrator (ADR-0018).

Staging directories are written by workers, which process hostile data and are
therefore not trusted. A compromised worker could replace a directory or file
by a symbolic link between a check and a use (TOCTOU), to make the orchestrator
read one of its own files (for example a secret) into storage.

Everything is therefore opened relative to directory file descriptors, with
``O_NOFOLLOW`` on every component, and checked with ``fstat`` on the opened
descriptor. ``O_NONBLOCK`` keeps a FIFO from blocking the orchestrator. Only
regular files are returned, as open descriptors: the caller copies the bytes
(a new inode in storage) and never links or renames the staged file.
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from flowline.core.errors import ErrorCategory
from flowline.core.models import validate_path_segment

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
MAX_DEPTH = 128
MAX_PROBLEMS = 200


@dataclass
class WalkReport:
    """Problems met while walking: anything not imported is reported."""

    problems: list[tuple[ErrorCategory, str]] = field(default_factory=list)
    hidden_problems: int = 0
    incomplete: bool = False

    def add(self, category: ErrorCategory, message: str, *, incomplete: bool = True) -> None:
        self.incomplete = self.incomplete or incomplete
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append((category, message[:1024]))
        else:
            self.hidden_problems += 1


def open_directory(root: Path, relative: tuple[str, ...]) -> int | None:
    """Open ``root/relative`` without following any link below the trusted root.
    Returns None if a component is missing or is not a real directory."""
    fd = os.open(root, _DIR_FLAGS)
    for part in relative:
        try:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
        except OSError:
            os.close(fd)
            return None
        os.close(fd)
        fd = child
    return fd


def walk_files(
    dir_fd: int,
    report: WalkReport,
    *,
    exclude_top: frozenset[str] = frozenset(),
    label: str = "",
) -> Iterator[tuple[str, int]]:
    """Yield ``(relative path, open fd)`` for each regular file under ``dir_fd``.

    The caller must close each yielded descriptor. Entries are visited in sorted
    order (deterministic). Non-regular entries and unsafe names are reported.
    """
    yield from _walk(dir_fd, (), report, exclude_top, label)


def _walk(
    dir_fd: int,
    prefix: tuple[str, ...],
    report: WalkReport,
    exclude_top: frozenset[str],
    label: str,
) -> Iterator[tuple[str, int]]:
    if len(prefix) > MAX_DEPTH:
        report.add(ErrorCategory.SECURITY_LIMIT, f"{label}: directory nesting too deep, skipped")
        return
    with os.scandir(dir_fd) as entries:
        names = sorted(entry.name for entry in entries)
    for name in names:
        if not prefix and name in exclude_top:
            continue
        shown = "/".join((*prefix, name))
        try:
            validate_path_segment(name)
        except ValueError:
            report.add(ErrorCategory.SECURITY_LIMIT, f"{label}: unsafe name ignored: {shown!r}")
            continue
        try:
            fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
        except OSError:
            # ELOOP: a symbolic link (never followed); ENXIO: a socket; others: vanished.
            report.add(
                ErrorCategory.SECURITY_LIMIT, f"{label}: non-regular entry ignored: {shown!r}"
            )
            continue
        mode = os.fstat(fd).st_mode
        if stat.S_ISREG(mode):
            yield "/".join((*prefix, name)), fd
            continue
        if stat.S_ISDIR(mode):
            try:
                os.close(fd)
                child = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
            except OSError:
                report.add(ErrorCategory.SECURITY_LIMIT, f"{label}: directory changed: {shown!r}")
                continue
            try:
                yield from _walk(child, (*prefix, name), report, exclude_top, label)
            finally:
                os.close(child)
            continue
        os.close(fd)
        report.add(ErrorCategory.SECURITY_LIMIT, f"{label}: non-regular entry ignored: {shown!r}")


def close_quietly(fd: int) -> None:
    with contextlib.suppress(OSError):
        os.close(fd)
