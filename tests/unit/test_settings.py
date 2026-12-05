from __future__ import annotations

from pathlib import Path

import pytest

from flowline.core.config import load_config
from flowline.core.errors import ConfigurationError
from flowline.core.settings import load_settings, read_secret_file
from tests.conftest import CONFIG_DIR

ENV = (
    "FLOWLINE_DATA_ROOT",
    "FLOWLINE_DATABASE_URL",
    "FLOWLINE_DATABASE_PASSWORD_FILE",
    "FLOWLINE_DATABASE_PORT",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def test_data_root_comes_from_configuration() -> None:
    settings = load_settings().with_config(load_config(CONFIG_DIR))
    assert settings.data_root == Path("/data")
    assert settings.store_root == Path("/data/store")
    assert settings.staging_root == Path("/data/staging")


def test_data_root_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FLOWLINE_DATA_ROOT", str(tmp_path))
    settings = load_settings().with_config(load_config(CONFIG_DIR))
    assert settings.incoming_dir == tmp_path / "incoming"


def test_data_root_requires_configuration() -> None:
    with pytest.raises(ConfigurationError):
        _ = load_settings().store_root


def test_database_url_built_from_password_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = tmp_path / "pw"
    secret.write_text("p@ss/word:x\n")
    monkeypatch.setenv("FLOWLINE_DATABASE_PASSWORD_FILE", str(secret))
    url = load_settings().database.url()
    assert url.startswith("postgresql+psycopg://flowline:")
    assert "p%40ss%2Fword%3Ax@database:5432/flowline" in url


def test_invalid_port_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOWLINE_DATABASE_PORT", "abc")
    with pytest.raises(ConfigurationError):
        load_settings()


@pytest.mark.parametrize("content", [b"", b"\n", b"x" * 5000])
def test_secret_file_must_be_small_and_non_empty(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "s"
    path.write_bytes(content)
    with pytest.raises(ConfigurationError):
        read_secret_file(path)


def test_secret_file_must_be_regular(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to("/etc/hostname")
    with pytest.raises(ConfigurationError):
        read_secret_file(link)
