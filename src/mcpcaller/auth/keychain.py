"""Token storage with keyring + chmod-600 file fallback.

The token bundle for a server is one JSON document containing the access
token, refresh token, expiry, and the OAuth client metadata we discovered
during DCR. Stuffing it under a single keyring entry keeps the surface
small and avoids partial-update races.

When ``keyring`` is unavailable (headless Linux without libsecret, ``no
backend available``, ``KeyringLocked``, etc.) we fall back to a chmod-600
file in ``~/.config/mcpcaller/tokens/<server>.json``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import keyring
import keyring.errors
from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field

from mcpcaller import paths

SERVICE_PREFIX = "mcpcaller"
ENV_TOKEN_PREFIX = "MCPCALLER_TOKEN_"


class TokenBundle(BaseModel):
    """One-stop record for everything we know about a server's auth state."""

    model_config = ConfigDict(extra="ignore")

    access_token: str
    refresh_token: str | None = None
    token_type: str = "Bearer"
    expires_at: str | None = None  # ISO timestamp
    scope: str | None = None

    # OAuth server metadata that we want to keep around for refresh.
    token_endpoint: str | None = None
    registration_endpoint: str | None = None
    authorization_endpoint: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    issuer: str | None = None
    user_email: str | None = None
    # RFC 8707 resource identifier the token was bound to. Sent on refresh
    # so the AS knows which audience to issue the new token for.
    resource: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    def is_expired(self, *, leeway_seconds: int = 30) -> bool:
        if not self.expires_at:
            return False
        try:
            exp = datetime.fromisoformat(self.expires_at)
        except ValueError:
            return False
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        return datetime.now(UTC) + timedelta(seconds=leeway_seconds) >= exp


# --- Service-name helpers ----------------------------------------------------


def _service(server: str) -> str:
    return f"{SERVICE_PREFIX}:{server}"


def _username() -> str:
    return "default"


def env_override(server: str) -> str | None:
    """``MCPCALLER_TOKEN_<SERVER>`` overrides the keychain lookup entirely."""
    key = ENV_TOKEN_PREFIX + server.upper().replace("-", "_")
    return os.environ.get(key)


def file_lock_for(server: str) -> FileLock:
    paths.ensure_dir(paths.tokens_dir(), mode=0o700)
    return FileLock(str(paths.token_file_path(server)) + ".lock", timeout=5.0)


# --- Public API --------------------------------------------------------------


def load(server: str) -> TokenBundle | None:
    """Load tokens for ``server``, honouring env override + file fallback."""
    override = env_override(server)
    if override is not None:
        return TokenBundle(access_token=override)

    # Try keychain first.
    payload = _load_keychain(server)
    if payload is None:
        # File fallback.
        payload = _load_file(server)
    if payload is None:
        return None
    try:
        return TokenBundle.model_validate_json(payload)
    except Exception:
        return None


def save(server: str, bundle: TokenBundle) -> str:
    """Persist ``bundle`` for ``server``. Returns ``"keychain"`` or ``"file"``.

    Falls back to a chmod-600 file under ``~/.config/mcpcaller/tokens`` when no
    keyring backend is reachable.
    """
    payload = bundle.model_dump_json()

    # Try keychain first; gracefully degrade.
    try:
        keyring.set_password(_service(server), _username(), payload)
        # Once we can write to the keyring, also nuke any stale fallback file.
        _delete_file(server)
        return "keychain"
    except (keyring.errors.NoKeyringError, keyring.errors.KeyringError, RuntimeError):
        return _save_file(server, payload)


def delete(server: str) -> None:
    """Remove tokens from both keychain and file fallback. Idempotent."""
    try:
        keyring.delete_password(_service(server), _username())
    except (
        keyring.errors.NoKeyringError,
        keyring.errors.KeyringError,
        keyring.errors.PasswordDeleteError,
        RuntimeError,
    ):
        pass
    _delete_file(server)


# --- Internals ---------------------------------------------------------------


def _load_keychain(server: str) -> str | None:
    try:
        return keyring.get_password(_service(server), _username())
    except (keyring.errors.NoKeyringError, keyring.errors.KeyringError, RuntimeError):
        return None


def _load_file(server: str) -> str | None:
    p = paths.token_file_path(server)
    if not p.exists():
        return None
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def _save_file(server: str, payload: str) -> str:
    paths.ensure_dir(paths.tokens_dir(), mode=0o700)
    p = paths.token_file_path(server)
    with file_lock_for(server):
        # Write + chmod 600 atomically-ish. We write to temp, chmod, rename.
        tmp = Path(str(p) + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, p)
    return "file"


def _delete_file(server: str) -> None:
    p = paths.token_file_path(server)
    try:
        p.unlink()
    except FileNotFoundError:
        pass
