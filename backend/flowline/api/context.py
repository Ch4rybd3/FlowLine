"""Dependencies shared by the API routes (built once, injectable in tests)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from flowline.core.config import FlowLineConfig
from flowline.storage.local import LocalStorage
from flowline.transport.base import Transport


@dataclass
class ApiContext:
    config: FlowLineConfig
    engine: Engine
    sessions: sessionmaker[Session]
    storage: LocalStorage
    incoming_dir: Path
    transport: Transport | None
    frontend_dir: Path | None = None
