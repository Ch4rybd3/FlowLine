"""Plaso / log2timeline adapter (cahier des charges §3.1, ADR-0019).

Runs the official Plaso tools of the worker-plaso image (``log2timeline.py``,
``pinfo.py``, ``psort.py``) through the run driver ``flowline.plaso.run``, in a
separate process under the ProcessRunner limits. Plaso receives the whole input:
the directory of files extracted from an evidence item, or the evidence file
itself when it is not an archive. Plaso's own parser signatures decide what is
parsed; FlowLine adds no parser (ADR-0014).

Native outputs: ``timeline.plaso`` (storage file, read-only after log2timeline),
``timeline.jsonl`` and ``timeline.csv`` (psort exports, UTC, no deduplication),
``pinfo.json``, the Plaso log files and the run report ``plaso_run.json``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
from flowline.plaso.run import EXPORTS, REPORT_FILE
from flowline.security.process import Invocation, ProcessResult

SPEC_FILE = "plaso-spec.json"
EXIT_STATUS = {0: EngineStatus.SUCCESS, 10: EngineStatus.PARTIAL, 20: EngineStatus.FAILED}
MAX_REPORT_BYTES = 4 * 2**20
PARSERS_PATTERN = re.compile(r"^[A-Za-z0-9_/,!*]{1,256}$")
VERSION_PATTERN = re.compile(r"""^__version__\s*=\s*["']([0-9A-Za-z.+-]{1,32})["']""", re.M)
GiB = 2**30

# Defaults; each can be overridden in engines.yaml (plaso.parameters).
DEFAULT_PARAMETERS: dict[str, int | bool | str] = {
    "workers": 4,
    # Plaso's own limits (log2timeline --process_memory_limit / --worker_memory_limit).
    "process_memory_limit_bytes": 4 * GiB,
    "worker_memory_limit_bytes": 2 * GiB,
    # filestat is excluded: it would date the FlowLine working copies of the files
    # (extraction and import times), not the original files (ADR-0019).
    "parsers": "!filestat",
    "export_jsonl": True,
    "export_csv": True,
}


class PlasoAdapter(EngineAdapter):
    engine_id = "plaso"
    name = "Plaso / log2timeline"
    provenance = EngineProvenance(
        source_url="https://github.com/log2timeline/plaso (image docker.io/log2timeline/plaso)",
        license="Apache-2.0",
    )

    def __init__(
        self,
        tools_dir: Path = Path("/usr/bin"),
        package_init: Path = Path("/usr/lib/python3/dist-packages/plaso/__init__.py"),
        python: Path | None = None,
        image: str | None = None,
    ) -> None:
        self.tools_dir = tools_dir
        self.package_init = package_init
        self.python = python or Path(sys.executable)
        self.image = image if image is not None else os.environ.get("FLOWLINE_PLASO_IMAGE", "")
        self._version: str | None = None

    def _tool(self, name: str) -> Path:
        return self.tools_dir / name

    def detect_version(self) -> str | None:
        """Version of the installed Plaso package, read from its source (not executed)."""
        if self._version is not None:
            return self._version
        for tool in ("log2timeline.py", "psort.py", "pinfo.py"):
            path = self._tool(tool)
            if not path.is_file() or not os.access(path, os.X_OK):
                return None
        try:
            text = self.package_init.read_text(encoding="utf-8", errors="replace")[:65536]
        except OSError:
            return None
        match = VERSION_PATTERN.search(text)
        if match is None:
            return None
        version = f"plaso {match.group(1)}"
        if self.image:
            version += f" ({self.image})"
        self._version = version[:256]
        return self._version

    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            # Plaso recognizes its inputs itself; the families are for planning only.
            accepted_families=frozenset(),
            input_formats=frozenset({"directory", "file"}),
            output_formats=frozenset(
                {"application/x-plaso-storage", "application/x-ndjson", "text/csv"}
            ),
            parameters={
                "workers": int,
                "process_memory_limit_bytes": int,
                "worker_memory_limit_bytes": int,
                "parsers": str,
                "export_jsonl": bool,
                "export_csv": bool,
            },
        )

    def effective_parameters(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        return {**DEFAULT_PARAMETERS, **parameters}

    def validate_inputs(self, ctx: ExecutionContext) -> None:
        if len(ctx.input_paths) != 1:
            raise EngineInputError("plaso expects exactly one input (extracted tree or file)")
        if ctx.secret_files:
            raise EngineInputError("plaso never receives secrets")
        params = self.effective_parameters(ctx.parameters)
        if not 1 <= params["workers"] <= 64:
            raise EngineInputError("workers must be between 1 and 64")
        for key in ("process_memory_limit_bytes", "worker_memory_limit_bytes"):
            if not 256 * 2**20 <= params[key] <= 256 * GiB:
                raise EngineInputError(f"{key} must be between 256 MiB and 256 GiB")
        if not PARSERS_PATTERN.match(params["parsers"]):
            raise EngineInputError("invalid parsers expression")

    def build_invocation(self, ctx: ExecutionContext) -> Invocation:
        params = self.effective_parameters(ctx.parameters)
        spec = {
            "source": str(ctx.input_paths[0]),
            "output_dir": str(ctx.output_dir),
            "work_dir": str(ctx.work_dir),
            "log2timeline": str(self._tool("log2timeline.py")),
            "pinfo": str(self._tool("pinfo.py")),
            "psort": str(self._tool("psort.py")),
            "workers": params["workers"],
            "process_memory_limit": params["process_memory_limit_bytes"],
            "worker_memory_limit": params["worker_memory_limit_bytes"],
            "parsers": params["parsers"],
            "exports": [name for name in EXPORTS if params[f"export_{name}"]],
        }
        spec_path = ctx.work_dir / SPEC_FILE
        fd = os.open(spec_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(spec, handle)
        return Invocation(
            argv=(str(self.python), "-I", "-B", "-m", "flowline.plaso.run", str(spec_path)),
            cwd=ctx.work_dir,
            timeout_seconds=ctx.timeout_seconds,
            # Plaso runs worker processes. RLIMIT_NPROC counts every process of the
            # uid on the host (containers run as the host owner of ./data), so it
            # would refuse those forks: the number of processes is bounded by the
            # container pids_limit (cgroup) instead. Memory, file size and open
            # file limits still apply to every process (ADR-0019).
            limits=dataclasses.replace(ctx.limits, max_processes=None),
        )

    def interpret(
        self, ctx: ExecutionContext, result: ProcessResult, outputs: tuple[OutputFile, ...]
    ) -> tuple[EngineStatus, list[AttemptError]]:
        status = EXIT_STATUS.get(result.exit_code if result.exit_code is not None else -1)
        report = _read_report(ctx.output_dir / REPORT_FILE)
        if status is None or report is None or report.get("status") != status.value:
            detail = "no valid run report" if report is None else f"exit code {result.exit_code}"
            return (EngineStatus.PARTIAL if outputs else EngineStatus.FAILED), [
                AttemptError(
                    category=ErrorCategory.EXECUTION_ERROR,
                    message=f"plaso run driver failed ({detail})",
                )
            ]
        errors: list[AttemptError] = []
        for step in report.get("steps", []):
            if step.get("exit_code") != 0:
                errors.append(
                    AttemptError(
                        category=ErrorCategory.EXECUTION_ERROR,
                        message=f"{step.get('name')} exited with code {step.get('exit_code')}"
                        + (f": {step['error']}" if step.get("error") else ""),
                    )
                )
        counters = report.get("counters") or {}
        if counters.get("aborted"):
            errors.append(
                AttemptError(
                    category=ErrorCategory.PARTIAL_RESULT,
                    message="the Plaso session is marked aborted",
                )
            )
            if status == EngineStatus.SUCCESS:
                status = EngineStatus.PARTIAL
        warnings = counters.get("warnings_total") or 0
        if warnings:
            # Plaso stores a warning when a parser fails on a file or record: what it
            # could parse is kept, the rest is listed in pinfo.json (warnings section).
            errors.append(
                AttemptError(
                    category=ErrorCategory.PARTIAL_RESULT,
                    message=f"Plaso recorded {warnings} extraction warnings "
                    "(files or records not parsed): see pinfo.json",
                )
            )
        return status, errors[:100]


def _read_report(path: Path) -> dict[str, Any] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        return None
    try:
        report = json.loads(data)
    except ValueError:
        return None
    return report if isinstance(report, dict) else None
