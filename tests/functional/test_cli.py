"""CLI client commands against the in-process API."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from flowline.api.app import create_app
from flowline.cli import main as cli
from tests.platform import Platform

runner = CliRunner()


@pytest.fixture
def cli_env(platform: Platform, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Platform:
    token_file = tmp_path / "token"
    token_file.write_text(platform.admin_token)
    token_file.chmod(0o600)
    monkeypatch.setenv("FLOWLINE_API_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("FLOWLINE_API_TOKEN", raising=False)
    app = create_app(platform.ctx)

    def fake_client(timeout: float | None = 30.0) -> TestClient:
        token = cli._token()
        return TestClient(
            app,
            base_url="http://testserver/api/v1",
            headers={"Authorization": f"Bearer {token}"},
        )

    monkeypatch.setattr(cli, "client", fake_client)
    return platform


def invoke(*args: str) -> str:
    result = runner.invoke(cli.app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_full_cli_workflow(cli_env: Platform, tmp_path: Path) -> None:
    case = json.loads(invoke("case", "create", "CLI-1", "--title", "CLI test", "--json"))
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"cli evidence")
    out = json.loads(invoke("evidence", "upload", case["id"], str(sample), "--json"))
    assert out["sha256"] == hashlib.sha256(b"cli evidence").hexdigest()
    job = json.loads(
        invoke(
            "job", "create", case["id"], "--evidence", out["id"], "--profile", "inventory", "--json"
        )
    )
    cli_env.run()  # orchestrator, worker_core and worker_ingest
    assert "succeeded" in invoke("job", "show", job["id"])
    watch = runner.invoke(cli.app, ["job", "watch", job["id"]])
    assert watch.exit_code == 0 and "succeeded" in watch.output

    artifacts = json.loads(invoke("artifact", "list", job["id"], "--json"))
    stdout = next(a for a in artifacts if a["storage_key"].endswith("stdout.log"))
    target = tmp_path / "stdout.log"
    assert "verified" in invoke("artifact", "download", stdout["id"], "-o", str(target))
    assert hashlib.sha256(target.read_bytes()).hexdigest() == stdout["sha256"]
    refused = runner.invoke(cli.app, ["artifact", "download", stdout["id"], "-o", str(target)])
    assert refused.exit_code == 1 and "already exists" in refused.output


def test_cancel_and_errors(cli_env: Platform, tmp_path: Path) -> None:
    case = json.loads(invoke("case", "create", "CLI-2", "--title", "t", "--json"))
    sample = tmp_path / "s.bin"
    sample.write_bytes(b"x")
    ev = json.loads(invoke("evidence", "upload", case["id"], str(sample), "--json"))
    job = json.loads(
        invoke(
            "job", "create", case["id"], "--evidence", ev["id"], "--profile", "inventory", "--json"
        )
    )
    assert "cancelled" in invoke("job", "cancel", job["id"])
    bad = runner.invoke(
        cli.app, ["job", "create", case["id"], "--evidence", ev["id"], "--profile", "nope"]
    )
    assert bad.exit_code == 1 and "unknown profile" in bad.output


def test_missing_token_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLOWLINE_API_TOKEN_FILE", raising=False)
    monkeypatch.delenv("FLOWLINE_API_TOKEN", raising=False)
    result = runner.invoke(cli.app, ["case", "list"])
    assert result.exit_code == 1
    assert "FLOWLINE_API_TOKEN_FILE" in result.output


def test_no_command_accepts_a_token_argument() -> None:
    import typer.main

    command = typer.main.get_command(cli.app)

    def walk(cmd):  # type: ignore[no-untyped-def]
        for param in getattr(cmd, "params", []):
            for opt in getattr(param, "opts", []):
                assert "token" not in opt.lower() or opt == "token_id", (cmd.name, opt)
        for sub in getattr(cmd, "commands", {}).values():
            walk(sub)

    walk(command)


def test_archive_password_file_and_inventory(cli_env: Platform, tmp_path: Path) -> None:
    """SYNTHETIC encrypted archive, password given through a 0600 file."""
    from tests.fixtures import archives as fx

    case = json.loads(invoke("case", "create", "CLI-3", "--title", "t", "--json"))
    archive = fx.aes_zip(
        tmp_path / "enc.zip", {"Logs/Security.evtx": b"ElfFile\x00" + b"\x00" * 64}
    )
    ev = json.loads(
        invoke("evidence", "upload", case["id"], str(archive), "--kind", "archive", "--json")
    )
    assert ev["declared_kind"] == "archive"

    loose = tmp_path / "loose.pw"
    loose.write_text(fx.PASSWORD + "\n")
    loose.chmod(0o644)
    refused = runner.invoke(
        cli.app,
        [
            "job",
            "create",
            case["id"],
            "--evidence",
            ev["id"],
            "--profile",
            "inventory",
            "--password-file",
            f"{ev['id']}={loose}",
        ],
    )
    assert refused.exit_code == 1 and "owner only" in refused.output
    assert fx.PASSWORD not in refused.output

    good = tmp_path / "good.pw"
    good.write_text(fx.PASSWORD + "\n")
    good.chmod(0o600)
    out = invoke(
        "job",
        "create",
        case["id"],
        "--evidence",
        ev["id"],
        "--profile",
        "inventory",
        "--password-file",
        f"{ev['id']}={good}",
    )
    assert fx.PASSWORD not in out
    cli_env.run()
    shown = invoke("evidence", "show", ev["id"])
    assert "windows_evtx: 1" in shown and "encrypted" in shown
    inventory = invoke("evidence", "inventory", ev["id"])
    assert "Logs/Security.evtx" in inventory and "1 of 1 entries" in inventory


def test_password_prompt_needs_a_terminal(cli_env: Platform) -> None:
    result = runner.invoke(
        cli.app,
        ["job", "create", "c", "--evidence", "e", "--password-for", "e"],
    )
    assert result.exit_code == 1 and "--password-file" in result.output
