"""REST API v1 routes."""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from collections.abc import Iterator
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import text

from flowline.api.auth import Principal, get_context, require
from flowline.api.context import ApiContext
from flowline.api.schemas import (
    AuditEvent,
    CaseCreate,
    EngineInfo,
    EnginesResponse,
    JobCreate,
    JobDetail,
    Page,
    ProfileInfo,
    ReadyResponse,
    RetryResponse,
    TokenCreate,
    TokenCreated,
    TokenInfo,
    Whoami,
    WorkerInfo,
)
from flowline.auth.tokens import Scope
from flowline.core.errors import InvalidInputError, NotFoundError
from flowline.core.models import Artifact, Case, Evidence, EvidenceKind, Job
from flowline.database import migrate
from flowline.database.repository import Repository, aware, now
from flowline.database.session import transaction
from flowline.database.tables import ApiTokenRow
from flowline.storage.base import Layout

router = APIRouter(prefix="/api/v1")

READ = Depends(require(Scope.READ))
WRITE = Depends(require(Scope.WRITE))
ADMIN = Depends(require(Scope.ADMIN))
CTX = Depends(get_context)
_CHUNK = 1024 * 1024
_EXTENSION = re.compile(r"^(\.[a-z0-9]{1,10}){1,3}$")


def _page(ctx: ApiContext, limit: int, offset: int) -> tuple[int, int]:
    return min(max(limit, 1), ctx.config.security.api.max_page_size), max(offset, 0)


# --------------------------------------------------------------------------- system


@router.get("/health", tags=["system"], summary="Liveness probe")
def health() -> dict[str, str]:
    from flowline import __version__

    return {"status": "ok", "version": __version__}


@router.get("/ready", tags=["system"], summary="Readiness probe", response_model=ReadyResponse)
def ready(ctx: ApiContext = CTX) -> ReadyResponse:
    checks: dict[str, bool] = {}
    try:
        with transaction(ctx.sessions) as s:
            s.execute(text("SELECT 1"))
        checks["database"] = True
        checks["schema"] = migrate.is_up_to_date(ctx.engine)
    except Exception:  # readiness must report, not raise
        checks["database"] = checks.get("database", False)
        checks["schema"] = False
    checks["queue"] = bool(ctx.transport and ctx.transport.ping())
    checks["storage"] = ctx.storage.root.is_dir() and ctx.incoming_dir.is_dir()
    ok = all(checks.values())
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="not ready: " + ", ".join(k for k, v in checks.items() if not v),
        )
    return ReadyResponse(status="ready", checks=checks)


@router.get("/whoami", tags=["system"], response_model=Whoami)
def whoami(principal: Principal = READ) -> Whoami:
    return Whoami(
        token_id=principal.token_id,
        name=principal.name,
        scopes=sorted(s.value for s in principal.scopes),
    )


@router.get("/settings", tags=["system"], summary="Non-secret limits and parameters")
def settings_view(ctx: ApiContext = CTX, _: Principal = READ) -> dict[str, object]:
    cfg = ctx.config
    return {
        "pipeline": cfg.pipeline.model_dump(mode="json"),
        "security": cfg.security.model_dump(mode="json"),
        "storage": {
            "backend": cfg.storage.backend,
            "layout_version": cfg.storage.layout_version,
            "retention": cfg.storage.retention.model_dump(mode="json"),
        },
    }


# --------------------------------------------------------------------------- cases


@router.post("/cases", tags=["cases"], status_code=201, response_model=Case)
def create_case(body: CaseCreate, principal: Principal = WRITE, ctx: ApiContext = CTX) -> Case:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        case = repo.create_case(
            Case(
                reference=body.reference,
                title=body.title,
                description=body.description,
                created_by=principal.actor,
            )
        )
        repo.audit(principal.actor, "case.create", "case", case.id, {"reference": case.reference})
        return case


@router.get("/cases", tags=["cases"], response_model=Page[Case])
def list_cases(
    limit: int = 50, offset: int = 0, _: Principal = READ, ctx: ApiContext = CTX
) -> Page[Case]:
    limit, offset = _page(ctx, limit, offset)
    with transaction(ctx.sessions) as s:
        items, total = Repository(s).list_cases(limit, offset)
    return Page[Case](items=items, total=total, limit=limit, offset=offset)


@router.get("/cases/{case_id}", tags=["cases"], response_model=Case)
def get_case(case_id: UUID, _: Principal = READ, ctx: ApiContext = CTX) -> Case:
    with transaction(ctx.sessions) as s:
        return Repository(s).get_case(case_id)


# --------------------------------------------------------------------------- evidence


def display_name(filename: str) -> str:
    """Name kept for display only: last path component, no control characters."""
    name = re.split(r"[/\\]", filename)[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C")
    name = name.strip()[:255]
    return name or "unnamed"


def declared_extension(name: str) -> str | None:
    suffixes = "".join(PurePosixPath(name.lower()).suffixes[-3:])
    return suffixes if _EXTENSION.fullmatch(suffixes) else None


@router.post(
    "/cases/{case_id}/evidence",
    tags=["evidence"],
    status_code=201,
    response_model=Evidence,
    summary="Upload an evidence item (raw request body, streamed)",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_evidence(
    case_id: UUID,
    request: Request,
    filename: str = Query(min_length=1, max_length=1024),
    principal: Principal = WRITE,
    ctx: ApiContext = CTX,
) -> Evidence:
    limit = ctx.config.security.api.max_upload_bytes
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        raise HTTPException(status_code=413, detail=f"upload larger than {limit} bytes")

    def ensure_case() -> None:
        with transaction(ctx.sessions) as s:
            Repository(s).get_case_row(case_id)

    await run_in_threadpool(ensure_case)
    evidence_id = uuid4()
    tmp = ctx.incoming_dir / f"{evidence_id}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail=f"upload larger than {limit} bytes")
                digest.update(chunk)
                await run_in_threadpool(handle.write, chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if size == 0:
            raise InvalidInputError("empty evidence")
        name = display_name(filename)
        evidence = Evidence(
            id=evidence_id,
            case_id=case_id,
            original_filename=name,
            kind=EvidenceKind.UNKNOWN,  # format detection: Phase 2
            declared_extension=declared_extension(name),
            size_bytes=size,
            sha256=digest.hexdigest(),
            storage_key=Layout.evidence(case_id, evidence_id),
            submitted_by=principal.actor,
            source="api",
        )

        def store() -> Evidence:
            with transaction(ctx.sessions) as s:
                repo = Repository(s)
                repo.add_evidence(evidence)
                # Stored before commit: if storing fails, nothing is recorded.
                ctx.storage.put_file(
                    evidence.storage_key, tmp, move=True, known_sha256=evidence.sha256
                )
                repo.audit(
                    principal.actor,
                    "evidence.upload",
                    "evidence",
                    evidence.id,
                    {"case_id": str(case_id), "sha256": evidence.sha256, "size": size},
                )
            return evidence

        return await run_in_threadpool(store)
    finally:
        tmp.unlink(missing_ok=True)


@router.get("/cases/{case_id}/evidence", tags=["evidence"], response_model=Page[Evidence])
def list_evidence(
    case_id: UUID, limit: int = 50, offset: int = 0, _: Principal = READ, ctx: ApiContext = CTX
) -> Page[Evidence]:
    limit, offset = _page(ctx, limit, offset)
    with transaction(ctx.sessions) as s:
        items, total = Repository(s).list_evidence(case_id, limit, offset)
    return Page[Evidence](items=items, total=total, limit=limit, offset=offset)


@router.get("/evidence/{evidence_id}", tags=["evidence"], response_model=Evidence)
def get_evidence(evidence_id: UUID, _: Principal = READ, ctx: ApiContext = CTX) -> Evidence:
    with transaction(ctx.sessions) as s:
        return Repository(s).get_evidence(evidence_id)


# --------------------------------------------------------------------------- jobs


@router.post("/cases/{case_id}/jobs", tags=["jobs"], status_code=201, response_model=Job)
def create_job(
    case_id: UUID, body: JobCreate, principal: Principal = WRITE, ctx: ApiContext = CTX
) -> Job:
    profile = ctx.config.profiles.get(body.profile)
    if profile is None:
        raise InvalidInputError(f"unknown profile {body.profile!r}")
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        job = repo.create_job(
            Job(
                case_id=case_id,
                evidence_ids=body.evidence_ids,
                profile=profile.id,
                profile_version=profile.version,
                priority=body.priority
                if body.priority is not None
                else ctx.config.pipeline.default_priority,
                requested_by=principal.actor,
            )
        )
        repo.audit(
            principal.actor,
            "job.create",
            "job",
            job.id,
            {"case_id": str(case_id), "profile": profile.id, "profile_version": profile.version},
        )
        return job


@router.get("/cases/{case_id}/jobs", tags=["jobs"], response_model=Page[Job])
def list_jobs(
    case_id: UUID, limit: int = 50, offset: int = 0, _: Principal = READ, ctx: ApiContext = CTX
) -> Page[Job]:
    limit, offset = _page(ctx, limit, offset)
    with transaction(ctx.sessions) as s:
        items, total = Repository(s).list_jobs(case_id, limit, offset)
    return Page[Job](items=items, total=total, limit=limit, offset=offset)


@router.get("/jobs/{job_id}", tags=["jobs"], response_model=JobDetail)
def get_job(job_id: UUID, _: Principal = READ, ctx: ApiContext = CTX) -> JobDetail:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        return JobDetail(job=repo.get_job(job_id), tasks=repo.get_job_tasks(job_id))


@router.post("/jobs/{job_id}/cancel", tags=["jobs"], response_model=Job)
def cancel_job(job_id: UUID, principal: Principal = WRITE, ctx: ApiContext = CTX) -> Job:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        job = repo.request_cancel_job(job_id)
        repo.audit(principal.actor, "job.cancel", "job", job_id)
        return job


@router.post("/jobs/{job_id}/retry", tags=["jobs"], response_model=RetryResponse)
def retry_job(job_id: UUID, principal: Principal = WRITE, ctx: ApiContext = CTX) -> RetryResponse:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        job, retried, refused = repo.retry_job(job_id)
        repo.audit(
            principal.actor,
            "job.retry",
            "job",
            job_id,
            {"tasks": [str(t) for t in retried], "refused": refused},
        )
        return RetryResponse(job=job, retried_task_ids=retried, refused=refused)


# --------------------------------------------------------------------------- artifacts


@router.get("/jobs/{job_id}/artifacts", tags=["artifacts"], response_model=list[Artifact])
def list_artifacts(job_id: UUID, _: Principal = READ, ctx: ApiContext = CTX) -> list[Artifact]:
    with transaction(ctx.sessions) as s:
        return Repository(s).list_job_artifacts(job_id)


@router.get("/artifacts/{artifact_id}", tags=["artifacts"], response_model=Artifact)
def get_artifact(artifact_id: UUID, _: Principal = READ, ctx: ApiContext = CTX) -> Artifact:
    with transaction(ctx.sessions) as s:
        return Repository(s).get_artifact(artifact_id)


@router.get(
    "/artifacts/{artifact_id}/content",
    tags=["artifacts"],
    summary="Download an artifact (always as an attachment, never rendered)",
    response_class=StreamingResponse,
)
def download_artifact(
    artifact_id: UUID, principal: Principal = READ, ctx: ApiContext = CTX
) -> StreamingResponse:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        artifact = repo.get_artifact(artifact_id)
        repo.audit(principal.actor, "artifact.download", "artifact", artifact_id)
    handle = ctx.storage.open_read(artifact.storage_key)

    def chunks() -> Iterator[bytes]:
        with handle:
            while chunk := handle.read(_CHUNK):
                yield chunk

    filename = re.sub(r"[^A-Za-z0-9._-]", "_", artifact.storage_key.rsplit("/", 1)[-1])[:128]
    return StreamingResponse(
        chunks(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(artifact.size_bytes),
            "X-FlowLine-SHA256": artifact.sha256,
        },
    )


# --------------------------------------------------------------------------- engines


@router.get("/engines", tags=["engines"], response_model=EnginesResponse)
def engines(_: Principal = READ, ctx: ApiContext = CTX) -> EnginesResponse:
    lost_after = timedelta(seconds=ctx.config.pipeline.worker_lost_after_seconds)
    with transaction(ctx.sessions) as s:
        rows = Repository(s).list_workers()
    current = now()
    workers = [
        WorkerInfo(
            worker_id=w.worker_id,
            last_seen=aware(w.last_seen),
            online=current - (aware(w.last_seen) or current) <= lost_after,
            engines=list(w.engines or []),
            running=list(w.running or []),
        )
        for w in rows
    ]
    infos = []
    for engine in ctx.config.engines.engines:
        reported = [
            {"worker_id": w.worker_id, **e}
            for w in workers
            if w.online
            for e in w.engines
            if e.get("engine_id") == engine.id
        ]
        infos.append(
            EngineInfo(
                id=engine.id,
                name=engine.name,
                integration_status=engine.integration_status.value,
                enabled=engine.enabled,
                worker=engine.worker,
                accepted_families=engine.accepted_families,
                reported=reported,
            )
        )
    return EnginesResponse(engines=infos, workers=workers)


@router.get("/profiles", tags=["engines"], response_model=list[ProfileInfo])
def profiles(_: Principal = READ, ctx: ApiContext = CTX) -> list[ProfileInfo]:
    return [
        ProfileInfo(id=p.id, version=p.version, description=p.description, engines=p.engines)
        for p in ctx.config.profiles.profiles
    ]


# --------------------------------------------------------------------------- administration


def _token_info(row: ApiTokenRow) -> TokenInfo:
    return TokenInfo(
        id=row.id,
        name=row.name,
        scopes=list(row.scopes),
        created_at=aware(row.created_at),
        created_by=row.created_by,
        expires_at=aware(row.expires_at),
        revoked_at=aware(row.revoked_at),
        last_used_at=aware(row.last_used_at),
    )


@router.post("/tokens", tags=["admin"], status_code=201, response_model=TokenCreated)
def create_token(
    body: TokenCreate, principal: Principal = ADMIN, ctx: ApiContext = CTX
) -> TokenCreated:
    expires = now() + timedelta(days=body.expires_in_days) if body.expires_in_days else None
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        row, token = repo.create_token(body.name, body.scopes, principal.actor, expires)
        repo.audit(
            principal.actor,
            "token.create",
            "token",
            row.id,
            {"name": row.name, "scopes": list(row.scopes)},
        )
        info = _token_info(row)
    return TokenCreated(**info.model_dump(), token=token)


@router.get("/tokens", tags=["admin"], response_model=list[TokenInfo])
def list_tokens(_: Principal = ADMIN, ctx: ApiContext = CTX) -> list[TokenInfo]:
    with transaction(ctx.sessions) as s:
        return [_token_info(r) for r in Repository(s).list_tokens()]


@router.post("/tokens/{token_id}/revoke", tags=["admin"], response_model=TokenInfo)
def revoke_token(token_id: UUID, principal: Principal = ADMIN, ctx: ApiContext = CTX) -> TokenInfo:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        row = repo.revoke_token(token_id)
        repo.audit(principal.actor, "token.revoke", "token", token_id)
        return _token_info(row)


@router.get("/audit", tags=["admin"], response_model=list[AuditEvent])
def audit(
    limit: int = 100, offset: int = 0, _: Principal = ADMIN, ctx: ApiContext = CTX
) -> list[AuditEvent]:
    limit, offset = _page(ctx, limit, offset)
    with transaction(ctx.sessions) as s:
        return [
            AuditEvent(
                id=r.id,
                at=aware(r.at),
                actor=r.actor,
                action=r.action,
                resource_type=r.resource_type,
                resource_id=r.resource_id,
                details=dict(r.details or {}),
            )
            for r in Repository(s).list_audit(limit, offset)
        ]


__all__ = ["NotFoundError", "router"]
