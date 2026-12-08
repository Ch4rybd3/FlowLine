from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from flowline.core.config import load_config
from flowline.core.errors import ConfigurationError
from tests.conftest import CONFIG_DIR


def _edit(config_dir: Path, filename: str, mutate) -> None:  # type: ignore[no-untyped-def]
    path = config_dir / filename
    data = yaml.safe_load(path.read_text())
    mutate(data)
    path.write_text(yaml.safe_dump(data))


def test_shipped_configuration_is_valid() -> None:
    cfg = load_config(CONFIG_DIR)
    assert cfg.storage.backend == "local"


def test_only_validated_engines_are_enabled() -> None:
    """Phase 3: the integrity check (sha256sum), ingest (identification and archive
    extraction, ADR-0014) and Plaso, the first forensic engine (ADR-0019)."""
    cfg = load_config(CONFIG_DIR)
    enabled = [e.id for e in cfg.engines.engines if e.enabled]
    assert enabled == ["integrity_check", "ingest", "plaso"]
    others = [e for e in cfg.engines.engines if e.id not in enabled]
    assert all(e.integration_status.value == "planned" for e in others)
    # Only ingest may produce extracted trees and receive archive passwords.
    assert [e.id for e in cfg.engines.engines if "extraction" in e.produces] == ["ingest"]
    assert [e.id for e in cfg.engines.engines if e.accepts_secrets] == ["ingest"]
    # Only Plaso recognizes its inputs itself; disk and memory images wait for Phases 5-6.
    assert [e.id for e in cfg.engines.engines if e.accepts_unrecognized] == ["plaso"]
    plaso = cfg.engines.get("plaso")
    assert plaso is not None
    assert not {"disk_image", "memory_image"} & set(plaso.accepted_families)
    assert plaso.parameters["parsers"] == "!filestat"


def test_engine_parameters_are_scalars_without_free_form_text(config_copy: Path) -> None:
    def add(d: dict) -> None:  # type: ignore[type-arg]
        d["engines"][2]["parameters"] = {"parsers": "!filestat; rm -rf /"}

    _edit(config_copy, "engines.yaml", add)
    with pytest.raises(ConfigurationError):
        load_config(config_copy)

    def nested(d: dict) -> None:  # type: ignore[type-arg]
        d["engines"][2]["parameters"] = {"workers": [1, 2]}

    _edit(config_copy, "engines.yaml", nested)
    with pytest.raises(ConfigurationError):
        load_config(config_copy)


def test_pre_task_must_reference_a_declared_engine(config_copy: Path) -> None:
    _edit(config_copy, "pipeline.yaml", lambda d: d.update(pre_tasks=["ghost"]))
    with pytest.raises(ConfigurationError, match="pre_tasks"):
        load_config(config_copy)


def test_missing_file_is_reported(config_copy: Path) -> None:
    (config_copy / "profiles.yaml").unlink()
    with pytest.raises(ConfigurationError, match=r"profiles\.yaml"):
        load_config(config_copy)


def test_unknown_key_is_rejected(config_copy: Path) -> None:
    _edit(config_copy, "pipeline.yaml", lambda d: d.update(typo_key=1))
    with pytest.raises(ConfigurationError, match="typo_key"):
        load_config(config_copy)


def test_out_of_range_value_is_rejected(config_copy: Path) -> None:
    _edit(
        config_copy, "pipeline.yaml", lambda d: d["concurrency"].update(global_max_running_tasks=0)
    )
    with pytest.raises(ConfigurationError, match="global_max_running_tasks"):
        load_config(config_copy)


def test_profile_referencing_unknown_engine_is_rejected(config_copy: Path) -> None:
    _edit(config_copy, "profiles.yaml", lambda d: d["profiles"][0]["engines"].append("ghost"))
    with pytest.raises(ConfigurationError, match="unknown engine 'ghost'"):
        load_config(config_copy)


def test_engine_referencing_unknown_family_is_rejected(config_copy: Path) -> None:
    _edit(
        config_copy,
        "engines.yaml",
        lambda d: d["engines"][0]["accepted_families"].append("nope"),
    )
    with pytest.raises(ConfigurationError, match="unknown family 'nope'"):
        load_config(config_copy)


def test_duplicate_engine_ids_are_rejected(config_copy: Path) -> None:
    _edit(config_copy, "engines.yaml", lambda d: d["engines"].append(dict(d["engines"][0])))
    with pytest.raises(ConfigurationError, match="duplicate engine ids"):
        load_config(config_copy)


def test_empty_file_uses_defaults(config_copy: Path) -> None:
    (config_copy / "pipeline.yaml").write_text("")
    assert load_config(config_copy).pipeline.concurrency.global_max_running_tasks == 4
