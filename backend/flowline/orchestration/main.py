"""Orchestrator entry point: ``flowline-orchestrator``."""

from __future__ import annotations

import logging
import signal
import sys
from types import FrameType

from flowline.core.config import load_config
from flowline.core.errors import FlowLineError
from flowline.core.logging import configure_logging
from flowline.core.settings import load_settings
from flowline.database import migrate
from flowline.database.session import make_engine, make_session_factory
from flowline.orchestration.service import Orchestrator
from flowline.storage.local import LocalStorage
from flowline.transport.valkey import ValkeyTransport

log = logging.getLogger("flowline.orchestrator")


def main() -> None:
    settings = load_settings()
    config = load_config(settings.config_dir)
    settings = settings.with_config(config)
    configure_logging(config.pipeline.log_level, config.pipeline.log_format.value)
    engine = make_engine(settings.database.url())
    if not migrate.is_up_to_date(engine):
        log.error("database schema is not up to date: run the migrate service first")
        sys.exit(2)
    orchestrator = Orchestrator(
        sessions=make_session_factory(engine),
        transport=ValkeyTransport.from_settings(settings.queue),
        config=config,
        storage=LocalStorage(settings.store_root),
        staging_root=settings.staging_root,
    )

    def stop(signum: int, _frame: FrameType | None) -> None:
        log.info("stop requested (signal %s)", signum)
        orchestrator.stop_requested = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("orchestrator started", extra={"workers": orchestrator.workers})
    try:
        orchestrator.run_forever()
    except FlowLineError as exc:
        log.error("orchestrator stopped on error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
