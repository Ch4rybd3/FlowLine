"""Business operations on persisted state, shared by the API, orchestrator and CLI.

Every status change goes through the state machine (``ensure_transition``).
Attempts are append-only: retries add rows, they never update a finished one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from flowline.auth.tokens import Scope, generate_token, hash_token, is_well_formed
from flowline.core.errors import (
    ConflictError,
    ErrorCategory,
    InvalidInputError,
    InvalidStateTransitionError,
    NotFoundError,
)
from flowline.core.models import (
    Artifact,
    ArtifactKind,
    AttemptError,
    Case,
    Evidence,
    EvidenceKind,
    Job,
    PlanEntry,
    PlanEntryStatus,
    Task,
    TaskAttempt,
)
from flowline.core.states import (
    ACTIVE_STATUSES,
    RETRYABLE_STATUSES,
    TERMINAL_STATUSES,
    RunStatus,
    aggregate_job_status,
    ensure_transition,
)
from flowline.database.tables import (
    ApiTokenRow,
    ArtifactRow,
    AuditEventRow,
    CaseRow,
    EvidenceRow,
    ExtractionRow,
    InventoryItemRow,
    JobEvidenceRow,
    JobRow,
    TaskAttemptRow,
    TaskRow,
    WorkerStatusRow,
)

TOKEN_LAST_USED_RESOLUTION = timedelta(minutes=1)


def now() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; every stored datetime is UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- conversions


def case_from_row(row: CaseRow) -> Case:
    return Case(
        id=row.id,
        reference=row.reference,
        title=row.title,
        description=row.description,
        created_at=aware(row.created_at),
        created_by=row.created_by,
    )


def evidence_from_row(row: EvidenceRow) -> Evidence:
    return Evidence(
        id=row.id,
        case_id=row.case_id,
        original_filename=row.original_filename,
        kind=EvidenceKind(row.kind),
        declared_kind=EvidenceKind(row.declared_kind) if row.declared_kind else None,
        declared_extension=row.declared_extension,
        detected_format=row.detected_format,
        format_mismatch=row.format_mismatch,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        encrypted=row.encrypted,
        storage_key=row.storage_key,
        ingested_at=aware(row.ingested_at),
        submitted_by=row.submitted_by,
        source=row.source,
    )


def attempt_from_row(row: TaskAttemptRow, artifact_ids: list[UUID]) -> TaskAttempt:
    errors = [AttemptError.model_validate(e) for e in row.errors or []]
    return TaskAttempt(
        number=row.number,
        status=RunStatus(row.status),
        queued_at=aware(row.queued_at),
        started_at=aware(row.started_at),
        finished_at=aware(row.finished_at),
        worker_id=row.worker_id,
        engine_version=row.engine_version,
        exit_code=row.exit_code,
        invocation=list(row.invocation or []),
        error=errors[0] if errors else None,
        errors=errors,
        stdout_truncated=row.stdout_truncated,
        stderr_truncated=row.stderr_truncated,
        output_artifact_ids=artifact_ids,
    )


def task_from_row(row: TaskRow, artifacts_by_attempt: dict[int, list[UUID]]) -> Task:
    return Task(
        id=row.id,
        job_id=row.job_id,
        engine_id=row.engine_id,
        worker=row.worker,
        depends_on=[UUID(d) for d in row.depends_on or []],
        priority=row.priority,
        input_evidence_ids=[UUID(e) for e in row.input_evidence_ids or []],
        input_artifact_ids=[UUID(a) for a in row.input_artifact_ids or []],
        parameters=dict(row.parameters or {}),
        max_attempts=row.max_attempts,
        timeout_seconds=row.timeout_seconds,
        status=RunStatus(row.status),
        status_reason=row.status_reason,
        created_at=aware(row.created_at),
        attempts=[
            attempt_from_row(a, artifacts_by_attempt.get(a.number, [])) for a in row.attempts
        ],
    )


def job_from_row(row: JobRow) -> Job:
    return Job(
        id=row.id,
        case_id=row.case_id,
        evidence_ids=[link.evidence_id for link in row.evidence_links],
        profile=row.profile,
        profile_version=row.profile_version,
        priority=row.priority,
        status=RunStatus(row.status),
        created_at=aware(row.created_at),
        started_at=aware(row.started_at),
        finished_at=aware(row.finished_at),
        requested_by=row.requested_by,
        plan=[PlanEntry.model_validate(p) for p in row.plan or []],
        status_reason=row.status_reason,
    )


def artifact_from_row(row: ArtifactRow) -> Artifact:
    return Artifact(
        id=row.id,
        case_id=row.case_id,
        kind=ArtifactKind(row.kind),
        storage_key=row.storage_key,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        media_type=row.media_type,
        job_id=row.job_id,
        task_id=row.task_id,
        attempt_number=row.attempt_number,
        produced_by_engine=row.produced_by_engine,
        produced_by_engine_version=row.produced_by_engine_version,
        derived_from=[UUID(d) for d in row.derived_from or []],
        immutable=row.immutable,
        created_at=aware(row.created_at),
    )


# --------------------------------------------------------------------------- repository


class Repository:
    def __init__(self, session: Session) -> None:
        self.s = session

    # ---- audit -----------------------------------------------------------------------

    def audit(
        self,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: UUID | str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.s.add(
            AuditEventRow(
                id=uuid4(),
                at=now(),
                actor=actor,
                action=action,
                resource_type=resource_type,
                resource_id=str(resource_id) if resource_id is not None else None,
                details=details or {},
            )
        )

    def list_audit(self, limit: int, offset: int) -> list[AuditEventRow]:
        stmt = select(AuditEventRow).order_by(AuditEventRow.at.desc()).limit(limit).offset(offset)
        return list(self.s.scalars(stmt))

    # ---- cases -----------------------------------------------------------------------

    def create_case(self, case: Case) -> Case:
        exists = self.s.scalar(select(CaseRow.id).where(CaseRow.reference == case.reference))
        if exists is not None:
            raise ConflictError(f"case reference {case.reference!r} already exists")
        self.s.add(
            CaseRow(
                id=case.id,
                reference=case.reference,
                title=case.title,
                description=case.description,
                created_at=case.created_at,
                created_by=case.created_by,
            )
        )
        self.s.flush()
        return case

    def get_case_row(self, case_id: UUID) -> CaseRow:
        row = self.s.get(CaseRow, case_id)
        if row is None:
            raise NotFoundError("case not found")
        return row

    def get_case(self, case_id: UUID) -> Case:
        return case_from_row(self.get_case_row(case_id))

    def list_cases(self, limit: int, offset: int) -> tuple[list[Case], int]:
        total = self.s.scalar(select(func.count()).select_from(CaseRow)) or 0
        stmt = select(CaseRow).order_by(CaseRow.created_at.desc()).limit(limit).offset(offset)
        return [case_from_row(r) for r in self.s.scalars(stmt)], total

    # ---- evidence --------------------------------------------------------------------

    def add_evidence(self, evidence: Evidence) -> Evidence:
        self.get_case_row(evidence.case_id)
        self.s.add(
            EvidenceRow(
                id=evidence.id,
                case_id=evidence.case_id,
                original_filename=evidence.original_filename,
                kind=evidence.kind.value,
                declared_kind=evidence.declared_kind.value if evidence.declared_kind else None,
                declared_extension=evidence.declared_extension,
                detected_format=evidence.detected_format,
                format_mismatch=evidence.format_mismatch,
                size_bytes=evidence.size_bytes,
                sha256=evidence.sha256,
                encrypted=evidence.encrypted,
                storage_key=evidence.storage_key,
                ingested_at=evidence.ingested_at,
                submitted_by=evidence.submitted_by,
                source=evidence.source,
            )
        )
        self.s.flush()
        return evidence

    def get_evidence(self, evidence_id: UUID) -> Evidence:
        row = self.s.get(EvidenceRow, evidence_id)
        if row is None:
            raise NotFoundError("evidence not found")
        return evidence_from_row(row)

    def list_evidence(self, case_id: UUID, limit: int, offset: int) -> tuple[list[Evidence], int]:
        self.get_case_row(case_id)
        base = select(EvidenceRow).where(EvidenceRow.case_id == case_id)
        total = self.s.scalar(select(func.count()).select_from(base.subquery())) or 0
        stmt = base.order_by(EvidenceRow.ingested_at).limit(limit).offset(offset)
        return [evidence_from_row(r) for r in self.s.scalars(stmt)], total

    # ---- jobs ------------------------------------------------------------------------

    def create_job(self, job: Job) -> Job:
        self.get_case_row(job.case_id)
        if len(set(job.evidence_ids)) != len(job.evidence_ids):
            raise InvalidInputError("duplicate evidence ids")
        for evidence_id in job.evidence_ids:
            ev = self.s.get(EvidenceRow, evidence_id)
            if ev is None or ev.case_id != job.case_id:
                raise InvalidInputError(f"evidence {evidence_id} does not belong to this case")
        row = JobRow(
            id=job.id,
            case_id=job.case_id,
            profile=job.profile,
            profile_version=job.profile_version,
            priority=job.priority,
            status=RunStatus.PENDING.value,
            status_reason="",
            plan=[],
            planned=False,
            created_at=job.created_at,
            requested_by=job.requested_by,
        )
        row.evidence_links = [
            JobEvidenceRow(job_id=job.id, evidence_id=e, position=i)
            for i, e in enumerate(job.evidence_ids)
        ]
        self.s.add(row)
        self.s.flush()
        return job

    def _job_row(self, job_id: UUID, *, lock: bool = False) -> JobRow:
        stmt = (
            select(JobRow)
            .where(JobRow.id == job_id)
            .options(
                selectinload(JobRow.evidence_links),
                selectinload(JobRow.tasks).selectinload(TaskRow.attempts),
            )
        )
        if lock:
            stmt = stmt.with_for_update()
        row = self.s.scalar(stmt)
        if row is None:
            raise NotFoundError("job not found")
        return row

    def get_job(self, job_id: UUID) -> Job:
        return job_from_row(self._job_row(job_id))

    def get_job_tasks(self, job_id: UUID) -> list[Task]:
        row = self._job_row(job_id)
        artifacts = self.s.scalars(
            select(ArtifactRow).where(ArtifactRow.job_id == job_id).order_by(ArtifactRow.created_at)
        )
        by_task: dict[UUID, dict[int, list[UUID]]] = {}
        for art in artifacts:
            if art.task_id is not None and art.attempt_number is not None:
                by_task.setdefault(art.task_id, {}).setdefault(art.attempt_number, []).append(
                    art.id
                )
        return [task_from_row(t, by_task.get(t.id, {})) for t in row.tasks]

    def list_jobs(self, case_id: UUID, limit: int, offset: int) -> tuple[list[Job], int]:
        self.get_case_row(case_id)
        base = select(JobRow).where(JobRow.case_id == case_id)
        total = self.s.scalar(select(func.count()).select_from(base.subquery())) or 0
        stmt = (
            base.options(selectinload(JobRow.evidence_links))
            .order_by(JobRow.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return [job_from_row(r) for r in self.s.scalars(stmt)], total

    def refresh_job_status(self, job: JobRow) -> None:
        """Recompute a job's status from its tasks and plan, and set timestamps."""
        if not job.planned:
            return
        statuses = [RunStatus(t.status) for t in job.tasks]
        status = aggregate_job_status(statuses)
        reason = ""
        unavailable = sorted(
            {p["engine_id"] for p in job.plan if p["status"] == PlanEntryStatus.UNAVAILABLE}
        )
        if status == RunStatus.SUCCEEDED and unavailable:
            status = RunStatus.PARTIAL
            reason = "engines unavailable: " + ", ".join(unavailable)
        elif status in (RunStatus.FAILED, RunStatus.PARTIAL, RunStatus.TIMED_OUT):
            failed = sorted(
                {
                    t.engine_id
                    for t in job.tasks
                    if t.status
                    in (
                        RunStatus.FAILED.value,
                        RunStatus.TIMED_OUT.value,
                        RunStatus.CANCELLED.value,
                    )
                }
            )
            parts = []
            if failed:
                parts.append("unsuccessful engines: " + ", ".join(failed))
            if unavailable:
                parts.append("engines unavailable: " + ", ".join(unavailable))
            reason = "; ".join(parts)
        if status in TERMINAL_STATUSES and any(
            not link.analysis_planned for link in job.evidence_links
        ):
            # Pre-tasks are done but the analysis of some evidence is not planned yet.
            status = (
                RunStatus.CANCEL_REQUESTED
                if job.status == RunStatus.CANCEL_REQUESTED.value
                else RunStatus.RUNNING
            )
            reason = ""
        job.status = status.value
        job.status_reason = reason
        if status not in (RunStatus.PENDING, RunStatus.QUEUED) and job.started_at is None:
            job.started_at = now()
        if status in TERMINAL_STATUSES:
            job.finished_at = job.finished_at or now()
        else:
            job.finished_at = None

    def set_secret_refs(self, job_id: UUID, refs: dict[UUID, str]) -> None:
        """Attach single-use secret references to the evidence links of a new job."""
        job = self._job_row(job_id, lock=True)
        links = {link.evidence_id: link for link in job.evidence_links}
        for evidence_id, ref in refs.items():
            if evidence_id not in links:
                raise InvalidInputError(
                    f"archive password for evidence {evidence_id} not in the job"
                )
            links[evidence_id].secret_ref = ref

    def take_secret_refs(self, job_id: UUID) -> list[str]:
        """Detach the secret references not yet consumed (cancelled job): the caller
        deletes the secrets from the queue."""
        job = self._job_row(job_id, lock=True)
        refs: list[str] = []
        for link in job.evidence_links:
            if link.secret_ref:
                refs.append(link.secret_ref)
                link.secret_ref = None
        for task in job.tasks:
            if task.secret_ref:
                refs.append(task.secret_ref)
                task.secret_ref = None
        return refs

    def request_cancel_job(self, job_id: UUID) -> Job:
        job = self._job_row(job_id, lock=True)
        status = RunStatus(job.status)
        if status in TERMINAL_STATUSES:
            raise ConflictError(f"job already finished ({status.value})")
        if not job.planned:
            job.status = RunStatus.CANCELLED.value
            job.status_reason = "cancelled before planning"
            job.finished_at = now()
            return job_from_row(job)
        for task in job.tasks:
            current = RunStatus(task.status)
            if current == RunStatus.PENDING:
                task.status = ensure_transition(current, RunStatus.CANCELLED).value
            elif current in (RunStatus.QUEUED, RunStatus.RUNNING):
                task.status = ensure_transition(current, RunStatus.CANCEL_REQUESTED).value
                attempt = task.attempts[-1] if task.attempts else None
                if attempt is not None and attempt.status not in {
                    s.value for s in TERMINAL_STATUSES
                }:
                    attempt.status = RunStatus.CANCEL_REQUESTED.value
        self.refresh_job_status(job)
        return job_from_row(job)

    def retry_job(
        self,
        job_id: UUID,
        pre_tasks: frozenset[str] = frozenset(),
        secret_engines: frozenset[str] = frozenset(),
        secret_refs: dict[UUID, str] | None = None,
    ) -> tuple[Job, list[UUID], list[str]]:
        """Re-queue every retryable task. Returns the job, retried task ids, refusals.

        When a pre-task of an evidence item is retried, the analysis of that item is
        planned again once its pre-tasks are finished. ``secret_refs`` gives a new
        archive password (reference) per evidence item, attached to its retried task
        of an engine in ``secret_engines``."""
        job = self._job_row(job_id, lock=True)
        if RunStatus(job.status) not in TERMINAL_STATUSES:
            raise ConflictError("only a finished job can be retried")
        retried: list[UUID] = []
        refused: list[str] = []
        for task in job.tasks:
            status = RunStatus(task.status)
            if status not in RETRYABLE_STATUSES:
                continue
            if len(task.attempts) >= task.max_attempts:
                refused.append(f"{task.engine_id} ({task.id}): maximum attempts reached")
                continue
            task.status = RunStatus.PENDING.value  # explicit retry: new attempt on dispatch
            task.status_reason = "retry requested"
            task.not_before = None
            retried.append(task.id)
        if not retried:
            raise ConflictError("nothing to retry: " + ("; ".join(refused) or "no failed task"))
        by_id = {t.id: t for t in job.tasks}
        retried_pre = {
            UUID(by_id[t].input_evidence_ids[0])
            for t in retried
            if by_id[t].engine_id in pre_tasks and by_id[t].input_evidence_ids
        }
        for link in job.evidence_links:
            if link.evidence_id in retried_pre:
                link.analysis_planned = False
        for evidence_id, ref in (secret_refs or {}).items():
            targets = [
                by_id[t]
                for t in retried
                if by_id[t].engine_id in secret_engines
                and by_id[t].input_evidence_ids == [str(evidence_id)]
            ]
            if not targets:
                raise InvalidInputError(
                    f"archive password for evidence {evidence_id}: its extraction is not retried"
                )
            for task in targets:
                task.secret_ref = ref
        self.refresh_job_status(job)
        return job_from_row(job), retried, refused

    # ---- artifacts -------------------------------------------------------------------

    def add_artifact(self, artifact: Artifact) -> Artifact:
        self.s.add(
            ArtifactRow(
                id=artifact.id,
                case_id=artifact.case_id,
                kind=artifact.kind.value,
                storage_key=artifact.storage_key,
                sha256=artifact.sha256,
                size_bytes=artifact.size_bytes,
                media_type=artifact.media_type,
                job_id=artifact.job_id,
                task_id=artifact.task_id,
                attempt_number=artifact.attempt_number,
                produced_by_engine=artifact.produced_by_engine,
                produced_by_engine_version=artifact.produced_by_engine_version,
                derived_from=[str(d) for d in artifact.derived_from],
                immutable=artifact.immutable,
                created_at=artifact.created_at,
            )
        )
        self.s.flush()
        return artifact

    def get_artifact(self, artifact_id: UUID) -> Artifact:
        row = self.s.get(ArtifactRow, artifact_id)
        if row is None:
            raise NotFoundError("artifact not found")
        return artifact_from_row(row)

    # ---- extractions and inventory ---------------------------------------------------

    def list_extractions(self, evidence_id: UUID) -> list[ExtractionRow]:
        self.get_evidence(evidence_id)
        stmt = (
            select(ExtractionRow)
            .where(ExtractionRow.evidence_id == evidence_id)
            .order_by(ExtractionRow.created_at.desc())
        )
        return list(self.s.scalars(stmt))

    def list_inventory(
        self,
        evidence_id: UUID,
        *,
        extraction_id: UUID | None,
        family: str | None,
        status: str | None,
        unrecognized: bool | None,
        limit: int,
        offset: int,
    ) -> tuple[ExtractionRow | None, list[InventoryItemRow], int]:
        """Inventory of one extraction (the latest one by default), filtered."""
        extractions = self.list_extractions(evidence_id)
        if extraction_id is not None:
            extractions = [e for e in extractions if e.id == extraction_id]
            if not extractions:
                raise NotFoundError("extraction not found for this evidence")
        if not extractions:
            return None, [], 0
        extraction = extractions[0]
        base = select(InventoryItemRow).where(InventoryItemRow.extraction_id == extraction.id)
        if family is not None:
            base = base.where(InventoryItemRow.family_tags.contains(f"|{family}|", autoescape=True))
        if status is not None:
            base = base.where(InventoryItemRow.status == status)
        if unrecognized is not None:
            base = base.where(InventoryItemRow.unrecognized.is_(unrecognized))
        total = self.s.scalar(select(func.count()).select_from(base.subquery())) or 0
        rows = self.s.scalars(base.order_by(InventoryItemRow.id).limit(limit).offset(offset))
        return extraction, list(rows), total

    def get_extraction_for_purge(self, extraction_id: UUID) -> ExtractionRow:
        """Lock an extraction whose extracted files may be removed: its job must be
        finished (no task may still read the files)."""
        row = self.s.get(ExtractionRow, extraction_id, with_for_update=True)
        if row is None:
            raise NotFoundError("extraction not found")
        job = self._job_row(row.job_id)
        if RunStatus(job.status) not in TERMINAL_STATUSES:
            raise ConflictError(f"job not finished ({job.status}): extracted files are in use")
        return row

    def get_inventory_item(self, item_id: int) -> tuple[InventoryItemRow, ExtractionRow]:
        row = self.s.get(InventoryItemRow, item_id)
        if row is None:
            raise NotFoundError("inventory item not found")
        extraction = self.s.get(ExtractionRow, row.extraction_id)
        if extraction is None:
            raise NotFoundError("extraction not found")
        return row, extraction

    def list_job_artifacts(self, job_id: UUID) -> list[Artifact]:
        self._job_row(job_id)
        stmt = (
            select(ArtifactRow)
            .where(ArtifactRow.job_id == job_id)
            .order_by(ArtifactRow.created_at, ArtifactRow.storage_key)
        )
        return [artifact_from_row(r) for r in self.s.scalars(stmt)]

    # ---- tokens ----------------------------------------------------------------------

    def create_token(
        self,
        name: str,
        scopes: list[Scope],
        created_by: str,
        expires_at: datetime | None = None,
    ) -> tuple[ApiTokenRow, str]:
        if not scopes:
            raise InvalidInputError("at least one scope is required")
        if not 1 <= len(name) <= 128:
            raise InvalidInputError("token name must be 1 to 128 characters")
        token = generate_token()
        row = ApiTokenRow(
            id=uuid4(),
            name=name,
            secret_sha256=hash_token(token),
            scopes=sorted({s.value for s in scopes}),
            created_at=now(),
            created_by=created_by,
            expires_at=expires_at,
        )
        self.s.add(row)
        self.s.flush()
        return row, token

    def authenticate(self, token: str) -> ApiTokenRow | None:
        if not is_well_formed(token):
            return None
        row = self.s.scalar(
            select(ApiTokenRow).where(ApiTokenRow.secret_sha256 == hash_token(token))
        )
        if row is None or row.revoked_at is not None:
            return None
        expires = aware(row.expires_at)
        current = now()
        if expires is not None and expires <= current:
            return None
        last = aware(row.last_used_at)
        if last is None or current - last > TOKEN_LAST_USED_RESOLUTION:
            row.last_used_at = current
        return row

    def list_tokens(self) -> list[ApiTokenRow]:
        return list(self.s.scalars(select(ApiTokenRow).order_by(ApiTokenRow.created_at)))

    def revoke_token(self, token_id: UUID) -> ApiTokenRow:
        row = self.s.get(ApiTokenRow, token_id)
        if row is None:
            raise NotFoundError("token not found")
        if row.revoked_at is None:
            row.revoked_at = now()
        return row

    # ---- workers ---------------------------------------------------------------------

    def list_workers(self) -> list[WorkerStatusRow]:
        return list(self.s.scalars(select(WorkerStatusRow).order_by(WorkerStatusRow.worker_id)))


def active_status_values() -> set[str]:
    return {s.value for s in ACTIVE_STATUSES}


def error_dict(category: ErrorCategory, message: str) -> dict[str, str]:
    return AttemptError(category=category, message=message[:4096]).model_dump(mode="json")


__all__ = [
    "InvalidStateTransitionError",
    "Repository",
    "active_status_values",
    "error_dict",
    "now",
]
