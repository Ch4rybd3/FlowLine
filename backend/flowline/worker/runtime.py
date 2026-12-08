"""Worker runtime: consumes dispatches, runs adapters, reports results.

The worker never accesses the database. It only sees:
- its dispatch stream and its own result stream (Valkey ACL);
- evidence, read-only (``<store>/evidence``);
- for analysis workers (worker_plaso): the extracted files, read-only
  (``<store>/extracted``), when a task receives an extracted tree (ADR-0019);
- its staging area, where each attempt gets ``work/``, ``out/`` and ``logs/``;
- for worker_ingest only: single-use archive secrets, taken (GETDEL) from the queue
  and written to a 0600 file on a private tmpfs for the duration of the attempt.

Outputs stay in staging: the orchestrator (trusted) inventories, hashes and
stores them. Single-threaded on purpose (``preexec_fn`` safety, see
ProcessRunner): cancellation notifications and heartbeats are handled from the
runner's ``on_tick`` callback.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import stat
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from flowline.core.errors import (
    ConfigurationError,
    ErrorCategory,
    FlowLineError,
    InvalidInputError,
    MissingSecretError,
)
from flowline.core.messages import (
    EngineHealthV1,
    OutputDescriptor,
    OutputTreeDescriptor,
    RunningAttemptV1,
    TaskDispatchV1,
    TaskResultV1,
    TaskStartedV1,
    WorkerHeartbeatV1,
    decode_message,
    encode_message,
)
from flowline.core.models import AttemptError, validate_storage_key
from flowline.engines.contract import (
    ARCHIVE_PASSWORD_SECRET,
    EngineAdapter,
    EngineStatus,
    ExecutionContext,
)
from flowline.security.process import ProcessRunner, ResourceLimits
from flowline.transport.base import (
    CANCEL_CHANNEL,
    Delivery,
    Transport,
    TransportError,
    dispatch_stream,
    result_stream,
)

log = logging.getLogger("flowline.worker")


def _now() -> datetime:
    return datetime.now(UTC)


class WorkerRuntime:
    def __init__(
        self,
        *,
        worker: str,
        consumer: str,
        transport: Transport,
        adapters: dict[str, EngineAdapter],
        store_root: Path,
        staging_root: Path,
        runner: ProcessRunner,
        limits: ResourceLimits,
        heartbeat_seconds: float = 10.0,
        secret_dir: Path | None = None,
    ) -> None:
        self.worker = worker
        self.consumer = consumer
        self.transport = transport
        self.adapters = adapters
        self.store_root = store_root
        self.staging_root = staging_root
        self.runner = runner
        self.limits = limits
        self.heartbeat_seconds = heartbeat_seconds
        self.secret_dir = secret_dir  # private tmpfs; None: this worker takes no secret
        self.dispatch_stream = dispatch_stream(worker)
        self.result_stream = result_stream(worker)
        self._last_heartbeat = 0.0
        self._recently_cancelled: deque[tuple[str, int]] = deque(maxlen=1000)
        self._running: tuple[UUID, int, threading.Event] | None = None
        self._subscription = transport.subscribe(CANCEL_CHANNEL)
        self.stop_requested = False

    # ---- lifecycle -------------------------------------------------------------------

    def recover(self) -> int:
        """Report attempts that were in progress when this worker died. Not re-run:
        the orchestrator decides about a new attempt."""
        count = 0
        for delivery in self.transport.claim_pending(self.dispatch_stream, self.consumer):
            try:
                message = decode_message(delivery.payload, TaskDispatchV1)
            except InvalidInputError:
                self.transport.ack(self.dispatch_stream, delivery.entry_id)
                continue
            self._send_failure(
                message,
                ErrorCategory.INTERRUPTED,
                "worker restarted while the attempt was in progress",
            )
            self.transport.ack(self.dispatch_stream, delivery.entry_id)
            count += 1
        return count

    def run_forever(self, block_ms: int = 1000, retry_seconds: float = 2.0) -> None:
        """Main loop. Queue errors (not started yet, restarted) are retried, not fatal."""
        recovered = False
        while not self.stop_requested:
            try:
                if not recovered:
                    self.recover()
                    recovered = True
                self.tick(block_ms)
            except TransportError as exc:
                log.warning("queue unavailable, retrying: %s", exc)
                recovered = False
                time.sleep(retry_seconds)

    def tick(self, block_ms: int = 0) -> int:
        self._poll_notifications()
        self._heartbeat_if_due()
        deliveries = self.transport.read([self.dispatch_stream], self.consumer, 1, block_ms)
        for delivery in deliveries:
            self.handle(delivery)
        return len(deliveries)

    # ---- notifications and heartbeat -------------------------------------------------

    def _poll_notifications(self) -> None:
        while (raw := self._subscription.poll()) is not None:
            try:
                data = json.loads(raw)
                key = (str(UUID(str(data["task_id"]))), int(data["attempt"]))
            except (ValueError, KeyError, TypeError):
                continue
            self._recently_cancelled.append(key)
            if self._running is not None:
                task_id, attempt, event = self._running
                if (str(task_id), attempt) == key:
                    event.set()

    def _on_tick(self) -> None:
        self._poll_notifications()
        self._heartbeat_if_due()
        if self.stop_requested and self._running is not None:
            self._running[2].set()

    def _heartbeat_if_due(self) -> None:
        if time.monotonic() - self._last_heartbeat < self.heartbeat_seconds:
            return
        self._last_heartbeat = time.monotonic()
        engines = []
        for adapter in self.adapters.values():
            health = adapter.health()
            engines.append(
                EngineHealthV1(
                    engine_id=adapter.engine_id,
                    available=health.available,
                    version=health.version,
                    detail=health.detail[:1024],
                )
            )
        running = (
            [RunningAttemptV1(task_id=self._running[0], attempt=self._running[1])]
            if self._running
            else []
        )
        heartbeat = WorkerHeartbeatV1(worker_id=self.consumer, engines=engines, running=running)
        try:
            self.transport.send(self.result_stream, encode_message(heartbeat))
        except FlowLineError as exc:
            log.warning("heartbeat failed: %s", exc)

    # ---- task handling ---------------------------------------------------------------

    def handle(self, delivery: Delivery) -> None:
        try:
            message = decode_message(delivery.payload, TaskDispatchV1)
        except InvalidInputError as exc:
            log.error("rejected invalid dispatch %s: %s", delivery.entry_id, exc)
            self.transport.ack(self.dispatch_stream, delivery.entry_id)
            return
        try:
            self._execute(message)
        except Exception as exc:  # never leave an attempt without a result
            log.exception("unexpected error while executing task %s", message.task_id)
            self._send_failure(
                message, ErrorCategory.INTERNAL_ERROR, f"worker error: {type(exc).__name__}"
            )
        finally:
            self.transport.ack(self.dispatch_stream, delivery.entry_id)

    def _execute(self, message: TaskDispatchV1) -> None:
        context = {"task_id": str(message.task_id), "attempt": message.attempt}
        if (str(message.task_id), message.attempt) in self._recently_cancelled:
            self._send_failure(message, ErrorCategory.CANCELLED, "cancelled before start")
            return
        adapter = self.adapters.get(message.engine_id)
        if adapter is None:
            self._send_failure(
                message,
                ErrorCategory.ENGINE_UNAVAILABLE,
                f"engine {message.engine_id!r} is not hosted by worker {self.worker}",
            )
            return
        attempt_dir = self.staging_root / str(message.task_id) / f"attempt-{message.attempt}"
        try:
            attempt_dir.mkdir(parents=True, mode=0o750)
        except FileExistsError:
            self._send_failure(
                message, ErrorCategory.INTERNAL_ERROR, "attempt directory already exists"
            )
            return
        dirs = {}
        for name in ("work", "out", "logs"):
            dirs[name] = attempt_dir / name
            dirs[name].mkdir(mode=0o750)
        try:
            inputs = [self._resolve_input(i.storage_key, i.kind) for i in message.inputs]
        except InvalidInputError as exc:
            self._send_failure(message, ErrorCategory.INVALID_INPUT, str(exc))
            return
        secret_files: dict[str, Path] = {}
        if message.secret_ref is not None:
            try:
                secret_files[ARCHIVE_PASSWORD_SECRET] = self._take_secret(message)
            except FlowLineError as exc:
                self._send_failure(message, exc.category, str(exc))
                return
        try:
            self._run_attempt(message, adapter, inputs, dirs, secret_files, context)
        finally:
            for path in secret_files.values():
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()

    def _take_secret(self, message: TaskDispatchV1) -> Path:
        """Consume the single-use secret and write it to a 0600 file on the private tmpfs."""
        if self.secret_dir is None:
            raise ConfigurationError("this worker does not accept secrets")
        assert message.secret_ref is not None  # noqa: S101 - checked by the caller
        value = self.transport.take_secret(message.secret_ref)
        if value is None:
            raise MissingSecretError("archive password expired or already used: provide it again")
        path = self.secret_dir / f"{message.task_id}-{message.attempt}"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            view = memoryview(value)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        return path

    def _run_attempt(
        self,
        message: TaskDispatchV1,
        adapter: EngineAdapter,
        inputs: list[Path],
        dirs: dict[str, Path],
        secret_files: dict[str, Path],
        context: dict[str, object],
    ) -> None:
        event = threading.Event()
        ctx = ExecutionContext(
            task_id=str(message.task_id),
            attempt=message.attempt,
            input_paths=tuple(inputs),
            work_dir=dirs["work"],
            output_dir=dirs["out"],
            log_dir=dirs["logs"],
            timeout_seconds=message.timeout_seconds,
            parameters=dict(message.parameters),
            cancel_event=event,
            input_sha256={str(p): i.sha256 for p, i in zip(inputs, message.inputs, strict=True)},
            input_display_names={
                str(p): i.display_name
                for p, i in zip(inputs, message.inputs, strict=True)
                if i.display_name is not None
            },
            input_declared_kinds={
                str(p): i.declared_kind
                for p, i in zip(inputs, message.inputs, strict=True)
                if i.declared_kind is not None
            },
            secret_files=secret_files,
            limits=self.limits,
            on_tick=self._on_tick,
        )
        self._send(
            TaskStartedV1(
                task_id=message.task_id,
                attempt=message.attempt,
                engine_id=message.engine_id,
                engine_version=adapter.detect_version(),
                worker_id=self.consumer,
            )
        )
        log.info("attempt started", extra=context)
        self._running = (message.task_id, message.attempt, event)
        try:
            result = adapter.execute(ctx, self.runner)
        finally:
            self._running = None
            shutil.rmtree(dirs["work"], ignore_errors=True)
        status = result.status
        errors = list(result.errors)
        if status == EngineStatus.CANCELLED and self.stop_requested:
            status = EngineStatus.FAILED
            errors = [
                AttemptError(
                    category=ErrorCategory.INTERRUPTED, message="worker stopped during execution"
                )
            ]
        self._send(
            TaskResultV1(
                task_id=message.task_id,
                attempt=message.attempt,
                engine_id=message.engine_id,
                engine_version=result.engine_version,
                status=status.value,
                exit_code=result.exit_code,
                started_at=result.started_at,
                finished_at=result.finished_at,
                invocation=result.invocation,
                outputs=[
                    OutputDescriptor(
                        relative_path=o.relative_path,
                        size_bytes=o.size_bytes,
                        sha256=o.sha256,
                        role=o.role,
                    )
                    for o in result.outputs
                ],
                output_trees=[
                    OutputTreeDescriptor(
                        relative_dir=t.relative_dir,
                        role=t.role,
                        file_count=t.file_count,
                        total_bytes=t.total_bytes,
                    )
                    for t in result.trees
                ],
                errors=errors,
                stdout_truncated=result.stdout_truncated,
                stderr_truncated=result.stderr_truncated,
                worker_id=self.consumer,
            )
        )
        log.info("attempt finished", extra={**context, "status": status.value})

    def _resolve_input(self, key: str, kind: str = "file") -> Path:
        """Map an input storage key to its read-only path: an evidence object, or a
        directory of extracted files (``kind == "tree"``). Nothing else is readable."""
        try:
            validate_storage_key(key)
        except ValueError as exc:
            raise InvalidInputError(f"invalid input key: {exc}") from exc
        expected = "extracted/" if kind == "tree" else "evidence/"
        if not key.startswith(expected):
            raise InvalidInputError(
                "inputs must be evidence objects or extracted trees of the matching kind"
            )
        path = self.store_root.joinpath(*key.split("/"))
        current = self.store_root
        for part in key.split("/"):
            current = current / part
            if current.is_symlink():
                raise InvalidInputError("symlink in input path")
        try:
            st = path.lstat()
        except FileNotFoundError as exc:
            raise InvalidInputError("input object not found") from exc
        if kind == "tree":
            if not stat.S_ISDIR(st.st_mode):
                raise InvalidInputError("extracted tree is not a directory")
        elif not stat.S_ISREG(st.st_mode):
            raise InvalidInputError("input object is not a regular file")
        return path

    def _send_failure(self, message: TaskDispatchV1, category: ErrorCategory, text: str) -> None:
        moment = _now()
        self._send(
            TaskResultV1(
                task_id=message.task_id,
                attempt=message.attempt,
                engine_id=message.engine_id,
                engine_version=None,
                status="cancelled" if category == ErrorCategory.CANCELLED else "failed",
                exit_code=None,
                started_at=moment,
                finished_at=moment,
                invocation=[],
                errors=[AttemptError(category=category, message=text)],
                worker_id=self.consumer,
            )
        )

    def _send(self, message: TaskStartedV1 | TaskResultV1) -> None:
        self.transport.send(self.result_stream, encode_message(message))
