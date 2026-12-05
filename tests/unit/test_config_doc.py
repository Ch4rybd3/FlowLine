from __future__ import annotations

from flowline.core.config import CONFIG_FILES
from flowline.core.config_doc import render_reference
from tests.conftest import REPO_ROOT


def test_configuration_reference_is_up_to_date() -> None:
    committed = (REPO_ROOT / "docs/user-guide/configuration-reference.md").read_text()
    assert committed == render_reference(), (
        "configuration reference outdated: run `uv run python scripts/gen_config_reference.py`"
    )


def test_every_config_field_has_a_description() -> None:
    from pydantic import BaseModel

    def walk(model: type[BaseModel]) -> None:
        for name, info in model.model_fields.items():
            ann = info.annotation
            if isinstance(ann, type) and issubclass(ann, BaseModel):
                walk(ann)  # a section: its leaf fields carry the descriptions
                continue
            assert info.description, f"{model.__name__}.{name} has no description"
            for arg in getattr(ann, "__args__", ()):
                if isinstance(arg, type) and issubclass(arg, BaseModel):
                    walk(arg)

    for model in CONFIG_FILES.values():
        walk(model)


def test_openapi_document_is_up_to_date() -> None:
    import json

    from flowline.api.app import openapi_schema

    committed = (REPO_ROOT / "docs/api/openapi.json").read_text()
    current = json.dumps(openapi_schema(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    assert committed == current, (
        "OpenAPI document outdated: run `uv run python scripts/gen_openapi.py`"
    )
