"""Orchestrator: planning, dispatch, results, cancellation and recovery.

PostgreSQL is the source of truth; the transport only carries messages
(ADR-0003). A single orchestrator instance is assumed (documented limitation).

Trust model: messages from workers are claims. The orchestrator checks that a
message comes from the worker the task was dispatched to (one result stream per
worker), that it concerns the current attempt, and it inventories and hashes
the produced files itself before storing them.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from flowline.core.config import FlowLineConfig
from flowline.core.errors import ErrorCategory, FlowLineError, InvalidInputError, StorageError
from flowline.core.messages import (
    InputDescriptor,
    TaskDispatchV1,
    TaskResultV1,
    TaskStartedV1,
    WorkerHeartbeatV1,
    decode_worker_message,
    encode_message,
    validate_relative_path,
)
from flowline.core.models import Artifact, ArtifactKind, PlanEntryStatus
from flowline.core.states import RunStatus, can_transition, ensure_transition
from flowline.database.repository import Repository, aware, error_dict, now
from flowline.database.session import transaction
from flowline.database.tables import (
    EvidenceRow,
    JobRow,
    TaskAttemptRow,
    TaskRow,
    WorkerStatusRow,
)
from flowline.orchestration.planner import build_plan
from flowline.storage.base import Layout
from flowline.storage.local import LocalStorage
from flowline.transport.base import (
    CANCEL_CHANNEL,
    Delivery,
    Transport,
    TransportError,
    dispatch_stream,
    result_stream,
)

log = logging.getLogger("flowline.orchestrator")

CONSUMER = "orchestrator"
ACTIVE_TASK_STATES = (
    RunStatus.QUEUED.value,
    RunStatus.RUNNING.value,
    RunStatus.CANCEL_REQUESTED.value,
)
OPEN_ATTEMPT_STATES = ACTIVE_TASK_STATES
ENGINE_STATUS_MAP = {
    "success": RunStatus.SUCCEEDED,
    "partial": RunStatus.PARTIAL,
    "failed": RunStatus.FAILED,
    "cancelled": RunStatus.CANCELLED,
    "timeout": RunStatus.TIMED_OUT,
}
# Errors that are deterministic: an automatic retry would fail the same way.
NON_RETRYABLE = {
    ErrorCategory.INVALID_INPUT.value,
    ErrorCategory.INTEGRITY_ERROR.value,
    ErrorCategory.UNSUPPORTED_FORMAT.value,
    ErrorCategory.WRONG_SECRET.value,
    ErrorCategory.SECURITY_LIMIT.value,
    ErrorCategory.CANCELLED.value,
}
UNSENT_ATTEMPT_GRACE = timedelta(seconds=60)


class Orchestrator:
    def __init__(
        self,
        *,
        sessions: sessionmaker[Session],
        transport: Transport,
        config: FlowLineConfig,
        storage: LocalStorage,
        staging_root: Path,
    ) -> None:
        self.sessions = sessions
        self.transport = transport
        self.config = config
        self.storage = storage
        self.staging_root = staging_root
        self.workers = sorted({e.worker for e in config.engines.engines})
        self.stop_requested = False

    # ---- lifecycle -------------------------------------------------------------------

    def startup(self) -> None:
        for worker in self.workers:
            self.transport.ensure_group(dispatch_stream(worker))
            self.transport.ensure_group(result_stream(worker))

    def run_forever(self) -> None:
        """Main loop. Queue errors are retried: consumer groups are re-created after a
        queue restart (the queue is not persistent, ADR-0003)."""
        interval = self.config.pipeline.poll_interval_seconds
        ready = False
        while not self.stop_requested:
            started = time.monotonic()
            try:
                if not ready:
                    self.startup()
                    ready = True
                self.tick(block_ms=int(interval * 1000))
            except TransportError as exc:
                log.warning("queue unavailable, retrying: %s", exc)
                ready = False
            elapsed = time.monotonic() - started
            if elapsed < interval:
                time.sleep(interval - elapsed)

    def tick(self, block_ms: int = 0) -> None:
        self.plan_pending_jobs()
        self.process_worker_messages(block_ms)
        self.handle_cancellations()
        self.detect_lost_attempts()
        self.propagate_dependency_failures()
        self.dispatch_ready_tasks()

    # ---- planning --------------------------------------------------------------------

    def plan_pending_jobs(self) -> None:
        with transaction(self.sessions) as s:
            jobs = s.scalars(
                select(JobRow)
                .where(JobRow.planned.is_(False), JobRow.status == RunStatus.PENDING.value)
                .options(selectinload(JobRow.evidence_links))
                .with_for_update(skip_locked=True)
            ).all()
            for job in jobs:
                evidence_ids = [link.evidence_id for link in job.evidence_links]
                plan = build_plan(self.config, job.profile, evidence_ids)
                job.plan = [e.model_dump(mode="json") for e in plan.entries]
                job.planned = True
                if plan.error:
                    job.status = RunStatus.FAILED.value
                    job.status_reason = plan.error
                    job.finished_at = now()
                    log.warning(
                        "job not planned", extra={"job_id": str(job.id), "reason": plan.error}
                    )
                    continue
                for planned in plan.tasks:
                    s.add(
                        TaskRow(
                            id=planned.id,
                            job_id=job.id,
                            engine_id=planned.engine_id,
                            worker=planned.worker,
                            depends_on=[str(d) for d in planned.depends_on],
                            priority=job.priority,
                            input_evidence_ids=[str(planned.evidence_id)],
                            input_artifact_ids=[],
                            parameters={},
                            max_attempts=planned.max_attempts,
                            timeout_seconds=planned.timeout_seconds,
                            status=RunStatus.PENDING.value,
                            status_reason="",
                            created_at=now(),
                        )
                    )
                log.info(
                    "job planned",
                    extra={
                        "job_id": str(job.id),
                        "tasks": len(plan.tasks),
                        "unavailable": [
                            e.engine_id
                            for e in plan.entries
                            if e.status == PlanEntryStatus.UNAVAILABLE
                        ],
                    },
                )

    # ---- dispatch --------------------------------------------------------------------

    def dispatch_ready_tasks(self) -> int:
        cfg = self.config
        dispatched = 0
        with transaction(self.sessions) as s:
            active = s.scalars(select(TaskRow).where(TaskRow.status.in_(ACTIVE_TASK_STATES))).all()
            running_total = len(active)
            per_engine = Counter(t.engine_id for t in active)
            pending = s.execute(
                select(TaskRow, JobRow)
                .join(JobRow, TaskRow.job_id == JobRow.id)
                .where(TaskRow.status == RunStatus.PENDING.value)
                .order_by(JobRow.priority.desc(), TaskRow.priority.desc(), TaskRow.created_at)
                .with_for_update(of=TaskRow, skip_locked=True)
            ).all()
            if not pending:
                return 0
            dep_ids = {UUID(d) for task, _ in pending for d in task.depends_on}
            dep_status = (
                {t.id: t.status for t in s.scalars(select(TaskRow).where(TaskRow.id.in_(dep_ids)))}
                if dep_ids
                else {}
            )
            current = now()
            to_send: list[tuple[UUID, int]] = []
            for task, job in pending:
                if running_total >= cfg.pipeline.concurrency.global_max_running_tasks:
                    break
                if job.status in (RunStatus.CANCEL_REQUESTED.value, RunStatus.CANCELLED.value):
                    continue
                not_before = aware(task.not_before)
                if not_before is not None and not_before > current:
                    continue
                if any(
                    dep_status.get(UUID(d)) != RunStatus.SUCCEEDED.value for d in task.depends_on
                ):
                    continue
                engine = cfg.engines.get(task.engine_id)
                limit = (
                    engine.max_concurrency
                    if engine and engine.max_concurrency
                    else cfg.pipeline.concurrency.default_engine_max_running_tasks
                )
                if per_engine[task.engine_id] >= limit:
                    continue
                number = len(task.attempts) + 1
                s.add(
                    TaskAttemptRow(
                        id=uuid4(),
                        task_id=task.id,
                        number=number,
                        status=RunStatus.QUEUED.value,
                        queued_at=current,
                        invocation=[],
                        errors=[],
                    )
                )
                task.status = ensure_transition(RunStatus.PENDING, RunStatus.QUEUED).value
                task.status_reason = ""
                running_total += 1
                per_engine[task.engine_id] += 1
                to_send.append((task.id, number))
                Repository(s).refresh_job_status(job)
        # Attempts are committed before sending: a crash in between leaves an
        # attempt without message id, detected and marked interrupted later.
        for task_id, number in to_send:
            try:
                self._send_dispatch(task_id, number)
                dispatched += 1
            except FlowLineError as exc:
                log.error("dispatch failed", extra={"task_id": str(task_id), "error": str(exc)})
        return dispatched

    def _send_dispatch(self, task_id: UUID, number: int) -> None:
        with transaction(self.sessions) as s:
            task = s.get(TaskRow, task_id)
            assert task is not None  # noqa: S101 - committed just before
            job = s.get(JobRow, task.job_id)
            assert job is not None  # noqa: S101
            attempt = next(a for a in task.attempts if a.number == number)
            evidence = [s.get(EvidenceRow, UUID(e)) for e in task.input_evidence_ids]
            inputs = [
                InputDescriptor(storage_key=e.storage_key, sha256=e.sha256, size_bytes=e.size_bytes)
                for e in evidence
                if e is not None
            ]
            message = TaskDispatchV1(
                case_id=job.case_id,
                job_id=job.id,
                task_id=task.id,
                attempt=number,
                engine_id=task.engine_id,
                inputs=inputs,
                parameters=dict(task.parameters or {}),
                timeout_seconds=task.timeout_seconds,
            )
            attempt.transport_message_id = self.transport.send(
                dispatch_stream(task.worker), encode_message(message)
            )
            log.info(
                "attempt dispatched",
                extra={
                    "job_id": str(job.id),
                    "task_id": str(task.id),
                    "attempt": number,
                    "engine": task.engine_id,
                },
            )

    def propagate_dependency_failures(self) -> None:
        with transaction(self.sessions) as s:
            pending = s.scalars(
                select(TaskRow).where(
                    TaskRow.status == RunStatus.PENDING.value, TaskRow.depends_on != []
                )
            ).all()
            for task in pending:
                deps = [s.get(TaskRow, UUID(d)) for d in task.depends_on]
                failed = [
                    d
                    for d in deps
                    if d is not None
                    and d.status
                    in {
                        st.value
                        for st in (
                            RunStatus.FAILED,
                            RunStatus.TIMED_OUT,
                            RunStatus.CANCELLED,
                            RunStatus.PARTIAL,
                        )
                    }
                ]
                if not failed:
                    continue
                task.status = ensure_transition(RunStatus.PENDING, RunStatus.FAILED).value
                task.status_reason = f"{ErrorCategory.DEPENDENCY_FAILED.value}: " + ", ".join(
                    f"{d.engine_id} {d.status}" for d in failed
                )
                Repository(s).refresh_job_status(task.job)

    # ---- worker messages -------------------------------------------------------------

    def process_worker_messages(self, block_ms: int = 0) -> int:
        streams = [result_stream(w) for w in self.workers]
        deliveries = self.transport.read(streams, CONSUMER, 100, block_ms)
        for delivery in deliveries:
            self._process_delivery(delivery)
        return len(deliveries)

    def _process_delivery(self, delivery: Delivery) -> None:
        worker = delivery.stream.removeprefix("flowline:r:")
        try:
            message = decode_worker_message(delivery.payload)
        except InvalidInputError as exc:
            log.error("invalid worker message", extra={"worker": worker, "error": str(exc)})
            self.transport.ack(delivery.stream, delivery.entry_id)
            return
        try:
            with transaction(self.sessions) as s:
                if isinstance(message, WorkerHeartbeatV1):
                    self._on_heartbeat(s, worker, message)
                elif isinstance(message, TaskStartedV1):
                    self._on_started(s, worker, message)
                else:
                    self._on_result(s, worker, message)
        except StorageError as exc:
            # Leave the message pending: storage problems are usually transient.
            log.error("cannot store results, will retry", extra={"error": str(exc)})
            return
        self.transport.ack(delivery.stream, delivery.entry_id)

    def _current_attempt(
        self, s: Session, worker: str, task_id: UUID, number: int
    ) -> tuple[TaskRow, TaskAttemptRow] | None:
        task = s.get(TaskRow, task_id, with_for_update=True)
        if task is None or task.worker != worker:
            log.warning(
                "message for an unknown task or from the wrong worker",
                extra={"task_id": str(task_id), "worker": worker},
            )
            return None
        attempt = task.attempts[-1] if task.attempts else None
        if attempt is None or attempt.number != number:
            log.warning(
                "message for a stale attempt", extra={"task_id": str(task_id), "attempt": number}
            )
            return None
        if attempt.status not in OPEN_ATTEMPT_STATES:
            log.warning(
                "late message for a finished attempt",
                extra={"task_id": str(task_id), "attempt": number},
            )
            return None
        return task, attempt

    def _on_heartbeat(self, s: Session, worker: str, msg: WorkerHeartbeatV1) -> None:
        row = s.get(WorkerStatusRow, msg.worker_id)
        data = dict(
            last_seen=now(),
            engines=[e.model_dump(mode="json") for e in msg.engines],
            running=[r.model_dump(mode="json") for r in msg.running],
        )
        if row is None:
            s.add(WorkerStatusRow(worker_id=msg.worker_id, **data))
        else:
            for key, value in data.items():
                setattr(row, key, value)
        # Messages of one worker are ordered: an attempt whose "started" message was
        # processed before this heartbeat, and that the heartbeat does not list, is
        # no longer running on that worker (its result would have come first).
        listed = {(str(r.task_id), r.attempt) for r in msg.running}
        open_attempts = s.scalars(
            select(TaskAttemptRow).where(
                TaskAttemptRow.worker_id == msg.worker_id,
                TaskAttemptRow.status.in_(OPEN_ATTEMPT_STATES),
                TaskAttemptRow.started_at.is_not(None),
            )
        ).all()
        for attempt in open_attempts:
            if (str(attempt.task_id), attempt.number) not in listed:
                self._finish(
                    s,
                    attempt.task,
                    attempt,
                    RunStatus.FAILED,
                    [error_dict(ErrorCategory.INTERRUPTED, "attempt no longer running on worker")],
                )

    def _on_started(self, s: Session, worker: str, msg: TaskStartedV1) -> None:
        found = self._current_attempt(s, worker, msg.task_id, msg.attempt)
        if found is None:
            return
        task, attempt = found
        attempt.started_at = now()
        attempt.worker_id = msg.worker_id
        attempt.engine_version = msg.engine_version
        if attempt.status == RunStatus.QUEUED.value:
            attempt.status = RunStatus.RUNNING.value
            task.status = ensure_transition(RunStatus(task.status), RunStatus.RUNNING).value
        Repository(s).refresh_job_status(task.job)

    def _on_result(self, s: Session, worker: str, msg: TaskResultV1) -> None:
        found = self._current_attempt(s, worker, msg.task_id, msg.attempt)
        if found is None:
            return
        task, attempt = found
        if msg.engine_id != task.engine_id:
            log.warning("result engine mismatch", extra={"task_id": str(task.id)})
            return
        attempt.worker_id = attempt.worker_id or msg.worker_id
        attempt.engine_version = msg.engine_version
        attempt.exit_code = msg.exit_code
        attempt.invocation = list(msg.invocation)
        attempt.stdout_truncated = msg.stdout_truncated
        attempt.stderr_truncated = msg.stderr_truncated
        errors = [e.model_dump(mode="json") for e in msg.errors]
        errors += self._import_outputs(s, worker, task, attempt, msg)
        self._finish(s, task, attempt, ENGINE_STATUS_MAP[msg.status], errors)

    def _finish(
        self,
        s: Session,
        task: TaskRow,
        attempt: TaskAttemptRow,
        target: RunStatus,
        errors: list[dict[str, str]],
    ) -> None:
        """Close an attempt and its task, scheduling an automatic retry if allowed."""
        current = RunStatus(task.status)
        if current == RunStatus.QUEUED and not can_transition(current, target):
            current = ensure_transition(current, RunStatus.RUNNING)  # start message lost
        task.status = ensure_transition(current, target).value
        attempt.status = target.value
        attempt.finished_at = now()
        attempt.errors = errors
        if errors:
            attempt.error_category = errors[0]["category"]
            attempt.error_message = errors[0]["message"]
        retry = self.config.pipeline.retry
        if (
            retry.automatic
            and target in (RunStatus.FAILED, RunStatus.TIMED_OUT)
            and len(task.attempts) < task.max_attempts
            and not any(e["category"] in NON_RETRYABLE for e in errors)
            and task.job.status not in (RunStatus.CANCEL_REQUESTED.value, RunStatus.CANCELLED.value)
        ):
            task.status = RunStatus.PENDING.value
            task.status_reason = f"automatic retry after attempt {attempt.number}"
            task.not_before = now() + timedelta(seconds=retry.backoff_seconds)
        log.info(
            "attempt finished",
            extra={
                "task_id": str(task.id),
                "attempt": attempt.number,
                "engine": task.engine_id,
                "status": target.value,
            },
        )
        Repository(s).refresh_job_status(task.job)

    # ---- outputs ---------------------------------------------------------------------

    def _import_outputs(
        self,
        s: Session,
        worker: str,
        task: TaskRow,
        attempt: TaskAttemptRow,
        msg: TaskResultV1,
    ) -> list[dict[str, str]]:
        """Move outputs and logs from staging into storage, hashing them ourselves."""
        problems: list[dict[str, str]] = []
        attempt_dir = self.staging_root / worker / str(task.id) / f"attempt-{attempt.number}"
        if not attempt_dir.is_dir():
            return problems
        job = task.job
        prefix = Layout.attempt_prefix(job.case_id, job.id, task.id, task.engine_id, attempt.number)
        claimed = {o.relative_path: o.sha256 for o in msg.outputs}
        found: dict[str, str] = {}
        repo = Repository(s)
        for sub, kind, media in (
            ("out", ArtifactKind.NATIVE_OUTPUT, "application/octet-stream"),
            ("logs", ArtifactKind.LOG, "text/plain"),
        ):
            base = attempt_dir / sub
            for path, rel in _regular_files(base, problems):
                key = Layout.attempt_file(prefix, f"{'native' if sub == 'out' else 'logs'}/{rel}")
                stored = self.storage.put_file(key, path, move=True)
                if sub == "out":
                    found[rel] = stored.sha256
                repo.add_artifact(
                    Artifact(
                        case_id=job.case_id,
                        kind=kind,
                        storage_key=key,
                        sha256=stored.sha256,
                        size_bytes=stored.size_bytes,
                        media_type=media,
                        job_id=job.id,
                        task_id=task.id,
                        attempt_number=attempt.number,
                        produced_by_engine=task.engine_id,
                        produced_by_engine_version=msg.engine_version,
                    )
                )
        if claimed != found:
            problems.append(
                error_dict(
                    ErrorCategory.INTERNAL_ERROR,
                    "outputs reported by the worker differ from the files found in staging; "
                    "the stored files and hashes were computed by the orchestrator",
                )
            )
        shutil.rmtree(attempt_dir, ignore_errors=True)
        return problems

    # ---- cancellation ----------------------------------------------------------------

    def handle_cancellations(self) -> None:
        with transaction(self.sessions) as s:
            tasks = s.scalars(
                select(TaskRow).where(TaskRow.status == RunStatus.CANCEL_REQUESTED.value)
            ).all()
            for task in tasks:
                attempt = task.attempts[-1] if task.attempts else None
                if attempt is None:
                    task.status = RunStatus.CANCELLED.value
                    Repository(s).refresh_job_status(task.job)
                    continue
                if attempt.cancel_signalled_at is not None:
                    continue
                stream = dispatch_stream(task.worker)
                message_id = attempt.transport_message_id
                if (
                    attempt.started_at is None
                    and message_id is not None
                    and not self.transport.is_delivered(stream, message_id)
                    and self.transport.delete(stream, message_id)
                ):
                    # Never reached a worker: cancelled for sure.
                    self._finish(
                        s,
                        task,
                        attempt,
                        RunStatus.CANCELLED,
                        [error_dict(ErrorCategory.CANCELLED, "cancelled before start")],
                    )
                    continue
                self.transport.publish(
                    CANCEL_CHANNEL,
                    json.dumps({"task_id": str(task.id), "attempt": attempt.number}).encode(),
                )
                attempt.cancel_signalled_at = now()

    # ---- recovery --------------------------------------------------------------------

    def detect_lost_attempts(self) -> None:
        cfg = self.config.pipeline
        current = now()
        with transaction(self.sessions) as s:
            attempts = s.scalars(
                select(TaskAttemptRow).where(TaskAttemptRow.status.in_(OPEN_ATTEMPT_STATES))
            ).all()
            workers = {w.worker_id: w for w in s.scalars(select(WorkerStatusRow))}
            for attempt in attempts:
                task = attempt.task
                reason: str | None = None
                if attempt.started_at is None:
                    queued_at = aware(attempt.queued_at) or current
                    if attempt.transport_message_id is None:
                        if current - queued_at > UNSENT_ATTEMPT_GRACE:
                            reason = "dispatch message was never sent"
                    elif not self.transport.exists(
                        dispatch_stream(task.worker), attempt.transport_message_id
                    ):
                        reason = "dispatch message lost (queue restarted)"
                else:
                    status = workers.get(attempt.worker_id or "")
                    last_seen = aware(status.last_seen) if status else None
                    started = aware(attempt.started_at) or current
                    reference = max(filter(None, [last_seen, started]))
                    if current - reference > timedelta(seconds=cfg.worker_lost_after_seconds):
                        reason = "worker lost (no heartbeat)"
                if reason is not None:
                    log.warning(
                        "attempt interrupted",
                        extra={
                            "task_id": str(task.id),
                            "attempt": attempt.number,
                            "reason": reason,
                        },
                    )
                    self._finish(
                        s,
                        task,
                        attempt,
                        RunStatus.FAILED,
                        [error_dict(ErrorCategory.INTERRUPTED, reason)],
                    )


def _regular_files(base: Path, problems: list[dict[str, str]]) -> list[tuple[Path, str]]:
    """Regular files under base, with validated relative paths. Others are reported."""
    files: list[tuple[Path, str]] = []
    if not base.is_dir():
        return files
    for directory, dirs, names in os.walk(base, followlinks=False):
        dirs.sort()
        for name in sorted(names) + [d for d in dirs if Path(directory, d).is_symlink()]:
            path = Path(directory) / name
            rel = path.relative_to(base).as_posix()
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                problems.append(
                    error_dict(ErrorCategory.SECURITY_LIMIT, f"non-regular output ignored: {rel!r}")
                )
                continue
            try:
                validate_relative_path(rel)
            except ValueError:
                problems.append(
                    error_dict(
                        ErrorCategory.SECURITY_LIMIT, f"output with unsafe name ignored: {rel!r}"
                    )
                )
                continue
            files.append((path, rel))
    return files
