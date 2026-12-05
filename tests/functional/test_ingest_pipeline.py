"""Ingestion through the whole pipeline: upload, pre-tasks, extraction import,
inventory, family classification, analysis planning, passwords and retention.

All archives are SYNTHETIC, built by ``tests.fixtures.archives``. No real engine
output is simulated: the ingest engine actually runs (in a subprocess).
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from flowline.auth.tokens import Scope
from flowline.core.config import CleanupPolicy
from tests.fixtures import archives as fx
from tests.platform import Platform

EVTX = b"ElfFile\x00" + b"\x00" * 120
UNKNOWN = b"some notes nobody parses\n"


def _manual_retention(platform: Platform) -> None:
    # The configuration is frozen: override it for this test only.
    retention = platform.orchestrator.config.storage.retention
    object.__setattr__(retention, "work_cleanup", CleanupPolicy.MANUAL)


def _archive(tmp_path: Path, files: dict[str, bytes], name: str = "collection.zip") -> bytes:
    return fx.zip_files(tmp_path / name, files).read_bytes()


def _inventory(platform: Platform, evidence_id: str, **params: Any) -> dict[str, Any]:
    r = platform.client.get(
        f"/api/v1/evidence/{evidence_id}/inventory", params=params, headers=platform.headers()
    )
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _create_job(platform: Platform, case_id: str, body: dict[str, Any]) -> Any:
    return platform.client.post(
        f"/api/v1/cases/{case_id}/jobs", json=body, headers=platform.headers()
    )


def _tasks(platform: Platform, job_id: str) -> dict[str, dict[str, Any]]:
    return {t["engine_id"]: t for t in platform.job(job_id)["tasks"]}


def test_archive_is_extracted_inventoried_and_classified(
    platform: Platform, tmp_path: Path
) -> None:
    _manual_retention(platform)
    case_id = platform.create_case()
    content = _archive(
        tmp_path,
        {"C/Windows/System32/winevt/Logs/System.evtx": EVTX, "notes/readme.txt": UNKNOWN},
    )
    evidence = platform.upload(case_id, content, "collection.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()

    detail = platform.job(job_id)
    assert detail["job"]["status"] == "succeeded", detail
    tasks = _tasks(platform, job_id)
    assert tasks["ingest"]["depends_on"] == [tasks["integrity_check"]["id"]]

    shown = platform.client.get(
        f"/api/v1/evidence/{evidence['id']}", headers=platform.headers()
    ).json()
    assert shown["kind"] == "archive" and shown["detected_format"] == "zip"
    assert shown["format_mismatch"] is False

    inv = _inventory(platform, evidence["id"])
    extraction = inv["extraction"]
    assert extraction["status"] == "success"
    assert extraction["files_stored"] == 2
    assert extraction["family_counts"] == {"windows_evtx": 1}
    assert extraction["unrecognized_files"] == 1
    assert extraction["content_available"] is True
    by_path = {i["path"]: i for i in inv["items"]}
    evtx = by_path["C/Windows/System32/winevt/Logs/System.evtx"]
    assert evtx["families"] == ["windows_evtx"] and not evtx["unrecognized"]
    assert evtx["sha256"] == hashlib.sha256(EVTX).hexdigest()
    readme = by_path["notes/readme.txt"]
    assert readme["unrecognized"] and readme["families"] == []

    only_unknown = _inventory(platform, evidence["id"], unrecognized="true")
    assert [i["path"] for i in only_unknown["items"]] == ["notes/readme.txt"]
    only_evtx = _inventory(platform, evidence["id"], family="windows_evtx")
    assert only_evtx["total"] == 1

    r = platform.client.get(f"/api/v1/inventory/{evtx['id']}/content", headers=platform.headers())
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.content == EVTX

    # Native ingest outputs are kept as artifacts of the ingest task.
    artifacts = platform.client.get(
        f"/api/v1/jobs/{job_id}/artifacts", headers=platform.headers()
    ).json()
    names = {
        a["storage_key"].rsplit("/", 1)[-1]
        for a in artifacts
        if a["task_id"] == tasks["ingest"]["id"]
    }
    assert {"ingest.json", "inventory.jsonl"} <= names
    # Staging of both workers is emptied.
    assert not any(p.is_file() for p in (platform.root / "staging").rglob("*"))


def test_signature_must_match_for_a_family(platform: Platform, tmp_path: Path) -> None:
    """A path matching an artifact family without its signature is not routed."""
    case_id = platform.create_case()
    content = _archive(tmp_path, {"Logs/Fake.evtx": b"not an event log"})
    evidence = platform.upload(case_id, content, "c.zip")
    platform.create_job(case_id, [evidence["id"]])
    platform.run()
    item = _inventory(platform, evidence["id"])["items"][0]
    assert item["families"] == [] and item["unrecognized"]
    assert "signature differs" in item["note"]


def test_non_archive_evidence_is_one_inventory_item(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"plain bytes\n" * 10, "blob.bin")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    inv = _inventory(platform, evidence["id"])
    assert inv["total"] == 1
    item = inv["items"][0]
    assert item["path"] is None and item["sha256"] == evidence["sha256"]
    assert item["unrecognized"] is True
    assert "not an archive" in item["reason"]


def test_declared_kind_is_kept_and_mismatch_reported(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    content = _archive(tmp_path, {"a.txt": b"a"})
    r = platform.client.post(
        f"/api/v1/cases/{case_id}/evidence",
        params={"filename": "image.raw", "kind": "memory_image"},
        content=content,
        headers={**platform.headers(), "Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 201, r.text
    evidence = r.json()
    assert evidence["declared_kind"] == "memory_image"
    platform.create_job(case_id, [evidence["id"]])
    platform.run()
    shown = platform.client.get(
        f"/api/v1/evidence/{evidence['id']}", headers=platform.headers()
    ).json()
    assert shown["kind"] == "archive" and shown["declared_kind"] == "memory_image"
    assert shown["format_mismatch"] is True


def test_hostile_archive_is_partial_and_traversal_refused(
    platform: Platform, tmp_path: Path
) -> None:
    case_id = platform.create_case()
    content = _archive(tmp_path, {"../../escape.txt": b"x", "ok.txt": b"fine"})
    evidence = platform.upload(case_id, content, "evil.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert not (platform.root / "escape.txt").exists()
    assert not any(p.name == "escape.txt" for p in platform.root.rglob("*"))
    assert platform.job(job_id)["job"]["status"] == "partial"
    inv = _inventory(platform, evidence["id"])
    statuses = sorted(i["status"] for i in inv["items"])
    assert "extracted" in statuses and len(statuses) == 2
    refused = next(i for i in inv["items"] if i["status"] != "extracted")
    assert refused["path"] is None and refused["reason"]


def test_encrypted_archive_with_password(
    platform: Platform, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    case_id = platform.create_case()
    content = fx.aes_zip(tmp_path / "enc.zip", {"Logs/Security.evtx": EVTX}).read_bytes()
    evidence = platform.upload(case_id, content, "enc.zip")
    r = _create_job(
        platform,
        case_id,
        {
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {evidence["id"]: fx.PASSWORD},
        },
    )
    assert r.status_code == 201, r.text
    assert fx.PASSWORD not in r.text
    job_id = r.json()["id"]
    assert len(platform.transport.secrets) == 1
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded", platform.job(job_id)
    inv = _inventory(platform, evidence["id"])
    assert inv["extraction"]["encrypted"] is True
    assert inv["extraction"]["family_counts"] == {"windows_evtx": 1}
    # The secret was consumed and leaves no trace.
    assert platform.transport.secrets == {}
    _assert_no_password_anywhere(platform, caplog)


def _assert_no_password_anywhere(platform: Platform, caplog: pytest.LogCaptureFixture) -> None:
    needle = fx.PASSWORD.encode()
    assert needle not in (platform.root / "flowline.db").read_bytes()
    assert fx.PASSWORD not in caplog.text
    for path in platform.root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            assert needle not in path.read_bytes(), path
    audit = platform.client.get("/api/v1/audit", headers=platform.headers()).text
    assert fx.PASSWORD not in audit


def test_missing_password_fails_then_retry_with_password(
    platform: Platform, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    case_id = platform.create_case()
    content = fx.aes_zip(tmp_path / "enc.zip", {"Logs/Security.evtx": EVTX}).read_bytes()
    evidence = platform.upload(case_id, content, "enc.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    detail = platform.job(job_id)
    # Integrity succeeded, extraction failed: the job is partial, never succeeded.
    assert detail["job"]["status"] == "partial", detail
    ingest = _tasks(platform, job_id)["ingest"]
    assert len(ingest["attempts"]) == 1  # not retried automatically
    assert ingest["attempts"][0]["error"]["category"] == "missing_secret"

    wrong = platform.client.post(
        f"/api/v1/jobs/{job_id}/retry",
        json={"archive_passwords": {evidence["id"]: "not-the-password"}},
        headers=platform.headers(),
    )
    assert wrong.status_code == 200, wrong.text
    platform.run()
    ingest = _tasks(platform, job_id)["ingest"]
    assert ingest["attempts"][-1]["error"]["category"] == "wrong_secret"

    good = platform.client.post(
        f"/api/v1/jobs/{job_id}/retry",
        json={"archive_passwords": {evidence["id"]: fx.PASSWORD}},
        headers=platform.headers(),
    )
    assert good.status_code == 200, good.text
    platform.run()
    detail = platform.job(job_id)
    assert detail["job"]["status"] == "succeeded", detail
    assert [a["status"] for a in _tasks(platform, job_id)["ingest"]["attempts"]] == [
        "failed",
        "failed",
        "succeeded",
    ]
    assert _inventory(platform, evidence["id"])["extraction"]["attempt_number"] == 3
    _assert_no_password_anywhere(platform, caplog)


def test_password_for_unknown_evidence_is_refused(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"x")
    r = _create_job(
        platform,
        case_id,
        {
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {"00000000-0000-0000-0000-000000000001": "pw"},
        },
    )
    assert r.status_code == 422
    assert "pw" not in r.json()["error"]["message"]
    assert platform.transport.secrets == {}


def test_cancel_drops_unused_password(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"x")
    r = _create_job(
        platform,
        case_id,
        {
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {evidence["id"]: fx.PASSWORD},
        },
    )
    job_id = r.json()["id"]
    platform.orchestrator.tick()  # planned; the secret now belongs to the ingest task
    assert len(platform.transport.secrets) == 1
    cancel = platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    assert cancel.status_code == 200
    assert platform.transport.secrets == {}
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "cancelled"


def test_retention_removes_extracted_files_and_keeps_inventory(
    platform: Platform, tmp_path: Path
) -> None:
    case_id = platform.create_case()
    content = _archive(tmp_path, {"Logs/System.evtx": EVTX})
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    inv = _inventory(platform, evidence["id"])
    assert inv["extraction"]["cleaned_at"] is not None
    assert inv["extraction"]["content_available"] is False
    item = inv["items"][0]
    assert item["sha256"] == hashlib.sha256(EVTX).hexdigest()
    assert item["content_available"] is False
    assert not (platform.root / "store" / "extracted").exists() or not any(
        p.is_file() for p in (platform.root / "store" / "extracted").rglob("*")
    )
    r = platform.client.get(f"/api/v1/inventory/{item['id']}/content", headers=platform.headers())
    assert r.status_code == 404
    # The evidence itself is never removed.
    assert (platform.root / "store" / evidence["storage_key"]).read_bytes() == content


def test_failed_job_keeps_extracted_files_for_diagnosis(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    content = _archive(tmp_path, {"../bad": b"x", "ok.txt": b"fine"})
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "partial"
    assert _inventory(platform, evidence["id"])["extraction"]["content_available"] is True


def test_purge_removes_extracted_files_of_a_finished_job(
    platform: Platform, tmp_path: Path
) -> None:
    case_id = platform.create_case()
    content = _archive(tmp_path, {"../bad": b"x", "ok.txt": b"fine"})
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "partial"  # kept for diagnosis
    extraction = _inventory(platform, evidence["id"])["extraction"]
    assert extraction["content_available"]

    reader = platform.token(Scope.WRITE)
    denied = platform.client.post(
        f"/api/v1/extractions/{extraction['id']}/purge",
        headers={"Authorization": f"Bearer {reader}"},
    )
    assert denied.status_code == 403
    r = platform.client.post(
        f"/api/v1/extractions/{extraction['id']}/purge", headers=platform.headers()
    )
    assert r.status_code == 200, r.text
    assert r.json()["content_available"] is False and r.json()["cleaned_at"]
    assert not any(p.is_file() for p in (platform.root / "store" / "extracted").rglob("*"))
    inv = _inventory(platform, evidence["id"])
    assert inv["total"] == 2 and all(not i["content_available"] for i in inv["items"])
    assert (platform.root / "store" / evidence["storage_key"]).read_bytes() == content
    audit = platform.client.get("/api/v1/audit", headers=platform.headers()).json()
    assert any(e["action"] == "extraction.purge" for e in audit)
    again = platform.client.post(
        f"/api/v1/extractions/{extraction['id']}/purge", headers=platform.headers()
    )
    assert again.status_code == 200  # idempotent


def test_purge_refused_while_job_runs(platform: Platform, tmp_path: Path) -> None:
    from sqlalchemy import select

    from flowline.database.session import transaction
    from flowline.database.tables import ExtractionRow, JobRow

    _manual_retention(platform)
    case_id = platform.create_case()
    evidence = platform.upload(case_id, _archive(tmp_path, {"a.txt": b"a"}), "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    with transaction(platform.ctx.sessions) as s:
        job = s.get(JobRow, UUID(job_id))
        assert job is not None
        job.status = "running"  # simulate a job still using its extraction
        extraction_id = s.scalars(select(ExtractionRow.id)).one()
    r = platform.client.post(
        f"/api/v1/extractions/{extraction_id}/purge", headers=platform.headers()
    )
    assert r.status_code == 409
