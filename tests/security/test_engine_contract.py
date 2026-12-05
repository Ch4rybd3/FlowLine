"""Contract tests of EngineAdapter with a SYNTHETIC adapter (not a real engine)."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from flowline.core.errors import ErrorCategory
from flowline.engines.contract import (
    EngineAdapter,
    EngineCapabilities,
    EngineInputError,
    EngineProvenance,
    EngineStatus,
    ExecutionContext,
)
from flowline.security.process import Invocation, ProcessRunner

pytestmark = pytest.mark.security


class SyntheticAdapter(EngineAdapter):
    """Copies its input to output_dir and behaves according to the 'mode' parameter."""

    engine_id = "synthetic_copy"
    name = "Synthetic copy engine (test only)"
    provenance = EngineProvenance(source_url="tests", license="n/a")

    def __init__(self, available: bool = True) -> None:
        self.available = available

    def detect_version(self) -> str | None:
        return "0.0-test" if self.available else None

    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            accepted_families=frozenset({"windows_evtx"}),
            parameters={"mode": str, "count": int},
        )

    def build_invocation(self, ctx: ExecutionContext) -> Invocation:
        mode = ctx.parameters.get("mode", "ok")
        code = (
            "import shutil, sys, time\n"
            "src, dst, mode = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "shutil.copy(src, dst + '/copy.bin')\n"
            "if mode == 'sleep': time.sleep(60)\n"
            "sys.exit(0 if mode == 'ok' else 2)\n"
        )
        return Invocation(
            argv=(
                sys.executable,
                "-I",
                "-c",
                code,
                str(ctx.input_paths[0]),
                str(ctx.output_dir),
                str(mode),
            ),
            cwd=ctx.work_dir,
            timeout_seconds=ctx.timeout_seconds,
        )


@pytest.fixture
def ctx_factory(tmp_path: Path):  # type: ignore[no-untyped-def]
    evidence = tmp_path / "evidence.bin"
    evidence.write_bytes(b"synthetic evidence")

    def make(**overrides: object) -> ExecutionContext:
        dirs = {}
        for name in ("work", "out", "logs"):
            d = tmp_path / f"{name}-{len(list(tmp_path.iterdir()))}"
            d.mkdir()
            dirs[name] = d
        params: dict[str, object] = dict(
            task_id="t1",
            attempt=1,
            input_paths=(evidence,),
            work_dir=dirs["work"],
            output_dir=dirs["out"],
            log_dir=dirs["logs"],
            timeout_seconds=20,
        )
        params.update(overrides)
        return ExecutionContext(**params)  # type: ignore[arg-type]

    return make


RUNNER = ProcessRunner(kill_grace_seconds=1)


def test_success_inventories_outputs_with_sha256(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    result = SyntheticAdapter().execute(ctx_factory(), RUNNER)
    assert result.status is EngineStatus.SUCCESS
    assert result.engine_version == "0.0-test"
    assert [o.relative_path for o in result.outputs] == ["copy.bin"]
    import hashlib

    assert result.outputs[0].sha256 == hashlib.sha256(b"synthetic evidence").hexdigest()
    assert result.invocation[0] == sys.executable


def test_nonzero_exit_with_outputs_is_partial(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    result = SyntheticAdapter().execute(ctx_factory(parameters={"mode": "fail"}), RUNNER)
    assert result.status is EngineStatus.PARTIAL
    assert result.exit_code == 2
    assert result.errors[0].category is ErrorCategory.EXECUTION_ERROR


def test_timeout_status(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    ctx = ctx_factory(parameters={"mode": "sleep"}, timeout_seconds=1)
    result = SyntheticAdapter().execute(ctx, RUNNER)
    assert result.status is EngineStatus.TIMEOUT
    assert result.errors[0].category is ErrorCategory.TIMEOUT


def test_cancel_before_start(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    event = threading.Event()
    event.set()
    result = SyntheticAdapter().execute(ctx_factory(cancel_event=event), RUNNER)
    assert result.status is EngineStatus.CANCELLED


def test_unavailable_engine(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    adapter = SyntheticAdapter(available=False)
    assert not adapter.health().available
    result = adapter.execute(ctx_factory(), RUNNER)
    assert result.status is EngineStatus.FAILED
    assert result.errors[0].category is ErrorCategory.ENGINE_UNAVAILABLE


@pytest.mark.parametrize("params", [{"shell": "rm -rf /"}, {"count": "3"}, {"count": True}])
def test_unknown_or_mistyped_parameters_rejected(ctx_factory, params) -> None:  # type: ignore[no-untyped-def]
    result = SyntheticAdapter().execute(ctx_factory(parameters=params), RUNNER)
    assert result.status is EngineStatus.FAILED
    assert result.errors[0].category is ErrorCategory.INVALID_INPUT


def test_symlink_input_rejected(ctx_factory, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    link = tmp_path / "link"
    link.symlink_to("/etc/passwd")
    result = SyntheticAdapter().execute(ctx_factory(input_paths=(link,)), RUNNER)
    assert result.status is EngineStatus.FAILED
    assert "symlink" in result.errors[0].message


def test_output_symlinks_are_not_inventoried(ctx_factory) -> None:  # type: ignore[no-untyped-def]
    ctx = ctx_factory()
    (ctx.output_dir / "evil").symlink_to("/etc/passwd")
    result = SyntheticAdapter().execute(ctx, RUNNER)
    assert [o.relative_path for o in result.outputs] == ["copy.bin"]


def test_invalid_engine_id_rejected_at_class_creation() -> None:
    with pytest.raises(TypeError):
        type("Bad", (SyntheticAdapter,), {"engine_id": "Bad Id!"})


def test_input_error_class_category() -> None:
    assert EngineInputError("x").category is ErrorCategory.INVALID_INPUT
