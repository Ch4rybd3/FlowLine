"""Common engine adapter contract (AGENTS.md §6, cahier des charges §4.4, ADR-0005).

The orchestrator only knows this contract and the capabilities declared by each
adapter. Everything engine-specific (command line, version detection, output
interpretation) lives in the adapter, which runs inside the engine's worker.

``EngineAdapter.execute`` is a template method: adapters implement the small
abstract hooks, the base class enforces the sequence
validate -> build invocation -> run -> inventory outputs -> interpret.
"""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from flowline.core.errors import ErrorCategory, FlowLineError
from flowline.core.models import AttemptError, is_safe_identifier
from flowline.core.states import RunStatus
from flowline.security.process import (
    Invocation,
    ProcessResult,
    ProcessRunner,
    ResourceLimits,
    redact_text,
)

ParameterValue = str | int | float | bool

# Name of the secret file slot holding an archive password (ADR-0009).
ARCHIVE_PASSWORD_SECRET = "archive_password"  # noqa: S105 - slot name, not a secret

# What an output is (ADR-0017). ``native``: files produced by the engine, kept as is.
# ``extraction``: a tree of files extracted from evidence, stored apart so that other
# engines can read it. An engine may only produce the roles declared in engines.yaml.
OutputRole = Literal["native", "extraction"]
OUTPUT_ROLES: frozenset[str] = frozenset({"native", "extraction"})


class EngineStatus(StrEnum):
    """Final state of one engine execution (AGENTS.md §6 vocabulary)."""

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"

    def to_run_status(self) -> RunStatus:
        return {
            EngineStatus.SUCCESS: RunStatus.SUCCEEDED,
            EngineStatus.PARTIAL: RunStatus.PARTIAL,
            EngineStatus.FAILED: RunStatus.FAILED,
            EngineStatus.CANCELLED: RunStatus.CANCELLED,
            EngineStatus.TIMEOUT: RunStatus.TIMED_OUT,
        }[self]


@dataclass(frozen=True)
class EngineProvenance:
    source_url: str
    license: str
    # Image reference (ideally by digest) and/or binary hash, when known.
    image_reference: str | None = None
    binary_sha256: str | None = None


@dataclass(frozen=True)
class EngineCapabilities:
    accepted_families: frozenset[str]
    input_formats: frozenset[str] = frozenset()
    output_formats: frozenset[str] = frozenset()
    supports_cancellation: bool = True
    # Output roles this engine produces (subset of OUTPUT_ROLES).
    produces: frozenset[str] = frozenset({"native"})
    # Parameters the adapter accepts, with their allowed Python type. Anything
    # else is rejected: profiles and API never pass free-form options.
    parameters: Mapping[str, type] = field(default_factory=dict)


@dataclass(frozen=True)
class HealthReport:
    available: bool
    version: str | None
    detail: str = ""


@dataclass(frozen=True)
class ExecutionContext:
    """Everything one execution may touch. Inputs are read-only paths."""

    task_id: str
    attempt: int
    input_paths: tuple[Path, ...]
    work_dir: Path  # scratch, removed after the attempt
    output_dir: Path  # native outputs of this attempt only
    log_dir: Path  # captured stdout/stderr
    timeout_seconds: float
    parameters: Mapping[str, ParameterValue] = field(default_factory=dict)
    # Paths to secret files (0600, tmpfs) - never the secret values themselves.
    secret_files: Mapping[str, Path] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # SHA-256 recorded at ingestion for each input path (str(path) -> hex digest).
    input_sha256: Mapping[str, str] = field(default_factory=dict)
    # Generic evidence metadata per input path: name given at upload (never trusted
    # as a path) and evidence kind declared by the analyst, if any.
    input_display_names: Mapping[str, str] = field(default_factory=dict)
    input_declared_kinds: Mapping[str, str] = field(default_factory=dict)
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    # Called regularly while the engine runs (cancellation polling, heartbeats).
    on_tick: Callable[[], None] | None = None


@dataclass(frozen=True)
class OutputFile:
    relative_path: str
    size_bytes: int
    sha256: str
    role: str = "native"


@dataclass(frozen=True)
class OutputTree:
    """A directory of outputs too large to list in a result message (extractions).
    The orchestrator walks, hashes and stores it itself."""

    relative_dir: str
    role: str
    file_count: int
    total_bytes: int


@dataclass(frozen=True)
class EngineResult:
    engine_id: str
    engine_version: str | None
    status: EngineStatus
    exit_code: int | None
    started_at: datetime
    finished_at: datetime
    duration_seconds: float
    invocation: list[str]  # redacted
    parameters: Mapping[str, ParameterValue]
    outputs: tuple[OutputFile, ...]
    stdout_path: Path | None
    stderr_path: Path | None
    stdout_truncated: bool
    stderr_truncated: bool
    errors: tuple[AttemptError, ...] = ()
    trees: tuple[OutputTree, ...] = ()


class EngineInputError(FlowLineError):
    category = ErrorCategory.INVALID_INPUT


class EngineAdapter(ABC):
    """Base class of every engine adapter."""

    engine_id: str
    name: str
    provenance: EngineProvenance

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        engine_id = getattr(cls, "engine_id", None)
        if engine_id is not None and not is_safe_identifier(engine_id):
            raise TypeError(f"invalid engine_id {engine_id!r}")

    # ---- hooks implemented by each adapter -------------------------------------------

    @abstractmethod
    def detect_version(self) -> str | None:
        """Return the real version of the installed engine, or None if unavailable."""

    @abstractmethod
    def capabilities(self) -> EngineCapabilities:
        """Declare what the engine accepts and produces."""

    @abstractmethod
    def build_invocation(self, ctx: ExecutionContext) -> Invocation:
        """Build the structured process call. Never through a shell."""

    def validate_inputs(self, ctx: ExecutionContext) -> None:
        """Engine-specific input checks. Raise EngineInputError on problems."""
        return None

    def output_trees(self) -> Mapping[str, str]:
        """Top-level directories of output_dir reported as trees: {name: role}.
        Their files are not listed one by one in the result."""
        return {}

    def interpret(
        self, ctx: ExecutionContext, result: ProcessResult, outputs: tuple[OutputFile, ...]
    ) -> tuple[EngineStatus, list[AttemptError]]:
        """Map a finished process to a final status. Override for engine semantics."""
        if result.exit_code == 0:
            return EngineStatus.SUCCESS, []
        status = EngineStatus.PARTIAL if outputs else EngineStatus.FAILED
        return status, [
            AttemptError(
                category=ErrorCategory.EXECUTION_ERROR,
                message=f"engine exited with code {result.exit_code}",
            )
        ]

    # ---- provided by the contract ----------------------------------------------------

    def health(self) -> HealthReport:
        try:
            version = self.detect_version()
        except Exception as exc:  # health must never raise
            return HealthReport(False, None, f"version detection failed: {type(exc).__name__}")
        if version is None:
            return HealthReport(False, None, "engine not found")
        return HealthReport(True, version)

    def validate_parameters(self, parameters: Mapping[str, ParameterValue]) -> None:
        allowed = self.capabilities().parameters
        for key, value in parameters.items():
            if key not in allowed:
                raise EngineInputError(f"unknown parameter {key!r} for engine {self.engine_id}")
            expected = allowed[key]
            # bool is a subclass of int: reject it where an int is expected.
            if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
                raise EngineInputError(f"parameter {key!r} must be {expected.__name__}")

    def execute(self, ctx: ExecutionContext, runner: ProcessRunner) -> EngineResult:
        started_at = datetime.now(UTC)
        t0 = time.monotonic()
        version: str | None = None
        invocation_redacted: list[str] = []
        secrets: tuple[str, ...] = ()

        def failure(status: EngineStatus, error: AttemptError) -> EngineResult:
            return EngineResult(
                engine_id=self.engine_id,
                engine_version=version,
                status=status,
                exit_code=None,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                duration_seconds=time.monotonic() - t0,
                invocation=invocation_redacted,
                parameters=dict(ctx.parameters),
                outputs=(),
                stdout_path=None,
                stderr_path=None,
                stdout_truncated=False,
                stderr_truncated=False,
                errors=(error,),
            )

        version = self.detect_version()
        if version is None:
            return failure(
                EngineStatus.FAILED,
                AttemptError(
                    category=ErrorCategory.ENGINE_UNAVAILABLE, message="engine unavailable"
                ),
            )
        try:
            self._check_context(ctx)
            self.validate_parameters(ctx.parameters)
            self.validate_inputs(ctx)
            invocation = self.build_invocation(ctx)
        except FlowLineError as exc:
            return failure(
                EngineStatus.FAILED, AttemptError(category=exc.category, message=str(exc))
            )
        secrets = invocation.secret_values
        invocation_redacted = invocation.redacted_argv()
        if ctx.cancel_event.is_set():
            return failure(
                EngineStatus.CANCELLED,
                AttemptError(category=ErrorCategory.CANCELLED, message="cancelled before start"),
            )
        try:
            proc = runner.run(invocation, ctx.log_dir, ctx.cancel_event, ctx.on_tick)
        except FlowLineError as exc:
            return failure(
                EngineStatus.FAILED,
                AttemptError(category=exc.category, message=redact_text(str(exc), secrets)),
            )
        trees_spec = self.output_trees()
        outputs = inventory_outputs(ctx.output_dir, exclude=frozenset(trees_spec))
        trees = tuple(
            measure_tree(ctx.output_dir, name, role) for name, role in sorted(trees_spec.items())
        )
        errors: list[AttemptError] = []
        if proc.start_error is not None:
            status = EngineStatus.FAILED
            errors.append(
                AttemptError(category=ErrorCategory.ENGINE_UNAVAILABLE, message=proc.start_error)
            )
        elif proc.timed_out:
            status = EngineStatus.TIMEOUT
            errors.append(
                AttemptError(
                    category=ErrorCategory.TIMEOUT,
                    message=f"timeout after {ctx.timeout_seconds:g}s",
                )
            )
        elif proc.cancelled:
            status = EngineStatus.CANCELLED
            errors.append(AttemptError(category=ErrorCategory.CANCELLED, message="cancelled"))
        else:
            status, errors = self.interpret(ctx, proc, outputs)
        if (proc.stdout_truncated or proc.stderr_truncated) and status == EngineStatus.SUCCESS:
            # Output was captured partially: report it, never hide it.
            errors.append(
                AttemptError(
                    category=ErrorCategory.PARTIAL_RESULT,
                    message="captured stdout/stderr truncated at configured limit",
                )
            )
        return EngineResult(
            engine_id=self.engine_id,
            engine_version=version,
            status=status,
            exit_code=proc.exit_code,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            duration_seconds=time.monotonic() - t0,
            invocation=proc.argv_redacted,
            parameters=dict(ctx.parameters),
            outputs=outputs,
            stdout_path=proc.stdout_path,
            stderr_path=proc.stderr_path,
            stdout_truncated=proc.stdout_truncated,
            stderr_truncated=proc.stderr_truncated,
            errors=tuple(
                AttemptError(category=e.category, message=redact_text(e.message, secrets))
                for e in errors
            ),
            trees=tuple(t for t in trees if t.file_count or t.total_bytes),
        )

    @staticmethod
    def _check_context(ctx: ExecutionContext) -> None:
        for directory in (ctx.work_dir, ctx.output_dir, ctx.log_dir):
            if not directory.is_dir():
                raise EngineInputError(f"missing execution directory: {directory}")
        if not ctx.input_paths:
            raise EngineInputError("no input")
        for path in ctx.input_paths:
            st = path.lstat() if path.exists() or path.is_symlink() else None
            if st is None:
                raise EngineInputError(f"input not found: {path}")
            if stat.S_ISLNK(st.st_mode):
                raise EngineInputError(f"input must not be a symlink: {path}")
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                raise EngineInputError(f"input must be a regular file or directory: {path}")


def inventory_outputs(
    output_dir: Path, exclude: frozenset[str] = frozenset()
) -> tuple[OutputFile, ...]:
    """List regular files produced under output_dir, with SHA-256. Symlinks are skipped,
    and so are the top-level directories named in ``exclude`` (output trees)."""
    files: list[OutputFile] = []
    if not output_dir.is_dir():
        return ()
    for root, dirs, names in os.walk(output_dir, followlinks=False):
        if Path(root) == output_dir:
            dirs[:] = [d for d in dirs if d not in exclude]
            names = [n for n in names if n not in exclude]
        dirs.sort()
        for name in sorted(names):
            path = Path(root) / name
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                continue
            files.append(
                OutputFile(
                    relative_path=path.relative_to(output_dir).as_posix(),
                    size_bytes=st.st_size,
                    sha256=sha256_file(path),
                )
            )
    return tuple(files)


def measure_tree(output_dir: Path, name: str, role: str) -> OutputTree:
    """Count regular files and bytes of an output tree (not hashed: the orchestrator
    hashes while importing). Symlinks and special files are not counted."""
    count = total = 0
    root = output_dir / name
    if root.is_dir() and not root.is_symlink():
        for current, _dirs, names in os.walk(root, followlinks=False):
            for entry in names:
                st = (Path(current) / entry).lstat()
                if stat.S_ISREG(st.st_mode):
                    count += 1
                    total += st.st_size
    return OutputTree(relative_dir=name, role=role, file_count=count, total_bytes=total)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()
