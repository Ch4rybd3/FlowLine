"""Runtime settings read from the environment (deployment configuration).

Secrets are never read from environment variables: only from files whose path
is given in ``*_FILE`` variables (Docker secrets under /run/secrets). The value
is read when needed and never logged.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from flowline.core.errors import ConfigurationError

if TYPE_CHECKING:
    from flowline.core.config import FlowLineConfig

MAX_SECRET_FILE_BYTES = 4096


def read_secret_file(path: Path) -> str:
    """Read a secret file, refusing anything but a small regular file."""
    try:
        st = path.lstat()
    except FileNotFoundError as exc:
        raise ConfigurationError(f"secret file not found: {path}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ConfigurationError(f"secret file is not a regular file: {path}")
    if st.st_size > MAX_SECRET_FILE_BYTES:
        raise ConfigurationError(f"secret file too large: {path}")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ConfigurationError(f"secret file is empty: {path}")
    return value


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    name: str
    user: str
    password_file: Path | None
    url_override: str | None = None  # tests / development only (e.g. sqlite)

    def url(self) -> str:
        if self.url_override:
            return self.url_override
        if self.password_file is None:
            raise ConfigurationError("FLOWLINE_DATABASE_PASSWORD_FILE is not set")
        password = quote(read_secret_file(self.password_file), safe="")
        return (
            f"postgresql+psycopg://{quote(self.user, safe='')}:{password}"
            f"@{self.host}:{self.port}/{quote(self.name, safe='')}"
        )


@dataclass(frozen=True)
class QueueSettings:
    host: str
    port: int
    user: str
    password_file: Path | None

    def password(self) -> str | None:
        return read_secret_file(self.password_file) if self.password_file else None


@dataclass(frozen=True)
class Settings:
    config_dir: Path
    database: DatabaseSettings
    queue: QueueSettings
    data_root_override: Path | None = None
    data_root_from_config: Path | None = None

    def with_config(self, config: FlowLineConfig) -> Settings:
        """Data root comes from ``storage.local.root`` unless FLOWLINE_DATA_ROOT is set."""
        return replace(self, data_root_from_config=Path(config.storage.local.root))

    @property
    def data_root(self) -> Path:
        root = self.data_root_override or self.data_root_from_config
        if root is None:
            raise ConfigurationError("data root unknown: configuration not loaded")
        return root

    @property
    def store_root(self) -> Path:
        return self.data_root / "store"

    @property
    def incoming_dir(self) -> Path:
        return self.data_root / "incoming"

    @property
    def staging_root(self) -> Path:
        return self.data_root / "staging"


def load_settings() -> Settings:
    def path_env(name: str) -> Path | None:
        value = _env(name)
        return Path(value) if value else None

    try:
        db_port = int(_env("FLOWLINE_DATABASE_PORT", "5432") or "5432")
        q_port = int(_env("FLOWLINE_QUEUE_PORT", "6379") or "6379")
    except ValueError as exc:
        raise ConfigurationError("database/queue ports must be integers") from exc
    return Settings(
        config_dir=Path(_env("FLOWLINE_CONFIG_DIR", "config") or "config"),
        data_root_override=path_env("FLOWLINE_DATA_ROOT"),
        database=DatabaseSettings(
            host=_env("FLOWLINE_DATABASE_HOST", "database") or "database",
            port=db_port,
            name=_env("FLOWLINE_DATABASE_NAME", "flowline") or "flowline",
            user=_env("FLOWLINE_DATABASE_USER", "flowline") or "flowline",
            password_file=path_env("FLOWLINE_DATABASE_PASSWORD_FILE"),
            url_override=_env("FLOWLINE_DATABASE_URL"),
        ),
        queue=QueueSettings(
            host=_env("FLOWLINE_QUEUE_HOST", "queue") or "queue",
            port=q_port,
            user=_env("FLOWLINE_QUEUE_USER", "default") or "default",
            password_file=path_env("FLOWLINE_QUEUE_PASSWORD_FILE"),
        ),
    )
