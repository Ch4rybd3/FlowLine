"""Safe extraction of collection archives (cahier des charges §5.2, ADR-0011, ADR-0017).

Archives are decoded by established libraries (``zipfile``, ``tarfile``, ``gzip``,
``bz2``, ``lzma`` from the standard library, ``pyzipper`` for AES ZIP, ``py7zr``
for 7z). They are never asked to write anything: FlowLine reads each entry as
a stream and writes it itself through :class:`SafeTree`, after deciding from
the entry type and the sanitized name whether it may be written at all.

This module runs in the isolated extraction subprocess of worker-ingest only.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import stat
import tarfile
import tarfile as tarfile_module
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any, BinaryIO, Literal, TextIO, cast

from flowline.core.errors import (
    ErrorCategory,
    FlowLineError,
    MissingSecretError,
    WrongSecretError,
)
from flowline.core.inventory import (
    NESTED_SUFFIX,
    EntryStatus,
    EntryType,
    IngestProblem,
    IngestStats,
    InventoryEntryV1,
)
from flowline.ingest.detect import ARCHIVE_EXTENSIONS, Format, declared_extension, sniff
from flowline.ingest.names import Namespace, SanitizedName, escape_name, sanitize
from flowline.ingest.writer import (
    Budget,
    DiskFullError,
    FileSink,
    LimitExceededError,
    Limits,
    SafeTree,
    WrittenFile,
)

CHUNK = 1024 * 1024
MAX_PROBLEMS = 1000
# Decoders fed hostile data may raise anything (TypeError, KeyError, IndexError...).
# Such errors are traced as a corrupted entry or archive, never propagated as a crash;
# fatal conditions (limits, disk full, secrets) are re-raised before these handlers.
_DECODE_ERRORS = (Exception,)
_FATAL = (LimitExceededError, DiskFullError)


class CorruptArchiveError(FlowLineError):
    category = ErrorCategory.INVALID_INPUT


class MagicInfo:
    """libmagic MIME type and description, if the library is available."""

    def __init__(self) -> None:
        try:
            import magic

            self._mime: Any = magic.Magic(mime=True)
            self._desc: Any = magic.Magic()
            self.version: str | None = str(magic.version())  # type: ignore[no-untyped-call]
        except Exception:  # library missing or unusable: information only
            self._mime = self._desc = None
            self.version = None

    def of(self, path: Path) -> tuple[str | None, str | None]:
        if self._mime is None:
            return None, None
        try:
            return (
                str(self._mime.from_file(str(path)))[:1024],
                str(self._desc.from_file(str(path)))[:1024],
            )
        except Exception:
            return None, None


@dataclass
class EntryMeta:
    entry_type: EntryType
    declared_size: int | None = None
    compressed_size: int | None = None
    mtime: datetime | None = None
    mtime_raw: str | None = None
    mtime_source: str = "none"
    mode: int | None = None
    link_target: str | None = None


def copy_stream(source: IO[bytes], sink: FileSink) -> None:
    while chunk := source.read(CHUNK):
        sink.write(chunk)


class Extraction:
    """One extraction run: tree, namespace, budget, inventory and problems."""

    def __init__(
        self,
        tree_root: Path,
        inventory: TextIO,
        limits: Limits,
        source_size: int,
        secret: bytes | None,
        magic: MagicInfo | None = None,
    ) -> None:
        self.limits = limits
        self.budget = Budget(limits)
        self.tree = SafeTree(tree_root, self.budget, source_size)
        self.namespace = Namespace(limits.max_name_bytes)
        self.inventory = inventory
        self.secret = secret
        self.magic = magic
        self.stats = IngestStats()
        self.problems: list[IngestProblem] = []
        self.problems_truncated = 0
        self.partial = False
        self.encrypted: bool | None = None  # top-level archive only

    def close(self) -> None:
        self.tree.close()

    # ---- bookkeeping -----------------------------------------------------------------

    def problem(self, category: ErrorCategory, message: str, *, partial: bool = True) -> None:
        if partial:
            self.partial = True
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(IngestProblem(category=category, message=message[:4096]))
        else:
            self.problems_truncated += 1

    def _bump(self, **deltas: int) -> None:
        data = self.stats.model_dump()
        for key, delta in deltas.items():
            data[key] += delta
        self.stats = IngestStats(**data)

    def emit(self, entry: InventoryEntryV1) -> None:
        self.inventory.write(entry.model_dump_json(exclude_defaults=False) + "\n")

    def _entry(
        self,
        original: str,
        meta: EntryMeta,
        status: EntryStatus,
        *,
        path: str | None = None,
        reason: str = "",
        written: WrittenFile | None = None,
        depth: int = 0,
        nested_in: str | None = None,
        renamed: bool = False,
        sanitized: bool = False,
        magic: tuple[str | None, str | None] = (None, None),
    ) -> InventoryEntryV1:
        return InventoryEntryV1(
            path=path,
            original_name=escape_name(original),
            entry_type=meta.entry_type,
            status=status,
            reason=reason[:1024],
            size_bytes=written.size if written else None,
            declared_size=meta.declared_size
            if meta.declared_size is None or meta.declared_size >= 0
            else None,
            sha256=written.sha256 if written else None,
            link_target=escape_name(meta.link_target) if meta.link_target is not None else None,
            mtime=meta.mtime,
            mtime_raw=meta.mtime_raw,
            mtime_source=meta.mtime_source,
            mode=meta.mode if meta.mode is not None and 0 <= meta.mode <= 0o177777 else None,
            mime=magic[0],
            description=magic[1],
            depth=depth,
            nested_in=nested_in,
            renamed=renamed,
            sanitized=sanitized,
        )

    # ---- entries ---------------------------------------------------------------------

    def skip(
        self,
        original: str,
        meta: EntryMeta,
        reason: str,
        *,
        depth: int,
        nested_in: str | None,
        status: EntryStatus = EntryStatus.SKIPPED,
    ) -> None:
        """Entry recorded as metadata only (link, special file...), never written."""
        self._bump(entries_skipped=1)
        self.emit(
            self._entry(original, meta, status, reason=reason, depth=depth, nested_in=nested_in)
        )

    def write_entry(
        self,
        original: str,
        meta: EntryMeta,
        copy: Callable[[FileSink], None],
        *,
        base: tuple[str, ...],
        backslash_is_separator: bool,
        depth: int,
        nested_in: str | None,
    ) -> tuple[str, ...] | None:
        """Write one regular-file entry. Returns its components if written."""
        name = sanitize(
            original,
            backslash_is_separator=backslash_is_separator,
            max_name_bytes=self.limits.max_name_bytes,
            max_path_bytes=self.limits.max_path_bytes,
        )
        if name.components is None:
            self.problem(
                ErrorCategory.SECURITY_LIMIT,
                f"entry {escape_name(original)!r} refused: {name.reason}",
            )
            self._bump(entries_failed=1)
            self.emit(
                self._entry(
                    original,
                    meta,
                    EntryStatus.FAILED,
                    reason=f"name refused: {name.reason}",
                    depth=depth,
                    nested_in=nested_in,
                )
            )
            return None
        full = (*base, *name.components)
        if len("/".join(full).encode("utf-8")) > self.limits.max_path_bytes:
            self.problem(
                ErrorCategory.SECURITY_LIMIT, f"entry {escape_name(original)!r}: path too long"
            )
            self._bump(entries_failed=1)
            self.emit(
                self._entry(
                    original,
                    meta,
                    EntryStatus.FAILED,
                    reason="path too long",
                    depth=depth,
                    nested_in=nested_in,
                )
            )
            return None
        components, renamed = self.namespace.claim(full)
        sink = self.tree.create(components, meta.compressed_size)
        reasons = [name.reason] if name.sanitized else []
        if renamed:
            reasons.append("renamed on name collision")
        try:
            copy(sink)
        except LimitExceededError as exc:
            sink.abort()
            self.problem(ErrorCategory.SECURITY_LIMIT, f"{escape_name(original)!r}: {exc}")
            self._bump(entries_failed=1)
            self.emit(
                self._entry(
                    original,
                    meta,
                    EntryStatus.FAILED,
                    path="/".join(components),
                    reason=str(exc),
                    depth=depth,
                    nested_in=nested_in,
                )
            )
            if exc.fatal:
                raise
            return None
        except BaseException:
            sink.abort()
            raise
        written = sink.close()
        path = "/".join(components)
        self._bump(
            files_extracted=1,
            bytes_written=written.size,
            renamed_on_collision=int(renamed),
            names_sanitized=int(name.sanitized),
        )
        self.emit(
            self._entry(
                original,
                meta,
                EntryStatus.EXTRACTED,
                path=path,
                reason="; ".join(reasons),
                written=written,
                depth=depth,
                nested_in=nested_in,
                renamed=renamed,
                sanitized=name.sanitized,
                magic=self.magic.of(self.tree.path(components)) if self.magic else (None, None),
            )
        )
        self._maybe_nested(components, depth)
        return components

    def entry_failed(
        self,
        original: str,
        meta: EntryMeta,
        exc: BaseException,
        *,
        depth: int,
        nested_in: str | None,
    ) -> None:
        message = f"{escape_name(original)!r}: {type(exc).__name__}: {exc}"[:1024]
        self.problem(ErrorCategory.INVALID_INPUT, f"entry could not be extracted: {message}")
        self._bump(entries_failed=1)
        self.emit(
            self._entry(
                original,
                meta,
                EntryStatus.FAILED,
                reason=f"corrupted or unreadable: {type(exc).__name__}",
                depth=depth,
                nested_in=nested_in,
            )
        )

    # ---- formats ---------------------------------------------------------------------

    def extract(
        self,
        path: Path,
        fmt: Format,
        display_name: str,
        *,
        base: tuple[str, ...] = (),
        depth: int = 0,
        nested_in: str | None = None,
    ) -> None:
        if fmt.container == "zip":
            self._zip(path, base, depth, nested_in)
        elif fmt.container == "7z":
            self._sevenzip(path, base, depth, nested_in)
        elif fmt.container == "tar":
            self._tar(path, fmt, base, depth, nested_in)
        elif fmt.compression is not None:
            self._stream(path, fmt, display_name, base, depth, nested_in)
        else:
            raise CorruptArchiveError(f"not an archive or compressed stream: {fmt.name}")

    def _maybe_nested(self, components: tuple[str, ...], depth: int) -> None:
        name = components[-1]
        if declared_extension(name) not in ARCHIVE_EXTENSIONS:
            return
        path = self.tree.path(components)
        fmt = sniff(path)
        if fmt.container is None and fmt.compression is None:
            return
        nested_in = "/".join(components)
        if depth >= self.limits.max_depth:
            self.problem(
                ErrorCategory.SECURITY_LIMIT,
                f"nested archive {nested_in!r} not extracted: depth limit "
                f"{self.limits.max_depth} (archive.max_nesting_depth)",
                partial=False,
            )
            return
        directory = self.namespace.claim_directory(components[:-1], name + NESTED_SUFFIX)
        saved_secret = self.secret
        self.secret = None  # the evidence password never applies to nested archives
        try:
            self.extract(path, fmt, name, base=directory, depth=depth + 1, nested_in=nested_in)
            self._bump(nested_archives_extracted=1)
        except _FATAL:
            raise
        except MissingSecretError:
            self.problem(
                ErrorCategory.MISSING_SECRET,
                f"nested archive {nested_in!r} is encrypted: not extracted",
            )
        except WrongSecretError:
            self.problem(
                ErrorCategory.WRONG_SECRET,
                f"nested archive {nested_in!r} is encrypted: not extracted",
            )
        except _DECODE_ERRORS as exc:
            self.problem(
                ErrorCategory.INVALID_INPUT,
                f"nested archive {nested_in!r} could not be extracted: {type(exc).__name__}",
            )
        finally:
            self.secret = saved_secret

    # ZIP ------------------------------------------------------------------------------

    def _zip(self, path: Path, base: tuple[str, ...], depth: int, nested_in: str | None) -> None:
        with path.open("rb") as handle:
            try:
                archive: zipfile.ZipFile = zipfile.ZipFile(handle)
            except _DECODE_ERRORS as exc:
                raise CorruptArchiveError(f"unreadable ZIP archive: {type(exc).__name__}") from exc
            with archive:
                infos = archive.infolist()
                encrypted = any(i.flag_bits & 0x1 for i in infos)
                if depth == 0:
                    self.encrypted = encrypted
                if encrypted and self.secret is None:
                    raise MissingSecretError("encrypted ZIP archive: a password is required")
                if any(i.compress_type == 99 for i in infos):  # WinZip AES
                    import pyzipper  # type: ignore[import-untyped]

                    archive.close()
                    archive = pyzipper.AESZipFile(handle)
                    infos = archive.infolist()
                password = self.secret if encrypted else None
                decrypted_once = False
                for info in infos:
                    self.budget.count_entry()
                    self._bump(entries_seen=1)
                    meta = _zip_meta(info)
                    if meta.entry_type == EntryType.DIRECTORY:
                        continue
                    if meta.entry_type != EntryType.FILE:
                        if meta.entry_type == EntryType.SYMLINK:
                            meta.link_target = _read_small(archive, info, password)
                        self.skip(
                            info.filename,
                            meta,
                            f"{meta.entry_type.value}: recorded, not created",
                            depth=depth,
                            nested_in=nested_in,
                        )
                        continue

                    def copy(sink: FileSink, info: zipfile.ZipInfo = info) -> None:
                        with archive.open(info, pwd=password) as source:
                            copy_stream(source, sink)

                    try:
                        self.write_entry(
                            info.filename,
                            meta,
                            copy,
                            base=base,
                            backslash_is_separator=True,
                            depth=depth,
                            nested_in=nested_in,
                        )
                        if info.flag_bits & 0x1:
                            decrypted_once = True
                    except _FATAL:
                        raise
                    except RuntimeError as exc:
                        if "password" in str(exc).lower():
                            raise WrongSecretError("wrong password for the ZIP archive") from exc
                        self.entry_failed(
                            info.filename, meta, exc, depth=depth, nested_in=nested_in
                        )
                    except _DECODE_ERRORS as exc:
                        if info.flag_bits & 0x1 and not decrypted_once:
                            # ZipCrypto accepts 1/256 wrong passwords at open time; the
                            # CRC then fails. Nothing decrypted yet: wrong password.
                            raise WrongSecretError("wrong password for the ZIP archive") from exc
                        self.entry_failed(
                            info.filename, meta, exc, depth=depth, nested_in=nested_in
                        )

    # TAR (streamed: no seeking, members in archive order) -------------------------------

    def _tar(
        self, path: Path, fmt: Format, base: tuple[str, ...], depth: int, nested_in: str | None
    ) -> None:
        modes: dict[str | None, Literal["r|gz", "r|bz2", "r|xz", "r|"]] = {
            "gzip": "r|gz",
            "bzip2": "r|bz2",
            "xz": "r|xz",
            None: "r|",
        }
        mode = modes[fmt.compression]
        with path.open("rb") as handle:
            try:
                archive = tarfile.open(  # noqa: SIM115
                    fileobj=handle, mode=mode, tarinfo=_TrackingTarInfo
                )
            except _DECODE_ERRORS as exc:
                raise CorruptArchiveError(f"unreadable TAR archive: {type(exc).__name__}") from exc
            with archive:
                members = _tar_members(archive)
                while True:
                    try:
                        member = next(members)
                    except StopIteration:
                        # tarfile silently ends iteration on a truncated, invalid or empty
                        # header after the first one: only an all-zero block is a real end.
                        end = getattr(archive, _TAR_END_ATTR, None)
                        if end != "EOFHeaderError":
                            self.problem(
                                ErrorCategory.INVALID_INPUT,
                                f"TAR stream ended without end-of-archive marker after "
                                f"{self.stats.entries_seen} entries ({end or 'no header'}): "
                                "truncated or corrupted archive",
                            )
                        break
                    except _DECODE_ERRORS as exc:
                        self.problem(
                            ErrorCategory.INVALID_INPUT,
                            f"TAR stream truncated or corrupted after {self.stats.entries_seen} "
                            f"entries: {type(exc).__name__}",
                        )
                        break
                    self.budget.count_entry()
                    self._bump(entries_seen=1)
                    meta = _tar_meta(member)
                    if meta.entry_type == EntryType.DIRECTORY:
                        continue
                    if meta.entry_type != EntryType.FILE:
                        self.skip(
                            member.name,
                            meta,
                            f"{meta.entry_type.value}: recorded, not created",
                            depth=depth,
                            nested_in=nested_in,
                        )
                        continue

                    def copy(sink: FileSink, member: tarfile.TarInfo = member) -> None:
                        source = archive.extractfile(member)
                        if source is not None:
                            copy_stream(source, sink)

                    try:
                        self.write_entry(
                            member.name,
                            meta,
                            copy,
                            base=base,
                            backslash_is_separator=False,
                            depth=depth,
                            nested_in=nested_in,
                        )
                    except _FATAL:
                        raise
                    except _DECODE_ERRORS as exc:
                        self.entry_failed(member.name, meta, exc, depth=depth, nested_in=nested_in)
                        self.problem(
                            ErrorCategory.INVALID_INPUT,
                            "TAR stream unreadable after a corrupted entry: extraction stopped",
                        )
                        break

    # 7z -------------------------------------------------------------------------------

    def _sevenzip(
        self, path: Path, base: tuple[str, ...], depth: int, nested_in: str | None
    ) -> None:
        import py7zr
        import py7zr.exceptions
        from py7zr.helpers import get_sanitized_output_path

        password: str | None = None
        if self.secret is not None:
            try:
                password = self.secret.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise WrongSecretError("password is not valid UTF-8") from exc
        with path.open("rb") as handle:
            try:
                archive = py7zr.SevenZipFile(handle, password=password)
            except py7zr.exceptions.PasswordRequired as exc:
                if depth == 0:
                    self.encrypted = True
                raise MissingSecretError("encrypted 7z archive: a password is required") from exc
            except _DECODE_ERRORS as exc:
                if password is not None:
                    raise WrongSecretError(
                        "wrong password for the 7z archive (encrypted headers)"
                    ) from exc
                raise CorruptArchiveError(f"unreadable 7z archive: {type(exc).__name__}") from exc
            with archive:
                encrypted = archive.needs_password()
                if depth == 0:
                    self.encrypted = encrypted
                if encrypted and password is None:
                    raise MissingSecretError("encrypted 7z archive: a password is required")
                plans: dict[str, _SevenZipEntry] = {}
                occurrences: dict[str, int] = {}
                for item in archive.files:
                    self.budget.count_entry()
                    self._bump(entries_seen=1)
                    meta = _sevenzip_meta(item)
                    if meta.entry_type == EntryType.DIRECTORY:
                        continue
                    if meta.entry_type != EntryType.FILE:
                        self.skip(
                            item.filename,
                            meta,
                            f"{meta.entry_type.value}: recorded, not created",
                            depth=depth,
                            nested_in=nested_in,
                        )
                        continue
                    if item.emptystream:
                        self.write_entry(
                            item.filename,
                            meta,
                            lambda sink: None,
                            base=base,
                            backslash_is_separator=True,
                            depth=depth,
                            nested_in=nested_in,
                        )
                        continue
                    # Reproduce the library's output naming to map its writes to entries.
                    if item.filename not in occurrences:
                        outname = item.filename
                        occurrences[item.filename] = 0
                    else:
                        outname = f"{item.filename}_{occurrences[item.filename]}"
                        occurrences[item.filename] += 1
                    try:
                        key = get_sanitized_output_path(outname, None).as_posix()
                    except py7zr.exceptions.Bad7zFile:
                        key = None
                    plans.setdefault(
                        key or f"\x00refused{len(plans)}",
                        _SevenZipEntry(item.filename, meta, refused_by_library=key is None),
                    )
                targets = {p.original for k, p in plans.items() if not p.refused_by_library}
                for plan in plans.values():
                    if plan.refused_by_library:
                        self.entry_failed(
                            plan.original,
                            plan.meta,
                            ValueError("name refused by the 7z library"),
                            depth=depth,
                            nested_in=nested_in,
                        )
                if not targets:
                    return
                factory = _SevenZipFactory(self, plans, base, depth, nested_in)
                try:
                    archive.extract(targets=targets, factory=factory)  # type: ignore[arg-type]
                except _FATAL:
                    factory.abort_open()
                    raise
                except Exception as exc:
                    factory.abort_open()
                    if encrypted and not factory.completed:
                        raise WrongSecretError("wrong password for the 7z archive") from exc
                    self.problem(
                        ErrorCategory.INVALID_INPUT,
                        f"7z decoding stopped: {type(exc).__name__}",
                    )
                for plan in plans.values():
                    if not plan.refused_by_library and not plan.done:
                        self.entry_failed(
                            plan.original,
                            plan.meta,
                            ValueError("not decoded (archive error)"),
                            depth=depth,
                            nested_in=nested_in,
                        )

    # single compressed stream ---------------------------------------------------------

    def _stream(
        self,
        path: Path,
        fmt: Format,
        display_name: str,
        base: tuple[str, ...],
        depth: int,
        nested_in: str | None,
    ) -> None:
        self.budget.count_entry()
        self._bump(entries_seen=1)
        name = PurePosixPath(display_name.replace("\\", "/")).name
        suffix = {"gzip": ".gz", "bzip2": ".bz2", "xz": ".xz"}[fmt.compression or "gzip"]
        stem = name[: -len(suffix)] if name.lower().endswith(suffix) else ""
        if not stem:
            stem = name + ".decompressed" if name else "decompressed"
        meta = EntryMeta(EntryType.FILE)

        def copy(sink: FileSink) -> None:
            with path.open("rb") as handle, _decompressor(handle, fmt) as source:
                copy_stream(source, sink)

        try:
            self.write_entry(
                stem,
                meta,
                copy,
                base=base,
                backslash_is_separator=False,
                depth=depth,
                nested_in=nested_in,
            )
        except _FATAL:
            raise
        except _DECODE_ERRORS as exc:
            self.entry_failed(stem, meta, exc, depth=depth, nested_in=nested_in)


@contextmanager
def _decompressor(handle: BinaryIO, fmt: Format) -> Iterator[IO[bytes]]:
    stream: IO[bytes]
    if fmt.compression == "gzip":
        stream = cast(IO[bytes], gzip.GzipFile(fileobj=handle))
    elif fmt.compression == "bzip2":
        stream = cast(IO[bytes], bz2.BZ2File(handle))
    else:
        stream = cast(IO[bytes], lzma.LZMAFile(handle))  # noqa: SIM115
    with stream:
        yield stream


@dataclass
class _SevenZipEntry:
    original: str
    meta: EntryMeta
    refused_by_library: bool = False
    done: bool = False


class _SevenZipFactory:
    """py7zr writer factory: every write goes to a FileSink of our SafeTree."""

    def __init__(
        self,
        extraction: Extraction,
        plans: dict[str, _SevenZipEntry],
        base: tuple[str, ...],
        depth: int,
        nested_in: str | None,
    ) -> None:
        self.extraction = extraction
        self.plans = plans
        self.base = base
        self.depth = depth
        self.nested_in = nested_in
        self.completed = 0
        self._open: list[_SevenZipWriter] = []

    def create(self, filename: str) -> Any:
        plan = self.plans.get(filename)
        writer = _SevenZipWriter(self, plan)
        self._open.append(writer)
        return writer

    def abort_open(self) -> None:
        for writer in self._open:
            writer.abort()
        self._open.clear()


class _SevenZipWriter:
    """Implements py7zr's Py7zIO protocol. Writes are buffered into a pipe-like
    hand-off: the entry is written by Extraction.write_entry when py7zr closes it."""

    def __init__(self, factory: _SevenZipFactory, plan: _SevenZipEntry | None) -> None:
        self.factory = factory
        self.plan = plan
        self.sink: FileSink | None = None
        self.components: tuple[str, ...] | None = None
        self.sanitized = SanitizedName(None, False, "")
        self.renamed = False
        self.limit: LimitExceededError | None = None
        self.size_written = 0
        if plan is not None:
            self._start()

    def _start(self) -> None:
        if self.plan is None:
            return
        extraction = self.factory.extraction
        name = sanitize(
            self.plan.original,
            backslash_is_separator=True,
            max_name_bytes=extraction.limits.max_name_bytes,
            max_path_bytes=extraction.limits.max_path_bytes,
        )
        if name.components is None:
            extraction.problem(
                ErrorCategory.SECURITY_LIMIT,
                f"entry {escape_name(self.plan.original)!r} refused: {name.reason}",
            )
            extraction._bump(entries_failed=1)
            extraction.emit(
                extraction._entry(
                    self.plan.original,
                    self.plan.meta,
                    EntryStatus.FAILED,
                    reason=f"name refused: {name.reason}",
                    depth=self.factory.depth,
                    nested_in=self.factory.nested_in,
                )
            )
            self.plan.done = True
            return
        self.sanitized = name
        components, self.renamed = extraction.namespace.claim(
            (*self.factory.base, *name.components)
        )
        self.components = components
        self.sink = extraction.tree.create(components, self.plan.meta.compressed_size)

    # Py7zIO protocol
    def write(self, data: bytes | bytearray) -> int:
        if self.sink is None or self.limit is not None:
            return len(data)  # discarded (refused entry or entry over its limit)
        try:
            self.sink.write(data)
        except LimitExceededError as exc:
            if exc.fatal:
                raise
            self.limit = exc  # keep consuming the solid stream, write nothing more
        return len(data)

    def read(self, size: int | None = None) -> bytes:
        return b""

    def seek(self, offset: int, whence: int = 0) -> int:
        return 0

    def flush(self) -> None:
        return None

    def size(self) -> int:
        return self.sink.size if self.sink is not None else 0

    def seekable(self) -> bool:
        return False

    def close(self) -> None:
        if self.plan is None or self.plan.done:
            return
        extraction = self.factory.extraction
        meta = self.plan.meta
        self.plan.done = True
        if self in self.factory._open:
            self.factory._open.remove(self)
        if self.sink is None or self.components is None:
            return
        path = "/".join(self.components)
        if self.limit is not None:
            self.sink.abort()
            extraction.problem(
                ErrorCategory.SECURITY_LIMIT, f"{escape_name(self.plan.original)!r}: {self.limit}"
            )
            extraction._bump(entries_failed=1)
            extraction.emit(
                extraction._entry(
                    self.plan.original,
                    meta,
                    EntryStatus.FAILED,
                    path=path,
                    reason=str(self.limit),
                    depth=self.factory.depth,
                    nested_in=self.factory.nested_in,
                )
            )
            return
        written = self.sink.close()
        self.factory.completed += 1
        reasons = [self.sanitized.reason] if self.sanitized.sanitized else []
        if self.renamed:
            reasons.append("renamed on name collision")
        extraction._bump(
            files_extracted=1,
            bytes_written=written.size,
            renamed_on_collision=int(self.renamed),
            names_sanitized=int(self.sanitized.sanitized),
        )
        extraction.emit(
            extraction._entry(
                self.plan.original,
                meta,
                EntryStatus.EXTRACTED,
                path=path,
                reason="; ".join(reasons),
                written=written,
                depth=self.factory.depth,
                nested_in=self.factory.nested_in,
                renamed=self.renamed,
                sanitized=self.sanitized.sanitized,
                magic=extraction.magic.of(extraction.tree.path(self.components))
                if extraction.magic
                else (None, None),
            )
        )
        extraction._maybe_nested(self.components, self.factory.depth)

    def abort(self) -> None:
        if self.sink is not None and not self.sink.closed:
            self.sink.abort()


# ---- metadata helpers -------------------------------------------------------------------


def _mode_type(mode: int) -> EntryType:
    if stat.S_ISREG(mode) or mode & 0o170000 == 0:
        return EntryType.FILE
    if stat.S_ISDIR(mode):
        return EntryType.DIRECTORY
    if stat.S_ISLNK(mode):
        return EntryType.SYMLINK
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        return EntryType.DEVICE
    if stat.S_ISFIFO(mode):
        return EntryType.FIFO
    if stat.S_ISSOCK(mode):
        return EntryType.SOCKET
    return EntryType.OTHER


def _zip_meta(info: zipfile.ZipInfo) -> EntryMeta:
    unix_mode = info.external_attr >> 16 if info.create_system == 3 else 0
    entry_type = EntryType.DIRECTORY if info.is_dir() else _mode_type(unix_mode)
    y, mo, d, h, mi, s = info.date_time
    return EntryMeta(
        entry_type=entry_type,
        declared_size=info.file_size,
        compressed_size=info.compress_size,
        mtime=None,  # DOS time is local time of an unknown timezone
        mtime_raw=f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}",
        mtime_source="zip_dos_local",
        mode=unix_mode or None,
    )


def _read_small(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, password: bytes | None
) -> str | None:
    try:
        with archive.open(info, pwd=password) as source:
            return source.read(4096).decode("utf-8", "surrogateescape")
    except Exception:
        return None


_TAR_END_ATTR = "_flowline_end_reason"


class _TrackingTarInfo(tarfile.TarInfo):
    """Records which header error ended the iteration (see Extraction._tar)."""

    @classmethod
    def fromtarfile(cls, tarfile: tarfile.TarFile) -> tarfile.TarInfo:  # type: ignore[override]
        try:
            info = super().fromtarfile(tarfile)
        except tarfile_module.HeaderError as exc:
            setattr(tarfile, _TAR_END_ATTR, type(exc).__name__)
            raise
        setattr(tarfile, _TAR_END_ATTR, None)
        return info


def _tar_members(archive: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    yield from archive


def _tar_meta(member: tarfile.TarInfo) -> EntryMeta:
    if member.isreg():
        entry_type = EntryType.FILE
    elif member.isdir():
        entry_type = EntryType.DIRECTORY
    elif member.issym():
        entry_type = EntryType.SYMLINK
    elif member.islnk():
        entry_type = EntryType.HARDLINK
    elif member.ischr() or member.isblk():
        entry_type = EntryType.DEVICE
    elif member.isfifo():
        entry_type = EntryType.FIFO
    else:
        entry_type = EntryType.OTHER
    mtime: datetime | None
    try:
        mtime = datetime.fromtimestamp(float(member.mtime), UTC)
    except (OverflowError, OSError, ValueError):
        mtime = None
    return EntryMeta(
        entry_type=entry_type,
        declared_size=member.size if member.size >= 0 else None,
        mtime=mtime,
        mtime_raw=str(member.mtime)[:64],
        mtime_source="tar_epoch_utc",
        mode=member.mode & 0o7777,
        link_target=member.linkname
        if entry_type in (EntryType.SYMLINK, EntryType.HARDLINK)
        else None,
    )


def _sevenzip_meta(item: Any) -> EntryMeta:
    if item.is_directory:
        entry_type = EntryType.DIRECTORY
    elif item.is_symlink or getattr(item, "is_junction", False):
        entry_type = EntryType.SYMLINK
    elif item.is_socket:
        entry_type = EntryType.SOCKET
    else:
        entry_type = EntryType.FILE
    properties = item.file_properties() or {}
    raw = properties.get("lastwritetime")
    mtime: datetime | None = None
    if raw is not None:
        try:
            from py7zr.helpers import ArchiveTimestamp

            mtime = datetime.fromtimestamp(ArchiveTimestamp(raw).totimestamp(), UTC)
        except (OverflowError, OSError, ValueError, TypeError):
            mtime = None
    return EntryMeta(
        entry_type=entry_type,
        declared_size=item.uncompressed if isinstance(item.uncompressed, int) else None,
        compressed_size=None,  # 7z compresses folders (solid blocks), not single files
        mtime=mtime,
        # ArchiveTimestamp is an int subclass whose repr() recurses: use int().
        mtime_raw=str(int(raw)) if raw is not None else None,
        mtime_source="7z_filetime_utc" if raw is not None else "none",
        mode=None,
    )
