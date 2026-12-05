"""Security tests of the REST API: authentication, scopes, uploads, leakage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.routing import APIRoute
from sqlalchemy import select, text

from flowline.api.routes import router
from flowline.auth.tokens import Scope
from flowline.database.session import transaction
from flowline.database.tables import ApiTokenRow
from tests.platform import Platform, build_platform

pytestmark = pytest.mark.security

PUBLIC = {"/api/v1/health", "/api/v1/ready", "/api/v1/openapi.json"}


def test_every_non_public_route_requires_a_token(platform: Platform) -> None:
    routes = [r for r in router.routes if isinstance(r, APIRoute) and r.path not in PUBLIC]
    assert len(routes) > 15
    dummy = "00000000-0000-0000-0000-000000000000"
    for route in routes:
        path = route.path.replace("{case_id}", dummy).replace("{job_id}", dummy)
        path = path.replace("{evidence_id}", dummy).replace("{artifact_id}", dummy)
        path = path.replace("{token_id}", dummy)
        for method in route.methods:
            r = platform.client.request(method, path)
            assert r.status_code == 401, (method, path, r.status_code)


@pytest.mark.parametrize(
    "header",
    ["Bearer ", "Bearer flt_short", "Basic abc", "Bearer flt_" + "A" * 43, "flt_" + "A" * 43],
)
def test_invalid_tokens_rejected(platform: Platform, header: str) -> None:
    r = platform.client.get("/api/v1/cases", headers={"Authorization": header})
    assert r.status_code == 401


def test_scopes_are_enforced(platform: Platform) -> None:
    read = platform.token(Scope.READ)
    write = platform.token(Scope.WRITE)
    body = {"reference": "C-1", "title": "t"}
    assert (
        platform.client.post("/api/v1/cases", json=body, headers=platform.headers(read)).status_code
        == 403
    )
    assert (
        platform.client.post(
            "/api/v1/cases", json=body, headers=platform.headers(write)
        ).status_code
        == 201
    )
    assert platform.client.get("/api/v1/cases", headers=platform.headers(read)).status_code == 200
    assert platform.client.get("/api/v1/tokens", headers=platform.headers(write)).status_code == 403
    assert platform.client.get("/api/v1/audit", headers=platform.headers(write)).status_code == 403


def test_revoked_and_expired_tokens_rejected(platform: Platform) -> None:
    token = platform.token(Scope.READ)
    tokens = platform.client.get("/api/v1/tokens", headers=platform.headers()).json()
    token_id = next(t["id"] for t in tokens if t["name"] == "test")
    assert platform.client.get("/api/v1/whoami", headers=platform.headers(token)).status_code == 200
    platform.client.post(f"/api/v1/tokens/{token_id}/revoke", headers=platform.headers())
    assert platform.client.get("/api/v1/whoami", headers=platform.headers(token)).status_code == 401

    expiring = platform.token(Scope.READ)
    with transaction(platform.ctx.sessions) as s:
        for row in s.scalars(select(ApiTokenRow).where(ApiTokenRow.revoked_at.is_(None))):
            if row.name == "test":
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert (
        platform.client.get("/api/v1/whoami", headers=platform.headers(expiring)).status_code == 401
    )


def test_tokens_are_shown_once_and_stored_hashed(platform: Platform) -> None:
    r = platform.client.post(
        "/api/v1/tokens", json={"name": "ci", "scopes": ["read"]}, headers=platform.headers()
    )
    assert r.status_code == 201
    token = r.json()["token"]
    listing = platform.client.get("/api/v1/tokens", headers=platform.headers()).text
    assert token not in listing
    with transaction(platform.ctx.sessions) as s:
        dump = " ".join(str(row) for row in s.execute(text("SELECT * FROM api_tokens")).all())
        audit = " ".join(str(row) for row in s.execute(text("SELECT * FROM audit_events")).all())
    assert token not in dump and token[4:] not in dump
    assert token not in audit and platform.admin_token not in audit


def test_upload_size_limit_enforced_while_streaming(tmp_path: Path, config_copy: Path) -> None:
    sec = yaml.safe_load((config_copy / "security.yaml").read_text())
    sec["api"]["max_upload_bytes"] = 1024 * 1024
    (config_copy / "security.yaml").write_text(yaml.safe_dump(sec))
    platform = build_platform(tmp_path / "data", config_copy)
    case_id = platform.create_case()

    def chunks():  # type: ignore[no-untyped-def]
        for _ in range(17):
            yield b"x" * 65536  # 1 MiB + 64 KiB, no Content-Length header

    r = platform.client.post(
        f"/api/v1/cases/{case_id}/evidence",
        params={"filename": "big.bin"},
        content=chunks(),
        headers=platform.headers(),
    )
    assert r.status_code == 413
    assert list((platform.root / "incoming").iterdir()) == []
    assert list((platform.root / "store").rglob("original")) == []


def test_declared_content_length_over_limit_rejected_early(platform: Platform) -> None:
    case_id = platform.create_case()
    r = platform.client.post(
        f"/api/v1/cases/{case_id}/evidence",
        params={"filename": "x"},
        content=b"x",
        headers={**platform.headers(), "Content-Length": str(10**15)},
    )
    assert r.status_code == 413


def test_hostile_filename_is_display_only(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"data", "../../etc/pass\x00wd\n.ZIP")
    assert evidence["original_filename"] == "passwd.ZIP"
    assert evidence["declared_extension"] == ".zip"
    assert evidence["storage_key"].startswith(f"evidence/{case_id}/")
    assert not Path("/etc/passwd.ZIP").exists()


def test_empty_upload_rejected(platform: Platform) -> None:
    case_id = platform.create_case()
    r = platform.client.post(
        f"/api/v1/cases/{case_id}/evidence",
        params={"filename": "empty"},
        content=b"",
        headers=platform.headers(),
    )
    assert r.status_code == 422
    assert list((platform.root / "store").rglob("original")) == []


def test_upload_to_unknown_case_rejected(platform: Platform) -> None:
    r = platform.client.post(
        "/api/v1/cases/00000000-0000-0000-0000-000000000000/evidence",
        params={"filename": "x"},
        content=b"x",
        headers=platform.headers(),
    )
    assert r.status_code == 404


def test_job_cannot_use_evidence_of_another_case(platform: Platform) -> None:
    case_a = platform.create_case("A")
    case_b = platform.create_case("B")
    evidence = platform.upload(case_a, b"data")
    r = platform.client.post(
        f"/api/v1/cases/{case_b}/jobs",
        json={"evidence_ids": [evidence["id"]], "profile": "integrity"},
        headers=platform.headers(),
    )
    assert r.status_code == 422


def test_unknown_profile_and_extra_fields_rejected(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"data")
    for body in (
        {"evidence_ids": [evidence["id"]], "profile": "nope"},
        {"evidence_ids": [evidence["id"]], "profile": "integrity", "command": "rm -rf /"},
    ):
        r = platform.client.post(
            f"/api/v1/cases/{case_id}/jobs", json=body, headers=platform.headers()
        )
        assert r.status_code == 422, body


def test_validation_errors_do_not_echo_values(platform: Platform) -> None:
    r = platform.client.post(
        "/api/v1/cases",
        json={"reference": "../SECRET-VALUE-123", "title": "t"},
        headers=platform.headers(),
    )
    assert r.status_code == 422
    assert "SECRET-VALUE-123" not in r.text


def test_duplicate_case_reference_conflict(platform: Platform) -> None:
    platform.create_case("DUP")
    r = platform.client.post(
        "/api/v1/cases", json={"reference": "DUP", "title": "t"}, headers=platform.headers()
    )
    assert r.status_code == 409


def test_rate_limit(tmp_path: Path, config_copy: Path) -> None:
    sec = yaml.safe_load((config_copy / "security.yaml").read_text())
    sec["api"]["rate_limit_per_minute"] = 10
    (config_copy / "security.yaml").write_text(yaml.safe_dump(sec))
    platform = build_platform(tmp_path / "data", config_copy)
    codes = [platform.client.get("/api/v1/health").status_code for _ in range(12)]
    assert codes[:10] == [200] * 10
    assert codes[10:] == [429, 429]


def test_sensitive_operations_are_audited(platform: Platform) -> None:
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"data")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=platform.headers())
    actions = [
        e["action"] for e in platform.client.get("/api/v1/audit", headers=platform.headers()).json()
    ]
    for expected in ("case.create", "evidence.upload", "job.create", "job.cancel"):
        assert expected in actions


def test_ui_is_served_with_strict_csp(platform: Platform) -> None:
    r = platform.client.get("/ui/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
