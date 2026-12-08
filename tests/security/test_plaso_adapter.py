"""Contract and security of the Plaso adapter and of tree inputs (ADR-0019).

The Plaso tools are SYNTHETIC stand-ins (tests/fixtures/fake_plaso): these tests
check the adapter, the run driver and the worker, not Plaso itself.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from flowline.core.errors import InvalidInputError
from flowline.engines.contract import ARCHIVE_PASSWORD_SECRET, EngineStatus, ExecutionContext
from flowline.engines.plaso import PlasoAdapter
from flowline.security.process import ProcessRunner, ResourceLimits
from flowline.transport.memory import MemoryTransport
from flowline.worker.runtime import WorkerRuntime
from tests.platform import FAKE_PLASO, fake_plaso_adapter

pytestmark = pytest.mark.security

RUNNER = ProcessRunner(kill_grace_seconds=1)


def _ctx(tmp_path: Path, source: Path, **extra: object) -> ExecutionContext:
    dirs = {}
    for name in ("work", "out", "logs"):
        dirs[name] = tmp_path / name
        dirs[name].mkdir()
    params: dict[str, object] = dict(
        task_id="t1",
        attempt=1,
        input_paths=(source,),
        work_dir=dirs["work"],
        output_dir=dirs["out"],
        log_dir=dirs["logs"],
        timeout_seconds=60,
    )
    params.update(extra)
    return ExecutionContext(**params)  # type: ignore[arg-type]


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.log").write_bytes(b"synthetic\n")
    return source


def test_version_is_read_not_executed(tmp_path: Path) -> None:
    adapter = fake_plaso_adapter()
    assert adapter.detect_version() == "plaso 0.0.0-synthetic (synthetic)"
    assert adapter.health().available
    missing = PlasoAdapter(tools_dir=tmp_path, package_init=FAKE_PLASO / "plaso_init.py")
    assert missing.detect_version() is None  # tools absent: engine unavailable
    assert not missing.health().available
    bad = tmp_path / "init.py"
    bad.write_text("__version__ = 'x; rm -rf /'\n")
    assert PlasoAdapter(tools_dir=FAKE_PLASO, package_init=bad).detect_version() is None


def test_invocation_is_the_isolated_driver_without_secrets(tmp_path: Path) -> None:
    adapter = fake_plaso_adapter()
    ctx = _ctx(
        tmp_path,
        _source(tmp_path),
        parameters={"workers": 2},
        limits=ResourceLimits(max_memory_bytes=2**33, max_processes=64, max_file_bytes=2**30),
    )
    invocation = adapter.build_invocation(ctx)
    assert invocation.argv[1:5] == ("-I", "-B", "-m", "flowline.plaso.run")
    assert invocation.env == {} and invocation.secret_values == ()
    # Memory and file limits are kept; the process count is bounded by the container
    # pids_limit (RLIMIT_NPROC is per host uid and would refuse Plaso's workers).
    assert invocation.limits.max_memory_bytes == ctx.limits.max_memory_bytes
    assert invocation.limits.max_file_bytes == ctx.limits.max_file_bytes
    assert invocation.limits.max_processes is None
    spec = json.loads(Path(invocation.argv[-1]).read_text())
    assert spec["workers"] == 2 and spec["parsers"] == "!filestat"
    assert spec["exports"] == ["jsonl", "csv"]
    assert Path(invocation.argv[-1]).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "parameters",
    [
        {"parsers": "!filestat --logfile /etc/passwd"},  # no option smuggling
        {"parsers": ""},
        {"workers": 0},
        {"workers": True},  # bool is not an int here
        {"process_memory_limit_bytes": 1},
        {"unknown": 1},
        {"export_csv": "yes"},
    ],
)
def test_invalid_parameters_are_refused(tmp_path: Path, parameters: dict[str, object]) -> None:
    result = fake_plaso_adapter().execute(
        _ctx(tmp_path, _source(tmp_path), parameters=parameters), RUNNER
    )
    assert result.status == EngineStatus.FAILED
    assert result.errors[0].category.value == "invalid_input"
    assert result.invocation == []  # nothing was started


def test_plaso_never_receives_secrets(tmp_path: Path) -> None:
    secret = tmp_path / "pw"
    secret.write_text("x")
    ctx = _ctx(tmp_path, _source(tmp_path), secret_files={ARCHIVE_PASSWORD_SECRET: secret})
    result = fake_plaso_adapter().execute(ctx, RUNNER)
    assert result.status == EngineStatus.FAILED
    assert "never receives secrets" in result.errors[0].message


def test_symlink_input_is_refused(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(_source(tmp_path))
    result = fake_plaso_adapter().execute(_ctx(tmp_path, link), RUNNER)
    assert result.status == EngineStatus.FAILED


def test_driver_gives_tools_a_minimal_environment(tmp_path: Path) -> None:
    """The Plaso tools run without the worker's environment (queue password file
    path, settings): only PATH, locale, HOME and TMPDIR in the attempt directory."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("pinfo.py", "psort.py"):
        (tools / name).symlink_to(FAKE_PLASO / name)
    probe = tools / "log2timeline.py"
    probe.write_text(
        "#!/bin/sh\n"
        'env > "$(dirname "$0")/../env.txt"\n'
        'exec "' + str(FAKE_PLASO / "log2timeline.py") + '" "$@"\n'
    )
    probe.chmod(0o755)
    adapter = PlasoAdapter(tools_dir=tools, package_init=FAKE_PLASO / "plaso_init.py", image="t")
    os.environ["FLOWLINE_QUEUE_PASSWORD_FILE"] = "/run/secrets/should-not-leak"
    try:
        result = adapter.execute(_ctx(tmp_path, _source(tmp_path)), RUNNER)
    finally:
        del os.environ["FLOWLINE_QUEUE_PASSWORD_FILE"]
    assert result.status == EngineStatus.SUCCESS, result.errors
    names = {line.split("=", 1)[0] for line in (tmp_path / "env.txt").read_text().splitlines()}
    assert names <= {"PATH", "LC_ALL", "LANG", "HOME", "TMPDIR", "PWD", "SHLVL", "_"}


def test_timeout_is_enforced_on_the_whole_run(tmp_path: Path) -> None:
    source = _source(tmp_path)
    (source / "FAKE_PLASO_SLEEP").write_bytes(b"")
    ctx = _ctx(tmp_path, source, timeout_seconds=2)
    result = fake_plaso_adapter().execute(ctx, RUNNER)
    assert result.status == EngineStatus.TIMEOUT


# ---- worker: what an analysis task may read --------------------------------------------


@pytest.fixture
def worker(tmp_path: Path) -> WorkerRuntime:
    store = tmp_path / "store"
    (store / "extracted" / "c" / "e").mkdir(parents=True)
    (store / "evidence" / "c" / "e").mkdir(parents=True)
    (store / "evidence" / "c" / "e" / "original").write_bytes(b"x")
    (store / "results" / "c").mkdir(parents=True)
    staging = tmp_path / "staging"
    staging.mkdir()
    return WorkerRuntime(
        worker="worker_plaso",
        consumer="w",
        transport=MemoryTransport(),
        adapters={"plaso": fake_plaso_adapter()},
        store_root=store,
        staging_root=staging,
        runner=RUNNER,
        limits=ResourceLimits(),
    )


def test_tree_input_must_be_an_extracted_directory(worker: WorkerRuntime) -> None:
    assert worker._resolve_input("extracted/c/e", "tree").is_dir()
    assert worker._resolve_input("evidence/c/e/original", "file").is_file()
    for key, kind in [
        ("evidence/c/e", "tree"),  # evidence is never a tree
        ("results/c", "tree"),  # results are not readable inputs
        ("extracted/c/e", "file"),  # kind and location must agree
        ("evidence/c/e/original", "tree"),
        ("extracted/../results/c", "tree"),
    ]:
        with pytest.raises(InvalidInputError):
            worker._resolve_input(key, kind)


def test_symlinked_tree_is_refused(worker: WorkerRuntime, tmp_path: Path) -> None:
    (worker.store_root / "extracted" / "c" / "link").symlink_to(tmp_path)
    with pytest.raises(InvalidInputError):
        worker._resolve_input("extracted/c/link", "tree")
    with pytest.raises(InvalidInputError):
        worker._resolve_input(f"extracted/c/link/{uuid4()}", "tree")
