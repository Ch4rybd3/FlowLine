"""Plaso run driver: ``python -I -B -m flowline.plaso.run SPEC`` (ADR-0019).

Runs the official Plaso tools of the worker image, one after the other, and
records what was done. It interprets no evidence content itself (ADR-0014):

1. ``log2timeline.py`` extracts events from the input (a directory of extracted
   files, or one evidence file) into ``timeline.plaso`` (native storage file);
   the file is then made read-only: the later steps only read it;
2. ``pinfo.py`` describes the storage file (session, event counters, warnings)
   in ``pinfo.json``;
3. ``psort.py`` exports every event (``--include_all``: no deduplication) to
   ``timeline.jsonl`` (json_line) and ``timeline.csv`` (dynamic), in UTC.

Each step is started without a shell, with a minimal environment; the whole
driver runs under the ProcessRunner limits, timeout and cancellation of the
worker (process group). The report ``plaso_run.json`` lists every step (argv,
exit code, duration), the outputs and the counters read from ``pinfo.json``.

Exit codes: 0 success, 10 partial (an export or the description failed, or
log2timeline failed after writing a storage file), 20 failed (no storage file).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

EXIT_SUCCESS, EXIT_PARTIAL, EXIT_FAILED = 0, 10, 20
STORAGE_FILE = "timeline.plaso"
PINFO_FILE = "pinfo.json"
REPORT_FILE = "plaso_run.json"
EXPORTS = {"jsonl": ("json_line", "timeline.jsonl"), "csv": ("dynamic", "timeline.csv")}
MAX_PINFO_BYTES = 64 * 2**20


def _run(argv: list[str], env: dict[str, str], cwd: Path) -> tuple[int | None, float, str]:
    start = time.monotonic()
    try:
        proc = subprocess.run(  # noqa: S603 - fixed tool paths, no shell
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, check=False, shell=False
        )
    except OSError as exc:
        return None, time.monotonic() - start, f"cannot start: {exc.strerror or exc}"
    return proc.returncode, time.monotonic() - start, ""


def _counters(path: Path) -> dict[str, Any]:
    """Event and warning counters from pinfo.json (output of the Plaso tool)."""
    try:
        if path.stat().st_size > MAX_PINFO_BYTES:
            return {"error": "pinfo.json too large to read"}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        return {"error": f"unreadable pinfo.json: {type(exc).__name__}"}
    counters = data.get("storage_counters") if isinstance(data, dict) else None
    session = (data.get("sessions") or {}).get("session") if isinstance(data, dict) else None
    result: dict[str, Any] = {}
    if isinstance(counters, dict):
        parsers = counters.get("parsers") or {}
        result["events_total"] = int(parsers.get("total", 0)) if isinstance(parsers, dict) else 0
        result["events_by_parser"] = {
            str(k): int(v) for k, v in parsers.items() if k != "total" and isinstance(v, int)
        }
        warnings = counters.get("warnings_by_parser") or {}
        result["warnings_by_parser"] = {
            str(k): int(v) for k, v in warnings.items() if isinstance(v, int)
        }
        result["warnings_total"] = sum(
            v for k, v in result["warnings_by_parser"].items() if k != "total"
        )
    if isinstance(session, dict):
        result["product_version"] = str(session.get("product_version", ""))[:64]
        result["aborted"] = bool(session.get("aborted", False))
        result["parser_filter_expression"] = str(session.get("parser_filter_expression", ""))[:256]
        result["preferred_time_zone"] = str(session.get("preferred_time_zone", ""))[:64]
    return result


def run(spec: dict[str, Any]) -> int:
    source = Path(spec["source"])
    out = Path(spec["output_dir"])
    work = Path(spec["work_dir"])
    tmp = work / "tmp"
    tmp.mkdir(mode=0o700, exist_ok=True)
    env = {
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
        "HOME": str(work),
        "TMPDIR": str(tmp),
    }
    storage = out / STORAGE_FILE
    steps: list[dict[str, Any]] = []
    partial = False

    def step(name: str, argv: list[str]) -> bool:
        code, duration, error = _run(argv, env, work)
        record: dict[str, Any] = {
            "name": name,
            "argv": argv,
            "exit_code": code,
            "duration_seconds": round(duration, 3),
        }
        if error:
            record["error"] = error
        steps.append(record)
        return code == 0

    l2t_ok = step(
        "log2timeline",
        [
            spec["log2timeline"],
            "--unattended",
            "--status_view",
            "none",
            "--logfile",
            str(out / "log2timeline.log.gz"),
            "--storage_file",
            str(storage),
            "--temporary_directory",
            str(tmp),
            "--workers",
            str(int(spec["workers"])),
            "--process_memory_limit",
            str(int(spec["process_memory_limit"])),
            "--worker_memory_limit",
            str(int(spec["worker_memory_limit"])),
            "--parsers",
            str(spec["parsers"]),
            str(source),
        ],
    )
    if not storage.is_file() or storage.is_symlink():
        status = EXIT_FAILED
    else:
        partial = not l2t_ok
        storage.chmod(0o444)  # immutable from now on: later steps only read it
        if not step(
            "pinfo",
            [
                spec["pinfo"],
                "--output_format",
                "json",
                "--sections",
                "sessions,events,warnings",
                "-w",
                str(out / PINFO_FILE),
                str(storage),
            ],
        ):
            partial = True
        for name in spec["exports"]:
            fmt, filename = EXPORTS[name]
            if not step(
                f"psort_{name}",
                [
                    spec["psort"],
                    "--unattended",
                    "--status_view",
                    "none",
                    "--logfile",
                    str(out / f"psort_{name}.log.gz"),
                    "--temporary_directory",
                    str(tmp),
                    "--output_time_zone",
                    "UTC",
                    "--include_all",
                    "-o",
                    fmt,
                    "-w",
                    str(out / filename),
                    str(storage),
                ],
            ):
                partial = True
        status = EXIT_PARTIAL if partial else EXIT_SUCCESS
    report = {
        "schema_version": 1,
        "status": {EXIT_SUCCESS: "success", EXIT_PARTIAL: "partial", EXIT_FAILED: "failed"}[status],
        "source_kind": "directory" if source.is_dir() else "file",
        "steps": steps,
        "counters": _counters(out / PINFO_FILE) if (out / PINFO_FILE).is_file() else {},
        "outputs": sorted(p.name for p in out.iterdir() if p.is_file() and p.name != REPORT_FILE),
    }
    fd = os.open(out / REPORT_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
    return status


def main() -> None:
    if len(sys.argv) != 2:
        sys.stderr.write("usage: python -m flowline.plaso.run SPEC\n")
        sys.exit(EXIT_FAILED)
    with Path(sys.argv[1]).open(encoding="utf-8") as handle:
        spec = json.load(handle)
    sys.exit(run(spec))


if __name__ == "__main__":
    main()
