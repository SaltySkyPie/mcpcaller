"""Tests for ``mcpcaller logout`` and ``mcpcaller refresh-token``."""

from __future__ import annotations

from mcpcaller import config as cfg
from mcpcaller.auth import keychain
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.config import HttpServer
from mcpcaller.exit_codes import USAGE_ERROR


def _seed_oauth_server() -> None:
    config = cfg.Config()
    cfg.add_server(config, "api", HttpServer(transport="http", url="https://x.test", auth="oauth"))
    cfg.save(config)


def test_logout_wipes_tokens(run_cli) -> None:
    _seed_oauth_server()
    keychain.save("api", TokenBundle(access_token="x"))

    out, err, code = run_cli("logout", "api")
    assert code == 0
    assert keychain.load("api") is None
    # Server still in config.
    assert "api" in cfg.load().servers


def test_logout_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("logout", "missing", expect_exit=USAGE_ERROR)
    assert "unknown" in err.lower()


def test_logout_idempotent_without_token(run_cli) -> None:
    _seed_oauth_server()
    out, err, code = run_cli("logout", "api")
    assert code == 0


def test_refresh_token_uses_stored_refresh(run_cli, monkeypatch) -> None:
    _seed_oauth_server()
    keychain.save(
        "api",
        TokenBundle(
            access_token="OLD",
            refresh_token="R",
            token_endpoint="https://x.test/token",
        ),
    )

    async def _refresh(bundle):
        return TokenBundle(access_token="NEW", refresh_token="R")

    async def _refresh_schema(name, server):
        from mcpcaller import schema_cache

        return schema_cache.save(name, tools=[], resources=[], prompts=[])

    monkeypatch.setattr("mcpcaller.commands.logout.oauth_module.refresh", _refresh)
    monkeypatch.setattr("mcpcaller.commands.logout.service.refresh_schema", _refresh_schema)

    out, err, code = run_cli("refresh-token", "api")
    assert code == 0
    bundle = keychain.load("api")
    assert bundle is not None and bundle.access_token == "NEW"


def test_refresh_token_no_token_errors(run_cli) -> None:
    _seed_oauth_server()
    out, err, code = run_cli("refresh-token", "api", expect_exit=USAGE_ERROR)
    assert "no tokens" in err.lower()


def test_refresh_token_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("refresh-token", "missing", expect_exit=USAGE_ERROR)
    assert "unknown" in err.lower()
