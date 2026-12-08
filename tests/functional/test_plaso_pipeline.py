"""Plaso through the whole pipeline (ADR-0019): planning from the inventory, the
extracted tree as input, native outputs, statuses and failure handling.

The adapter and the run driver are the real ones; the Plaso tools are SYNTHETIC
stand-ins (tests/fixtures/fake_plaso) that produce no real forensic result: they
only list the files they were given. The real Plaso is tested by scripts/e2e.sh
on a known dataset. Archives are SYNTHETIC (tests.fixtures.archives).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flowline.core.config import CleanupPolicy
from tests.fixtures import archives as fx
from tests.platform import Platform

EVTX = b"ElfFile\x00" + b"\x00" * 120
NATIVE = {
    "timeline.plaso",
    "timeline.jsonl",
    "timeline.csv",
    "pinfo.json",
    "plaso_run.json",
    "stdout.log",
    "stderr.log",
}


def _manual_retention(platform: Platform) -> None:
    retention = platform.orchestrator.config.storage.retention
    object.__setattr__(retention, "work_cleanup", CleanupPolicy.MANUAL)


def _timeline_job(platform: Platform, tmp_path: Path, files: dict[str, bytes]) -> tuple[str, str]:
    case_id = platform.create_case()
    content = fx.zip_files(tmp_path / "c.zip", files).read_bytes()
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]], profile="timeline")
    platform.run()
    return job_id, evidence["id"]


def _plaso_task(platform: Platform, job_id: str) -> dict[str, Any]:
    return next(t for t in platform.job(job_id)["tasks"] if t["engine_id"] == "plaso")


def _artifacts(platform: Platform, job_id: str) -> dict[str, dict[str, Any]]:
    r = platform.client.get(f"/api/v1/jobs/{job_id}/artifacts", headers=platform.headers())
    assert r.status_code == 200, r.text
    return {
        a["storage_key"].rsplit("/", 1)[-1]: a for a in r.json() if "/plaso/" in a["storage_key"]
    }


def _content(platform: Platform, artifact: dict[str, Any]) -> bytes:
    r = platform.client.get(
        f"/api/v1/artifacts/{artifact['id']}/content", headers=platform.headers()
    )
    assert r.status_code == 200, r.text
    return r.content


def test_plaso_gets_the_whole_extracted_tree(platform: Platform, tmp_path: Path) -> None:
    """Recognized and unrecognized files alike reach Plaso, read from extracted/."""
    files = {"C/Windows/System32/winevt/Logs/System.evtx": EVTX, "notes/todo.txt": b"x"}
    job_id, evidence_id = _timeline_job(platform, tmp_path, files)
    job = platform.job(job_id)["job"]
    assert job["status"] == "succeeded", job
    plan = next(e for e in job["plan"] if e["engine_id"] == "plaso")
    assert "windows_evtx" in plan["reason"] and "1 unrecognized files" in plan["reason"]

    task = _plaso_task(platform, job_id)
    assert task["parameters"]["parsers"] == "!filestat"  # recorded with the task
    attempt = task["attempts"][0]
    assert attempt["status"] == "succeeded"
    assert attempt["engine_version"] == "plaso 0.0.0-synthetic (synthetic)"

    artifacts = _artifacts(platform, job_id)
    assert set(artifacts) == NATIVE
    lines = _content(platform, artifacts["timeline.jsonl"]).decode().splitlines()
    given = sorted(json.loads(line)["display_name"] for line in lines)
    assert len(given) == 2
    assert all(f"/extracted/{job['case_id']}/{evidence_id}/" in p for p in given)
    assert given[0].endswith("C/Windows/System32/winevt/Logs/System.evtx")
    assert given[1].endswith("notes/todo.txt")

    report = json.loads(_content(platform, artifacts["plaso_run.json"]))
    assert report["status"] == "success" and report["source_kind"] == "directory"
    assert [s["name"] for s in report["steps"]] == [
        "log2timeline",
        "pinfo",
        "psort_jsonl",
        "psort_csv",
    ]
    l2t = report["steps"][0]["argv"]
    assert l2t[l2t.index("--parsers") + 1] == "!filestat"
    assert report["counters"]["events_total"] == 2
    psort = report["steps"][2]["argv"]
    assert "--include_all" in psort  # no deduplication of the exported events
    assert psort[psort.index("--output_time_zone") + 1] == "UTC"


def test_non_archive_evidence_is_given_as_a_file(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"opaque bytes FlowLine does not classify", "blob.bin")
    job_id = platform.create_job(case_id, [evidence["id"]], profile="timeline")
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    artifacts = _artifacts(platform, job_id)
    report = json.loads(_content(platform, artifacts["plaso_run.json"]))
    assert report["source_kind"] == "file"
    line = json.loads(_content(platform, artifacts["timeline.jsonl"]).decode().splitlines()[0])
    assert line["display_name"].endswith(f"/evidence/{case_id}/{evidence['id']}/original")


def test_plaso_storage_file_is_read_only_after_extraction(
    platform: Platform, tmp_path: Path
) -> None:
    from flowline.plaso.run import run

    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_bytes(b"a")
    out, work = tmp_path / "out", tmp_path / "work"
    out.mkdir()
    work.mkdir()
    fake = Path(__file__).resolve().parent.parent / "fixtures" / "fake_plaso"
    status = run(
        {
            "source": str(source),
            "output_dir": str(out),
            "work_dir": str(work),
            "log2timeline": str(fake / "log2timeline.py"),
            "pinfo": str(fake / "pinfo.py"),
            "psort": str(fake / "psort.py"),
            "workers": 1,
            "process_memory_limit": 2**30,
            "worker_memory_limit": 2**30,
            "parsers": "!filestat",
            "exports": ["jsonl"],
        }
    )
    assert status == 0
    assert (out / "timeline.plaso").stat().st_mode & 0o222 == 0
    assert not (out / "timeline.csv").exists()  # export disabled


def test_log2timeline_failure_fails_the_task(platform: Platform, tmp_path: Path) -> None:
    job_id, _ = _timeline_job(platform, tmp_path, {"FAKE_PLASO_FAIL": b"x"})
    attempts = _plaso_task(platform, job_id)["attempts"]
    assert attempts[0]["status"] == "failed"
    messages = [e["message"] for e in attempts[0]["errors"]]
    assert any("log2timeline exited with code 1" in m for m in messages)
    # Integrity and ingest succeeded: the job is partial, never succeeded.
    assert platform.job(job_id)["job"]["status"] == "partial"
    # What was produced is kept: run report and captured output.
    assert {"plaso_run.json", "stderr.log"} <= set(_artifacts(platform, job_id))


def test_failed_export_makes_the_run_partial(platform: Platform, tmp_path: Path) -> None:
    job_id, _ = _timeline_job(platform, tmp_path, {"FAKE_PLASO_EXPORT_FAIL": b"x"})
    attempt = _plaso_task(platform, job_id)["attempts"][0]
    assert attempt["status"] == "partial"
    assert any("psort_jsonl exited with code 1" in e["message"] for e in attempt["errors"])
    assert platform.job(job_id)["job"]["status"] == "partial"
    assert "timeline.plaso" in _artifacts(platform, job_id)  # the storage file is kept


def test_plaso_warnings_are_reported(platform: Platform, tmp_path: Path) -> None:
    job_id, _ = _timeline_job(platform, tmp_path, {"FAKE_PLASO_WARN": b"x"})
    attempt = _plaso_task(platform, job_id)["attempts"][0]
    assert attempt["status"] == "succeeded"
    warning = next(e for e in attempt["errors"] if e["category"] == "partial_result")
    assert "3 extraction warnings" in warning["message"]


def test_retry_after_purge_fails_clearly(platform: Platform, tmp_path: Path) -> None:
    """The extracted files of a finished job may be purged; a later retry of the
    analysis cannot use them and says so, without dispatching anything."""
    _manual_retention(platform)
    job_id, evidence_id = _timeline_job(platform, tmp_path, {"FAKE_PLASO_FAIL": b"x"})
    assert platform.job(job_id)["job"]["status"] == "partial"
    inv = platform.client.get(
        f"/api/v1/evidence/{evidence_id}/inventory", headers=platform.headers()
    ).json()
    r = platform.client.post(
        f"/api/v1/extractions/{inv['extraction']['id']}/purge", headers=platform.headers()
    )
    assert r.status_code == 200, r.text
    r = platform.client.post(f"/api/v1/jobs/{job_id}/retry", headers=platform.headers())
    assert r.status_code == 200, r.text
    platform.run()
    task = _plaso_task(platform, job_id)
    assert task["status"] == "failed"
    assert "extracted files of this evidence item were removed" in task["status_reason"]
    assert len(task["attempts"]) == 1  # no new attempt was dispatched
    assert platform.job(job_id)["job"]["status"] == "partial"


def test_inventory_profile_does_not_run_plaso(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    content = fx.zip_files(tmp_path / "c.zip", {"a.txt": b"a"}).read_bytes()
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]], profile="inventory")
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    assert all(t["engine_id"] != "plaso" for t in platform.job(job_id)["tasks"])
