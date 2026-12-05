"""FlowLine command line interface.

Client commands talk to the REST API (the single control path, with
authentication and audit). The token is read from ``FLOWLINE_API_TOKEN_FILE``
or ``FLOWLINE_API_TOKEN``, never from a command-line argument (it would be
visible in the process list and the shell history).

``flowline admin ...`` commands access the database directly and are meant to
be run inside the API container (bootstrap: migrations, first admin token).
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer

from flowline import __version__
from flowline.core.config import load_config
from flowline.core.errors import ConfigurationError
from flowline.core.settings import read_secret_file

app = typer.Typer(help="FlowLine DFIR pipeline.", no_args_is_help=True)
config_app = typer.Typer(help="Configuration commands.", no_args_is_help=True)
engines_app = typer.Typer(help="Engines and workers.", no_args_is_help=True)
case_app = typer.Typer(help="Investigations (cases).", no_args_is_help=True)
evidence_app = typer.Typer(help="Evidence items.", no_args_is_help=True)
job_app = typer.Typer(help="Processing jobs.", no_args_is_help=True)
artifact_app = typer.Typer(help="Produced artifacts.", no_args_is_help=True)
admin_app = typer.Typer(help="Administration (run inside the API container).", no_args_is_help=True)
token_app = typer.Typer(help="API tokens.", no_args_is_help=True)
for sub, name in (
    (config_app, "config"),
    (engines_app, "engines"),
    (case_app, "case"),
    (evidence_app, "evidence"),
    (job_app, "job"),
    (artifact_app, "artifact"),
    (admin_app, "admin"),
):
    app.add_typer(sub, name=name)
admin_app.add_typer(token_app, name="token")

ConfigDir = Annotated[
    Path,
    typer.Option(
        "--config-dir",
        envvar="FLOWLINE_CONFIG_DIR",
        help="Directory containing the FlowLine YAML configuration files.",
        file_okay=False,
    ),
]
JsonFlag = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]
TERMINAL = {"succeeded", "partial", "failed", "cancelled", "timed_out"}
_CHUNK = 1024 * 1024


def fail(message: str) -> None:
    typer.echo(f"error: {message}", err=True)
    raise typer.Exit(code=1)


# --------------------------------------------------------------------------- API client


def _token() -> str:
    path = os.environ.get("FLOWLINE_API_TOKEN_FILE")
    if path:
        try:
            return read_secret_file(Path(path))
        except ConfigurationError as exc:
            fail(str(exc))
    token = os.environ.get("FLOWLINE_API_TOKEN", "").strip()
    if not token:
        fail("no API token: set FLOWLINE_API_TOKEN_FILE (recommended) or FLOWLINE_API_TOKEN")
    return token


def client(timeout: float | None = 30.0) -> httpx.Client:
    base = os.environ.get("FLOWLINE_API_URL", "http://127.0.0.1:8000").rstrip("/")
    return httpx.Client(
        base_url=f"{base}/api/v1",
        headers={"Authorization": f"Bearer {_token()}"},
        timeout=timeout,
    )


def call(method: str, path: str, **kwargs: Any) -> Any:
    try:
        with client(kwargs.pop("timeout", 30.0)) as c:
            response = c.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        fail(f"cannot reach the API: {type(exc).__name__}")
    if response.status_code >= 400:
        try:
            detail = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = response.reason_phrase
        fail(f"{response.status_code} {detail}")
    return response.json()


def emit(data: Any, as_json: bool, lines: list[str]) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, default=str))
    else:
        for line in lines:
            typer.echo(line)


# --------------------------------------------------------------------------- local commands


@app.command()
def version() -> None:
    """Print the FlowLine version."""
    typer.echo(__version__)


@config_app.command("validate")
def config_validate(config_dir: ConfigDir = Path("config")) -> None:
    """Validate every configuration file and their cross-references."""
    try:
        cfg = load_config(config_dir)
    except ConfigurationError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    enabled = sum(1 for e in cfg.engines.engines if e.enabled)
    typer.echo(
        f"configuration valid: {len(cfg.engines.engines)} engines declared ({enabled} enabled), "
        f"{len(cfg.profiles.profiles)} profiles, "
        f"{len(cfg.artifact_mapping.families)} artifact families"
    )


@engines_app.command("list")
def engines_list(config_dir: ConfigDir = Path("config")) -> None:
    """List declared engines and their integration status (from local configuration)."""
    try:
        cfg = load_config(config_dir)
    except ConfigurationError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    for engine in cfg.engines.engines:
        state = "enabled" if engine.enabled else "disabled"
        typer.echo(
            f"{engine.id:<16} {engine.integration_status.value:<13} {state:<9} {engine.name}"
        )


# --------------------------------------------------------------------------- client commands


@app.command()
def status() -> None:
    """Check API liveness and readiness (database, schema, queue, storage)."""
    base = os.environ.get("FLOWLINE_API_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        health = httpx.get(f"{base}/api/v1/health", timeout=10)
        ready = httpx.get(f"{base}/api/v1/ready", timeout=10)
    except httpx.HTTPError as exc:
        fail(f"cannot reach the API at {base}: {type(exc).__name__}")
    typer.echo(f"api: {health.json().get('status')} (version {health.json().get('version')})")
    if ready.status_code == 200:
        checks = ready.json()["checks"]
        typer.echo("ready: " + ", ".join(f"{k}={'ok' if v else 'KO'}" for k, v in checks.items()))
    else:
        fail(f"not ready: {ready.json().get('error', {}).get('message', ready.status_code)}")


@engines_app.command("status")
def engines_status(as_json: JsonFlag = False) -> None:
    """Engines with the health reported by online workers."""
    data = call("GET", "/engines")
    lines = []
    for e in data["engines"]:
        reported = ", ".join(
            f"{r['worker_id']}:{'up' if r['available'] else 'down'}" for r in e["reported"]
        )
        lines.append(
            f"{e['id']:<16} {e['integration_status']:<13} "
            f"{'enabled' if e['enabled'] else 'disabled':<9} {reported or '-'}"
        )
    for w in data["workers"]:
        lines.append(
            f"worker {w['worker_id']}: {'online' if w['online'] else 'OFFLINE'}"
            f" (last seen {w['last_seen']})"
        )
    emit(data, as_json, lines)


@case_app.command("create")
def case_create(
    reference: str,
    title: Annotated[str, typer.Option("--title", help="Case title.")],
    description: Annotated[str, typer.Option("--description")] = "",
    as_json: JsonFlag = False,
) -> None:
    """Create an investigation."""
    data = call(
        "POST", "/cases", json={"reference": reference, "title": title, "description": description}
    )
    emit(data, as_json, [f"case {data['id']} created ({data['reference']})"])


@case_app.command("list")
def case_list(as_json: JsonFlag = False) -> None:
    """List investigations."""
    data = call("GET", "/cases", params={"limit": 200})
    emit(
        data,
        as_json,
        [f"{c['id']}  {c['reference']:<20} {c['title']}" for c in data["items"]],
    )


@case_app.command("show")
def case_show(case_id: str, as_json: JsonFlag = False) -> None:
    """Show an investigation with its evidence and jobs."""
    case = call("GET", f"/cases/{case_id}")
    evidence = call("GET", f"/cases/{case_id}/evidence", params={"limit": 200})
    jobs = call("GET", f"/cases/{case_id}/jobs", params={"limit": 200})
    lines = [f"{case['reference']}: {case['title']}", "evidence:"]
    lines += [
        f"  {e['id']}  {e['size_bytes']:>12}  {e['sha256']}  {e['original_filename']}"
        for e in evidence["items"]
    ]
    lines.append("jobs:")
    lines += [f"  {j['id']}  {j['status']:<16} {j['profile']}" for j in jobs["items"]]
    emit({"case": case, "evidence": evidence["items"], "jobs": jobs["items"]}, as_json, lines)


def _file_chunks(path: Path, digest: Any) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            yield chunk


@evidence_app.command("upload")
def evidence_upload(
    case_id: str,
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Declared kind (archive, disk_image, memory_image, file, ...). Optional: the "
            "kind is detected from the content, a difference is reported.",
        ),
    ] = None,
    as_json: JsonFlag = False,
) -> None:
    """Upload an evidence file. The SHA-256 computed locally is checked against the server's."""
    digest = hashlib.sha256()
    params = {"filename": path.name}
    if kind:
        params["kind"] = kind
    data = call(
        "POST",
        f"/cases/{case_id}/evidence",
        params=params,
        content=_file_chunks(path, digest),
        headers={"Content-Type": "application/octet-stream"},
        timeout=None,
    )
    if data["sha256"] != digest.hexdigest():
        fail(f"SHA-256 mismatch: local {digest.hexdigest()}, server {data['sha256']}")
    emit(data, as_json, [f"evidence {data['id']} stored, sha256 {data['sha256']} (verified)"])


@evidence_app.command("list")
def evidence_list(case_id: str, as_json: JsonFlag = False) -> None:
    """List the evidence of an investigation."""
    data = call("GET", f"/cases/{case_id}/evidence", params={"limit": 200})
    emit(
        data,
        as_json,
        [
            f"{e['id']}  {e['size_bytes']:>12}  {e['sha256']}  {e['original_filename']}"
            for e in data["items"]
        ],
    )


MAX_PASSWORD_FILE_BYTES = 1024

PasswordFor = Annotated[
    list[str] | None,
    typer.Option(
        "--password-for",
        help="Evidence id of an encrypted archive: its password is asked interactively "
        "(hidden input). Repeatable.",
    ),
]
PasswordFile = Annotated[
    list[str] | None,
    typer.Option(
        "--password-file",
        help="EVIDENCE_ID=PATH: read the archive password from a file readable by its owner "
        "only (mode 0600 or 0400). Repeatable. A password is never accepted as an argument.",
    ),
]


def _read_password_file(path: Path) -> str:
    """The whole file is the password, except one trailing newline."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        fail(f"cannot open password file {path}: {exc.strerror}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            fail(f"password file is not a regular file: {path}")
        if st.st_mode & 0o077:
            fail(f"password file {path} must be readable by its owner only (chmod 600)")
        raw = os.read(fd, MAX_PASSWORD_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_PASSWORD_FILE_BYTES:
        fail(f"password file too large: {path}")
    value = raw.decode("utf-8", errors="strict").removesuffix("\n").removesuffix("\r")
    if not value:
        fail(f"password file is empty: {path}")
    return value


def _archive_passwords(prompt_for: list[str] | None, files: list[str] | None) -> dict[str, str]:
    passwords: dict[str, str] = {}
    for item in files or []:
        evidence_id, sep, path = item.partition("=")
        if not sep or not evidence_id or not path:
            fail("--password-file expects EVIDENCE_ID=PATH")
        passwords[evidence_id] = _read_password_file(Path(path))
    for evidence_id in prompt_for or []:
        if not sys.stdin.isatty():
            fail("--password-for needs an interactive terminal: use --password-file")
        value = getpass.getpass(f"Archive password for evidence {evidence_id}: ")
        if not value:
            fail("empty password")
        passwords[evidence_id] = value
    return passwords


@job_app.command("create")
def job_create(
    case_id: str,
    evidence: Annotated[list[str], typer.Option("--evidence", help="Evidence id (repeatable).")],
    profile: Annotated[str, typer.Option("--profile")] = "standard",
    priority: Annotated[int | None, typer.Option("--priority", min=0, max=100)] = None,
    password_for: PasswordFor = None,
    password_file: PasswordFile = None,
    as_json: JsonFlag = False,
) -> None:
    """Create a job on evidence items with an analysis profile."""
    body: dict[str, Any] = {"evidence_ids": evidence, "profile": profile}
    if priority is not None:
        body["priority"] = priority
    passwords = _archive_passwords(password_for, password_file)
    if passwords:
        body["archive_passwords"] = passwords
    data = call("POST", f"/cases/{case_id}/jobs", json=body)
    emit(data, as_json, [f"job {data['id']} created ({data['status']})"])


@job_app.command("list")
def job_list(case_id: str, as_json: JsonFlag = False) -> None:
    """List the jobs of an investigation."""
    data = call("GET", f"/cases/{case_id}/jobs", params={"limit": 200})
    emit(
        data,
        as_json,
        [f"{j['id']}  {j['status']:<16} {j['profile']}  {j['created_at']}" for j in data["items"]],
    )


def _job_lines(detail: dict[str, Any]) -> list[str]:
    job = detail["job"]
    lines = [
        f"job {job['id']}: {job['status']}"
        + (f" ({job['status_reason']})" if job["status_reason"] else "")
    ]
    for entry in job["plan"]:
        if entry["status"] != "scheduled":
            lines.append(f"  plan: {entry['engine_id']} {entry['status']} - {entry['reason']}")
    for task in detail["tasks"]:
        lines.append(
            f"  task {task['engine_id']} {task['status']} {task['status_reason']}".rstrip()
        )
        for a in task["attempts"]:
            errors = "; ".join(f"{e['category']}: {e['message']}" for e in a["errors"])
            lines.append(f"    attempt {a['number']}: {a['status']} {errors}".rstrip())
    return lines


@job_app.command("show")
def job_show(job_id: str, as_json: JsonFlag = False) -> None:
    """Show a job, its plan, tasks and attempts."""
    detail = call("GET", f"/jobs/{job_id}")
    emit(detail, as_json, _job_lines(detail))


@job_app.command("watch")
def job_watch(job_id: str, interval: Annotated[float, typer.Option(min=0.5)] = 2.0) -> None:
    """Follow a job until it reaches a final status. Exit code 0 only if it succeeded."""
    last = None
    while True:
        detail = call("GET", f"/jobs/{job_id}")
        status_value = detail["job"]["status"]
        if status_value != last:
            typer.echo(f"{time.strftime('%H:%M:%S')} {status_value}")
            last = status_value
        if status_value in TERMINAL:
            for line in _job_lines(detail)[1:]:
                typer.echo(line)
            raise typer.Exit(code=0 if status_value == "succeeded" else 1)
        time.sleep(interval)


@job_app.command("cancel")
def job_cancel(job_id: str) -> None:
    """Request the cancellation of a job."""
    data = call("POST", f"/jobs/{job_id}/cancel")
    typer.echo(f"job {job_id}: {data['status']}")


@job_app.command("retry")
def job_retry(
    job_id: str, password_for: PasswordFor = None, password_file: PasswordFile = None
) -> None:
    """Retry the failed tasks of a finished job (new attempts, previous ones are kept).
    A (corrected) archive password can be given for a failed extraction."""
    passwords = _archive_passwords(password_for, password_file)
    data = call("POST", f"/jobs/{job_id}/retry", json={"archive_passwords": passwords})
    typer.echo(f"job {job_id}: {len(data['retried_task_ids'])} task(s) retried")
    for refusal in data["refused"]:
        typer.echo(f"  not retried: {refusal}")


@evidence_app.command("show")
def evidence_show(evidence_id: str, as_json: JsonFlag = False) -> None:
    """Show an evidence item, its detected format and its extractions."""
    data = call("GET", f"/evidence/{evidence_id}")
    extractions = call("GET", f"/evidence/{evidence_id}/extractions")
    lines = [
        f"evidence {data['id']}: {data['original_filename']}",
        f"  sha256 {data['sha256']}  size {data['size_bytes']}",
        f"  kind {data['kind']} (declared: {data.get('declared_kind') or '-'})"
        f"  format {data.get('detected_format') or '-'}"
        + ("  FORMAT MISMATCH" if data.get("format_mismatch") else "")
        + ("  encrypted" if data.get("encrypted") else ""),
    ]
    for e in extractions:
        lines.append(
            f"  extraction attempt {e['attempt_number']}: {e['status']}, "
            f"{e['files_stored']} files, {e['unrecognized_files']} unrecognized, "
            f"{e['problems']} problems"
            + ("" if e["content_available"] else ", extracted files removed")
        )
        for family, count in sorted(e["family_counts"].items()):
            lines.append(f"    {family}: {count}")
    emit({"evidence": data, "extractions": extractions}, as_json, lines)


@evidence_app.command("purge-extracted")
def evidence_purge_extracted(
    evidence_id: str,
    keep_latest: Annotated[
        bool, typer.Option("--keep-latest", help="Keep the files of the latest extraction.")
    ] = False,
) -> None:
    """Remove the extracted files of finished jobs (admin). The evidence, the inventory
    and the hashes are kept: only downloading extracted files is no longer possible."""
    extractions = call("GET", f"/evidence/{evidence_id}/extractions")
    targets = [e for e in extractions if e["content_available"]]
    if keep_latest and extractions and extractions[0]["content_available"]:
        targets = targets[1:]
    if not targets:
        typer.echo("nothing to remove")
        return
    freed = 0
    for e in targets:
        call("POST", f"/extractions/{e['id']}/purge")
        freed += e["bytes_stored"]
        typer.echo(f"extraction {e['id']} (attempt {e['attempt_number']}): files removed")
    typer.echo(f"{len(targets)} extraction(s), about {freed / 1024**3:.2f} GiB freed")


@evidence_app.command("inventory")
def evidence_inventory(
    evidence_id: str,
    family: Annotated[str | None, typer.Option("--family")] = None,
    unrecognized: Annotated[
        bool, typer.Option("--unrecognized", help="Only files matching no artifact family.")
    ] = False,
    entry_status: Annotated[
        str | None, typer.Option("--status", help="extracted, skipped or failed.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 200,
    offset: Annotated[int, typer.Option("--offset", min=0)] = 0,
    as_json: JsonFlag = False,
) -> None:
    """List the inventory of the latest extraction of an evidence item."""
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if family:
        params["family"] = family
    if unrecognized:
        params["unrecognized"] = "true"
    if entry_status:
        params["status"] = entry_status
    data = call("GET", f"/evidence/{evidence_id}/inventory", params=params)
    if data["extraction"] is None:
        emit(data, as_json, ["no extraction for this evidence item yet"])
        return

    def label(i: dict[str, Any]) -> str:
        return ",".join(i["families"]) or ("UNRECOGNIZED" if i["unrecognized"] else "-")

    lines = [
        f"{i['status']:<10} {label(i):<28} "
        f"{i['size_bytes'] if i['size_bytes'] is not None else '-':>12}  "
        f"{i['path'] or i['original_name']}" + (f"  [{i['reason']}]" if i["reason"] else "")
        for i in data["items"]
    ]
    lines.append(f"{len(data['items'])} of {data['total']} entries")
    emit(data, as_json, lines)


@artifact_app.command("list")
def artifact_list(job_id: str, as_json: JsonFlag = False) -> None:
    """List the artifacts (native outputs, logs) of a job."""
    data = call("GET", f"/jobs/{job_id}/artifacts")
    emit(
        data,
        as_json,
        [f"{a['id']}  {a['kind']:<14} {a['size_bytes']:>10}  {a['storage_key']}" for a in data],
    )


@artifact_app.command("download")
def artifact_download(
    artifact_id: str,
    output: Annotated[Path, typer.Option("--output", "-o", dir_okay=False)],
) -> None:
    """Download an artifact and verify its SHA-256. Never overwrites an existing file."""
    if output.exists():
        fail(f"{output} already exists")
    digest = hashlib.sha256()
    partial = output.with_name(output.name + ".part")
    try:
        with client(None) as c, c.stream("GET", f"/artifacts/{artifact_id}/content") as response:
            if response.status_code >= 400:
                fail(f"{response.status_code} download refused")
            expected = response.headers.get("x-flowline-sha256", "")
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                for chunk in response.iter_bytes(_CHUNK):
                    digest.update(chunk)
                    handle.write(chunk)
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        fail(f"download failed: {type(exc).__name__}")
    if digest.hexdigest() != expected:
        partial.unlink(missing_ok=True)
        fail("SHA-256 mismatch: download discarded")
    partial.rename(output)
    typer.echo(f"{output} written, sha256 {expected} (verified)")


# --------------------------------------------------------------------------- admin commands


def _admin_sessions() -> Any:
    from flowline.core.settings import load_settings
    from flowline.database.session import make_engine, make_session_factory

    engine = make_engine(load_settings().database.url())
    return engine, make_session_factory(engine)


@admin_app.command("migrate")
def admin_migrate() -> None:
    """Apply database migrations (idempotent)."""
    from flowline.database import migrate

    engine, _ = _admin_sessions()
    migrate.upgrade(engine)
    typer.echo(f"database schema at revision {migrate.current_revision(engine)}")


@token_app.command("create")
def token_create(
    name: Annotated[str, typer.Option("--name")],
    scope: Annotated[list[str], typer.Option("--scope", help="read, write or admin (repeatable).")],
    expires_in_days: Annotated[int | None, typer.Option(min=1, max=3650)] = None,
) -> None:
    """Create an API token. It is printed once, on stdout only."""
    from datetime import UTC, datetime, timedelta

    from flowline.auth.tokens import Scope
    from flowline.database.repository import Repository
    from flowline.database.session import transaction

    try:
        scopes = [Scope(s) for s in scope]
    except ValueError:
        fail("scopes must be read, write or admin")
    expires = datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
    _, sessions = _admin_sessions()
    with transaction(sessions) as s:
        repo = Repository(s)
        row, token = repo.create_token(name, scopes, "cli:admin", expires)
        repo.audit("cli:admin", "token.create", "token", row.id, {"name": name, "scopes": scope})
    typer.echo(
        f"token id {row.id} created; store this token now, it will not be shown again:", err=True
    )
    sys.stdout.write(token + "\n")


@token_app.command("list")
def token_list() -> None:
    """List API tokens (never their value)."""
    from flowline.database.repository import Repository
    from flowline.database.session import transaction

    _, sessions = _admin_sessions()
    with transaction(sessions) as s:
        for row in Repository(s).list_tokens():
            state = "revoked" if row.revoked_at else "active"
            typer.echo(f"{row.id}  {state:<8} {','.join(row.scopes):<18} {row.name}")


@token_app.command("revoke")
def token_revoke(token_id: str) -> None:
    """Revoke an API token."""
    from uuid import UUID

    from flowline.database.repository import Repository
    from flowline.database.session import transaction

    _, sessions = _admin_sessions()
    with transaction(sessions) as s:
        repo = Repository(s)
        repo.revoke_token(UUID(token_id))
        repo.audit("cli:admin", "token.revoke", "token", token_id)
    typer.echo(f"token {token_id} revoked")


if __name__ == "__main__":
    app()
