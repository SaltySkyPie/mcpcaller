from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcpcaller import config as cfg
from mcpcaller.config import Config, HttpServer, StdioServer
from mcpcaller.exit_codes import CLIError


def test_load_returns_empty_when_missing(tmp_path: Path) -> None:
    config = cfg.load(tmp_path / "missing.json")
    assert isinstance(config, Config)
    assert config.servers == {}
    assert config.current is None


def test_load_returns_empty_when_file_blank(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    p.write_text("\n", encoding="utf-8")
    assert cfg.load(p).servers == {}


def test_save_atomic(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    config = Config()
    cfg.add_server(config, "fs", StdioServer(command="echo", args=["x"]))
    cfg.save(config, p)
    data = json.loads(p.read_text())
    assert data["servers"]["fs"]["command"] == "echo"
    assert data["servers"]["fs"]["args"] == ["x"]
    # No leftover .tmp files.
    assert not list(p.parent.glob("*.tmp"))


def test_save_then_load_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    config = Config(current="srv")
    cfg.add_server(
        config,
        "srv",
        HttpServer(transport="http", url="https://x", auth="header", headers={"k": "v"}),
        set_current=True,
    )
    cfg.save(config, p)
    loaded = cfg.load(p)
    assert loaded.current == "srv"
    assert "srv" in loaded.servers
    server = loaded.servers["srv"]
    assert isinstance(server, HttpServer)
    assert server.headers == {"k": "v"}


def test_add_server_promotes_first_to_current(tmp_path: Path) -> None:
    config = Config()
    cfg.add_server(config, "first", StdioServer(command="x"))
    assert config.current == "first"
    cfg.add_server(config, "second", StdioServer(command="y"))
    # second add doesn't override current by default.
    assert config.current == "first"
    cfg.add_server(config, "third", StdioServer(command="z"), set_current=True)
    assert config.current == "third"


def test_remove_server_clears_current_if_needed(tmp_path: Path) -> None:
    config = Config()
    cfg.add_server(config, "a", StdioServer(command="x"))
    cfg.add_server(config, "b", StdioServer(command="y"), set_current=True)
    cfg.remove_server(config, "b")
    # Should fall back to one of the remaining servers (here "a").
    assert config.current == "a"
    cfg.remove_server(config, "a")
    assert config.current is None


def test_remove_unknown_server_is_noop() -> None:
    config = Config()
    cfg.remove_server(config, "missing")  # no exception
    assert config.servers == {}


def test_get_server_unknown_raises_clierror() -> None:
    config = Config()
    with pytest.raises(CLIError):
        cfg.get_server(config, "nope")


def test_extra_keys_rejected_with_explicit_models() -> None:
    """We use ``extra='forbid'`` so typos in config don't go silently."""
    raw = {
        "current": None,
        "servers": {
            "x": {"transport": "stdio", "command": "echo", "extra_typo": True},
        },
    }
    with pytest.raises(Exception):
        Config.model_validate(raw)


def test_save_creates_parent_dirs(tmp_path: Path) -> None:
    p = tmp_path / "deeper" / "still" / "config.json"
    cfg.save(Config(), p)
    assert p.exists()


def test_utcnow_iso_returns_iso_string() -> None:
    s = cfg.utcnow_iso()
    assert "T" in s
    assert s.endswith("+00:00") or s.endswith("Z")
