"""Evidence integrity check with GNU coreutils ``sha256sum``.

This is not a forensic parser (ADR-0014): it re-computes the SHA-256 of an
evidence item with a standard tool and compares it with the value recorded at
ingestion, for the chain of custody. The tool's stdout is the native output and
is kept as a log artifact.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from flowline.core.errors import ErrorCategory
from flowline.core.models import AttemptError
from flowline.engines.contract import (
    EngineAdapter,
    EngineCapabilities,
    EngineInputError,
    EngineProvenance,
    EngineStatus,
    ExecutionContext,
    OutputFile,
)
from flowline.security.process import Invocation, ProcessResult, ProcessRunner, ResourceLimits

SHA256SUM = Path("/usr/bin/sha256sum")
_LINE = re.compile(r"^\\?([0-9a-f]{64}) [ *]")


class IntegrityCheckAdapter(EngineAdapter):
    engine_id = "integrity_check"
    name = "Evidence integrity check (GNU coreutils sha256sum)"
    provenance = EngineProvenance(
        source_url="https://www.gnu.org/software/coreutils/",
        license="GPL-3.0-or-later (executed as a separate program)",
    )

    def __init__(self, executable: Path = SHA256SUM) -> None:
        self.executable = executable
        self._version: str | None = None

    def detect_version(self) -> str | None:
        if self._version is not None:
            return self._version
        if not self.executable.is_file():
            return None
        with tempfile.TemporaryDirectory(prefix="flowline-version-") as tmp:
            result = ProcessRunner(kill_grace_seconds=1, max_stream_bytes=64 * 1024).run(
                Invocation(
                    argv=(str(self.executable), "--version"),
                    cwd=Path(tmp),
                    timeout_seconds=10,
                    limits=ResourceLimits(max_memory_bytes=256 * 1024 * 1024),
                ),
                Path(tmp) / "logs",
            )
            if result.exit_code != 0:
                return None
            first_line = result.stdout_path.read_text(errors="replace").splitlines()[:1]
        self._version = first_line[0].strip()[:256] if first_line else None
        return self._version

    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            accepted_families=frozenset(),  # evidence-level pre-task, any evidence kind
            input_formats=frozenset({"any"}),
            output_formats=frozenset({"text/plain"}),
        )

    def validate_inputs(self, ctx: ExecutionContext) -> None:
        if len(ctx.input_paths) != 1:
            raise EngineInputError("integrity_check expects exactly one input")
        path = ctx.input_paths[0]
        if not path.is_file():
            raise EngineInputError("integrity_check input must be a regular file")
        if str(path) not in ctx.input_sha256:
            raise EngineInputError("no recorded SHA-256 for the input")

    def build_invocation(self, ctx: ExecutionContext) -> Invocation:
        return Invocation(
            argv=(str(self.executable), "--", str(ctx.input_paths[0])),
            cwd=ctx.work_dir,
            timeout_seconds=ctx.timeout_seconds,
            limits=ctx.limits,
        )

    def interpret(
        self, ctx: ExecutionContext, result: ProcessResult, outputs: tuple[OutputFile, ...]
    ) -> tuple[EngineStatus, list[AttemptError]]:
        if result.exit_code != 0:
            return EngineStatus.FAILED, [
                AttemptError(
                    category=ErrorCategory.EXECUTION_ERROR,
                    message=f"sha256sum exited with code {result.exit_code}",
                )
            ]
        lines = result.stdout_path.read_text(errors="replace").splitlines()
        match = _LINE.match(lines[0]) if lines else None
        if match is None:
            return EngineStatus.FAILED, [
                AttemptError(
                    category=ErrorCategory.EXECUTION_ERROR,
                    message="unexpected sha256sum output format",
                )
            ]
        computed = match.group(1)
        expected = ctx.input_sha256[str(ctx.input_paths[0])]
        if computed != expected:
            return EngineStatus.FAILED, [
                AttemptError(
                    category=ErrorCategory.INTEGRITY_ERROR,
                    message=f"SHA-256 mismatch: computed {computed}, recorded {expected}",
                )
            ]
        return EngineStatus.SUCCESS, []
