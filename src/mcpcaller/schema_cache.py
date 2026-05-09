"""Per-server schema cache.

Caches ``tools/list``, ``resources/list``, ``prompts/list`` results so ``--help``
and flag generation don't require a network round-trip on every invocation.

Concurrency model:
- ``flock`` on ``schemas/<name>.lock`` while writing.
- TTL-based refresh: stale entries are re-fetched on demand.
- Schemas are content-hashed so we can cheaply detect server-side drift.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from mcpcaller import paths


class CachedSchema(BaseModel):
    """On-disk shape of a single cached schema file."""

    model_config = ConfigDict(extra="ignore")

    server_version: str | None = None
    fetched_at: str
    hash: str
    tools: list[dict[str, Any]] = Field(default_factory=list)
    resources: list[dict[str, Any]] = Field(default_factory=list)
    prompts: list[dict[str, Any]] = Field(default_factory=list)


def _hash_payload(tools: list, resources: list, prompts: list) -> str:
    """Stable content hash of the three primitive lists.

    JSON is canonicalised (sorted keys, no whitespace) so re-ordering by the
    server doesn't trigger a false "changed" signal.
    """
    payload = json.dumps(
        {"tools": tools, "resources": resources, "prompts": prompts},
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load(server: str) -> CachedSchema | None:
    """Read the cache for ``server`` if it exists, otherwise None."""
    p = paths.schema_path(server)
    if not p.exists():
        return None
    try:
        return CachedSchema.model_validate_json(p.read_text(encoding="utf-8"))
    except Exception:
        # Corrupt cache shouldn't wedge the user — treat as "no cache".
        return None


def save(
    server: str,
    *,
    tools: list[dict[str, Any]],
    resources: list[dict[str, Any]],
    prompts: list[dict[str, Any]],
    server_version: str | None = None,
) -> CachedSchema:
    """Atomically write a new cache file for ``server``."""
    paths.ensure_dir(paths.schemas_dir(), mode=0o700)
    cached = CachedSchema(
        server_version=server_version,
        fetched_at=datetime.now(UTC).isoformat(),
        hash=_hash_payload(tools, resources, prompts),
        tools=tools,
        resources=resources,
        prompts=prompts,
    )
    p = paths.schema_path(server)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{server}-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(cached.model_dump_json(indent=2))
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return cached


def remove(server: str) -> None:
    """Delete cache + lock for ``server``. Idempotent."""
    for path in (paths.schema_path(server), paths.schema_lock_path(server)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def is_stale(cached: CachedSchema | None, ttl_hours: int) -> bool:
    """True when the cache should be refreshed (missing or older than TTL)."""
    if cached is None:
        return True
    if ttl_hours <= 0:
        return True
    try:
        fetched = datetime.fromisoformat(cached.fetched_at)
    except ValueError:
        return True
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=UTC)
    return datetime.now(UTC) - fetched > timedelta(hours=ttl_hours)


def lock_for(server: str, *, timeout: float = 5.0) -> FileLock:
    """Return a ``FileLock`` for ``server``'s schema file.

    Caller is responsible for using it via ``with`` and handling ``Timeout``.
    """
    paths.ensure_dir(paths.schemas_dir(), mode=0o700)
    return FileLock(str(paths.schema_lock_path(server)), timeout=timeout)


# Re-exported so command modules don't need to depend directly on filelock.
LockTimeout = Timeout


def find_tool(cached: CachedSchema, name: str) -> dict[str, Any] | None:
    for t in cached.tools:
        if t.get("name") == name:
            return t
    return None


def find_prompt(cached: CachedSchema, name: str) -> dict[str, Any] | None:
    for p in cached.prompts:
        if p.get("name") == name:
            return p
    return None


def lock_path(server: str) -> Path:
    return paths.schema_lock_path(server)
