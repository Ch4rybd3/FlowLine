"""Evidence identification and safe archive extraction (cahier des charges §5.1-5.2).

Not a forensic parser (ADR-0014): it identifies the evidence format from its
signature and unpacks collection archives with standard decoding libraries
(ADR-0017). The work runs in a separate Python process (``flowline.ingest.run``)
started through ProcessRunner, so the time, memory, process and file-size limits
apply to the code that touches the hostile content, and a crash in a decoding
library only ends that process.

Native outputs: ``ingest.json`` (report) and ``inventory.jsonl`` (one line per
entry). The ``extracted/`` directory is an output tree of role ``extraction``.
"""

from __future__ import annotations

import json
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from pydantic import ValidationError

from flowline.core.config import ArchiveLimits
from flowline.core.errors import ErrorCategory
from flowline.core.inventory import MAX_REPORT_BYTES, REPORT_FILE, TREE_DIR, IngestReportV1
from flowline.core.models import AttemptError
from flowline.engines.contract import (
    ARCHIVE_PASSWORD_SECRET,
    EngineAdapter,
    EngineCapabilities,
    EngineInputError,
    EngineProvenance,
    EngineStatus,
    ExecutionContext,
    OutputFile,
)
from flowline.security.process import Invocation, ProcessResult

SECRET_NAME = ARCHIVE_PASSWORD_SECRET
SPEC_FILE = "ingest-spec.json"
EXIT_STATUS = {0: EngineStatus.SUCCESS, 10: EngineStatus.PARTIAL, 20: EngineStatus.FAILED}
MAX_REPORTED_PROBLEMS = 50


class IngestAdapter(EngineAdapter):
    engine_id = "ingest"
    name = "Evidence identification and safe archive extraction"
    provenance = EngineProvenance(
        source_url="FlowLine repository: backend/flowline/ingest",
        license="PolyForm-Shield-1.0.0; decoders: Python stdlib (PSF), py7zr (LGPL-2.1-or-later), "
        "pyzipper (MIT), libmagic (BSD-2-Clause)",
    )

    def __init__(self, limits: ArchiveLimits, python: Path | None = None) -> None:
        self.limits = limits
        self.python = python or Path(sys.executable)
        self._version: str | None = None

    def detect_version(self) -> str | None:
        """Versions of the decoding libraries really installed in this worker."""
        if self._version is not None:
            return self._version
        if not self.python.is_file():
            return None
        parts = []
        for package in ("flowline", "py7zr", "pyzipper", "python-magic"):
            try:
                parts.append(f"{package} {version(package)}")
            except PackageNotFoundError:
                return None  # a decoder is missing: the engine is unavailable
        try:
            import magic

            parts.append(f"libmagic {magic.version()}")  # type: ignore[no-untyped-call]
        except Exception:  # libmagic shared library missing
            return None
        self._version = "; ".join(parts)[:256]
        return self._version

    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            accepted_families=frozenset(),  # evidence-level pre-task, any evidence kind
            input_formats=frozenset({"zip", "7z", "tar", "gzip", "bzip2", "xz", "any"}),
            output_formats=frozenset({"application/json", "application/x-ndjson"}),
            produces=frozenset({"native", "extraction"}),
        )

    def output_trees(self) -> dict[str, str]:
        return {TREE_DIR: "extraction"}

    def validate_inputs(self, ctx: ExecutionContext) -> None:
        if len(ctx.input_paths) != 1:
            raise EngineInputError("ingest expects exactly one evidence item")
        if not ctx.input_paths[0].is_file():
            raise EngineInputError("ingest input must be a regular file")
        if set(ctx.secret_files) - {SECRET_NAME}:
            raise EngineInputError("unexpected secret for ingest")

    def build_invocation(self, ctx: ExecutionContext) -> Invocation:
        evidence = ctx.input_paths[0]
        key = str(evidence)
        secret_file = ctx.secret_files.get(SECRET_NAME)
        secrets: tuple[str, ...] = ()
        if secret_file is not None:
            # Only to redact it from captured output: the value is read by the
            # extraction process from the file, never passed in argv or environment.
            raw = secret_file.read_bytes()
            secrets = tuple({raw.decode("utf-8", "replace"), raw.decode("latin-1")} - {""})
        spec = {
            "evidence_path": key,
            "output_dir": str(ctx.output_dir),
            "display_name": ctx.input_display_names.get(key, evidence.name)[:1024],
            "declared_kind": ctx.input_declared_kinds.get(key),
            "secret_file": str(secret_file) if secret_file is not None else None,
            "max_entries": self.limits.max_entries,
            "max_total_bytes": self.limits.max_total_uncompressed_bytes,
            "max_entry_bytes": self.limits.max_entry_uncompressed_bytes,
            "max_ratio": self.limits.max_compression_ratio,
            "max_depth": self.limits.max_nesting_depth,
            "max_path_bytes": self.limits.max_path_bytes,
            "max_name_bytes": self.limits.max_name_bytes,
        }
        spec_path = ctx.work_dir / SPEC_FILE
        fd = os.open(spec_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(spec, handle)
        return Invocation(
            argv=(str(self.python), "-I", "-B", "-m", "flowline.ingest.run", str(spec_path)),
            cwd=ctx.work_dir,
            timeout_seconds=ctx.timeout_seconds,
            limits=ctx.limits,
            secret_values=secrets,
        )

    def interpret(
        self, ctx: ExecutionContext, result: ProcessResult, outputs: tuple[OutputFile, ...]
    ) -> tuple[EngineStatus, list[AttemptError]]:
        status = EXIT_STATUS.get(result.exit_code if result.exit_code is not None else -1)
        report = _read_report(ctx.output_dir / REPORT_FILE)
        if status is None or report is None:
            detail = "no valid report" if report is None else f"exit code {result.exit_code}"
            return EngineStatus.FAILED, [
                AttemptError(
                    category=ErrorCategory.EXECUTION_ERROR,
                    message=f"extraction process failed ({detail})",
                )
            ]
        if report.status != status.value:
            return EngineStatus.FAILED, [
                AttemptError(
                    category=ErrorCategory.EXECUTION_ERROR,
                    message="extraction report and exit code disagree",
                )
            ]
        errors = [
            AttemptError(category=p.category, message=p.message[:1024])
            for p in report.problems[:MAX_REPORTED_PROBLEMS]
        ]
        hidden = len(report.problems) - len(errors) + report.problems_truncated
        if hidden > 0:
            errors.append(
                AttemptError(
                    category=ErrorCategory.PARTIAL_RESULT,
                    message=f"{hidden} more problems: see ingest.json and inventory.jsonl",
                )
            )
        return status, errors[:100]


def _read_report(path: Path) -> IngestReportV1 | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        return None
    try:
        return IngestReportV1.model_validate_json(data)
    except ValidationError:
        return None
