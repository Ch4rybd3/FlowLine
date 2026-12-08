"""Which adapters each worker hosts. Engine specifics stay out of the orchestrator."""

from __future__ import annotations

from collections.abc import Callable

from flowline.core.config import FlowLineConfig
from flowline.engines.contract import EngineAdapter
from flowline.engines.ingest import IngestAdapter
from flowline.engines.integrity import IntegrityCheckAdapter
from flowline.engines.plaso import PlasoAdapter

WORKER_ADAPTERS: dict[str, list[Callable[[FlowLineConfig], EngineAdapter]]] = {
    "worker_core": [lambda config: IntegrityCheckAdapter()],
    "worker_ingest": [lambda config: IngestAdapter(config.security.archive)],
    "worker_plaso": [lambda config: PlasoAdapter()],
}


def adapters_for(worker: str, config: FlowLineConfig) -> dict[str, EngineAdapter]:
    factories = WORKER_ADAPTERS.get(worker)
    if factories is None:
        raise KeyError(f"unknown worker {worker!r}")
    adapters = [factory(config) for factory in factories]
    return {adapter.engine_id: adapter for adapter in adapters}
