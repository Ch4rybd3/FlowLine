"""Safe execution of external engine processes.

Guarantees enforced in code (AGENTS.md §4):
- no shell: argv is a list, ``shell=False``, absolute executable path required;
- secrets never in argv: an invocation whose argv contains a declared secret is rejected;
- no environment inheritance: the child only receives the variables given explicitly;
- wall-clock timeout and cooperative cancellation, killing the whole process group
  (SIGTERM, then SIGKILL after a grace period);
- resource limits through setrlimit (address space, processes, file size, no core dumps);
- stdout/stderr captured to files, capped in size, with secrets redacted.

The child is started in its own session so that it cannot outlive a timeout by
spawning grandchildren in the same group.
"""

from __future__ import annotations

import contextlib
import os
import resource
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from flowline.core.errors import InvalidInputError

REDACTED = "***REDACTED***"
_READ_CHUNK = 64 * 1024
_POLL_INTERVAL = 0.1
# Safe minimal PATH for engines that spawn helpers by name.
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"


@dataclass(frozen=True)
class ResourceLimits:
    """Per-process limits. ``None`` leaves the inherited (container) limit."""

    max_memory_bytes: int | None = None
    max_processes: int | None = None
    max_file_bytes: int | None = None
    max_open_files: int | None = 4096
    allow_core_dumps: bool = False


@dataclass(frozen=True)
class Invocation:
    """A fully structured process call, built by an engine adapter."""

    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: float
    env: Mapping[str, str] = field(default_factory=dict)
    limits: ResourceLimits = field(default_factory=ResourceLimits)
    # Secret values that must never appear in argv, logs or captured output.
    secret_values: tuple[str, ...] = ()

    def redacted_argv(self) -> list[str]:
        return [redact_text(arg, self.secret_values) for arg in self.argv]


@dataclass(frozen=True)
class ProcessResult:
    argv_redacted: list[str]
    exit_code: int | None
    duration_seconds: float
    timed_out: bool
    cancelled: bool
    stdout_path: Path
    stderr_path: Path
    stdout_truncated: bool
    stderr_truncated: bool
    start_error: str | None = None


def redact_text(text: str, secrets: Sequence[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def redact_bytes(data: bytes, secrets: Sequence[str]) -> bytes:
    for secret in secrets:
        if secret:
            data = data.replace(secret.encode("utf-8"), REDACTED.encode("utf-8"))
    return data


def validate_invocation(invocation: Invocation) -> None:
    """Reject invocations that break the execution rules. Raises InvalidInputError."""
    if not invocation.argv:
        raise InvalidInputError("empty argv")
    executable = Path(invocation.argv[0])
    if not executable.is_absolute():
        raise InvalidInputError("executable path must be absolute")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise InvalidInputError(f"executable not found or not executable: {executable}")
    for arg in invocation.argv:
        if "\x00" in arg:
            raise InvalidInputError("argv must not contain NUL bytes")
        for secret in invocation.secret_values:
            if secret and secret in arg:
                raise InvalidInputError("a secret value appears in argv; use a protected channel")
    for key, value in invocation.env.items():
        if not key or "=" in key or "\x00" in key or "\x00" in value:
            raise InvalidInputError(f"invalid environment variable name or value: {key!r}")
        for secret in invocation.secret_values:
            if secret and secret in value:
                raise InvalidInputError("a secret value appears in the environment")
    if invocation.timeout_seconds <= 0:
        raise InvalidInputError("timeout must be positive")
    if not invocation.cwd.is_dir():
        raise InvalidInputError(f"working directory does not exist: {invocation.cwd}")


def _make_preexec(limits: ResourceLimits) -> Callable[[], None]:
    def apply() -> None:  # runs in the child between fork and exec
        if limits.max_memory_bytes is not None:
            resource.setrlimit(resource.RLIMIT_AS, (limits.max_memory_bytes,) * 2)
        if limits.max_processes is not None:
            resource.setrlimit(resource.RLIMIT_NPROC, (limits.max_processes,) * 2)
        if limits.max_file_bytes is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_file_bytes,) * 2)
        if limits.max_open_files is not None:
            resource.setrlimit(resource.RLIMIT_NOFILE, (limits.max_open_files,) * 2)
        if not limits.allow_core_dumps:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return apply


class _CappedSink:
    def __init__(self, path: Path, cap: int) -> None:
        self.path = path
        self.cap = cap
        self.written = 0
        self.truncated = False
        # 0o600: captured output may contain evidence-derived data.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._file = os.fdopen(fd, "wb")

    def write(self, chunk: bytes) -> None:
        remaining = self.cap - self.written
        if remaining <= 0:
            self.truncated = True
            return
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
            self.truncated = True
        self._file.write(chunk)
        self.written += len(chunk)

    def close(self) -> None:
        self._file.close()


class ProcessRunner:
    """Runs one Invocation with capture, limits, timeout and cancellation."""

    def __init__(self, *, kill_grace_seconds: float = 10.0, max_stream_bytes: int = 16 * 2**20):
        self.kill_grace_seconds = kill_grace_seconds
        self.max_stream_bytes = max_stream_bytes

    def run(
        self,
        invocation: Invocation,
        log_dir: Path,
        cancel_event: threading.Event | None = None,
        on_tick: Callable[[], None] | None = None,
    ) -> ProcessResult:
        """Run the invocation. ``on_tick`` is called on every loop iteration (about
        every 100 ms) from this thread, e.g. to poll cancellation notifications."""
        validate_invocation(invocation)
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("stdout.log", "stderr.log"):
            if (log_dir / name).exists() or (log_dir / name).is_symlink():
                # One log directory per attempt: never overwrite previous logs.
                raise InvalidInputError(f"log directory already used: {log_dir}")
        sinks = {
            "stdout": _CappedSink(log_dir / "stdout.log", self.max_stream_bytes),
            "stderr": _CappedSink(log_dir / "stderr.log", self.max_stream_bytes),
        }
        env = {"PATH": DEFAULT_PATH, "LC_ALL": "C.UTF-8", **invocation.env}
        start = time.monotonic()
        timed_out = cancelled = False
        exit_code: int | None = None
        start_error: str | None = None
        try:
            try:
                proc = subprocess.Popen(  # noqa: S603 - argv validated, shell disabled
                    list(invocation.argv),
                    cwd=invocation.cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                    close_fds=True,
                    start_new_session=True,
                    preexec_fn=_make_preexec(invocation.limits),  # single-threaded worker loop
                )
            except OSError as exc:
                start_error = f"failed to start process: {exc.strerror or exc}"
            else:
                timed_out, cancelled = self._pump(
                    proc, sinks, invocation, start, cancel_event, on_tick
                )
                exit_code = proc.returncode
        finally:
            for sink in sinks.values():
                sink.close()
        for sink in sinks.values():
            self._redact_file(sink.path, invocation.secret_values)
        return ProcessResult(
            argv_redacted=invocation.redacted_argv(),
            exit_code=exit_code,
            duration_seconds=time.monotonic() - start,
            timed_out=timed_out,
            cancelled=cancelled,
            stdout_path=sinks["stdout"].path,
            stderr_path=sinks["stderr"].path,
            stdout_truncated=sinks["stdout"].truncated,
            stderr_truncated=sinks["stderr"].truncated,
            start_error=start_error,
        )

    def _pump(
        self,
        proc: subprocess.Popen[bytes],
        sinks: dict[str, _CappedSink],
        invocation: Invocation,
        start: float,
        cancel_event: threading.Event | None,
        on_tick: Callable[[], None] | None,
    ) -> tuple[bool, bool]:
        assert proc.stdout is not None and proc.stderr is not None  # noqa: S101
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ, sinks["stdout"])
        selector.register(proc.stderr, selectors.EVENT_READ, sinks["stderr"])
        deadline = start + invocation.timeout_seconds
        timed_out = cancelled = False
        terminated_at: float | None = None
        open_streams = 2
        while open_streams or proc.poll() is None:
            if on_tick is not None:
                on_tick()
            if terminated_at is None:
                if time.monotonic() >= deadline:
                    timed_out = True
                elif cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                if timed_out or cancelled:
                    self._terminate_group(proc)
                    terminated_at = time.monotonic()
            elif time.monotonic() - terminated_at > self.kill_grace_seconds + 5:
                # A descendant escaped the process group and still holds the pipes:
                # stop reading rather than hang. The leader itself has been killed.
                proc.wait()
                break
            if open_streams:
                for key, _ in selector.select(timeout=_POLL_INTERVAL):
                    chunk = os.read(key.fd, _READ_CHUNK)
                    if chunk:
                        key.data.write(chunk)
                    else:
                        selector.unregister(key.fileobj)
                        open_streams -= 1
            else:
                time.sleep(_POLL_INTERVAL)
        selector.close()
        proc.stdout.close()
        proc.stderr.close()
        return timed_out, cancelled

    def _terminate_group(self, proc: subprocess.Popen[bytes]) -> None:
        """SIGTERM the process group, then SIGKILL after the grace period."""
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=self.kill_grace_seconds)
        # Kill the whole group regardless: grandchildren may ignore SIGTERM or
        # keep the output pipes open after the leader exited.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)

    @staticmethod
    def _redact_file(path: Path, secrets: Sequence[str]) -> None:
        if not any(secrets):
            return
        data = path.read_bytes()
        cleaned = redact_bytes(data, secrets)
        if cleaned != data:
            path.write_bytes(cleaned)
