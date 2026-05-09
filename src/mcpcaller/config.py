"""Config file reading/writing and pydantic models.

The config file lives at ``~/.config/mcpcaller/config.json`` (or wherever
``platformdirs.user_config_dir`` resolves to) unless the user passes
``--config`` or sets ``MCPCALLER_HOME``.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from mcpcaller import paths


class Defaults(BaseModel):
    """Tunables that apply to every server unless overridden."""

    model_config = ConfigDict(extra="forbid")

    schema_ttl_hours: int = 24


# --- Server transport variants -------------------------------------------------

# We keep three concrete transport models discriminated on `transport` so we
# don't end up with a pile of optional fields and unclear semantics.


class StdioServer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: Literal["stdio"] = "stdio"
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    auth: Literal["none"] = "none"
    added_at: str | None = None


class HttpServer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transport: Literal["http", "sse"] = "http"
    url: str
    auth: Literal["none", "oauth", "header"] = "none"
    headers: dict[str, str] = Field(default_factory=dict)
    added_at: str | None = None


Server = Annotated[StdioServer | HttpServer, Field(discriminator="transport")]


class Config(BaseModel):
    """Top-level config persisted on disk."""

    model_config = ConfigDict(extra="forbid")

    current: str | None = None
    servers: dict[str, Server] = Field(default_factory=dict)
    defaults: Defaults = Field(default_factory=Defaults)


# --- Load / save --------------------------------------------------------------


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def load(path: Path | None = None) -> Config:
    """Load the config from ``path`` or the default location.

    Missing file is treated as "empty config". Any parse error bubbles up so the
    user gets a clear traceback rather than silent data loss.
    """
    p = paths.config_path(path)
    if not p.exists():
        return Config()
    raw = p.read_text(encoding="utf-8")
    if not raw.strip():
        return Config()
    data = json.loads(raw)
    return Config.model_validate(data)


def save(config: Config, path: Path | None = None) -> Path:
    """Atomically write the config out.

    We use ``tempfile + os.replace`` so a crash mid-write never produces a
    half-formed config that breaks every subsequent invocation.
    """
    p = paths.config_path(path)
    paths.ensure_dir(p.parent)
    serialized = config.model_dump_json(indent=2, exclude_none=False) + "\n"

    # NamedTemporaryFile so we get atomic move on the same filesystem.
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return p


# --- Mutation helpers --------------------------------------------------------


def add_server(
    config: Config,
    name: str,
    server: Server,
    *,
    set_current: bool | None = None,
) -> Config:
    """Insert/replace a server, optionally promoting it to current.

    ``set_current=None`` means "only set as current if this is the first server",
    matching the spec's default for ``mcpcaller add``.
    """
    is_first = not config.servers
    config.servers[name] = server
    if set_current is True or (set_current is None and is_first):
        config.current = name
    return config


def remove_server(config: Config, name: str) -> Config:
    config.servers.pop(name, None)
    if config.current == name:
        config.current = next(iter(config.servers), None)
    return config


def get_server(config: Config, name: str) -> Server:
    if name not in config.servers:
        from mcpcaller.exit_codes import USAGE_ERROR, CLIError

        raise CLIError(
            f"unknown server '{name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    return config.servers[name]
