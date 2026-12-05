"""Worker entry point: ``flowline-worker`` (environment-configured)."""

from __future__ import annotations

import logging
import os
import signal
import socket
import sys
from types import FrameType

from flowline.core.config import load_config
from flowline.core.errors import FlowLineError
from flowline.core.logging import configure_logging
from flowline.core.settings import load_settings
from flowline.security.process import ProcessRunner, ResourceLimits
from flowline.transport.valkey import ValkeyTransport
from flowline.worker.registry import adapters_for
from flowline.worker.runtime import WorkerRuntime

log = logging.getLogger("flowline.worker")


def main() -> None:
    settings = load_settings()
    config = load_config(settings.config_dir)
    settings = settings.with_config(config)
    configure_logging(config.pipeline.log_level, config.pipeline.log_format.value)
    worker = os.environ.get("FLOWLINE_WORKER_ID", "")
    try:
        adapters = adapters_for(worker)
    except KeyError:
        log.error("unknown or missing FLOWLINE_WORKER_ID")
        sys.exit(2)
    limits_cfg = config.security.process
    try:
        runtime = WorkerRuntime(
            worker=worker,
            consumer=f"{worker}-{socket.gethostname()}"[:128],
            transport=ValkeyTransport.from_settings(settings.queue),
            adapters=adapters,
            store_root=settings.store_root,
            staging_root=settings.staging_root / worker,
            runner=ProcessRunner(
                kill_grace_seconds=limits_cfg.kill_grace_seconds,
                max_stream_bytes=limits_cfg.max_captured_stream_bytes,
            ),
            limits=ResourceLimits(
                max_memory_bytes=limits_cfg.max_memory_bytes,
                max_processes=limits_cfg.max_processes,
                max_file_bytes=limits_cfg.max_output_file_bytes,
            ),
            heartbeat_seconds=config.pipeline.worker_heartbeat_seconds,
        )
    except FlowLineError as exc:
        log.error("worker cannot start: %s", exc)
        sys.exit(1)

    def stop(signum: int, _frame: FrameType | None) -> None:
        log.info("stop requested (signal %s)", signum)
        runtime.stop_requested = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("worker started", extra={"worker": worker, "engines": sorted(adapters)})
    try:
        runtime.run_forever()
    except FlowLineError as exc:
        log.error("worker stopped on error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
