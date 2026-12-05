from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from flowline import __version__
from flowline.api.app import create_app
from flowline.cli.main import app as cli_app
from tests.conftest import CONFIG_DIR


def test_health_endpoint_and_security_headers() -> None:
    client = TestClient(create_app())
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_interactive_docs_are_not_exposed() -> None:
    client = TestClient(create_app())
    assert client.get("/docs").status_code == 404
    assert client.get("/api/v1/openapi.json").status_code == 200


def test_cli_config_validate_ok() -> None:
    result = CliRunner().invoke(cli_app, ["config", "validate", "--config-dir", str(CONFIG_DIR)])
    assert result.exit_code == 0, result.output
    assert "0 enabled" in result.output


def test_cli_config_validate_reports_errors(config_copy: Path) -> None:
    (config_copy / "security.yaml").write_text("archive: [1, 2]\n")
    result = CliRunner().invoke(cli_app, ["config", "validate", "--config-dir", str(config_copy)])
    assert result.exit_code == 1
    assert "security.yaml" in result.output
