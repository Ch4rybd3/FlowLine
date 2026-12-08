"""End-to-end pipeline behaviour in one process (API + orchestrator + worker).

Covers the Phase 1 exit criteria: create/view a case, create/view a test job,
follow its asynchronous state, cancel it, and keep metadata across restarts.
"""

from __future__ import annotations

import hashlib
import io
import stat
import zipfile
from pathlib import Path

from flowline.database.session import make_engine, make_session_factory
from flowline.orchestration.service import Orchestrator
from tests.platform import Platform

CONTENT = b"synthetic evidence content\n" * 100


def _run(platform: Platform, worker, rounds: int = 6) -> None:  # type: ignore[no-untyped-def]
    """Drive the given core worker together with an ingest and a (synthetic) Plaso worker."""
    platform.run(
        worker,
        platform.make_worker("worker_ingest", "worker_ingest-run"),
        platform.make_worker("worker_plaso", "worker_plaso-run"),
        rounds=rounds,
    )


def test_integrity_job_succeeds_and_keeps_native_output(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT, "collect.zip")
    assert evidence["sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert evidence["declared_extension"] == ".zip"
    job_id = platform.create_job(case_id, [evidence["id"]])
    assert platform.job(job_id)["job"]["status"] == "pending"

    platform.orchestrator.tick()  # plan + dispatch
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "queued"
    # Pre-tasks are chained: ingest waits for the integrity check.
    assert [t["engine_id"] for t in detail["tasks"]] == ["integrity_check", "ingest"]
    assert [t["status"] for t in detail["tasks"]] == ["queued", "pending"]

    worker = platform.make_worker()
    _run(platform, worker)
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "succeeded", detail
    attempt = detail["tasks"][0]["attempts"][0]
    assert attempt["status"] == "succeeded"
    assert attempt["engine_version"].startswith("sha256sum")
    assert attempt["invocation"][0] == "/usr/bin/sha256sum"
    assert detail["job"]["started_at"] and detail["job"]["finished_at"]

    artifacts = platform.client.get(
        f"/api/v1/jobs/{job_id}/artifacts", headers=platform.headers()
    ).json()
    integrity_task = detail["tasks"][0]["id"]
    kinds = sorted(
        (a["kind"], a["storage_key"].rsplit("/", 1)[-1])
        for a in artifacts
        if a["task_id"] == integrity_task
    )
    assert kinds == [("log", "stderr.log"), ("log", "stdout.log")]
    stdout = next(
        a
        for a in artifacts
        if a["storage_key"].endswith("stdout.log") and a["task_id"] == integrity_task
    )
    r = platform.client.get(f"/api/v1/artifacts/{stdout['id']}/content", headers=platform.headers())
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment")
    assert hashlib.sha256(CONTENT).hexdigest() in r.text
    assert hashlib.sha256(r.content).hexdigest() == stdout["sha256"]
    # Staging is emptied once outputs are stored.
    assert not any((platform.root / "staging" / "worker_core").rglob("*.log"))


def test_evidence_is_stored_read_only_and_unchanged(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    path = platform.root / "store" / evidence["storage_key"]
    assert path.read_bytes() == CONTENT
    assert stat.S_IMODE(path.stat().st_mode) == 0o440


def test_tampered_evidence_fails_integrity(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    path = platform.root / "store" / evidence["storage_key"]
    path.chmod(0o640)
    path.write_bytes(CONTENT + b"tampered")
    job_id = platform.create_job(case_id, [evidence["id"]])
    _run(platform, platform.make_worker())
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "failed"
    error = detail["tasks"][0]["attempts"][0]["error"]
    assert error["category"] == "integrity_error"


def test_profile_with_unavailable_engines_is_partial_not_succeeded(platform: Platform) -> None:
    """Unavailable engines make the job partial only when the inventory holds artifacts
    they would have processed (SYNTHETIC archive with an EVTX signature). Plaso runs
    (synthetic tools) on the extracted tree."""
    case_id = platform.create_case()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("C/Windows/System32/winevt/Logs/Security.evtx", b"ElfFile\x00" + b"\x00" * 64)
    evidence = platform.upload(case_id, archive.getvalue(), "collection.zip")
    job_id = platform.create_job(case_id, [evidence["id"]], profile="standard")
    _run(platform, platform.make_worker())
    job = platform.job(job_id)["job"]
    assert job["status"] == "partial"
    assert "engines unavailable" in job["status_reason"]
    by_engine = {e["engine_id"]: e for e in job["plan"] if e["stage"] == "analysis"}
    assert by_engine["plaso"]["status"] == "scheduled"
    assert "windows_evtx" in by_engine["plaso"]["reason"]
    assert by_engine["evtxecmd"]["status"] == "unavailable"
    assert "windows_evtx" in by_engine["evtxecmd"]["reason"]
    assert by_engine["webhistory"]["status"] == "not_applicable"


def test_unrecognized_file_goes_to_plaso_only(platform: Platform) -> None:
    """A file FlowLine does not classify is reported as unrecognized and given to Plaso,
    which recognizes its inputs itself (ADR-0019); the other engines do not apply."""
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]], profile="standard")
    _run(platform, platform.make_worker())
    job = platform.job(job_id)["job"]
    assert job["status"] == "succeeded", job
    by_engine = {e["engine_id"]: e for e in job["plan"] if e["stage"] == "analysis"}
    assert by_engine["plaso"]["status"] == "scheduled"
    assert "1 unrecognized files" in by_engine["plaso"]["reason"]
    assert by_engine["evtxecmd"]["status"] == "not_applicable"
    assert by_engine["webhistory"]["status"] == "not_applicable"


def test_cancel_queued_job_never_reaches_worker(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    assert platform.job(job_id)["job"]["status"] == "queued"
    r = platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    assert r.status_code == 200
    assert r.json()["status"] == "cancel_requested"
    platform.orchestrator.tick()
    worker = platform.make_worker()
    assert worker.tick() == 0  # message removed from the queue
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "cancelled"
    assert detail["tasks"][0]["attempts"][0]["status"] == "cancelled"


def test_cancel_pending_job_before_planning(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    r = platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    assert r.json()["status"] == "cancelled"
    platform.orchestrator.tick()
    assert platform.job(job_id)["tasks"] == []
    again = platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    assert again.status_code == 409


def test_cancel_running_attempt_through_notification(platform: Platform) -> None:
    """A delivered message cannot be withdrawn: the worker is notified instead."""
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    worker = platform.make_worker()
    # Simulate delivery to a worker that has not started executing yet.
    deliveries = platform.transport.read(["flowline:q:worker_core"], "worker_core-1", 1, 0)
    platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    platform.orchestrator.tick()  # publishes the cancellation
    worker._poll_notifications()
    worker.handle(deliveries[0])
    _run(platform, worker)
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "cancelled"


def test_retry_creates_new_attempt_and_keeps_previous(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    path = platform.root / "store" / evidence["storage_key"]
    path.chmod(0o640)
    path.write_bytes(b"tampered")
    job_id = platform.create_job(case_id, [evidence["id"]])
    worker = platform.make_worker()
    _run(platform, worker)
    assert platform.job(job_id)["job"]["status"] == "failed"
    path.write_bytes(CONTENT)  # evidence restored
    r = platform.client.post(f"/api/v1/jobs/{job_id}/retry", headers=platform.headers())
    assert r.status_code == 200, r.text
    _run(platform, worker)
    detail = platform.job(job_id)
    attempts = detail["tasks"][0]["attempts"]
    assert [a["status"] for a in attempts] == ["failed", "succeeded"]
    assert detail["tasks"][1]["status"] == "succeeded"  # ingest ran after the retry
    assert detail["job"]["status"] == "succeeded"
    keys = [
        a["storage_key"]
        for a in platform.client.get(
            f"/api/v1/jobs/{job_id}/artifacts", headers=platform.headers()
        ).json()
    ]
    assert any("/attempt-1/" in k for k in keys) and any("/attempt-2/" in k for k in keys)


def test_retry_refused_when_running_or_max_attempts(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    r = platform.client.post(f"/api/v1/jobs/{job_id}/retry", headers=platform.headers())
    assert r.status_code == 409


def test_metadata_survives_restart(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    _run(platform, platform.make_worker())
    # "Restart": brand-new engine, sessions and orchestrator on the same database.
    engine = make_engine(f"sqlite:///{platform.root / 'flowline.db'}")
    platform.ctx.engine = engine
    platform.ctx.sessions = make_session_factory(engine)
    assert (
        platform.client.get(f"/api/v1/cases/{case_id}", headers=platform.headers()).status_code
        == 200
    )
    assert platform.job(job_id)["job"]["status"] == "succeeded"


def test_lost_dispatch_after_queue_restart_is_interrupted(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    platform.transport.entries.clear()  # queue restarted without persistence
    fresh = Orchestrator(
        sessions=platform.ctx.sessions,
        transport=platform.transport,
        config=platform.config,
        storage=platform.ctx.storage,
        staging_root=platform.root / "staging",
    )
    fresh.startup()
    fresh.tick()
    detail = platform.job(job_id)
    attempt = detail["tasks"][0]["attempts"][0]
    assert attempt["status"] == "failed"
    assert attempt["error"]["category"] == "interrupted"
    assert detail["job"]["status"] == "failed"


def test_worker_crash_during_attempt_is_reported(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    platform.transport.read(["flowline:q:worker_core"], "worker_core-1", 1, 0)  # then "crash"
    restarted = platform.make_worker()
    assert restarted.recover() == 1
    platform.orchestrator.tick()
    attempt = platform.job(job_id)["tasks"][0]["attempts"][0]
    assert attempt["error"]["category"] == "interrupted"


def test_result_from_wrong_worker_is_ignored(platform: Platform) -> None:
    from datetime import UTC, datetime
    from uuid import UUID

    from flowline.core.messages import TaskResultV1, encode_message

    case_id = platform.create_case()
    evidence = platform.upload(case_id, CONTENT)
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.orchestrator.tick()
    task = platform.job(job_id)["tasks"][0]
    forged = TaskResultV1(
        task_id=UUID(task["id"]),
        attempt=1,
        engine_id="integrity_check",
        engine_version="x",
        status="success",
        exit_code=0,
        started_at=datetime.now(UTC),
        finished_at=datetime.now(UTC),
        invocation=[],
        worker_id="evil",
    )
    # A compromised worker can only write its own result stream.
    platform.orchestrator.workers.append("worker_plaso")
    platform.transport.send("flowline:r:worker_plaso", encode_message(forged))
    platform.orchestrator.tick()
    assert platform.job(job_id)["tasks"][0]["status"] == "queued"


def test_engines_endpoint_reports_worker_health(platform: Platform) -> None:
    worker = platform.make_worker()
    worker.tick()
    platform.orchestrator.tick()
    data = platform.client.get("/api/v1/engines", headers=platform.headers()).json()
    integrity = next(e for e in data["engines"] if e["id"] == "integrity_check")
    assert integrity["enabled"] and integrity["reported"][0]["available"]
    plaso = next(e for e in data["engines"] if e["id"] == "plaso")
    assert plaso["integration_status"] == "integrated" and plaso["enabled"]
    assert plaso["reported"] == []  # no Plaso worker has reported yet
    evtx = next(e for e in data["engines"] if e["id"] == "evtxecmd")
    assert evtx["integration_status"] == "planned" and not evtx["enabled"]
    assert data["workers"][0]["online"]
    platform.make_worker("worker_plaso").tick()
    platform.orchestrator.tick()
    data = platform.client.get("/api/v1/engines", headers=platform.headers()).json()
    plaso = next(e for e in data["engines"] if e["id"] == "plaso")
    assert plaso["reported"][0]["available"]
    assert plaso["reported"][0]["version"] == "plaso 0.0.0-synthetic (synthetic)"


def test_worker_and_orchestrator_survive_queue_errors(platform: Platform, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Queue errors (not started, restarted) are retried instead of crashing the loop."""
    from flowline.transport.base import TransportError

    worker = platform.make_worker()
    calls = {"n": 0}
    original = platform.transport.read

    def flaky_read(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransportError("NOGROUP")
        worker.stop_requested = True
        return original(*args, **kwargs)

    monkeypatch.setattr(platform.transport, "read", flaky_read)
    worker.run_forever(block_ms=0, retry_seconds=0)
    assert calls["n"] == 2

    startups = {"n": 0}
    orchestrator = platform.orchestrator
    original_startup = orchestrator.startup

    def flaky_startup() -> None:
        startups["n"] += 1
        if startups["n"] == 1:
            raise TransportError("connection refused")
        original_startup()
        orchestrator.stop_requested = True

    monkeypatch.setattr(orchestrator, "startup", flaky_startup)
    monkeypatch.setattr(platform.transport, "read", original)
    orchestrator.run_forever()
    assert startups["n"] == 2
