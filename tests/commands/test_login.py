"""Tests for ``mcpcaller login``."""

from __future__ import annotations

from mcpcaller import config as cfg
from mcpcaller.auth import keychain
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.config import HttpServer
from mcpcaller.exit_codes import USAGE_ERROR


def test_login_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("login", "missing", expect_exit=USAGE_ERROR)
    assert "unknown" in err.lower()


def test_login_stdio_server_errors(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("login", "mock", expect_exit=USAGE_ERROR)
    assert "not an http server" in err.lower()


def test_login_runs_browser_flow_and_persists_token(run_cli, monkeypatch) -> None:
    """Login should call browser_flow and store the resulting bundle."""
    # Set up an HTTP server in config (skipping the schema probe).
    from mcpcaller import schema_cache

    config = cfg.Config()
    cfg.add_server(config, "api", HttpServer(transport="http", url="https://x.test", auth="oauth"))
    cfg.save(config)
    schema_cache.save("api", tools=[], resources=[], prompts=[])

    captured: dict[str, str] = {}

    async def _fake_browser(server_url, **kwargs):
        captured["url"] = server_url
        return TokenBundle(access_token="ATOK", refresh_token="RTOK")

    async def _fake_refresh_schema(name, server):
        return schema_cache.load(name)

    monkeypatch.setattr("mcpcaller.commands.login.oauth.browser_flow", _fake_browser)
    monkeypatch.setattr("mcpcaller.commands.login.service.refresh_schema", _fake_refresh_schema)

    out, err, code = run_cli("login", "api")
    assert code == 0
    assert "logged in" in err.lower()
    assert captured["url"] == "https://x.test"
    bundle = keychain.load("api")
    assert bundle is not None and bundle.access_token == "ATOK"


def test_login_device_code_path(run_cli, monkeypatch) -> None:
    from mcpcaller import schema_cache

    config = cfg.Config()
    cfg.add_server(config, "api", HttpServer(transport="http", url="https://x.test", auth="oauth"))
    cfg.save(config)
    schema_cache.save("api", tools=[], resources=[], prompts=[])

    called: dict[str, bool] = {}

    async def _device(*a, **kw):
        called["device"] = True
        return TokenBundle(access_token="DEV")

    async def _refresh(name, server):
        return schema_cache.load(name)

    monkeypatch.setattr("mcpcaller.commands.login.oauth.device_code_flow", _device)
    monkeypatch.setattr("mcpcaller.commands.login.service.refresh_schema", _refresh)

    out, err, code = run_cli("login", "api", "--device-code")
    assert code == 0
    assert called.get("device") is True
