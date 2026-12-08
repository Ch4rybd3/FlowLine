"""Orchestrator: planning, dispatch, results, cancellation, recovery and retention.

PostgreSQL is the source of truth; the transport only carries messages
(ADR-0003). A single orchestrator instance is assumed (documented limitation).

Trust model: messages from workers are claims. The orchestrator checks that a
message comes from the worker the task was dispatched to (one result stream per
worker), that it concerns the current attempt, and it imports the produced files
itself: it walks staging through directory descriptors without following links,
copies the bytes into new storage objects and hashes them (ADR-0018).

Importing a result happens in three steps so that a crash never loses or
duplicates it: the result is recorded on the attempt (and the message
acknowledged), the files are copied outside any database transaction, then the
inventory and the final status are written. Pending imports are resumed at
every loop, and copying is idempotent.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import insert, select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from flowline.core.config import CleanupPolicy, FlowLineConfig
from flowline.core.errors import ErrorCategory, FlowLineError, InvalidInputError, StorageError
from flowline.core.inventory import (
    INVENTORY_FILE,
    MAX_INVENTORY_LINE_BYTES,
    MAX_REPORT_BYTES,
    REPORT_FILE,
    EntryStatus,
    IngestReportV1,
    InventoryEntryV1,
)
from flowline.core.messages import (
    InputDescriptor,
    TaskDispatchV1,
    TaskResultV1,
    TaskStartedV1,
    WorkerHeartbeatV1,
    decode_worker_message,
    encode_message,
)
from flowline.core.models import Artifact, ArtifactKind
from flowline.core.states import TERMINAL_STATUSES, RunStatus, can_transition, ensure_transition
from flowline.database.repository import Repository, aware, error_dict, now
from flowline.database.session import transaction
from flowline.database.tables import (
    EvidenceRow,
    ExtractionRow,
    InventoryItemRow,
    JobEvidenceRow,
    JobRow,
    TaskAttemptRow,
    TaskRow,
    WorkerStatusRow,
)
from flowline.orchestration.classify import Classifier
from flowline.orchestration.planner import PlannedTask, build_analysis_plan, build_pre_plan
from flowline.orchestration.staging import WalkReport, close_quietly, open_directory, walk_files
from flowline.storage.base import Layout, StoredObject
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
TERMINAL_VALUES = tuple(s.value for s in TERMINAL_STATUSES)
CANCEL_VALUES = (RunStatus.CANCEL_REQUESTED.value, RunStatus.CANCELLED.value)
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
    ErrorCategory.MISSING_SECRET.value,
    ErrorCategory.WRONG_SECRET.value,
    ErrorCategory.SECURITY_LIMIT.value,
    ErrorCategory.CANCELLED.value,
}
# A dependency that produced (possibly partial) results can be used by the next task;
# a partial result is reported on the task and makes the job partial anyway.
USABLE_DEPENDENCY = (RunStatus.SUCCEEDED.value, RunStatus.PARTIAL.value)
FAILED_DEPENDENCY = (RunStatus.FAILED.value, RunStatus.TIMED_OUT.value, RunStatus.CANCELLED.value)
UNSENT_ATTEMPT_GRACE = timedelta(seconds=60)
MAX_NATIVE_FILES = 20_000
INSERT_BATCH = 5000


@dataclass
class _ImportContext:
    case_id: UUID
    job_id: UUID
    task_id: UUID
    engine_id: str
    worker: str
    attempt: int
    evidence_ids: list[str]
    produces: frozenset[str]
    engine_version: str | None


@dataclass
class _ImportedFiles:
    artifacts: list[Artifact] = field(default_factory=list)
    tree_prefix: str | None = None
    tree_files: dict[str, tuple[StoredObject, bytes]] = field(default_factory=dict)
    problems: list[dict[str, str]] = field(default_factory=list)
    incomplete: bool = False

    def problem(self, category: ErrorCategory, message: str, *, incomplete: bool = True) -> None:
        self.problems.append(error_dict(category, message))
        self.incomplete = self.incomplete or incomplete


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
        self.classifier = Classifier(config.artifact_mapping)
        self.pre_tasks = frozenset(config.pipeline.pre_tasks)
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
        self.resume_pending_imports()
        self.plan_pending_jobs()
        self.process_worker_messages(block_ms)
        self.handle_cancellations()
        self.detect_lost_attempts()
        self.propagate_dependency_failures()
        self.plan_analysis()  # after the outcomes above, so a finished chain is seen at once
        self.dispatch_ready_tasks()
        self.apply_retention()

    # ---- planning, stage 1: pre-tasks ------------------------------------------------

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
                plan = build_pre_plan(self.config, job.profile, evidence_ids)
                job.plan = [e.model_dump(mode="json") for e in plan.entries]
                job.planned = True
                secrets = {link.evidence_id: link.secret_ref for link in job.evidence_links}
                for link in job.evidence_links:
                    link.secret_ref = None  # moved to the task that opens the archive
                if plan.error:
                    job.status = RunStatus.FAILED.value
                    job.status_reason = plan.error
                    job.finished_at = now()
                    for link in job.evidence_links:
                        link.analysis_planned = True
                    log.warning(
                        "job not planned", extra={"job_id": str(job.id), "reason": plan.error}
                    )
                    continue
                for planned in plan.tasks:
                    secret_ref = None
                    if planned.accepts_secrets:
                        secret_ref = secrets.get(planned.evidence_id)
                        secrets[planned.evidence_id] = None  # one task per secret
                    s.add(self._task_row(job, planned, secret_ref))
                log.info(
                    "job planned (pre-tasks)",
                    extra={"job_id": str(job.id), "tasks": len(plan.tasks)},
                )

    @staticmethod
    def _task_row(job: JobRow, planned: PlannedTask, secret_ref: str | None) -> TaskRow:
        return TaskRow(
            id=planned.id,
            job_id=job.id,
            engine_id=planned.engine_id,
            worker=planned.worker,
            depends_on=[str(d) for d in planned.depends_on],
            priority=job.priority,
            input_evidence_ids=[str(planned.evidence_id)],
            input_artifact_ids=[],
            parameters=dict(planned.parameters),
            max_attempts=planned.max_attempts,
            timeout_seconds=planned.timeout_seconds,
            status=RunStatus.PENDING.value,
            status_reason="",
            created_at=now(),
            secret_ref=secret_ref,
        )

    # ---- planning, stage 2: analysis from the inventory ------------------------------

    def plan_analysis(self) -> None:
        waiting = select(JobEvidenceRow.job_id).where(JobEvidenceRow.analysis_planned.is_(False))
        with transaction(self.sessions) as s:
            jobs = s.scalars(
                select(JobRow)
                .where(
                    JobRow.planned.is_(True),
                    JobRow.status.not_in(TERMINAL_VALUES),
                    JobRow.id.in_(waiting),
                )
                .options(selectinload(JobRow.evidence_links), selectinload(JobRow.tasks))
                .with_for_update(skip_locked=True)
            ).all()
            for job in jobs:
                for link in job.evidence_links:
                    if not link.analysis_planned:
                        self._plan_evidence_analysis(s, job, link)
                Repository(s).refresh_job_status(job)

    def _plan_evidence_analysis(self, s: Session, job: JobRow, link: JobEvidenceRow) -> None:
        if job.status in CANCEL_VALUES:
            link.analysis_planned = True
            return
        evidence = str(link.evidence_id)
        pre = [
            t
            for t in job.tasks
            if t.engine_id in self.pre_tasks and t.input_evidence_ids == [evidence]
        ]
        if any(t.status not in TERMINAL_VALUES for t in pre):
            return
        families, unrecognized, reason = self._evidence_families(s, pre)
        plan = build_analysis_plan(
            self.config, job.profile, link.evidence_id, families, reason, unrecognized
        )
        existing = {
            t.engine_id
            for t in job.tasks
            if t.input_evidence_ids == [evidence] and t.engine_id not in self.pre_tasks
        }
        entries = [e for e in plan.entries if e.engine_id not in existing]
        # Plan entries of an earlier analysis planning of this evidence (before a retry)
        # are replaced, except those of tasks that exist.
        kept = [
            p
            for p in job.plan
            if not (
                p.get("stage", "analysis") == "analysis"
                and p.get("evidence_id") == evidence
                and p.get("engine_id") not in existing
            )
        ]
        job.plan = kept + [e.model_dump(mode="json") for e in entries]
        deps = [t.id for t in pre]
        for planned in plan.tasks:
            if planned.engine_id in existing:
                continue
            planned.depends_on = deps
            s.add(self._task_row(job, planned, None))
        s.flush()
        link.analysis_planned = True
        log.info(
            "analysis planned",
            extra={
                "job_id": str(job.id),
                "evidence_id": evidence,
                "families": sorted(families),
                "tasks": len(plan.tasks),
            },
        )

    def _evidence_families(self, s: Session, pre: list[TaskRow]) -> tuple[set[str], int, str]:
        """Artifact families and unrecognized file count of an evidence item, from the
        extraction of its pre-tasks."""
        extracting = [t for t in pre if "extraction" in self._produces(t.engine_id)]
        if not extracting:
            return set(), 0, "no inventory (no extraction engine among the pre-tasks)"
        task = extracting[-1]
        if task.status not in USABLE_DEPENDENCY:
            return set(), 0, f"no inventory ({task.engine_id} {task.status})"
        extraction = self._latest_extraction(s, [str(task.id)])
        if extraction is None:
            return set(), 0, "no inventory recorded"
        return set(extraction.family_counts), extraction.unrecognized_files, ""

    @staticmethod
    def _latest_extraction(s: Session, task_ids: list[str]) -> ExtractionRow | None:
        if not task_ids:
            return None
        return s.scalars(
            select(ExtractionRow)
            .where(ExtractionRow.task_id.in_([UUID(t) for t in task_ids]))
            .order_by(ExtractionRow.created_at.desc(), ExtractionRow.attempt_number.desc())
            .limit(1)
        ).first()

    def _analysis_input(self, s: Session, task: TaskRow, evidence: EvidenceRow) -> InputDescriptor:
        """Input of an analysis task: the files extracted from its evidence item by a
        pre-task it depends on, or the evidence item itself when nothing was extracted
        (not an archive). Raises InvalidInputError when the extracted files are gone."""
        file_input = InputDescriptor(
            storage_key=evidence.storage_key,
            sha256=evidence.sha256,
            size_bytes=evidence.size_bytes,
            display_name=evidence.original_filename,
            declared_kind=evidence.declared_kind,
        )
        if task.engine_id in self.pre_tasks:
            return file_input
        extraction = self._latest_extraction(s, list(task.depends_on))
        if extraction is None or extraction.storage_prefix is None:
            return file_input
        if extraction.cleaned_at is not None:
            raise InvalidInputError(
                "the extracted files of this evidence item were removed (retention or purge): "
                "create a new job to extract them again"
            )
        return InputDescriptor(
            storage_key=extraction.storage_prefix,
            kind="tree",
            sha256=evidence.sha256,
            size_bytes=extraction.bytes_stored,
            display_name=evidence.original_filename,
            declared_kind=evidence.declared_kind,
        )

    def _produces(self, engine_id: str) -> frozenset[str]:
        engine = self.config.engines.get(engine_id)
        return frozenset(engine.produces) if engine else frozenset({"native"})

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
                if job.status in CANCEL_VALUES:
                    continue
                not_before = aware(task.not_before)
                if not_before is not None and not_before > current:
                    continue
                if any(dep_status.get(UUID(d)) not in USABLE_DEPENDENCY for d in task.depends_on):
                    continue
                engine = cfg.engines.get(task.engine_id)
                limit = (
                    engine.max_concurrency
                    if engine and engine.max_concurrency
                    else cfg.pipeline.concurrency.default_engine_max_running_tasks
                )
                if per_engine[task.engine_id] >= limit:
                    continue
                try:
                    for e in task.input_evidence_ids:
                        evidence_row = s.get(EvidenceRow, UUID(e))
                        if evidence_row is not None:
                            self._analysis_input(s, task, evidence_row)
                except InvalidInputError as exc:
                    task.status = ensure_transition(RunStatus.PENDING, RunStatus.FAILED).value
                    task.status_reason = f"{ErrorCategory.INVALID_INPUT.value}: {exc}"[:1024]
                    Repository(s).refresh_job_status(job)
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
            inputs = [self._analysis_input(s, task, e) for e in evidence if e is not None]
            message = TaskDispatchV1(
                case_id=job.case_id,
                job_id=job.id,
                task_id=task.id,
                attempt=number,
                engine_id=task.engine_id,
                inputs=inputs,
                parameters=dict(task.parameters or {}),
                timeout_seconds=task.timeout_seconds,
                secret_ref=task.secret_ref,
            )
            attempt.transport_message_id = self.transport.send(
                dispatch_stream(task.worker), encode_message(message)
            )
            # The secret is consumed by the worker: a later attempt needs a new one.
            task.secret_ref = None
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
                failed = [d for d in deps if d is not None and d.status in FAILED_DEPENDENCY]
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
        attempt_id: UUID | None = None
        with transaction(self.sessions) as s:
            if isinstance(message, WorkerHeartbeatV1):
                self._on_heartbeat(s, worker, message)
            elif isinstance(message, TaskStartedV1):
                self._on_started(s, worker, message)
            else:
                attempt_id = self._on_result(s, worker, message)
        self.transport.ack(delivery.stream, delivery.entry_id)
        if attempt_id is not None:
            self._safe_import(attempt_id)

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
        if attempt.status not in OPEN_ATTEMPT_STATES or attempt.pending_result is not None:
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
                TaskAttemptRow.pending_result.is_(None),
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

    def _on_result(self, s: Session, worker: str, msg: TaskResultV1) -> UUID | None:
        """Step 1 of the import: record the result on the attempt."""
        found = self._current_attempt(s, worker, msg.task_id, msg.attempt)
        if found is None:
            return None
        task, attempt = found
        if msg.engine_id != task.engine_id:
            log.warning("result engine mismatch", extra={"task_id": str(task.id)})
            return None
        attempt.worker_id = attempt.worker_id or msg.worker_id
        attempt.engine_version = msg.engine_version
        attempt.exit_code = msg.exit_code
        attempt.invocation = list(msg.invocation)
        attempt.stdout_truncated = msg.stdout_truncated
        attempt.stderr_truncated = msg.stderr_truncated
        attempt.pending_result = msg.model_dump(mode="json")
        return attempt.id

    def resume_pending_imports(self) -> None:
        with transaction(self.sessions) as s:
            ids = list(
                s.scalars(
                    select(TaskAttemptRow.id).where(TaskAttemptRow.pending_result.is_not(None))
                )
            )
        for attempt_id in ids:
            self._safe_import(attempt_id)

    def _safe_import(self, attempt_id: UUID) -> None:
        try:
            self._import_attempt(attempt_id)
        except StorageError as exc:
            # Reading back just-stored outputs failed: the import stays pending and is
            # resumed at the next loop (copying is idempotent).
            log.error("import interrupted, will resume", extra={"error": str(exc)})

    def _import_attempt(self, attempt_id: UUID) -> None:
        """Steps 2 and 3 of the import: copy files, then record inventory and status."""
        with transaction(self.sessions) as s:
            attempt = s.get(TaskAttemptRow, attempt_id)
            if attempt is None or attempt.pending_result is None:
                return
            task, job = attempt.task, attempt.task.job
            msg = TaskResultV1.model_validate(attempt.pending_result)
            ctx = _ImportContext(
                case_id=job.case_id,
                job_id=job.id,
                task_id=task.id,
                engine_id=task.engine_id,
                worker=task.worker,
                attempt=attempt.number,
                evidence_ids=list(task.input_evidence_ids),
                produces=self._produces(task.engine_id),
                engine_version=msg.engine_version,
            )
        storage_failure: str | None = None
        try:
            files = self._import_files(ctx, msg)
        except StorageError as exc:
            log.error(
                "cannot store results", extra={"task_id": str(ctx.task_id), "error": str(exc)}
            )
            files = _ImportedFiles()
            storage_failure = str(exc)
        with transaction(self.sessions) as s:
            task_row = s.get(TaskRow, ctx.task_id, with_for_update=True)
            attempt = s.get(TaskAttemptRow, attempt_id)
            if task_row is None or attempt is None or attempt.pending_result is None:
                return
            errors = [e.model_dump(mode="json") for e in msg.errors] + files.problems
            target = ENGINE_STATUS_MAP[msg.status]
            if storage_failure is not None:
                target = RunStatus.FAILED
                errors.insert(0, error_dict(ErrorCategory.STORAGE_ERROR, storage_failure))
            elif files.incomplete and target == RunStatus.SUCCEEDED:
                target = RunStatus.PARTIAL
            repo = Repository(s)
            for artifact in files.artifacts:
                repo.add_artifact(artifact)
            if "extraction" in ctx.produces and storage_failure is None:
                errors += self._record_extraction(s, ctx, files)
            attempt.pending_result = None
            if attempt.status in OPEN_ATTEMPT_STATES:
                self._finish(s, task_row, attempt, target, errors)
        if storage_failure is None:
            self._remove_staging(ctx)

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
        attempt.errors = errors[:100]
        if errors:
            attempt.error_category = errors[0]["category"]
            attempt.error_message = errors[0]["message"]
        retry = self.config.pipeline.retry
        if (
            retry.automatic
            and target in (RunStatus.FAILED, RunStatus.TIMED_OUT)
            and len(task.attempts) < task.max_attempts
            and not any(e["category"] in NON_RETRYABLE for e in errors)
            and task.job.status not in CANCEL_VALUES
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

    # ---- outputs: file import (no database transaction) ------------------------------

    def _import_files(self, ctx: _ImportContext, msg: TaskResultV1) -> _ImportedFiles:
        out = _ImportedFiles()
        attempt_fd = open_directory(
            self.staging_root, (ctx.worker, str(ctx.task_id), f"attempt-{ctx.attempt}")
        )
        if attempt_fd is None:
            if msg.outputs or msg.output_trees:
                out.problem(ErrorCategory.STORAGE_ERROR, "outputs reported but staging is missing")
            return out
        walk = WalkReport()
        try:
            trees: dict[str, str] = {}
            for tree in msg.output_trees:
                if (
                    "/" in tree.relative_dir
                    or tree.role not in ctx.produces
                    or tree.role == "native"
                ):
                    out.problem(
                        ErrorCategory.SECURITY_LIMIT,
                        f"output tree {tree.relative_dir!r} of role {tree.role!r} refused "
                        f"(engine {ctx.engine_id} declares: {', '.join(sorted(ctx.produces))})",
                    )
                    continue
                if tree.role == "extraction" and any(r == "extraction" for r in trees.values()):
                    out.problem(ErrorCategory.SECURITY_LIMIT, "more than one extraction tree")
                    continue
                trees[tree.relative_dir] = tree.role
            excluded = frozenset(t.relative_dir for t in msg.output_trees)
            prefix = Layout.attempt_prefix(
                ctx.case_id, ctx.job_id, ctx.task_id, ctx.engine_id, ctx.attempt
            )
            found = self._import_native(ctx, attempt_fd, prefix, excluded, walk, out)
            claimed = {o.relative_path: o.sha256 for o in msg.outputs}
            if claimed != found:
                out.problem(
                    ErrorCategory.INTERNAL_ERROR,
                    "outputs reported by the worker differ from the files found in staging; "
                    "the stored files and hashes were computed by the orchestrator",
                )
            for name in trees:
                self._import_tree(ctx, attempt_fd, name, walk, out)
        finally:
            os.close(attempt_fd)
        for category, message in walk.problems:
            out.problem(category, message)
        if walk.hidden_problems:
            out.problem(
                ErrorCategory.SECURITY_LIMIT, f"{walk.hidden_problems} more import problems"
            )
        out.incomplete = out.incomplete or walk.incomplete
        return out

    def _import_native(
        self,
        ctx: _ImportContext,
        attempt_fd: int,
        prefix: str,
        excluded: frozenset[str],
        walk: WalkReport,
        out: _ImportedFiles,
    ) -> dict[str, str]:
        found: dict[str, str] = {}
        count = 0
        for sub, kind, media, segment in (
            ("out", ArtifactKind.NATIVE_OUTPUT, "application/octet-stream", "native"),
            ("logs", ArtifactKind.LOG, "text/plain", "logs"),
        ):
            sub_fd = _open_child(attempt_fd, sub)
            if sub_fd is None:
                continue
            try:
                exclude = excluded if sub == "out" else frozenset()
                for rel, fd in walk_files(sub_fd, walk, exclude_top=exclude, label=sub):
                    try:
                        count += 1
                        if count > MAX_NATIVE_FILES:
                            out.problem(
                                ErrorCategory.SECURITY_LIMIT,
                                f"more than {MAX_NATIVE_FILES} output files: the rest is ignored",
                            )
                            break
                        key = Layout.attempt_file(prefix, f"{segment}/{rel}")
                        stored, _ = self.storage.put_fd(key, fd)
                    finally:
                        close_quietly(fd)
                    if sub == "out":
                        found[rel] = stored.sha256
                    out.artifacts.append(
                        Artifact(
                            case_id=ctx.case_id,
                            kind=kind,
                            storage_key=key,
                            sha256=stored.sha256,
                            size_bytes=stored.size_bytes,
                            media_type=media,
                            job_id=ctx.job_id,
                            task_id=ctx.task_id,
                            attempt_number=ctx.attempt,
                            produced_by_engine=ctx.engine_id,
                            produced_by_engine_version=ctx.engine_version,
                        )
                    )
            finally:
                os.close(sub_fd)
        return found

    def _import_tree(
        self, ctx: _ImportContext, attempt_fd: int, name: str, walk: WalkReport, out: _ImportedFiles
    ) -> None:
        if len(ctx.evidence_ids) != 1:
            out.problem(
                ErrorCategory.SECURITY_LIMIT, "an extraction tree needs exactly one evidence"
            )
            return
        out_fd = _open_child(attempt_fd, "out")
        tree_fd = _open_child(out_fd, name) if out_fd is not None else None
        if out_fd is not None:
            os.close(out_fd)
        if tree_fd is None:
            return  # nothing was extracted
        limits = self.config.security.archive
        prefix = Layout.extraction_prefix(
            ctx.case_id, UUID(ctx.evidence_ids[0]), ctx.task_id, ctx.attempt
        )
        out.tree_prefix = prefix
        total = 0
        keys: list[str] = []
        try:
            for rel, fd in walk_files(tree_fd, walk, label=f"out/{name}"):
                try:
                    if len(keys) >= limits.max_entries:
                        out.problem(
                            ErrorCategory.SECURITY_LIMIT,
                            f"extracted tree has more than {limits.max_entries} files "
                            "(archive.max_entries): the rest is not imported",
                        )
                        break
                    size = os.fstat(fd).st_size
                    if total + size > limits.max_total_uncompressed_bytes:
                        out.problem(
                            ErrorCategory.SECURITY_LIMIT,
                            "extracted tree larger than archive.max_total_uncompressed_bytes: "
                            "the rest is not imported",
                        )
                        break
                    key = Layout.attempt_file(prefix, rel)
                    stored, head = self.storage.put_fd(key, fd, sync_dir=False)
                finally:
                    close_quietly(fd)
                total += stored.size_bytes
                keys.append(key)
                out.tree_files[rel] = (stored, head)
        finally:
            os.close(tree_fd)
            self.storage.sync_dirs(keys)

    # ---- outputs: inventory (database) -----------------------------------------------

    def _record_extraction(
        self, s: Session, ctx: _ImportContext, files: _ImportedFiles
    ) -> list[dict[str, str]]:
        """Record the extraction and its inventory, classify extracted files into
        artifact families, and update the evidence detection fields."""
        problems: list[dict[str, str]] = []
        report_artifact = _find_native(files, REPORT_FILE)
        inventory_artifact = _find_native(files, INVENTORY_FILE)
        report = self._read_report(report_artifact)
        if report is None or len(ctx.evidence_ids) != 1:
            problems.append(error_dict(ErrorCategory.EXECUTION_ERROR, "no valid ingest report"))
            return problems
        evidence = s.get(EvidenceRow, UUID(ctx.evidence_ids[0]))
        if evidence is None:
            return problems
        detection = report.detection
        evidence.kind = detection.kind.value
        evidence.detected_format = detection.detected_format
        evidence.format_mismatch = detection.format_mismatch
        evidence.encrypted = detection.encrypted
        if evidence.declared_extension is None:
            evidence.declared_extension = detection.declared_extension
        extraction = ExtractionRow(
            id=uuid4(),
            case_id=ctx.case_id,
            evidence_id=evidence.id,
            job_id=ctx.job_id,
            task_id=ctx.task_id,
            attempt_number=ctx.attempt,
            status=report.status,
            storage_prefix=files.tree_prefix if files.tree_files else None,
            detected_format=detection.detected_format,
            encrypted=detection.encrypted,
            entries=0,
            files_stored=len(files.tree_files),
            bytes_stored=sum(f[0].size_bytes for f in files.tree_files.values()),
            unrecognized_files=0,
            family_counts={},
            problems=len(report.problems) + report.problems_truncated,
            tools=dict(report.tools),
            created_at=now(),
        )
        s.add(extraction)
        s.flush()
        families: Counter[str] = Counter()
        unrecognized = 0
        batch: list[dict[str, Any]] = []
        entries = 0

        def add(row: dict[str, Any], *, analysable: bool) -> None:
            """``analysable``: an extracted file, or the evidence item taken as a whole."""
            nonlocal entries, unrecognized
            entries += 1
            row["family_tags"] = "|" + "|".join(row["families"]) + "|" if row["families"] else ""
            row["unrecognized"] = analysable and not row["families"]
            if analysable:
                families.update(row["families"])
                if not row["families"]:
                    unrecognized += 1
            batch.append(row)
            if len(batch) >= INSERT_BATCH:
                s.execute(insert(InventoryItemRow), batch)
                batch.clear()

        base = {"extraction_id": extraction.id, "evidence_id": evidence.id}
        if report.status != "failed" and not report.extracted:
            kinds = self.classifier.classify_evidence(detection.kind.value)
            add(
                _item(
                    base,
                    path=None,
                    original_name=evidence.original_filename,
                    status=EntryStatus.SKIPPED.value,
                    reason="not an archive: the evidence item is analysed as a whole",
                    size_bytes=evidence.size_bytes,
                    sha256=evidence.sha256,
                    storage_key=evidence.storage_key,
                    families=list(kinds),
                    mime=detection.mime,
                    description=detection.description,
                ),
                analysable=True,
            )
        else:
            seen: set[str] = set()
            invalid = 0
            for entry in self._read_inventory(inventory_artifact, problems):
                if entry is None:
                    invalid += 1
                    continue
                row = self._inventory_row(base, entry, files, seen, problems)
                add(row, analysable=row["storage_key"] is not None)
            if invalid:
                problems.append(
                    error_dict(ErrorCategory.INVALID_INPUT, f"{invalid} invalid inventory lines")
                )
            for rel in sorted(set(files.tree_files) - seen):
                stored, head = files.tree_files[rel]
                cls = self.classifier.classify_file(rel, head)
                problems.append(
                    error_dict(
                        ErrorCategory.INTERNAL_ERROR,
                        f"extracted file {rel!r} is missing from the inventory",
                    )
                )
                add(
                    _item(
                        base,
                        path=rel,
                        original_name="",
                        status=EntryStatus.EXTRACTED.value,
                        size_bytes=stored.size_bytes,
                        sha256=stored.sha256,
                        storage_key=stored.key,
                        families=list(cls.families),
                        note="present in the extracted tree but not listed in the inventory",
                    ),
                    analysable=True,
                )
        if batch:
            s.execute(insert(InventoryItemRow), batch)
        extraction.entries = entries
        extraction.unrecognized_files = unrecognized
        extraction.family_counts = dict(sorted(families.items()))
        if unrecognized:
            log.info(
                "unrecognized files reported, not processed",
                extra={"evidence_id": str(evidence.id), "count": unrecognized},
            )
        return problems[:50]

    def _inventory_row(
        self,
        base: dict[str, Any],
        entry: InventoryEntryV1,
        files: _ImportedFiles,
        seen: set[str],
        problems: list[dict[str, str]],
    ) -> dict[str, Any]:
        note = ""
        sha256 = size = key = None
        family_list: list[str] = []
        if entry.status == EntryStatus.EXTRACTED and entry.path is not None:
            imported = files.tree_files.get(entry.path)
            if imported is None:
                note = "listed as extracted but not imported (missing or over a limit)"
                problems.append(error_dict(ErrorCategory.PARTIAL_RESULT, f"{entry.path!r}: {note}"))
            else:
                seen.add(entry.path)
                stored, head = imported
                sha256, size, key = stored.sha256, stored.size_bytes, stored.key
                if entry.sha256 is not None and entry.sha256 != stored.sha256:
                    note = "hash reported by the extraction differs: stored hash computed on import"
                    problems.append(
                        error_dict(ErrorCategory.INTEGRITY_ERROR, f"{entry.path!r}: {note}")
                    )
                cls = self.classifier.classify_file(entry.path, head)
                family_list = list(cls.families)
                note = "; ".join(filter(None, [note, cls.note]))
        return _item(
            base,
            path=entry.path,
            original_name=entry.original_name,
            entry_type=entry.entry_type.value,
            status=entry.status.value,
            reason=entry.reason,
            size_bytes=size if size is not None else entry.size_bytes,
            declared_size=entry.declared_size,
            sha256=sha256,
            storage_key=key,
            link_target=entry.link_target,
            mtime=entry.mtime,
            mtime_raw=entry.mtime_raw,
            mtime_source=entry.mtime_source,
            mime=entry.mime,
            description=entry.description,
            depth=entry.depth,
            nested_in=entry.nested_in,
            renamed=entry.renamed,
            sanitized=entry.sanitized,
            families=family_list,
            note=note,
        )

    def _read_report(self, artifact: Artifact | None) -> IngestReportV1 | None:
        if artifact is None or artifact.size_bytes > MAX_REPORT_BYTES:
            return None
        with self.storage.open_read(artifact.storage_key) as handle:
            data = handle.read(MAX_REPORT_BYTES + 1)
        try:
            return IngestReportV1.model_validate_json(data)
        except ValidationError:
            return None

    def _read_inventory(
        self, artifact: Artifact | None, problems: list[dict[str, str]]
    ) -> Iterator[InventoryEntryV1 | None]:
        if artifact is None:
            problems.append(error_dict(ErrorCategory.EXECUTION_ERROR, "inventory file missing"))
            return
        max_lines = self.config.security.archive.max_entries + 1
        lines = 0
        with self.storage.open_read(artifact.storage_key) as handle:
            while raw := handle.readline(MAX_INVENTORY_LINE_BYTES + 1):
                lines += 1
                if lines > max_lines:
                    problems.append(
                        error_dict(ErrorCategory.SECURITY_LIMIT, "inventory longer than allowed")
                    )
                    return
                if len(raw) > MAX_INVENTORY_LINE_BYTES:
                    # Skip the rest of an over-long line.
                    while raw and not raw.endswith(b"\n"):
                        raw = handle.readline(MAX_INVENTORY_LINE_BYTES + 1)
                    yield None
                    continue
                try:
                    yield InventoryEntryV1.model_validate_json(raw)
                except ValidationError:
                    yield None

    def _remove_staging(self, ctx: _ImportContext) -> None:
        """Remove an imported attempt directory without following worker-made links."""
        task_fd = open_directory(self.staging_root, (ctx.worker, str(ctx.task_id)))
        if task_fd is None:
            return
        try:
            shutil.rmtree(f"attempt-{ctx.attempt}", dir_fd=task_fd)
            with contextlib.suppress(OSError):
                worker_fd = open_directory(self.staging_root, (ctx.worker,))
                if worker_fd is not None:
                    try:
                        os.rmdir(str(ctx.task_id), dir_fd=worker_fd)  # only if empty
                    finally:
                        os.close(worker_fd)
        except OSError as exc:
            log.warning(
                "cannot remove staging", extra={"task_id": str(ctx.task_id), "error": str(exc)}
            )
        finally:
            os.close(task_fd)

    # ---- retention -------------------------------------------------------------------

    def apply_retention(self) -> None:
        """Remove extracted trees of finished jobs (storage.retention.work_cleanup).
        The inventory, hashes and native outputs are kept."""
        policy = self.config.storage.retention.work_cleanup
        if policy == CleanupPolicy.MANUAL:
            return
        statuses = (
            TERMINAL_VALUES
            if policy == CleanupPolicy.ON_JOB_COMPLETION
            else (RunStatus.SUCCEEDED.value,)
        )
        with transaction(self.sessions) as s:
            rows = s.scalars(
                select(ExtractionRow)
                .join(JobRow, ExtractionRow.job_id == JobRow.id)
                .where(
                    ExtractionRow.cleaned_at.is_(None),
                    ExtractionRow.storage_prefix.is_not(None),
                    JobRow.status.in_(statuses),
                )
                .with_for_update(of=ExtractionRow, skip_locked=True)
            ).all()
            for row in rows:
                assert row.storage_prefix is not None  # noqa: S101 - filtered above
                try:
                    removed = self.storage.remove_tree(row.storage_prefix)
                except StorageError as exc:
                    log.error("retention: cannot remove extraction", extra={"error": str(exc)})
                    continue
                row.cleaned_at = now()
                log.info(
                    "extracted files removed (retention policy)",
                    extra={"extraction_id": str(row.id), "files": removed, "policy": policy.value},
                )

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
                if attempt.cancel_signalled_at is not None or attempt.pending_result is not None:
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
                select(TaskAttemptRow).where(
                    TaskAttemptRow.status.in_(OPEN_ATTEMPT_STATES),
                    TaskAttemptRow.pending_result.is_(None),
                )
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


def _open_child(dir_fd: int, name: str) -> int | None:
    try:
        return os.open(
            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd
        )
    except OSError:
        return None


def _find_native(files: _ImportedFiles, name: str) -> Artifact | None:
    suffix = f"/native/{name}"
    return next(
        (
            a
            for a in files.artifacts
            if a.kind == ArtifactKind.NATIVE_OUTPUT and a.storage_key.endswith(suffix)
        ),
        None,
    )


def _item(base: dict[str, Any], **values: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        **base,
        "path": None,
        "original_name": "",
        "entry_type": "file",
        "status": EntryStatus.SKIPPED.value,
        "reason": "",
        "size_bytes": None,
        "declared_size": None,
        "sha256": None,
        "storage_key": None,
        "link_target": None,
        "mtime": None,
        "mtime_raw": None,
        "mtime_source": "none",
        "mime": None,
        "description": None,
        "depth": 0,
        "nested_in": None,
        "renamed": False,
        "sanitized": False,
        "families": [],
        "note": "",
    }
    row.update(values)
    row["reason"] = (row["reason"] or "")[:1024]
    row["note"] = (row["note"] or "")[:1024]
    return row
