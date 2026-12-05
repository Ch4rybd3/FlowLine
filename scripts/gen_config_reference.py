"""Regenerate docs/user-guide/configuration-reference.md from the configuration schema."""

from __future__ import annotations

from pathlib import Path

from flowline.core.config_doc import render_reference

TARGET = Path(__file__).resolve().parent.parent / "docs/user-guide/configuration-reference.md"

if __name__ == "__main__":
    TARGET.write_text(render_reference(), encoding="utf-8")
    print(f"written {TARGET}")  # noqa: T201
