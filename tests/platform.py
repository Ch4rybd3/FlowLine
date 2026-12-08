"""In-process FlowLine platform for tests: real code, SQLite, in-memory transport.

The integrity engine runs the real /usr/bin/sha256sum and the ingest engine the
real extraction code. worker_plaso runs the real Plaso adapter and run driver
with SYNTHETIC stand-ins for the Plaso tools (tests/fixtures/fake_plaso: no real
forensic result); the real Plaso is tested in the deployed stack (e2e.sh).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from flowline.api.app import create_app
from flowline.api.context import ApiContext
from flowline.auth.tokens import Scope
from flowline.core.config import FlowLineConfig, load_config
from flowline.database import migrate
from flowline.database.repository import Repository
from flowline.database.session import make_engine, make_session_factory, transaction
from flowline.engines.contract import EngineAdapter
from flowline.engines.plaso import PlasoAdapter
from flowline.orchestration.service import Orchestrator
from flowline.security.process import ProcessRunner, ResourceLimits
from flowline.storage.local import LocalStorage
from flowline.transport.memory import MemoryTransport
from flowline.worker.registry import adapters_for
from flowline.worker.runtime import WorkerRuntime

FAKE_PLASO = Path(__file__).resolve().parent / "fixtures" / "fake_plaso"


def fake_plaso_adapter() -> PlasoAdapter:
    """The real adapter, pointed at the SYNTHETIC Plaso tools."""
    return PlasoAdapter(
        tools_dir=FAKE_PLASO, package_init=FAKE_PLASO / "plaso_init.py", image="synthetic"
    )


@dataclass
class Platform:
    root: Path
    config: FlowLineConfig
    ctx: ApiContext
    client: TestClient
    transport: MemoryTransport
    orchestrator: Orchestrator
    admin_token: str

    def headers(self, token: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token or self.admin_token}"}

    def make_worker(
        self, worker: str = "worker_core", consumer: str | None = None
    ) -> WorkerRuntime:
        secret_dir = None
        if worker == "worker_ingest":
            secret_dir = self.root / "secrets-tmpfs"
            secret_dir.mkdir(mode=0o700, exist_ok=True)
        (self.root / "staging" / worker).mkdir(parents=True, exist_ok=True)
        adapters: dict[str, EngineAdapter] = (
            {"plaso": fake_plaso_adapter()}
            if worker == "worker_plaso"
            else adapters_for(worker, self.config)
        )
        return WorkerRuntime(
            worker=worker,
            consumer=consumer or f"{worker}-1",
            secret_dir=secret_dir,
            transport=self.transport,
            adapters=adapters,
            store_root=self.root / "store",
            staging_root=self.root / "staging" / worker,
            runner=ProcessRunner(kill_grace_seconds=1, max_stream_bytes=1024 * 1024),
            limits=ResourceLimits(max_memory_bytes=1024**3),
            heartbeat_seconds=0,
        )

    def run(self, *workers: WorkerRuntime, rounds: int = 6) -> None:
        """Drive orchestrator and workers (worker_core, worker_ingest and worker_plaso
        by default)."""
        if not workers:
            workers = (
                self.make_worker(),
                self.make_worker("worker_ingest"),
                self.make_worker("worker_plaso"),
            )
        for _ in range(rounds):
            self.orchestrator.tick()
            for worker in workers:
                worker.tick()
        self.orchestrator.tick()

    def token(self, *scopes: Scope) -> str:
        with transaction(self.ctx.sessions) as s:
            _, token = Repository(s).create_token("test", list(scopes), "tests")
        return token

    # Convenience API helpers -----------------------------------------------------------

    def create_case(self, reference: str = "CASE-001") -> str:
        r = self.client.post(
            "/api/v1/cases", json={"reference": reference, "title": "Test"}, headers=self.headers()
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def upload(self, case_id: str, content: bytes, filename: str = "sample.bin") -> dict:  # type: ignore[type-arg]
        r = self.client.post(
            f"/api/v1/cases/{case_id}/evidence",
            params={"filename": filename},
            content=content,
            headers={**self.headers(), "Content-Type": "application/octet-stream"},
        )
        assert r.status_code == 201, r.text
        return r.json()  # type: ignore[no-any-return]

    def create_job(self, case_id: str, evidence_ids: list[str], profile: str = "inventory") -> str:
        r = self.client.post(
            f"/api/v1/cases/{case_id}/jobs",
            json={"evidence_ids": evidence_ids, "profile": profile},
            headers=self.headers(),
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def job(self, job_id: str) -> dict:  # type: ignore[type-arg]
        r = self.client.get(f"/api/v1/jobs/{job_id}", headers=self.headers())
        assert r.status_code == 200, r.text
        return r.json()  # type: ignore[no-any-return]


def build_platform(root: Path, config_dir: Path, engine: Engine | None = None) -> Platform:
    for sub in ("store", "incoming", "staging"):
        (root / sub).mkdir(parents=True)
    config = load_config(config_dir)
    if engine is None:
        engine = make_engine(f"sqlite:///{root / 'flowline.db'}")
    migrate.upgrade(engine)
    sessions = make_session_factory(engine)
    transport = MemoryTransport()
    storage = LocalStorage(root / "store")
    ctx = ApiContext(
        config=config,
        engine=engine,
        sessions=sessions,
        storage=storage,
        incoming_dir=root / "incoming",
        transport=transport,
        frontend_dir=Path(__file__).resolve().parent.parent / "frontend",
    )
    with transaction(sessions) as s:
        _, admin = Repository(s).create_token("admin", [Scope.ADMIN], "tests")
    orchestrator = Orchestrator(
        sessions=sessions,
        transport=transport,
        config=config,
        storage=storage,
        staging_root=root / "staging",
    )
    orchestrator.startup()
    return Platform(
        root=root,
        config=config,
        ctx=ctx,
        client=TestClient(create_app(ctx)),
        transport=transport,
        orchestrator=orchestrator,
        admin_token=admin,
    )
