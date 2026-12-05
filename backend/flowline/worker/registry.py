"""Which adapters each worker hosts. Engine specifics stay out of the orchestrator."""

from __future__ import annotations

from collections.abc import Callable

from flowline.engines.contract import EngineAdapter
from flowline.engines.integrity import IntegrityCheckAdapter

WORKER_ADAPTERS: dict[str, list[Callable[[], EngineAdapter]]] = {
    "worker_core": [IntegrityCheckAdapter],
}


def adapters_for(worker: str) -> dict[str, EngineAdapter]:
    factories = WORKER_ADAPTERS.get(worker)
    if factories is None:
        raise KeyError(f"unknown worker {worker!r}")
    adapters = [factory() for factory in factories]
    return {adapter.engine_id: adapter for adapter in adapters}
