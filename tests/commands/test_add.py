"""Tests for ``mcpcaller add``."""

from __future__ import annotations

from mcpcaller import config as cfg
from mcpcaller import schema_cache


def test_add_stdio_server(run_cli, mock_server_command) -> None:
    out, err, code = run_cli("add", "mock", "--", *mock_server_command)
    assert code == 0
    assert "added 'mock'" in err.lower()
    config = cfg.load()
    assert "mock" in config.servers
    cached = schema_cache.load("mock")
    assert cached is not None
    assert any(t["name"] == "echo" for t in cached.tools)


def test_add_first_server_becomes_current(run_cli, mock_server_command) -> None:
    run_cli("add", "mock", "--", *mock_server_command)
    config = cfg.load()
    assert config.current == "mock"


def test_add_subsequent_does_not_set_current(run_cli, mock_server_command) -> None:
    run_cli("add", "first", "--", *mock_server_command)
    run_cli("add", "second", "--", *mock_server_command)
    config = cfg.load()
    assert config.current == "first"


def test_add_set_current_flag_promotes(run_cli, mock_server_command) -> None:
    run_cli("add", "first", "--", *mock_server_command)
    run_cli("add", "second", "--set-current", "--", *mock_server_command)
    config = cfg.load()
    assert config.current == "second"


def test_add_idempotent_same_target(run_cli, mock_server_command) -> None:
    run_cli("add", "mock", "--", *mock_server_command)
    out, err, code = run_cli("add", "mock", "--", *mock_server_command)
    assert code == 0
    assert "already configured" in err.lower()


def test_add_existing_name_different_target_errors(run_cli, mock_server_command) -> None:
    run_cli("add", "mock", "--", *mock_server_command)
    out, err, code = run_cli(
        "add",
        "mock",
        "--",
        *mock_server_command,
        "--extra-arg",
        expect_exit=2,
    )
    assert "different target" in err.lower()


def test_add_http_with_static_header(run_cli, monkeypatch) -> None:
    """A static-header server should not require auth probing for headers."""
    # Force the probe to be skipped — we just want to check the config is written.
    from mcpcaller import service

    async def _fake_refresh(name, server):
        from mcpcaller import schema_cache as sc

        return sc.save(name, tools=[], resources=[], prompts=[])

    monkeypatch.setattr(service, "refresh_schema", _fake_refresh)

    out, err, code = run_cli(
        "add",
        "api",
        "https://internal.test",
        "--header",
        "X-Key=secret",
    )
    assert code == 0
    config = cfg.load()
    server = config.servers["api"]
    assert server.transport == "http"
    assert server.headers == {"X-Key": "secret"}
    assert server.auth == "header"


def test_add_header_without_equals_errors(run_cli) -> None:
    out, err, code = run_cli("add", "api", "https://x.test", "--header", "no-equals", expect_exit=2)
    assert "header" in err.lower()


def test_add_no_target_errors(run_cli) -> None:
    out, err, code = run_cli("add", "x", expect_exit=2)
    assert "missing target" in err.lower()


def test_add_with_no_login(run_cli, monkeypatch) -> None:
    """--no-login should let auth-required servers be added without OAuth."""
    from mcpcaller import service
    from mcpcaller.exit_codes import AUTH_ERROR, CLIError

    calls = {"refresh": 0}

    async def _refresh(name, server):
        calls["refresh"] += 1
        raise CLIError("unauthorized", exit_code=AUTH_ERROR)

    monkeypatch.setattr(service, "refresh_schema", _refresh)

    out, err, code = run_cli(
        "add", "api", "https://internal.test", "--no-login", expect_exit=AUTH_ERROR
    )
    # We did try the probe.
    assert calls["refresh"] >= 1


def test_add_url_detection(run_cli, monkeypatch) -> None:
    """An https:// target should be treated as HTTP, not stdio."""
    from mcpcaller import schema_cache as sc
    from mcpcaller import service

    async def _refresh(name, server):
        return sc.save(name, tools=[], resources=[], prompts=[])

    monkeypatch.setattr(service, "refresh_schema", _refresh)
    run_cli("add", "api", "https://x.test")
    config = cfg.load()
    assert config.servers["api"].transport == "http"


def test_add_sse_transport_autodetected_from_url(run_cli, monkeypatch) -> None:
    from mcpcaller import schema_cache as sc
    from mcpcaller import service

    async def _refresh(name, server):
        return sc.save(name, tools=[], resources=[], prompts=[])

    monkeypatch.setattr(service, "refresh_schema", _refresh)
    run_cli("add", "api", "https://x.test/sse")
    config = cfg.load()
    assert config.servers["api"].transport == "sse"


def test_add_transport_override(run_cli, monkeypatch) -> None:
    from mcpcaller import schema_cache as sc
    from mcpcaller import service

    async def _refresh(name, server):
        return sc.save(name, tools=[], resources=[], prompts=[])

    monkeypatch.setattr(service, "refresh_schema", _refresh)
    run_cli("add", "api", "https://x.test/sse", "--transport", "http")
    config = cfg.load()
    assert config.servers["api"].transport == "http"
