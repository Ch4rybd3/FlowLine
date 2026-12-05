"""Generate the configuration reference (Markdown) from the configuration models."""

from __future__ import annotations

import json
from enum import Enum
from typing import Any, Literal, get_args, get_origin

from annotated_types import Ge, Le
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from flowline.core.config import CONFIG_FILES

HEADER = """# Configuration reference

<!-- GENERATED FILE - do not edit. Run: uv run python scripts/gen_config_reference.py -->

This page is generated from the configuration schema (`backend/flowline/core/config.py`).
Every parameter lists its type, default value, accepted range and, when relevant, its
security impact. Unknown keys are rejected. Secrets are never configured in these files.
"""


def _type_name(annotation: Any) -> str:
    if get_origin(annotation) is Literal:
        return " or ".join(json.dumps(a) for a in get_args(annotation))
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return " or ".join(json.dumps(m.value) for m in annotation)
    text = getattr(annotation, "__name__", None) or str(annotation)
    return text.replace("typing.", "").replace("flowline.core.config.", "")


def _default(info: FieldInfo) -> str:
    if info.default_factory is not None:
        value = info.default_factory()  # type: ignore[call-arg]
        if isinstance(value, BaseModel):
            return "(section)"
    else:
        value = info.default
    if value is PydanticUndefined:
        return "**required**"
    if isinstance(value, Enum):
        value = value.value
    return f"`{json.dumps(value)}`"


def _constraints(info: FieldInfo) -> str:
    parts: list[str] = []
    for meta in info.metadata:
        if isinstance(meta, Ge):
            parts.append(f">= {meta.ge}")
        elif isinstance(meta, Le):
            parts.append(f"<= {meta.le}")
        elif hasattr(meta, "pattern") and meta.pattern:
            parts.append(f"pattern `{meta.pattern}`")
        elif hasattr(meta, "min_length") and meta.min_length:
            parts.append(f"min length {meta.min_length}")
    return ", ".join(parts)


def _escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _rows(model: type[BaseModel], prefix: str) -> list[str]:
    rows: list[str] = []
    for name, info in model.model_fields.items():
        key = f"{prefix}{name}"
        annotation = info.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            rows.extend(_rows(annotation, f"{key}."))
            continue
        extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
        security = str(extra.get("security", ""))
        rows.append(
            "| `{}` | {} | {} | {} | {} | {} |".format(
                key,
                _escape(_type_name(annotation)),
                _default(info),
                _escape(_constraints(info)),
                _escape(info.description or ""),
                _escape(security),
            )
        )
    return rows


def _list_item_section(model: type[BaseModel]) -> list[str]:
    lines: list[str] = []
    for name, info in model.model_fields.items():
        args = getattr(info.annotation, "__args__", ())
        if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
            lines += [
                "",
                f"Each entry of `{name}`:",
                "",
                "| Key | Type | Default | Constraints | Description | Security |",
                "|---|---|---|---|---|---|",
                *_rows(args[0], ""),
            ]
    return lines


def render_reference() -> str:
    out = [HEADER]
    for filename, model in CONFIG_FILES.items():
        out += [
            f"## `config/{filename}`",
            "",
            "| Key | Type | Default | Constraints | Description | Security |",
            "|---|---|---|---|---|---|",
            *_rows(model, ""),
            *_list_item_section(model),
            "",
        ]
    return "\n".join(out).rstrip() + "\n"
