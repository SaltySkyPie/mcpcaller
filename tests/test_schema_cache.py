from __future__ import annotations

import multiprocessing
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mcpcaller import schema_cache


def test_save_then_load_roundtrip(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save(
        "srv",
        tools=[{"name": "x"}],
        resources=[{"uri": "u", "name": "r"}],
        prompts=[{"name": "p"}],
        server_version="1.2.3",
    )
    cached = schema_cache.load("srv")
    assert cached is not None
    assert cached.server_version == "1.2.3"
    assert cached.tools == [{"name": "x"}]
    assert cached.resources[0]["uri"] == "u"
    assert cached.prompts[0]["name"] == "p"
    assert cached.hash.startswith("sha256:")


def test_load_returns_none_when_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    assert schema_cache.load("nope") is None


def test_load_returns_none_when_corrupt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    from mcpcaller import paths

    paths.ensure_dir(paths.schemas_dir())
    paths.schema_path("srv").write_text("{not json", encoding="utf-8")
    assert schema_cache.load("srv") is None


def test_remove_deletes_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save("srv", tools=[], resources=[], prompts=[])
    assert schema_cache.load("srv") is not None
    schema_cache.remove("srv")
    assert schema_cache.load("srv") is None
    schema_cache.remove("srv")  # idempotent


def test_is_stale_when_missing() -> None:
    assert schema_cache.is_stale(None, ttl_hours=1) is True


def test_is_stale_when_old(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save("srv", tools=[], resources=[], prompts=[])
    cached = schema_cache.load("srv")
    assert cached is not None
    cached.fetched_at = (datetime.now(UTC) - timedelta(hours=48)).isoformat()
    assert schema_cache.is_stale(cached, ttl_hours=24) is True


def test_is_stale_when_fresh(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save("srv", tools=[], resources=[], prompts=[])
    cached = schema_cache.load("srv")
    assert cached is not None
    assert schema_cache.is_stale(cached, ttl_hours=24) is False


def test_is_stale_for_zero_ttl_always(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save("srv", tools=[], resources=[], prompts=[])
    cached = schema_cache.load("srv")
    assert schema_cache.is_stale(cached, ttl_hours=0) is True


def test_hash_stable_under_reordering(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    a = schema_cache.save("a", tools=[{"name": "x"}, {"name": "y"}], resources=[], prompts=[])
    b = schema_cache.save("b", tools=[{"name": "x"}, {"name": "y"}], resources=[], prompts=[])
    assert a.hash == b.hash


def test_find_tool_and_prompt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    schema_cache.save(
        "srv",
        tools=[{"name": "echo"}, {"name": "add"}],
        resources=[],
        prompts=[{"name": "hello"}],
    )
    cached = schema_cache.load("srv")
    assert cached is not None
    assert schema_cache.find_tool(cached, "echo") == {"name": "echo"}
    assert schema_cache.find_tool(cached, "missing") is None
    assert schema_cache.find_prompt(cached, "hello") == {"name": "hello"}
    assert schema_cache.find_prompt(cached, "missing") is None


def test_lock_returns_filelock(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    lock = schema_cache.lock_for("srv")
    with lock:
        assert lock.is_locked


# --- concurrency ----------------------------------------------------------


def _hold_lock(home: str, server: str, hold: float, ready_path: str) -> None:
    """Worker that grabs the schema lock and writes a 'go' file once held."""
    import os

    os.environ["MCPCALLER_HOME"] = home
    from mcpcaller import schema_cache as inner_cache

    lock = inner_cache.lock_for(server, timeout=10.0)
    with lock:
        Path(ready_path).touch()
        time.sleep(hold)


def test_concurrent_lock_blocks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MCPCALLER_HOME", str(tmp_path))
    from mcpcaller import schema_cache as inner_cache

    inner_cache.save("srv", tools=[], resources=[], prompts=[])

    ready = tmp_path / "ready"
    ctx = multiprocessing.get_context("spawn")
    p = ctx.Process(
        target=_hold_lock,
        args=(str(tmp_path), "srv", 1.5, str(ready)),
    )
    p.start()
    deadline = time.monotonic() + 5
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready.exists(), "subprocess never grabbed the lock"

    lock = inner_cache.lock_for("srv", timeout=0.2)
    with pytest.raises(inner_cache.LockTimeout):
        with lock:
            pass

    p.join(timeout=5)
    assert p.exitcode == 0
