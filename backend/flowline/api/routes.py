"""REST API v1 routes."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import unicodedata
from collections.abc import Iterator
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Annotated, Any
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
    ExtractionInfo,
    InventoryItem,
    InventoryPage,
    JobCreate,
    JobDetail,
    Page,
    ProfileInfo,
    ReadyResponse,
    RetryRequest,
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
from flowline.database.tables import ApiTokenRow, ExtractionRow, InventoryItemRow
from flowline.storage.base import REMOVABLE_PREFIX, Layout
from flowline.transport.base import TransportError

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

DeclaredKind = Annotated[
    EvidenceKind | None,
    Query(
        description="Kind stated by the analyst (optional). The detected kind is set by the "
        "ingest pre-task from the content; a difference is reported, never trusted blindly.",
    ),
]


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
    kind: DeclaredKind = None,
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
            kind=EvidenceKind.UNKNOWN,  # detected from content by the ingest pre-task
            declared_kind=kind if kind != EvidenceKind.UNKNOWN else None,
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


def _store_secrets(ctx: ApiContext, passwords: dict[UUID, Any]) -> dict[UUID, str]:
    """Put archive passwords in the queue under fresh single-use references.

    Only references reach the database; the values are never logged or stored."""
    if not passwords:
        return {}
    if ctx.transport is None:
        raise TransportError("queue not configured")
    ttl = ctx.config.security.secrets.archive_secret_ttl_seconds
    refs: dict[UUID, str] = {}
    try:
        for evidence_id, password in passwords.items():
            ref = "sec_" + secrets.token_urlsafe(32)
            ctx.transport.put_secret(ref, password.get_secret_value().encode(), ttl)
            refs[evidence_id] = ref
    except TransportError:
        _drop_secrets(ctx, list(refs.values()))
        raise
    return refs


def _drop_secrets(ctx: ApiContext, refs: list[str]) -> None:
    """Best effort: a secret not deleted expires with its TTL."""
    if ctx.transport is None:
        return
    for ref in refs:
        with contextlib.suppress(TransportError):
            ctx.transport.drop_secret(ref)


@router.post("/cases/{case_id}/jobs", tags=["jobs"], status_code=201, response_model=Job)
def create_job(
    case_id: UUID, body: JobCreate, principal: Principal = WRITE, ctx: ApiContext = CTX
) -> Job:
    profile = ctx.config.profiles.get(body.profile)
    if profile is None:
        raise InvalidInputError(f"unknown profile {body.profile!r}")
    unknown = set(body.archive_passwords) - set(body.evidence_ids)
    if unknown:
        raise InvalidInputError("archive password given for an evidence item not in the job")
    refs = _store_secrets(ctx, body.archive_passwords)
    try:
        return _create_job(ctx, case_id, body, profile.id, profile.version, principal, refs)
    except Exception:
        _drop_secrets(ctx, list(refs.values()))
        raise


def _create_job(
    ctx: ApiContext,
    case_id: UUID,
    body: JobCreate,
    profile_id: str,
    profile_version: str,
    principal: Principal,
    refs: dict[UUID, str],
) -> Job:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        job = repo.create_job(
            Job(
                case_id=case_id,
                evidence_ids=body.evidence_ids,
                profile=profile_id,
                profile_version=profile_version,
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
            {
                "case_id": str(case_id),
                "profile": profile_id,
                "profile_version": profile_version,
                # Which items came with a password; never the password itself.
                "archive_passwords_for": sorted(str(e) for e in refs),
            },
        )
        if refs:
            repo.set_secret_refs(job.id, refs)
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
        unused = repo.take_secret_refs(job_id)
        repo.audit(principal.actor, "job.cancel", "job", job_id)
    _drop_secrets(ctx, unused)
    return job


@router.post("/jobs/{job_id}/retry", tags=["jobs"], response_model=RetryResponse)
def retry_job(
    job_id: UUID,
    body: RetryRequest | None = None,
    principal: Principal = WRITE,
    ctx: ApiContext = CTX,
) -> RetryResponse:
    """Retry failed tasks. An archive password (new or corrected) can be given per
    evidence item: it is used by the retried extraction of that item."""
    passwords = body.archive_passwords if body else {}
    refs = _store_secrets(ctx, passwords)
    engines = ctx.config.engines.engines
    try:
        with transaction(ctx.sessions) as s:
            repo = Repository(s)
            job, retried, refused = repo.retry_job(
                job_id,
                pre_tasks=frozenset(ctx.config.pipeline.pre_tasks),
                secret_engines=frozenset(e.id for e in engines if e.accepts_secrets),
                secret_refs=refs,
            )
            repo.audit(
                principal.actor,
                "job.retry",
                "job",
                job_id,
                {
                    "tasks": [str(t) for t in retried],
                    "refused": refused,
                    "archive_passwords_for": sorted(str(e) for e in refs),
                },
            )
            return RetryResponse(job=job, retried_task_ids=retried, refused=refused)
    except Exception:
        _drop_secrets(ctx, list(refs.values()))
        raise


# --------------------------------------------------------------------------- inventory


def _extraction_info(row: ExtractionRow) -> ExtractionInfo:
    return ExtractionInfo(
        id=row.id,
        evidence_id=row.evidence_id,
        job_id=row.job_id,
        task_id=row.task_id,
        attempt_number=row.attempt_number,
        status=row.status,
        detected_format=row.detected_format,
        encrypted=row.encrypted,
        entries=row.entries,
        files_stored=row.files_stored,
        bytes_stored=row.bytes_stored,
        unrecognized_files=row.unrecognized_files,
        family_counts=dict(row.family_counts or {}),
        problems=row.problems,
        tools=dict(row.tools or {}),
        created_at=aware(row.created_at) or row.created_at,
        cleaned_at=aware(row.cleaned_at),
        content_available=row.storage_prefix is not None and row.cleaned_at is None,
    )


def _item_available(row: InventoryItemRow, extraction: ExtractionRow) -> bool:
    if row.storage_key is None:
        return False
    # The evidence item itself (non-archive) stays available; extracted files
    # disappear with the retention policy.
    return extraction.cleaned_at is None or not row.storage_key.startswith(REMOVABLE_PREFIX)


def _inventory_item(row: InventoryItemRow, extraction: ExtractionRow) -> InventoryItem:
    return InventoryItem(
        id=row.id,
        path=row.path,
        original_name=row.original_name,
        entry_type=row.entry_type,
        status=row.status,
        reason=row.reason,
        size_bytes=row.size_bytes,
        declared_size=row.declared_size,
        sha256=row.sha256,
        link_target=row.link_target,
        mtime=aware(row.mtime),
        mtime_raw=row.mtime_raw,
        mtime_source=row.mtime_source,
        mime=row.mime,
        description=row.description,
        depth=row.depth,
        nested_in=row.nested_in,
        renamed=row.renamed,
        sanitized=row.sanitized,
        families=list(row.families or []),
        unrecognized=row.unrecognized,
        note=row.note,
        content_available=_item_available(row, extraction),
    )


@router.get(
    "/evidence/{evidence_id}/extractions",
    tags=["inventory"],
    response_model=list[ExtractionInfo],
    summary="Extractions (ingest runs) of an evidence item, latest first",
)
def list_extractions(
    evidence_id: UUID, _: Principal = READ, ctx: ApiContext = CTX
) -> list[ExtractionInfo]:
    with transaction(ctx.sessions) as s:
        return [_extraction_info(r) for r in Repository(s).list_extractions(evidence_id)]


@router.get(
    "/evidence/{evidence_id}/inventory",
    tags=["inventory"],
    response_model=InventoryPage,
    summary="Inventory of an evidence item (latest extraction by default)",
)
def get_inventory(
    evidence_id: UUID,
    extraction_id: UUID | None = None,
    family: str | None = Query(None, pattern=r"^[a-z][a-z0-9_]{0,63}$"),
    status: str | None = Query(None, pattern=r"^[a-z_]{1,32}$"),
    unrecognized: bool | None = Query(
        None, description="true: only files matching no artifact family (reported, not processed)."
    ),
    limit: int = 100,
    offset: int = 0,
    _: Principal = READ,
    ctx: ApiContext = CTX,
) -> InventoryPage:
    limit, offset = _page(ctx, limit, offset)
    with transaction(ctx.sessions) as s:
        extraction, rows, total = Repository(s).list_inventory(
            evidence_id,
            extraction_id=extraction_id,
            family=family,
            status=status,
            unrecognized=unrecognized,
            limit=limit,
            offset=offset,
        )
        return InventoryPage(
            extraction=_extraction_info(extraction) if extraction else None,
            items=[_inventory_item(r, extraction) for r in rows] if extraction else [],
            total=total,
            limit=limit,
            offset=offset,
        )


@router.post(
    "/extractions/{extraction_id}/purge",
    tags=["inventory"],
    response_model=ExtractionInfo,
    summary="Remove the extracted files of a finished job (inventory and hashes are kept)",
)
def purge_extraction(
    extraction_id: UUID, principal: Principal = ADMIN, ctx: ApiContext = CTX
) -> ExtractionInfo:
    """Frees the storage used by extracted files, for example those kept after a job
    that did not succeed (``storage.retention.work_cleanup``). The evidence, the
    inventory, the hashes and the native outputs are never removed."""
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        row = repo.get_extraction_for_purge(extraction_id)
        removed = 0
        if row.storage_prefix is not None and row.cleaned_at is None:
            removed = ctx.storage.remove_tree(row.storage_prefix)
            row.cleaned_at = now()
        repo.audit(
            principal.actor,
            "extraction.purge",
            "extraction",
            extraction_id,
            {"evidence_id": str(row.evidence_id), "files_removed": removed},
        )
        return _extraction_info(row)


@router.get(
    "/inventory/{item_id}/content",
    tags=["inventory"],
    summary="Download an extracted file (always as an attachment, never rendered)",
    response_class=StreamingResponse,
)
def download_inventory_item(
    item_id: int, principal: Principal = READ, ctx: ApiContext = CTX
) -> StreamingResponse:
    with transaction(ctx.sessions) as s:
        repo = Repository(s)
        row, extraction = repo.get_inventory_item(item_id)
        if not _item_available(row, extraction) or row.storage_key is None:
            raise NotFoundError("content not available (not extracted or removed by retention)")
        key, sha256, size = row.storage_key, row.sha256 or "", row.size_bytes or 0
        repo.audit(principal.actor, "inventory.download", "inventory_item", str(item_id))
    return _attachment(ctx, key, sha256, size)


def _attachment(ctx: ApiContext, key: str, sha256: str, size: int) -> StreamingResponse:
    handle = ctx.storage.open_read(key)

    def chunks() -> Iterator[bytes]:
        with handle:
            while chunk := handle.read(_CHUNK):
                yield chunk

    filename = re.sub(r"[^A-Za-z0-9._-]", "_", key.rsplit("/", 1)[-1])[:128]
    return StreamingResponse(
        chunks(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size),
            "X-FlowLine-SHA256": sha256,
        },
    )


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
    return _attachment(ctx, artifact.storage_key, artifact.sha256, artifact.size_bytes)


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
