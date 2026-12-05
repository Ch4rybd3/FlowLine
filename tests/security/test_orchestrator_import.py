"""The orchestrator imports worker outputs as untrusted data (ADR-0018).

A compromised worker controls its staging directory and its messages. These
tests forge both and check that nothing outside staging is read, that roles a
worker's engine does not declare are refused, that hashes are recomputed, and
that a result import survives an orchestrator crash.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from flowline.core.errors import StorageError
from flowline.core.messages import (
    OutputDescriptor,
    OutputTreeDescriptor,
    TaskResultV1,
    WorkerHeartbeatV1,
    encode_message,
)
from flowline.database.session import transaction
from flowline.database.tables import ExtractionRow, TaskAttemptRow
from flowline.orchestration.service import Orchestrator
from tests.platform import Platform

pytestmark = pytest.mark.security

SECRET = b"orchestrator-only secret content"


def _dispatched(platform: Platform) -> tuple[str, dict[str, Any]]:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"evidence")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    task = platform.job(job_id)["tasks"][0]
    assert task["engine_id"] == "integrity_check" and task["status"] == "queued"
    return job_id, task


def _attempt_dir(platform: Platform, task: dict[str, Any]) -> Path:
    path = platform.root / "staging" / "worker_core" / task["id"] / "attempt-1"
    (path / "out").mkdir(parents=True)
    (path / "logs").mkdir()
    return path


def _send(platform: Platform, task: dict[str, Any], **fields: Any) -> None:
    now = datetime.now(UTC)
    result = TaskResultV1(
        task_id=UUID(task["id"]),
        attempt=1,
        engine_id="integrity_check",
        engine_version="forged",
        status=fields.pop("status", "success"),
        exit_code=0,
        started_at=now,
        finished_at=now,
        invocation=[],
        worker_id="worker_core-1",
        **fields,
    )
    platform.transport.send("flowline:r:worker_core", encode_message(result))


def _attempt(platform: Platform, job_id: str) -> dict[str, Any]:
    return platform.job(job_id)["tasks"][0]["attempts"][0]  # type: ignore[no-any-return]


def _stored_files(platform: Platform) -> list[bytes]:
    store = platform.root / "store"
    return [p.read_bytes() for p in store.rglob("*") if p.is_file() and "evidence" not in p.parts]


def test_symlink_in_staging_is_never_followed(platform: Platform, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_bytes(SECRET)
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "out" / "leak.txt").symlink_to(secret)
    (staging / "logs" / "stdout.log").write_bytes(b"ok")
    _send(platform, task)
    platform.orchestrator.tick()
    attempt = _attempt(platform, job_id)
    assert attempt["status"] == "partial"
    assert not any(SECRET in data for data in _stored_files(platform))


def test_symlinked_directory_in_staging_is_never_followed(
    platform: Platform, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(SECRET)
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "out" / "dir").symlink_to(outside, target_is_directory=True)
    _send(platform, task)
    platform.orchestrator.tick()
    assert _attempt(platform, job_id)["status"] == "partial"
    assert not any(SECRET in data for data in _stored_files(platform))


def test_symlinked_attempt_directory_is_refused(platform: Platform, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "out").mkdir(parents=True)
    (outside / "out" / "secret.txt").write_bytes(SECRET)
    job_id, task = _dispatched(platform)
    task_dir = platform.root / "staging" / "worker_core" / task["id"]
    task_dir.mkdir(parents=True)
    (task_dir / "attempt-1").symlink_to(outside, target_is_directory=True)
    _send(
        platform,
        task,
        outputs=[OutputDescriptor(relative_path="secret.txt", size_bytes=1, sha256="0" * 64)],
    )
    platform.orchestrator.tick()
    attempt = _attempt(platform, job_id)
    assert attempt["status"] == "partial"
    assert not any(SECRET in data for data in _stored_files(platform))


def test_fifo_in_staging_does_not_block_import(platform: Platform) -> None:
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    os.mkfifo(staging / "out" / "pipe")
    (staging / "out" / "real.txt").write_bytes(b"real")
    _send(platform, task)
    platform.orchestrator.tick()  # would hang forever if the FIFO were opened blocking
    assert _attempt(platform, job_id)["status"] == "partial"


def test_hashes_claimed_by_the_worker_are_not_trusted(platform: Platform) -> None:
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "out" / "result.txt").write_bytes(b"real content")
    _send(
        platform,
        task,
        outputs=[OutputDescriptor(relative_path="result.txt", size_bytes=12, sha256="a" * 64)],
    )
    platform.orchestrator.tick()
    assert _attempt(platform, job_id)["status"] == "partial"
    artifacts = platform.client.get(
        f"/api/v1/jobs/{job_id}/artifacts", headers=platform.headers()
    ).json()
    stored = next(a for a in artifacts if a["storage_key"].endswith("result.txt"))
    import hashlib

    assert stored["sha256"] == hashlib.sha256(b"real content").hexdigest()


def test_extraction_tree_from_an_engine_that_does_not_declare_it_is_refused(
    platform: Platform,
) -> None:
    """integrity_check only produces native outputs: a claimed extraction tree from
    its worker is refused (a compromised worker cannot inject an inventory)."""
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "out" / "extracted").mkdir()
    (staging / "out" / "extracted" / "Security.evtx").write_bytes(b"ElfFile\x00")
    _send(
        platform,
        task,
        output_trees=[
            OutputTreeDescriptor(
                relative_dir="extracted", role="extraction", file_count=1, total_bytes=8
            )
        ],
    )
    platform.orchestrator.tick()
    attempt = _attempt(platform, job_id)
    assert attempt["status"] == "partial"
    assert "refused" in str(platform.job(job_id))
    with transaction(platform.ctx.sessions) as s:
        assert s.scalars(select(ExtractionRow)).all() == []
    assert not (platform.root / "store" / "extracted").exists()


def test_import_resumes_after_orchestrator_crash(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "logs" / "stdout.log").write_bytes(b"ok")
    _send(platform, task)

    def crash(self: Orchestrator, attempt_id: UUID) -> None:
        raise SystemExit("crash after the result was recorded")

    monkeypatch.setattr(Orchestrator, "_import_attempt", crash)
    with pytest.raises(SystemExit):
        platform.orchestrator.tick()
    monkeypatch.undo()
    # The message was acknowledged; the result is kept on the attempt.
    assert platform.transport.read(["flowline:r:worker_core"], "orchestrator", 10, 0) == []
    with transaction(platform.ctx.sessions) as s:
        pending = s.scalars(
            select(TaskAttemptRow).where(TaskAttemptRow.pending_result.is_not(None))
        ).all()
        assert len(pending) == 1
    # A heartbeat not listing the attempt must not mark it interrupted meanwhile.
    platform.transport.send(
        "flowline:r:worker_core",
        encode_message(WorkerHeartbeatV1(worker_id="worker_core-1", engines=[], running=[])),
    )
    fresh = Orchestrator(
        sessions=platform.ctx.sessions,
        transport=platform.transport,
        config=platform.config,
        storage=platform.ctx.storage,
        staging_root=platform.root / "staging",
    )
    fresh.tick()
    attempt = _attempt(platform, job_id)
    assert attempt["status"] == "succeeded", attempt
    assert not staging.exists()


def test_storage_failure_fails_the_attempt_and_keeps_staging(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, task = _dispatched(platform)
    staging = _attempt_dir(platform, task)
    (staging / "logs" / "stdout.log").write_bytes(b"ok")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise StorageError("disk full")

    monkeypatch.setattr(platform.ctx.storage, "put_fd", broken)
    _send(platform, task)
    platform.orchestrator.tick()
    attempt = _attempt(platform, job_id)
    assert attempt["status"] == "failed"
    assert attempt["error"]["category"] == "storage_error"
    assert (staging / "logs" / "stdout.log").exists()  # kept for diagnosis
