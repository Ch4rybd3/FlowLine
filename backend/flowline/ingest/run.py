"""Extraction subprocess: ``python -I -m flowline.ingest.run SPEC.json``.

Started by the ingest adapter through ProcessRunner (timeout, rlimits, no shell,
no inherited environment). It reads one evidence item read-only, writes the
extracted tree, ``inventory.jsonl`` and ``ingest.json`` into the output
directory, and exits with:

    0  success     10  partial     20  failed     2  invalid specification

The archive password, if any, is read from a 0600 file given in the
specification (never from argv or the environment) and the file is removed as
soon as it has been read.
"""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from flowline.core.errors import ErrorCategory, FlowLineError, MissingSecretError, WrongSecretError
from flowline.core.inventory import (
    INVENTORY_FILE,
    REPORT_FILE,
    TREE_DIR,
    Detection,
    IngestProblem,
    IngestReportV1,
)
from flowline.core.models import EvidenceKind
from flowline.ingest.detect import describe, sniff
from flowline.ingest.extract import Extraction, MagicInfo
from flowline.ingest.writer import DiskFullError, LimitExceededError, Limits

EXIT_SUCCESS, EXIT_PARTIAL, EXIT_FAILED, EXIT_USAGE = 0, 10, 20, 2
MAX_SECRET_BYTES = 1024


class IngestSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_path: Path
    output_dir: Path
    display_name: Annotated[str, Field(max_length=1024)]
    declared_kind: EvidenceKind | None = None
    secret_file: Path | None = None
    max_entries: Annotated[int, Field(ge=1)]
    max_total_bytes: Annotated[int, Field(ge=1)]
    max_entry_bytes: Annotated[int, Field(ge=1)]
    max_ratio: Annotated[int, Field(ge=1)]
    max_depth: Annotated[int, Field(ge=0, le=16)]
    max_path_bytes: Annotated[int, Field(ge=16)]
    max_name_bytes: Annotated[int, Field(ge=16, le=255)]

    def limits(self) -> Limits:
        return Limits(
            max_entries=self.max_entries,
            max_total_bytes=self.max_total_bytes,
            max_entry_bytes=self.max_entry_bytes,
            max_ratio=self.max_ratio,
            max_depth=self.max_depth,
            max_path_bytes=self.max_path_bytes,
            max_name_bytes=self.max_name_bytes,
        )


def read_secret(path: Path) -> bytes:
    """Read and immediately delete the secret file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            data = os.read(fd, MAX_SECRET_BYTES + 1)
        finally:
            os.close(fd)
    finally:
        with contextlib.suppress(OSError):  # the adapter removes it as well
            path.unlink()
    if len(data) > MAX_SECRET_BYTES:
        raise WrongSecretError("password too long")
    return data


def tool_versions(magic: MagicInfo) -> dict[str, str]:
    versions = {"python": sys.version.split()[0]}
    try:
        import py7zr

        versions["py7zr"] = str(py7zr.__version__)
    except Exception:
        versions["py7zr"] = "unavailable"
    try:
        from importlib.metadata import version

        versions["pyzipper"] = version("pyzipper")
    except Exception:
        versions["pyzipper"] = "unavailable"
    versions["libmagic"] = magic.version or "unavailable"
    return versions


def ingest(spec: IngestSpec) -> IngestReportV1:
    output = spec.output_dir
    magic = MagicInfo()
    secret = read_secret(spec.secret_file) if spec.secret_file else None
    fmt = sniff(spec.evidence_path)
    encrypted: bool | None = None
    base_detection = describe(
        spec.evidence_path,
        fmt,
        spec.display_name,
        spec.declared_kind,
        magic.of(spec.evidence_path),
        encrypted,
    )
    tools = tool_versions(magic)
    limits = spec.limits()
    limit_values = {k: v for k, v in spec.model_dump().items() if k.startswith("max_")}
    is_archive = fmt.container is not None or fmt.compression is not None
    with (output / INVENTORY_FILE).open("w", encoding="utf-8") as inventory:
        if not is_archive:
            return IngestReportV1(
                status="success",
                detection=base_detection,
                limits=limit_values,
                tools=tools,
                extracted=False,
            )
        extraction = Extraction(
            output / TREE_DIR,
            inventory,
            limits,
            spec.evidence_path.stat().st_size,
            secret,
            magic,
        )
        status = "success"
        fatal: IngestProblem | None = None
        try:
            extraction.extract(spec.evidence_path, fmt, spec.display_name)
        except MissingSecretError as exc:
            encrypted, status = True, "failed"
            fatal = IngestProblem(category=ErrorCategory.MISSING_SECRET, message=str(exc))
        except WrongSecretError as exc:
            encrypted, status = True, "failed"
            fatal = IngestProblem(category=ErrorCategory.WRONG_SECRET, message=str(exc))
        except LimitExceededError as exc:
            status = "partial"
            extraction.problem(ErrorCategory.SECURITY_LIMIT, f"extraction stopped: {exc}")
        except FlowLineError as exc:
            status = "failed"
            fatal = IngestProblem(category=exc.category, message=str(exc)[:4096])
        except DiskFullError as exc:
            status = "partial"
            extraction.problem(ErrorCategory.DISK_FULL, f"extraction stopped: {exc}")
        except MemoryError:
            status = "failed"
            fatal = IngestProblem(
                category=ErrorCategory.SECURITY_LIMIT, message="memory limit reached"
            )
        except Exception as exc:  # hostile input must never crash without a report
            status = "failed"
            fatal = IngestProblem(
                category=ErrorCategory.INVALID_INPUT,
                message=f"archive could not be decoded: {type(exc).__name__}",
            )
        finally:
            extraction.close()
        if extraction.encrypted is not None:
            encrypted = extraction.encrypted
        elif fmt.container == "tar" or (fmt.container is None and fmt.compression):
            encrypted = False  # TAR and gzip/bzip2/xz have no encryption
        if status == "success" and extraction.partial:
            status = "partial"
        problems = list(extraction.problems)
        if fatal is not None:
            problems.insert(0, fatal)
        detection = Detection(**{**base_detection.model_dump(), "encrypted": encrypted})
        return IngestReportV1(
            status=status,
            detection=detection,
            stats=extraction.stats,
            problems=problems[:1000],
            problems_truncated=extraction.problems_truncated + max(len(problems) - 1000, 0),
            limits=limit_values,
            tools=tools,
            extracted=status != "failed",
        )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m flowline.ingest.run SPEC.json", file=sys.stderr)  # noqa: T201
        return EXIT_USAGE
    try:
        spec = IngestSpec.model_validate_json(Path(args[0]).read_bytes())
    except (OSError, ValidationError) as exc:
        print(f"invalid specification: {type(exc).__name__}", file=sys.stderr)  # noqa: T201
        return EXIT_USAGE
    report = ingest(spec)
    (spec.output_dir / REPORT_FILE).write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(  # noqa: T201
        f"ingest {report.status}: {report.stats.files_extracted} files, "
        f"{report.stats.bytes_written} bytes, {len(report.problems)} problems"
    )
    return {"success": EXIT_SUCCESS, "partial": EXIT_PARTIAL, "failed": EXIT_FAILED}[report.status]


if __name__ == "__main__":
    sys.exit(main())
