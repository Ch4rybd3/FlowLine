"""Worker entry point: ``flowline-worker`` (environment-configured)."""

from __future__ import annotations

import logging
import os
import signal
import socket
import stat
import sys
from pathlib import Path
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


def _secret_dir() -> Path | None:
    """Private directory (tmpfs in deployment) where single-use secrets are written
    for the engine, only for workers that accept secrets (FLOWLINE_SECRET_DIR)."""
    value = os.environ.get("FLOWLINE_SECRET_DIR", "")
    if not value:
        return None
    path = Path(value)
    try:
        st = path.lstat()
    except OSError:
        log.error("FLOWLINE_SECRET_DIR does not exist")
        sys.exit(2)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        log.error("FLOWLINE_SECRET_DIR must be a directory owned by the worker user, mode 0700")
        sys.exit(2)
    return path


def main() -> None:
    settings = load_settings()
    config = load_config(settings.config_dir)
    settings = settings.with_config(config)
    configure_logging(config.pipeline.log_level, config.pipeline.log_format.value)
    worker = os.environ.get("FLOWLINE_WORKER_ID", "")
    try:
        adapters = adapters_for(worker, config)
    except KeyError:
        log.error("unknown or missing FLOWLINE_WORKER_ID")
        sys.exit(2)
    limits_cfg = config.security.process
    secret_dir = _secret_dir()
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
            secret_dir=secret_dir,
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
