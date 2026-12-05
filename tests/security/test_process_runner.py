"""Security tests of the process runner. Engines here are synthetic Python one-liners."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from flowline.core.errors import InvalidInputError
from flowline.security.process import (
    REDACTED,
    Invocation,
    ProcessRunner,
    ResourceLimits,
)

pytestmark = pytest.mark.security
PY = sys.executable


def _inv(tmp_path: Path, code: str, **kwargs: object) -> Invocation:
    params: dict[str, object] = dict(argv=(PY, "-I", "-c", code), cwd=tmp_path, timeout_seconds=20)
    params.update(kwargs)
    return Invocation(**params)  # type: ignore[arg-type]


def _runner() -> ProcessRunner:
    return ProcessRunner(kill_grace_seconds=1, max_stream_bytes=4096)


def test_captures_exit_code_and_streams(tmp_path: Path) -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    result = _runner().run(_inv(tmp_path, code), tmp_path / "logs")
    assert result.exit_code == 3
    assert result.stdout_path.read_text() == "out\n"
    assert result.stderr_path.read_text() == "err\n"
    assert oct(result.stdout_path.stat().st_mode & 0o777) == "0o600"


def test_relative_executable_rejected(tmp_path: Path) -> None:
    with pytest.raises(InvalidInputError, match="absolute"):
        _runner().run(
            Invocation(argv=("python3", "-c", "1"), cwd=tmp_path, timeout_seconds=5),
            tmp_path / "logs",
        )


def test_no_shell_interpretation(tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    code = "import sys; print(sys.argv[1])"
    payload = f"; touch {marker} $(touch {marker}) `touch {marker}`"
    inv = Invocation(argv=(PY, "-I", "-c", code, payload), cwd=tmp_path, timeout_seconds=10)
    result = _runner().run(inv, tmp_path / "logs")
    assert result.exit_code == 0
    assert not marker.exists()
    assert payload in result.stdout_path.read_text()


def test_secret_in_argv_is_refused(tmp_path: Path) -> None:
    inv = _inv(tmp_path, "pass", argv=(PY, "-c", "pass", "-pS3cr3t!"), secret_values=("S3cr3t!",))
    with pytest.raises(InvalidInputError, match="secret"):
        _runner().run(inv, tmp_path / "logs")


def test_secret_in_env_is_refused(tmp_path: Path) -> None:
    inv = _inv(tmp_path, "pass", env={"PASS": "S3cr3t!"}, secret_values=("S3cr3t!",))
    with pytest.raises(InvalidInputError, match="secret"):
        _runner().run(inv, tmp_path / "logs")


def test_secret_echoed_by_engine_is_redacted(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret"
    secret_file.write_text("S3cr3t!")
    code = (
        f"import sys; s=open({str(secret_file)!r}).read(); "
        "print('pw', s); print(s, file=sys.stderr)"
    )
    result = _runner().run(_inv(tmp_path, code, secret_values=("S3cr3t!",)), tmp_path / "logs")
    for path in (result.stdout_path, result.stderr_path):
        content = path.read_text()
        assert "S3cr3t!" not in content
        assert REDACTED in content


def test_environment_is_not_inherited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOWLINE_DB_PASSWORD", "leak-me")
    code = "import os; print(sorted(os.environ))"
    result = _runner().run(_inv(tmp_path, code, env={"ENGINE_OPT": "1"}), tmp_path / "logs")
    out = result.stdout_path.read_text()
    assert "FLOWLINE_DB_PASSWORD" not in out
    assert "ENGINE_OPT" in out


def test_timeout_kills_whole_process_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    start = time.monotonic()
    result = _runner().run(_inv(tmp_path, code, timeout_seconds=1.5), tmp_path / "logs")
    assert result.timed_out
    assert time.monotonic() - start < 15
    child_pid = int(pidfile.read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)


def test_sigterm_ignoring_process_is_killed(tmp_path: Path) -> None:
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    result = _runner().run(_inv(tmp_path, code, timeout_seconds=1), tmp_path / "logs")
    assert result.timed_out
    assert result.exit_code is not None and result.exit_code < 0


def test_cancellation(tmp_path: Path) -> None:
    event = threading.Event()
    threading.Timer(0.5, event.set).start()
    result = _runner().run(_inv(tmp_path, "import time; time.sleep(60)"), tmp_path / "logs", event)
    assert result.cancelled and not result.timed_out


def test_output_is_capped_and_flagged(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.write('x' * 100000)"
    result = _runner().run(_inv(tmp_path, code), tmp_path / "logs")
    assert result.stdout_truncated
    assert result.stdout_path.stat().st_size == 4096
    assert result.exit_code == 0


def test_memory_limit_is_applied(tmp_path: Path) -> None:
    code = "b = bytearray(512 * 1024 * 1024)"
    limits = ResourceLimits(max_memory_bytes=256 * 1024 * 1024)
    result = _runner().run(_inv(tmp_path, code, limits=limits), tmp_path / "logs")
    assert result.exit_code != 0
    assert "MemoryError" in result.stderr_path.read_text()


def test_core_dumps_disabled(tmp_path: Path) -> None:
    code = "import resource; print(resource.getrlimit(resource.RLIMIT_CORE))"
    result = _runner().run(_inv(tmp_path, code), tmp_path / "logs")
    assert result.stdout_path.read_text().strip() == "(0, 0)"


def test_start_failure_is_reported(tmp_path: Path) -> None:
    script = tmp_path / "bad-interpreter"
    script.write_text("#!/nonexistent/interpreter\n")
    script.chmod(0o700)
    inv = Invocation(argv=(str(script),), cwd=tmp_path, timeout_seconds=5)
    result = _runner().run(inv, tmp_path / "logs")
    assert result.exit_code is None
    assert result.start_error is not None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"argv": ()}, "empty argv"),
        ({"argv": (PY, "-c", "pass\x00")}, "NUL"),
        ({"argv": ("/etc/hostname",)}, "not executable"),
        ({"env": {"BAD=NAME": "x"}}, "environment"),
        ({"env": {"OK": "a\x00b"}}, "environment"),
        ({"timeout_seconds": 0}, "timeout"),
    ],
)
def test_invalid_invocations_rejected(
    tmp_path: Path, overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(InvalidInputError, match=message):
        _runner().run(_inv(tmp_path, "pass", **overrides), tmp_path / "logs")


def test_missing_working_directory_rejected(tmp_path: Path) -> None:
    with pytest.raises(InvalidInputError, match="working directory"):
        _runner().run(_inv(tmp_path, "pass", cwd=tmp_path / "missing"), tmp_path / "logs")


def test_log_files_are_never_overwritten(tmp_path: Path) -> None:
    _runner().run(_inv(tmp_path, "print(1)"), tmp_path / "logs")
    with pytest.raises(InvalidInputError, match="already used"):
        _runner().run(_inv(tmp_path, "print(2)"), tmp_path / "logs")
