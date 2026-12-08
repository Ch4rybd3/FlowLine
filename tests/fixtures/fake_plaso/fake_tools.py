"""SYNTHETIC stand-ins for log2timeline.py, pinfo.py and psort.py (NOT Plaso).

See README.md. Run as scripts by the real Plaso run driver in functional tests.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path


def _option(name: str) -> str:
    args = sys.argv[1:]
    return args[args.index(name) + 1]


def _source_files(source: Path) -> list[str]:
    if source.is_file():
        return [str(source)]
    return sorted(str(p) for p in source.rglob("*") if p.is_file())


def log2timeline() -> int:
    files = _source_files(Path(sys.argv[-1]))
    names = {Path(f).name for f in files}
    if "FAKE_PLASO_SLEEP" in names:
        time.sleep(30)
    if "FAKE_PLASO_FAIL" in names:
        sys.stderr.write("synthetic failure\n")
        return 1
    storage = {
        "synthetic": True,
        "parsers": _option("--parsers"),
        "files": files,
        "warn": "FAKE_PLASO_WARN" in names,
        "export_fail": "FAKE_PLASO_EXPORT_FAIL" in names,
    }
    Path(_option("--storage_file")).write_text(json.dumps(storage), encoding="utf-8")
    sys.stdout.write("Processing completed.\n")
    return 0


def _storage() -> dict[str, object]:
    data: dict[str, object] = json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
    return data


def pinfo() -> int:
    storage = _storage()
    files = storage["files"]
    count = len(files) if isinstance(files, list) else 0
    warnings = {"synthetic_parser": 3, "total": 3} if storage["warn"] else {}
    info = {
        "synthetic": True,
        "sessions": {
            "session": {
                "aborted": False,
                "product_version": "0.0.0-synthetic",
                "parser_filter_expression": storage["parsers"],
                "preferred_time_zone": "UTC",
            }
        },
        "storage_counters": {
            "parsers": {"synthetic_parser": count, "total": count},
            "warnings_by_parser": warnings,
        },
    }
    Path(_option("-w")).write_text(json.dumps(info), encoding="utf-8")
    return 0


def psort() -> int:
    storage = _storage()
    if storage["export_fail"]:
        return 1
    files = storage["files"] if isinstance(storage["files"], list) else []
    if _option("-o") == "json_line":
        lines = [
            json.dumps({"synthetic": True, "parser": "synthetic_parser", "display_name": f})
            for f in files
        ]
    else:
        lines = ["datetime,parser,display_name"]
        lines += [f"1970-01-01T00:00:00+00:00,synthetic_parser,{f}" for f in files]
    Path(_option("-w")).write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return 0
