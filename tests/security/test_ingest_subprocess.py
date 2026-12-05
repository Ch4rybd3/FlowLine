"""The extraction subprocess entry point, run exactly as the adapter runs it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from flowline.core.inventory import REPORT_FILE
from tests.fixtures import archives as fx
from tests.security.test_ingest_extraction import LIMITS

pytestmark = pytest.mark.security


def _spec(tmp_path: Path, source: Path, **extra: object) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "evidence_path": str(source),
                "output_dir": str(out),
                "display_name": source.name,
                **LIMITS,
                **extra,
            }
        )
    )
    return spec


def _run(spec: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", "-m", "flowline.ingest.run", str(spec)],
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": os.defpath},
        check=False,
    )


def test_exit_codes_and_report(tmp_path: Path) -> None:
    source = fx.zip_files(tmp_path / "a.zip", {"ok": b"1", "../bad": b"2"})
    spec = _spec(tmp_path, source)
    proc = _run(spec)
    assert proc.returncode == 10, proc.stderr  # partial
    report = json.loads((tmp_path / "out" / REPORT_FILE).read_text())
    assert report["type"] == "ingest.report" and report["status"] == "partial"


def test_secret_file_consumed_and_not_echoed(tmp_path: Path) -> None:
    source = fx.aes_zip(tmp_path / "e.zip", {"s": b"x"})
    secret = tmp_path / "pw"
    fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, fx.PASSWORD.encode())
    os.close(fd)
    proc = _run(_spec(tmp_path, source, secret_file=str(secret)))
    assert proc.returncode == 0, proc.stderr
    assert not secret.exists()
    assert fx.PASSWORD not in proc.stdout + proc.stderr


def test_secret_file_symlink_refused(tmp_path: Path) -> None:
    source = fx.aes_zip(tmp_path / "e.zip", {"s": b"x"})
    target = tmp_path / "target"
    target.write_text("not a secret")
    link = tmp_path / "pw"
    link.symlink_to(target)
    proc = _run(_spec(tmp_path, source, secret_file=str(link)))
    assert proc.returncode != 0
    assert target.exists()


@pytest.mark.parametrize("content", ["{}", "not json", '{"evidence_path": "/x", "extra": 1}'])
def test_invalid_spec(tmp_path: Path, content: str) -> None:
    spec = tmp_path / "spec.json"
    spec.write_text(content)
    proc = _run(spec)
    assert proc.returncode == 2
