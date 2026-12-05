"""Contract of the ingest adapter (engine integration contract, AGENTS.md §6)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from flowline.core.config import load_config
from flowline.engines.contract import (
    ARCHIVE_PASSWORD_SECRET,
    EngineInputError,
    EngineStatus,
    ExecutionContext,
)
from flowline.engines.ingest import IngestAdapter
from flowline.security.process import ProcessRunner
from tests.conftest import CONFIG_DIR
from tests.fixtures import archives as fx

pytestmark = pytest.mark.security

RUNNER = ProcessRunner(kill_grace_seconds=1)


@pytest.fixture
def adapter() -> IngestAdapter:
    return IngestAdapter(load_config(CONFIG_DIR).security.archive)


def _ctx(tmp_path: Path, inputs: tuple[Path, ...], **extra: object) -> ExecutionContext:
    dirs = {}
    for name in ("work", "out", "logs"):
        dirs[name] = tmp_path / name
        dirs[name].mkdir()
    params: dict[str, object] = dict(
        task_id="t1",
        attempt=1,
        input_paths=inputs,
        work_dir=dirs["work"],
        output_dir=dirs["out"],
        log_dir=dirs["logs"],
        timeout_seconds=60,
    )
    params.update(extra)
    return ExecutionContext(**params)  # type: ignore[arg-type]


def test_version_and_capabilities(adapter: IngestAdapter) -> None:
    version = adapter.detect_version()
    assert version is not None and "py7zr" in version and "libmagic" in version
    caps = adapter.capabilities()
    assert set(caps.produces) == {"native", "extraction"}
    assert adapter.output_trees() == {"extracted": "extraction"}
    assert adapter.health().available


def test_extracts_and_keeps_native_reports(adapter: IngestAdapter, tmp_path: Path) -> None:
    archive = fx.zip_files(tmp_path / "c.zip", {"a/b.txt": b"b"})
    result = adapter.execute(_ctx(tmp_path, (archive,)), RUNNER)
    assert result.status is EngineStatus.SUCCESS, result.errors
    native = {o.relative_path for o in result.outputs}
    assert {"ingest.json", "inventory.jsonl"} <= native
    assert not any(p.startswith("extracted/") for p in native)  # tree, not outputs
    assert [t.relative_dir for t in result.trees] == ["extracted"]
    assert (tmp_path / "out" / "extracted" / "a" / "b.txt").read_bytes() == b"b"


def test_password_never_in_argv_and_secret_file_consumed(
    adapter: IngestAdapter, tmp_path: Path
) -> None:
    archive = fx.aes_zip(tmp_path / "e.zip", {"a.txt": b"a"})
    secret = tmp_path / "secret"
    fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, fx.PASSWORD.encode())
    os.close(fd)
    ctx = _ctx(tmp_path, (archive,), secret_files={ARCHIVE_PASSWORD_SECRET: secret})
    result = adapter.execute(ctx, RUNNER)
    assert result.status is EngineStatus.SUCCESS, result.errors
    assert not any(fx.PASSWORD in arg for arg in result.invocation)
    for log in (result.stdout_path, result.stderr_path):
        assert log is not None and fx.PASSWORD.encode() not in log.read_bytes()
    assert not secret.exists()
    spec = next((tmp_path / "work").glob("*.json"))
    assert stat.S_IMODE(spec.stat().st_mode) == 0o600
    assert fx.PASSWORD.encode() not in spec.read_bytes()


def test_only_one_regular_input(adapter: IngestAdapter, tmp_path: Path) -> None:
    a = tmp_path / "a"
    a.write_bytes(b"a")
    with pytest.raises(EngineInputError):
        adapter.validate_inputs(_ctx(tmp_path, (a, a)))


def test_unknown_secret_is_refused(adapter: IngestAdapter, tmp_path: Path) -> None:
    a = tmp_path / "a"
    a.write_bytes(b"a")
    with pytest.raises(EngineInputError):
        adapter.validate_inputs(_ctx(tmp_path, (a,), secret_files={"api_key": a}))


def test_garbage_is_success_without_extraction(adapter: IngestAdapter, tmp_path: Path) -> None:
    blob = tmp_path / "blob.bin"
    blob.write_bytes(os.urandom(4096))
    result = adapter.execute(_ctx(tmp_path, (blob,)), RUNNER)
    assert result.status is EngineStatus.SUCCESS, result.errors
    assert result.trees == ()
