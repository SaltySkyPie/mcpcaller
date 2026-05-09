"""Build an MCP ``ClientSession`` from a server config entry.

We hide three things from command code:

1. The choice between stdio / streamable-HTTP / SSE transport.
2. Auth header injection (static API keys *or* OAuth bearer tokens).
3. Mapping low-level transport errors into ``CLIError`` with the right exit
   code so commands don't have to do their own try/except dance.

Usage:

    async with open_session(server_name, config) as session:
        await session.list_tools()
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.exceptions import McpError
from mcp.types import Implementation

from mcpcaller import output
from mcpcaller.config import HttpServer, Server, StdioServer
from mcpcaller.exit_codes import AUTH_ERROR, TRANSPORT_ERROR, CLIError

CLIENT_INFO = Implementation(name="mcpcaller", version="1.0.0")


@asynccontextmanager
async def open_session(
    server: Server,
    *,
    timeout_seconds: float = 60.0,
    bearer_token: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> AsyncIterator[ClientSession]:
    """Open a fully-initialised ``ClientSession``.

    On HTTP transports a 401 raises ``CLIError(AUTH_ERROR)`` with the
    ``WWW-Authenticate`` header attached. Callers that want lazy login
    (the ``service.session_for`` wrapper) catch that and re-enter with a
    fresh bearer token.
    """
    try:
        async with _open_streams(
            server,
            bearer_token=bearer_token,
            extra_headers=extra_headers,
        ) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(
                read_stream=read,
                write_stream=write,
                read_timeout_seconds=timedelta(seconds=timeout_seconds),
                client_info=CLIENT_INFO,
            ) as session:
                try:
                    await session.initialize()
                except McpError as e:
                    raise _classify_error(e) from e
                yield session
    except CLIError:
        raise
    except FileNotFoundError as e:
        raise CLIError(
            f"command not found: {e.filename or 'unknown'}",
            exit_code=TRANSPORT_ERROR,
            hint="check that the stdio command is installed",
        ) from e
    except Exception as e:  # final safety net
        # Walk through TaskGroup-wrapped exceptions to find an HTTPStatusError
        # carrying a 401, then propagate the WWW-Authenticate header so the
        # auth layer can use it for RFC 9728 discovery.
        status_err = _find_http_status_error(e)
        if status_err is not None and status_err.response.status_code == 401:
            www = status_err.response.headers.get("WWW-Authenticate")
            raise CLIError(
                f"authentication required: {status_err.response.status_code} from server",
                exit_code=AUTH_ERROR,
                hint="run `mcpcaller login <server>`",
                www_authenticate=www,
            ) from e

        msg = str(e) or e.__class__.__name__
        if _looks_like_auth(msg):
            raise CLIError(
                f"authentication failed: {msg}",
                exit_code=AUTH_ERROR,
                hint="run `mcpcaller login <server>`",
            ) from e
        raise CLIError(
            f"transport error: {msg}",
            exit_code=TRANSPORT_ERROR,
        ) from e


def _find_http_status_error(exc: BaseException) -> httpx.HTTPStatusError | None:
    """Return the first ``HTTPStatusError`` in an exception or its sub-exceptions.

    Anyio's ``ExceptionGroup`` (or stdlib's ``BaseExceptionGroup``) wraps the
    real exception; we drill through to find it.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return exc
    sub: list[BaseException] | None = getattr(exc, "exceptions", None)
    if sub:
        for child in sub:
            found = _find_http_status_error(child)
            if found is not None:
                return found
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        return _find_http_status_error(cause)
    return None


@asynccontextmanager
async def _open_streams(
    server: Server,
    *,
    bearer_token: str | None,
    extra_headers: dict[str, str] | None,
) -> AsyncIterator[tuple]:
    if isinstance(server, StdioServer):
        params = StdioServerParameters(
            command=server.command,
            args=list(server.args),
            env=server.env,
        )
        # Use the *original* stderr (not whatever captures pytest/rich have
        # installed). This matters: the captured stream may be closed by the
        # test harness mid-run, leading to an "I/O operation on closed file"
        # error from the subprocess transport.
        errlog = sys.__stderr__ if sys.__stderr__ is not None else sys.stderr
        async with stdio_client(params, errlog=errlog) as (read, write):
            yield read, write, None
        return

    if isinstance(server, HttpServer):
        headers: dict[str, str] = dict(server.headers)
        if extra_headers:
            headers.update(extra_headers)
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"

        if server.transport == "sse" or server.url.rstrip("/").endswith("/sse"):
            async with sse_client(server.url, headers=headers) as (read, write):
                yield read, write, None
            return

        async with streamablehttp_client(server.url, headers=headers) as (read, write, _get_id):
            yield read, write, _get_id
        return

    raise CLIError(
        f"unsupported server transport on {server!r}",
        exit_code=TRANSPORT_ERROR,
    )


def _looks_like_auth(message: str) -> bool:
    lower = message.lower()
    return "401" in lower or "unauthorized" in lower or "www-authenticate" in lower


def _classify_error(err: McpError) -> CLIError:
    """Translate a JSON-RPC error into a CLIError with the right exit code."""
    data = err.error
    code = data.code
    msg = data.message
    output.debug(f"json-rpc error code={code} message={msg}")
    # Auth errors come back wrapped in any of several JSON-RPC codes (-32000 in
    # particular is the catch-all server error MCP uses for auth failures), so
    # we check the message text first before falling back to code-based
    # classification.
    if "unauthorized" in msg.lower() or code == 401:
        return CLIError(
            f"unauthorized: {msg}",
            exit_code=AUTH_ERROR,
            hint="run `mcpcaller login <server>`",
        )
    # MCP uses standard JSON-RPC codes; -32001 is "method not found", -32602
    # invalid params. We surface them as transport errors since they imply the
    # server's not behaving as expected for a known method.
    if code in (-32000, -32001, -32600, -32601, -32602, -32603):
        return CLIError(f"server error ({code}): {msg}", exit_code=TRANSPORT_ERROR)
    return CLIError(f"server error ({code}): {msg}", exit_code=TRANSPORT_ERROR)
