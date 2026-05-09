"""Tests for the ``mcpcaller.service`` glue layer."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from datetime import UTC

import pytest

from mcpcaller import config as cfg
from mcpcaller import schema_cache, service
from mcpcaller.auth import keychain
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.config import HttpServer, StdioServer


def _stdio_server(repo_root) -> StdioServer:
    return StdioServer(
        command=sys.executable,
        args=["-m", "tests.fixtures.mock_mcp_server"],
        env={"PYTHONPATH": str(repo_root)},
    )


@pytest.mark.asyncio
async def test_get_token_no_oauth_returns_none(repo_root) -> None:
    server = _stdio_server(repo_root)
    assert await service.get_token("x", server) is None


@pytest.mark.asyncio
async def test_get_token_oauth_returns_bundle(monkeypatch) -> None:
    server = HttpServer(transport="http", url="https://x.test", auth="oauth")
    keychain.save("api", TokenBundle(access_token="ATOK"))
    bundle = await service.get_token("api", server)
    assert bundle is not None and bundle.access_token == "ATOK"


@pytest.mark.asyncio
async def test_get_token_refreshes_when_expired(monkeypatch) -> None:
    """An expired bundle with a refresh token triggers a refresh."""
    from datetime import datetime, timedelta

    server = HttpServer(transport="http", url="https://x.test", auth="oauth")
    expired = TokenBundle(
        access_token="OLD",
        refresh_token="R",
        token_endpoint="https://x.test/token",
        expires_at=(datetime.now(UTC) - timedelta(seconds=10)).isoformat(),
    )
    keychain.save("api", expired)

    async def _fake_refresh(b):
        return TokenBundle(access_token="NEW", refresh_token=b.refresh_token)

    monkeypatch.setattr("mcpcaller.service.oauth.refresh", _fake_refresh)
    bundle = await service.get_token("api", server)
    assert bundle is not None and bundle.access_token == "NEW"
    # Persisted.
    assert keychain.load("api").access_token == "NEW"


@pytest.mark.asyncio
async def test_session_for_stdio_works(repo_root) -> None:
    server = _stdio_server(repo_root)
    async with service.session_for("mock", server) as session:
        tools = await session.list_tools()
        assert any(t.name == "echo" for t in tools.tools)


@pytest.mark.asyncio
async def test_refresh_schema_persists(repo_root) -> None:
    server = _stdio_server(repo_root)
    cfg.save(cfg.Config(servers={"mock": server}, current="mock"))
    cached = await service.refresh_schema("mock", server)
    assert any(t["name"] == "echo" for t in cached.tools)
    # File on disk too.
    on_disk = schema_cache.load("mock")
    assert on_disk is not None and on_disk.hash == cached.hash


@pytest.mark.asyncio
async def test_ensure_schema_uses_cache_when_fresh(repo_root, monkeypatch) -> None:
    server = _stdio_server(repo_root)
    config = cfg.Config(servers={"mock": server}, current="mock")
    cfg.save(config)
    # Seed a fresh cache.
    schema_cache.save("mock", tools=[{"name": "fake"}], resources=[], prompts=[])

    calls = {"refreshes": 0}

    async def _fake_refresh(name, server):
        calls["refreshes"] += 1
        return schema_cache.load(name)

    monkeypatch.setattr(service, "refresh_schema", _fake_refresh)
    cached = await service.ensure_schema("mock", config)
    assert calls["refreshes"] == 0
    assert cached.tools[0]["name"] == "fake"


@pytest.mark.asyncio
async def test_ensure_schema_force_refreshes(repo_root, monkeypatch) -> None:
    server = _stdio_server(repo_root)
    config = cfg.Config(servers={"mock": server}, current="mock")
    cfg.save(config)
    schema_cache.save("mock", tools=[{"name": "fake"}], resources=[], prompts=[])

    calls = {"refreshes": 0}

    async def _fake_refresh(name, server):
        calls["refreshes"] += 1
        return schema_cache.load(name)

    monkeypatch.setattr(service, "refresh_schema", _fake_refresh)
    await service.ensure_schema("mock", config, force=True)
    assert calls["refreshes"] == 1


# --- Regression tests for the 1.0 bug-fix pass ---------------------------


@pytest.mark.asyncio
async def test_session_for_lazy_login_persists_auth_to_disk(monkeypatch) -> None:
    """After a successful lazy login, the on-disk config should remember
    that this server now uses oauth — otherwise the next invocation would
    ignore the keychain token and force another login."""
    from mcpcaller.exit_codes import AUTH_ERROR, CLIError

    server = HttpServer(transport="http", url="https://x.test", auth="none")
    config = cfg.Config()
    cfg.add_server(config, "api", server)
    cfg.save(config)

    attempt = {"n": 0}

    @asynccontextmanager
    async def _fake_open_session(srv, **kw):
        attempt["n"] += 1
        if attempt["n"] == 1:
            raise CLIError("401", exit_code=AUTH_ERROR)

        class _Session:
            pass

        yield _Session()

    async def _fake_browser(server_url, **kwargs):
        return TokenBundle(access_token="NEW", refresh_token="R")

    monkeypatch.setattr(service.transport, "open_session", _fake_open_session)
    monkeypatch.setattr(service.oauth, "browser_flow", _fake_browser)

    async with service.session_for("api", server) as s:
        assert s is not None

    # Persisted
    on_disk = cfg.load()
    assert isinstance(on_disk.servers["api"], HttpServer)
    assert on_disk.servers["api"].auth == "oauth"
    assert keychain.load("api").access_token == "NEW"


@pytest.mark.asyncio
async def test_session_for_yields_exactly_once_on_retry_failure(monkeypatch) -> None:
    """If the second attempt also fails, the caller should see a clean
    CLIError, not a "generator didn't yield" RuntimeError from
    asynccontextmanager."""
    from mcpcaller.exit_codes import AUTH_ERROR, CLIError

    server = HttpServer(transport="http", url="https://x.test", auth="oauth")
    config = cfg.Config()
    cfg.add_server(config, "api", server)
    cfg.save(config)

    @asynccontextmanager
    async def _fake_open_session(srv, **kw):
        raise CLIError("401", exit_code=AUTH_ERROR)
        yield  # pragma: no cover

    async def _fake_browser(server_url, **kwargs):
        return TokenBundle(access_token="NEW")

    monkeypatch.setattr(service.transport, "open_session", _fake_open_session)
    monkeypatch.setattr(service.oauth, "browser_flow", _fake_browser)

    with pytest.raises(CLIError) as ctx:
        async with service.session_for("api", server) as _:
            pass  # pragma: no cover
    assert ctx.value.exit_code == AUTH_ERROR


@pytest.mark.asyncio
async def test_fetch_schemas_propagates_non_method_not_found_errors(
    monkeypatch,
) -> None:
    """A real auth/transport blip during list_resources must NOT be silently
    cached as `[]` for 24h."""
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    class _Cap:
        resources = object()
        prompts = None

    class _FakeSession:
        def get_server_capabilities(self):
            return _Cap()

        async def list_tools(self):
            class _R:
                tools = []

            return _R()

        async def list_resources(self):
            raise McpError(ErrorData(code=-32000, message="upstream timeout"))

    with pytest.raises(McpError):
        await service.fetch_schemas(_FakeSession())


@pytest.mark.asyncio
async def test_fetch_schemas_swallows_method_not_found(monkeypatch) -> None:
    """-32601 (method not found) means "no entries". Quiet fall-through is OK."""
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    class _Cap:
        resources = object()
        prompts = object()

    class _FakeSession:
        def get_server_capabilities(self):
            return _Cap()

        async def list_tools(self):
            class _R:
                tools = []

            return _R()

        async def list_resources(self):
            raise McpError(ErrorData(code=-32601, message="not implemented"))

        async def list_prompts(self):
            raise McpError(ErrorData(code=-32601, message="not implemented"))

    out = await service.fetch_schemas(_FakeSession())
    assert out == {"tools": [], "resources": [], "prompts": []}


@pytest.mark.asyncio
async def test_refresh_schema_lock_timeout_uses_transport_error(monkeypatch, repo_root) -> None:
    """LockTimeout should raise CLIError(TRANSPORT_ERROR), not AUTH_ERROR —
    a stuck cache lock is a resource-contention issue, not auth."""
    from mcpcaller.exit_codes import TRANSPORT_ERROR, CLIError

    server = _stdio_server(repo_root)
    config = cfg.Config(servers={"mock": server}, current="mock")
    cfg.save(config)

    @asynccontextmanager
    async def _fake_session(srv_name, srv, **kw):
        class _S:
            def get_server_capabilities(self):
                return None

            async def list_tools(self):
                class _R:
                    tools = []

                return _R()

        yield _S()

    class _Boom:
        def __enter__(self):
            raise schema_cache.LockTimeout("locked")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(service, "session_for", _fake_session)
    monkeypatch.setattr(schema_cache, "lock_for", lambda *a, **k: _Boom())

    with pytest.raises(CLIError) as ctx:
        await service.refresh_schema("mock", server)
    assert ctx.value.exit_code == TRANSPORT_ERROR
