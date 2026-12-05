"""Single-use archive secrets (queue and worker) and extraction storage."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

import pytest

from flowline.core.errors import StorageError
from flowline.storage.local import LocalStorage
from flowline.transport.base import TransportError, secret_key
from flowline.transport.memory import MemoryTransport
from tests.fixtures import archives as fx
from tests.platform import Platform

pytestmark = pytest.mark.security

REF = "sec_" + "A" * 43


def test_secret_is_single_use() -> None:
    transport = MemoryTransport()
    transport.put_secret(REF, b"pw", 60)
    with pytest.raises(TransportError):
        transport.put_secret(REF, b"other", 60)  # never overwritten
    assert transport.take_secret(REF) == b"pw"
    assert transport.take_secret(REF) is None


def test_secret_expires() -> None:
    transport = MemoryTransport()
    transport.put_secret(REF, b"pw", 0)
    assert transport.take_secret(REF) is None


@pytest.mark.parametrize("ref", ["", "sec_short", "flowline:q:worker", "sec_" + "A" * 31 + "*"])
def test_secret_reference_is_validated(ref: str) -> None:
    with pytest.raises(ValueError):
        secret_key(ref)


def test_expired_secret_fails_without_retry(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    content = fx.aes_zip(tmp_path / "e.zip", {"a.txt": b"a"}).read_bytes()
    evidence = platform.upload(case_id, content, "e.zip")
    r = platform.client.post(
        f"/api/v1/cases/{case_id}/jobs",
        json={
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {evidence["id"]: fx.PASSWORD},
        },
        headers=platform.headers(),
    )
    job_id = r.json()["id"]
    platform.transport.secrets.clear()  # expired in the queue
    platform.run()
    ingest = next(t for t in platform.job(job_id)["tasks"] if t["engine_id"] == "ingest")
    assert len(ingest["attempts"]) == 1
    assert ingest["attempts"][0]["error"]["category"] == "missing_secret"


def test_worker_deletes_the_secret_file(platform: Platform, tmp_path: Path) -> None:
    case_id = platform.create_case()
    content = fx.aes_zip(tmp_path / "e.zip", {"a.txt": b"a"}).read_bytes()
    evidence = platform.upload(case_id, content, "e.zip")
    platform.client.post(
        f"/api/v1/cases/{case_id}/jobs",
        json={
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {evidence["id"]: fx.PASSWORD},
        },
        headers=platform.headers(),
    )
    platform.run()
    secret_dir = platform.root / "secrets-tmpfs"
    assert secret_dir.is_dir() and list(secret_dir.iterdir()) == []
    assert stat.S_IMODE(secret_dir.stat().st_mode) == 0o700


def test_queue_unavailable_refuses_the_job_without_leaking(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: object, **kwargs: object) -> None:
        raise TransportError("connection refused")

    monkeypatch.setattr(platform.transport, "put_secret", down)
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"x")
    r = platform.client.post(
        f"/api/v1/cases/{case_id}/jobs",
        json={
            "evidence_ids": [evidence["id"]],
            "profile": "inventory",
            "archive_passwords": {evidence["id"]: fx.PASSWORD},
        },
        headers=platform.headers(),
    )
    assert r.status_code == 503
    assert fx.PASSWORD not in r.text
    jobs = platform.client.get(f"/api/v1/cases/{case_id}/jobs", headers=platform.headers())
    assert jobs.json()["total"] == 0


# ---- storage --------------------------------------------------------------------------


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "store"
    root.mkdir()
    return LocalStorage(root)


def _fd(path: Path, data: bytes) -> int:
    path.write_bytes(data)
    return os.open(path, os.O_RDONLY)


def test_put_fd_copies_and_hashes(storage: LocalStorage, tmp_path: Path) -> None:
    src = tmp_path / "src"
    fd = _fd(src, b"payload" * 100)
    try:
        stored, head = storage.put_fd("extracted/a/b.txt", fd)
    finally:
        os.close(fd)
    assert stored.sha256 == hashlib.sha256(b"payload" * 100).hexdigest()
    assert head == (b"payload" * 100)[:64]
    dest = storage.root / "extracted/a/b.txt"
    assert stat.S_IMODE(dest.stat().st_mode) == 0o440
    assert dest.stat().st_ino != src.stat().st_ino  # a copy, never a link


def test_put_fd_is_idempotent_only_for_identical_content(
    storage: LocalStorage, tmp_path: Path
) -> None:
    for data in (b"same", b"same"):
        fd = _fd(tmp_path / "s", data)
        try:
            storage.put_fd("extracted/x", fd)
        finally:
            os.close(fd)
    fd = _fd(tmp_path / "s", b"different")
    try:
        with pytest.raises(StorageError):
            storage.put_fd("extracted/x", fd)
    finally:
        os.close(fd)


def test_put_fd_refuses_non_regular_files(storage: LocalStorage, tmp_path: Path) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(StorageError):
            storage.put_fd("extracted/dir", fd)
    finally:
        os.close(fd)


def test_remove_tree_only_under_extracted(storage: LocalStorage, tmp_path: Path) -> None:
    storage.put_file("evidence/c/e.bin", _write(tmp_path / "e", b"evidence"))
    for prefix in ("evidence/c", "extracted", "extracted/", "results/x", "extracted/../evidence"):
        with pytest.raises((StorageError, ValueError)):
            storage.remove_tree(prefix)
    assert (storage.root / "evidence/c/e.bin").exists()


def test_remove_tree_does_not_follow_links(storage: LocalStorage, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    storage.put_file("extracted/c/e/t/attempt-1/a.txt", _write(tmp_path / "a", b"a"))
    (storage.root / "extracted/c/e/t/attempt-1/link").symlink_to(outside)
    assert storage.remove_tree("extracted/c/e/t/attempt-1") >= 1
    assert (outside / "keep.txt").read_bytes() == b"keep"
    assert not (storage.root / "extracted/c/e/t/attempt-1").exists()
    assert storage.remove_tree("extracted/c/e/t/attempt-1") == 0


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
