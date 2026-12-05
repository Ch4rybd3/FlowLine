"""Regenerate docs/api/openapi.json from the API code."""

from __future__ import annotations

import json
from pathlib import Path

from flowline.api.app import openapi_schema

TARGET = Path(__file__).resolve().parent.parent / "docs/api/openapi.json"


def render() -> str:
    return json.dumps(openapi_schema(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


if __name__ == "__main__":
    TARGET.write_text(render(), encoding="utf-8")
    print(f"written {TARGET}")  # noqa: T201
