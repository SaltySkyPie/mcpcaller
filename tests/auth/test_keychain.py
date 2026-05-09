from __future__ import annotations

import multiprocessing
import os
import stat
from datetime import UTC, datetime, timedelta

import keyring.errors

from mcpcaller.auth import keychain
from mcpcaller.auth.keychain import TokenBundle


def _bundle() -> TokenBundle:
    return TokenBundle(
        access_token="atok",
        refresh_token="rtok",
        token_endpoint="https://example.com/token",
        client_id="cid",
        expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )


def test_save_and_load_via_keychain() -> None:
    keychain.save("srv", _bundle())
    loaded = keychain.load("srv")
    assert loaded is not None
    assert loaded.access_token == "atok"
    assert loaded.refresh_token == "rtok"
    assert loaded.token_endpoint == "https://example.com/token"


def test_load_returns_none_when_missing() -> None:
    assert keychain.load("nope") is None


def test_delete_is_idempotent() -> None:
    keychain.delete("nope")
    keychain.save("srv", _bundle())
    keychain.delete("srv")
    assert keychain.load("srv") is None
    keychain.delete("srv")  # double-delete fine


def test_env_override_takes_precedence(monkeypatch) -> None:
    keychain.save("srv", _bundle())
    monkeypatch.setenv("MCPCALLER_TOKEN_SRV", "from-env")
    loaded = keychain.load("srv")
    assert loaded is not None
    assert loaded.access_token == "from-env"


def test_env_override_handles_dashes(monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_TOKEN_MY_APP", "tok")
    loaded = keychain.load("my-app")
    assert loaded is not None and loaded.access_token == "tok"


def test_file_fallback_when_keyring_fails(tmp_path, monkeypatch) -> None:
    """When the keyring backend explodes, we fall back to chmod-600 file."""

    def boom(*_a, **_k):
        raise keyring.errors.NoKeyringError("no backend")

    monkeypatch.setattr("keyring.set_password", boom)
    monkeypatch.setattr("keyring.get_password", boom)

    where = keychain.save("srv", _bundle())
    assert where == "file"

    # Now load() should still find it via the file path.
    loaded = keychain.load("srv")
    assert loaded is not None and loaded.access_token == "atok"

    # File should be chmod 600 on POSIX.
    if os.name != "nt":
        from mcpcaller import paths

        mode = stat.S_IMODE(paths.token_file_path("srv").stat().st_mode)
        assert mode == 0o600


def test_token_bundle_expiry_check() -> None:
    fresh = TokenBundle(
        access_token="x", expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    )
    assert fresh.is_expired() is False

    expired = TokenBundle(
        access_token="x", expires_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    )
    assert expired.is_expired() is True

    none = TokenBundle(access_token="x")
    assert none.is_expired() is False  # no expiry == infinite


def test_token_bundle_handles_naive_datetime() -> None:
    """ISO strings without tz should be treated as UTC."""
    naive = (datetime.now() + timedelta(minutes=10)).isoformat()
    b = TokenBundle(access_token="x", expires_at=naive)
    assert b.is_expired() is False


def test_corrupt_keychain_payload_returns_none(memory_keyring) -> None:
    memory_keyring.set_password("mcpcaller:srv", "default", "{not json")
    assert keychain.load("srv") is None


def _save_in_process(home: str, server: str) -> None:
    os.environ["MCPCALLER_HOME"] = home
    # Simulate keyring being unavailable so we exercise the file path
    import keyring as kr
    import keyring.errors as kr_errors

    def boom(*_a, **_k):
        raise kr_errors.NoKeyringError("no backend")

    kr.set_password = boom  # type: ignore[assignment]
    kr.get_password = boom  # type: ignore[assignment]

    from mcpcaller.auth import keychain as inner

    bundle = TokenBundle(access_token="from-" + str(os.getpid()))
    inner.save(server, bundle)


def test_concurrent_file_writes_dont_corrupt(tmp_path, monkeypatch) -> None:
    """Two processes writing to the file token store shouldn't corrupt it."""
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_save_in_process, args=(str(tmp_path), "srv")) for _ in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=10)
    for p in procs:
        assert p.exitcode == 0, "subprocess died"
    # File should be readable JSON.
    from mcpcaller import paths

    payload = paths.token_file_path("srv").read_text()
    assert payload.startswith("{")
    bundle = TokenBundle.model_validate_json(payload)
    assert bundle.access_token.startswith("from-")
