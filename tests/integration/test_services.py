"""Integration tests against real PostgreSQL and Valkey.

Skipped unless the services are provided:
    FLOWLINE_TEST_DATABASE_URL=postgresql+psycopg://user:pass@host:port/db
    FLOWLINE_TEST_VALKEY_URL=redis://host:port/0
(``./scripts/integration.sh`` starts throwaway containers and runs them.)
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration

DB_URL = os.environ.get("FLOWLINE_TEST_DATABASE_URL")
VALKEY_URL = os.environ.get("FLOWLINE_TEST_VALKEY_URL")


@pytest.fixture
def valkey():  # type: ignore[no-untyped-def]
    if not VALKEY_URL:
        pytest.skip("FLOWLINE_TEST_VALKEY_URL not set")
    import redis

    from flowline.transport.valkey import ValkeyTransport

    client = redis.Redis.from_url(VALKEY_URL)
    client.flushdb()
    yield ValkeyTransport(client)
    client.flushdb()


def test_valkey_dispatch_read_ack_cycle(valkey) -> None:  # type: ignore[no-untyped-def]
    stream = f"flowline:q:test{uuid4().hex[:8]}"
    valkey.ensure_group(stream)
    valkey.ensure_group(stream)  # idempotent
    entry = valkey.send(stream, b"payload")
    assert valkey.exists(stream, entry)
    assert not valkey.is_delivered(stream, entry)
    deliveries = valkey.read([stream], "c1", 10, 0)
    assert [(d.entry_id, d.payload) for d in deliveries] == [(entry, b"payload")]
    assert valkey.is_delivered(stream, entry)
    # Not acknowledged: still pending for the same consumer after a "crash".
    assert [d.entry_id for d in valkey.claim_pending(stream, "c1")] == [entry]
    valkey.ack(stream, entry)
    assert valkey.claim_pending(stream, "c1") == []


def test_valkey_undelivered_message_can_be_withdrawn(valkey) -> None:  # type: ignore[no-untyped-def]
    stream = f"flowline:q:test{uuid4().hex[:8]}"
    valkey.ensure_group(stream)
    entry = valkey.send(stream, b"x")
    assert valkey.delete(stream, entry)
    assert not valkey.exists(stream, entry)
    assert valkey.read([stream], "c1", 10, 0) == []


def test_valkey_entry_deleted_while_pending_is_still_acknowledgeable(valkey) -> None:  # type: ignore[no-untyped-def]
    stream = f"flowline:q:test{uuid4().hex[:8]}"
    valkey.ensure_group(stream)
    entry = valkey.send(stream, b"x")
    valkey.read([stream], "c1", 10, 0)
    valkey.delete(stream, entry)
    pending = valkey.claim_pending(stream, "c1")
    assert [(d.entry_id, d.payload) for d in pending] == [(entry, b"")]
    valkey.ack(stream, entry)
    assert valkey.claim_pending(stream, "c1") == []


def test_valkey_pubsub(valkey) -> None:  # type: ignore[no-untyped-def]
    import time

    sub = valkey.subscribe("flowline:events:cancel")
    valkey.publish("flowline:events:cancel", b"hello")
    deadline = time.monotonic() + 5
    received = None
    while received is None and time.monotonic() < deadline:
        received = sub.poll()
        time.sleep(0.05)
    sub.close()
    assert received == b"hello"


def test_valkey_errors_are_typed_and_secret_free() -> None:
    import redis

    from flowline.transport.base import TransportError
    from flowline.transport.valkey import ValkeyTransport

    transport = ValkeyTransport(
        redis.Redis(host="127.0.0.1", port=1, password="s3cr3t-value", socket_connect_timeout=1)
    )
    assert transport.ping() is False
    with pytest.raises(TransportError) as info:
        transport.send("flowline:q:x", b"x")
    assert "s3cr3t-value" not in str(info.value)


@pytest.fixture
def pg_engine():  # type: ignore[no-untyped-def]
    if not DB_URL:
        pytest.skip("FLOWLINE_TEST_DATABASE_URL not set")
    from sqlalchemy import text

    from flowline.database.session import make_engine

    engine = make_engine(DB_URL)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    yield engine
    engine.dispose()


def test_postgres_migrations_upgrade_downgrade(pg_engine) -> None:  # type: ignore[no-untyped-def]
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from flowline.database import migrate
    from flowline.database.tables import Base

    assert not migrate.is_up_to_date(pg_engine)
    migrate.upgrade(pg_engine)
    assert migrate.is_up_to_date(pg_engine)
    with pg_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff
    migrate.downgrade(pg_engine, "base")
    assert migrate.current_revision(pg_engine) is None
    migrate.upgrade(pg_engine)


def test_postgres_full_pipeline(pg_engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Same in-process platform as the functional tests, on PostgreSQL."""
    from flowline.database import migrate
    from flowline.database.session import make_session_factory
    from tests.conftest import CONFIG_DIR
    from tests.platform import build_platform

    migrate.upgrade(pg_engine)
    platform = build_platform(tmp_path / "data", CONFIG_DIR, engine=pg_engine)
    case_id = platform.create_case()
    evidence = platform.upload(case_id, b"synthetic content on postgres")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    assert make_session_factory(pg_engine) is not None


def test_postgres_archive_inventory(pg_engine, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Extraction, bulk inventory insert and filters (JSONB, LIKE) on PostgreSQL.
    SYNTHETIC archive."""
    from flowline.database import migrate
    from tests.conftest import CONFIG_DIR
    from tests.fixtures import archives as fx
    from tests.platform import build_platform

    migrate.upgrade(pg_engine)
    platform = build_platform(tmp_path / "data", CONFIG_DIR, engine=pg_engine)
    case_id = platform.create_case()
    files = {f"Logs/{i}.evtx": b"ElfFile\x00" + bytes(64) for i in range(30)}
    files["notes/a_b%.txt"] = b"unrecognized"
    content = fx.zip_files(tmp_path / "c.zip", files).read_bytes()
    evidence = platform.upload(case_id, content, "c.zip")
    job_id = platform.create_job(case_id, [evidence["id"]])
    platform.run()
    assert platform.job(job_id)["job"]["status"] == "succeeded"
    headers = platform.headers()
    inv = platform.client.get(
        f"/api/v1/evidence/{evidence['id']}/inventory",
        params={"family": "windows_evtx", "limit": 10},
        headers=headers,
    ).json()
    assert inv["total"] == 30 and len(inv["items"]) == 10
    assert inv["extraction"]["family_counts"] == {"windows_evtx": 30}
    unknown = platform.client.get(
        f"/api/v1/evidence/{evidence['id']}/inventory",
        params={"unrecognized": "true"},
        headers=headers,
    ).json()
    assert [i["path"] for i in unknown["items"]] == ["notes/a_b%.txt"]
    # LIKE wildcards in the family filter are escaped.
    none = platform.client.get(
        f"/api/v1/evidence/{evidence['id']}/inventory",
        params={"family": "windows_e_tx"},
        headers=headers,
    ).json()
    assert none["total"] == 0


def test_valkey_secret_is_single_use(valkey) -> None:  # type: ignore[no-untyped-def]
    from flowline.transport.base import TransportError

    ref = "sec_" + uuid4().hex + uuid4().hex[:8]
    valkey.put_secret(ref, b"pw", 60)
    with pytest.raises(TransportError):
        valkey.put_secret(ref, b"other", 60)
    assert valkey.take_secret(ref) == b"pw"
    assert valkey.take_secret(ref) is None
    valkey.put_secret("sec_" + uuid4().hex + "x" * 8, b"pw", 60)
    other = "sec_" + uuid4().hex + uuid4().hex[:8]
    valkey.put_secret(other, b"pw", 60)
    valkey.drop_secret(other)
    assert valkey.take_secret(other) is None
