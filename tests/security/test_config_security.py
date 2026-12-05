from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from flowline.core.config import load_config
from flowline.core.errors import ConfigurationError

pytestmark = pytest.mark.security


def _set(config_dir: Path, filename: str, mutate) -> None:  # type: ignore[no-untyped-def]
    path = config_dir / filename
    data = yaml.safe_load(path.read_text())
    mutate(data)
    path.write_text(yaml.safe_dump(data))


def test_cors_wildcard_rejected(config_copy: Path) -> None:
    _set(config_copy, "security.yaml", lambda d: d["api"].update(cors_allowed_origins=["*"]))
    with pytest.raises(ConfigurationError, match=r"'\*'"):
        load_config(config_copy)


def test_planned_engine_cannot_be_enabled(config_copy: Path) -> None:
    def enable_first_planned(d):  # type: ignore[no-untyped-def]
        next(e for e in d["engines"] if e["integration_status"] == "planned").update(enabled=True)

    _set(config_copy, "engines.yaml", enable_first_planned)
    with pytest.raises(ConfigurationError, match="only planned"):
        load_config(config_copy)


def test_engine_network_access_cannot_be_granted(config_copy: Path) -> None:
    _set(config_copy, "engines.yaml", lambda d: d["engines"][0].update(network_access=True))
    with pytest.raises(ConfigurationError, match="network_access"):
        load_config(config_copy)


def test_profile_cannot_carry_commands(config_copy: Path) -> None:
    _set(config_copy, "profiles.yaml", lambda d: d["profiles"][0].update(command="rm -rf /"))
    with pytest.raises(ConfigurationError, match="command"):
        load_config(config_copy)


def test_unsafe_yaml_tags_are_not_executed(config_copy: Path, tmp_path: Path) -> None:
    marker = tmp_path / "pwned"
    (config_copy / "pipeline.yaml").write_text(
        f"!!python/object/apply:os.system ['touch {marker}']\n"
    )
    with pytest.raises(ConfigurationError, match="invalid YAML"):
        load_config(config_copy)
    assert not marker.exists()


def test_absolute_or_traversal_globs_rejected(config_copy: Path) -> None:
    _set(
        config_copy,
        "artifact_mapping.yaml",
        lambda d: d["families"][0].update(path_globs=["../../etc/*"]),
    )
    with pytest.raises(ConfigurationError, match="relative"):
        load_config(config_copy)


def test_oversized_config_rejected(config_copy: Path) -> None:
    (config_copy / "pipeline.yaml").write_text("# " + "x" * (1024 * 1024 + 10))
    with pytest.raises(ConfigurationError, match="too large"):
        load_config(config_copy)


def test_timeouts_cannot_be_disabled(config_copy: Path) -> None:
    _set(config_copy, "security.yaml", lambda d: d["process"].update(default_timeout_seconds=0))
    with pytest.raises(ConfigurationError, match="default_timeout_seconds"):
        load_config(config_copy)
