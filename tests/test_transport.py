"""Tests for ``mcpcaller.transport`` — the layer between commands and mcp."""

from __future__ import annotations

import sys

import pytest

from mcpcaller import transport
from mcpcaller.config import HttpServer, StdioServer
from mcpcaller.exit_codes import TRANSPORT_ERROR, CLIError


@pytest.mark.asyncio
async def test_open_session_stdio_initializes(repo_root) -> None:
    """End-to-end: open a session against the in-process mock server."""
    server = StdioServer(
        command=sys.executable,
        args=["-m", "tests.fixtures.mock_mcp_server"],
        env={"PYTHONPATH": str(repo_root)},
    )
    async with transport.open_session(server) as session:
        tools = await session.list_tools()
        assert any(t.name == "echo" for t in tools.tools)


@pytest.mark.asyncio
async def test_open_session_stdio_command_not_found() -> None:
    server = StdioServer(command="this-command-does-not-exist-xyz")
    with pytest.raises(CLIError) as ctx:
        async with transport.open_session(server):
            pass
    assert ctx.value.exit_code == TRANSPORT_ERROR


@pytest.mark.asyncio
async def test_open_session_unreachable_http() -> None:
    server = HttpServer(transport="http", url="http://127.0.0.1:1/foo")
    with pytest.raises(CLIError) as ctx:
        async with transport.open_session(server, timeout_seconds=2.0):
            pass
    assert ctx.value.exit_code in (TRANSPORT_ERROR, 3)  # AUTH or TRANSPORT


def test_classify_error_unauthorized() -> None:
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    err = McpError(ErrorData(code=-32000, message="unauthorized"))
    out = transport._classify_error(err)
    assert out.exit_code == 3  # AUTH_ERROR


def test_classify_error_generic() -> None:
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    err = McpError(ErrorData(code=-32600, message="bad"))
    out = transport._classify_error(err)
    assert out.exit_code == TRANSPORT_ERROR


def test_looks_like_auth() -> None:
    assert transport._looks_like_auth("HTTP 401 Unauthorized") is True
    assert transport._looks_like_auth("WWW-Authenticate: Bearer") is True
    assert transport._looks_like_auth("connection reset") is False
