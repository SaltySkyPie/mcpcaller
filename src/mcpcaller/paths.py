"""Filesystem locations for config, cache, and tokens.

Centralised so tests can override via ``MCPCALLER_HOME`` / ``--config``.
"""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_cache_dir, user_config_dir

_APP = "mcpcaller"


def _override_root() -> Path | None:
    """Return ``MCPCALLER_HOME`` if set; everything roots under it.

    This makes it trivial for tests (and headless deploys) to redirect every
    file mcpcaller writes into a single sandboxed directory.
    """
    raw = os.environ.get("MCPCALLER_HOME")
    return Path(raw).expanduser() if raw else None


def config_dir() -> Path:
    root = _override_root()
    return (root / "config") if root else Path(user_config_dir(_APP))


def cache_dir() -> Path:
    root = _override_root()
    return (root / "cache") if root else Path(user_cache_dir(_APP))


def config_path(override: Path | None = None) -> Path:
    if override is not None:
        return override
    return config_dir() / "config.json"


def schemas_dir() -> Path:
    return cache_dir() / "schemas"


def schema_path(server: str) -> Path:
    return schemas_dir() / f"{server}.json"


def schema_lock_path(server: str) -> Path:
    return schemas_dir() / f"{server}.lock"


def tokens_dir() -> Path:
    """File-based token fallback when no keychain is available."""
    d = config_dir() / "tokens"
    return d


def token_file_path(server: str) -> Path:
    return tokens_dir() / f"{server}.json"


def ensure_dir(path: Path, mode: int = 0o700) -> Path:
    """Create ``path`` with the given mode if it doesn't already exist."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, mode)
    except OSError:
        # Windows can't chmod the same way; permissions managed by the user there.
        pass
    return path
