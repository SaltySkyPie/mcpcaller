"""High-level glue between transport, auth, and the schema cache.

Commands shouldn't have to know how to:

- pick the right token (env var → keychain → file fallback),
- detect that an HTTP server returned 401 and kick off OAuth,
- refresh tokens before they expire,
- refresh the schema cache when it's stale,

…so this module wraps all of that.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.client.session import ClientSession
from mcp.shared.exceptions import McpError

from mcpcaller import config as cfg
from mcpcaller import schema_cache, transport
from mcpcaller.auth import keychain, oauth
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.config import Config, HttpServer, Server
from mcpcaller.exit_codes import AUTH_ERROR, TRANSPORT_ERROR, CLIError


async def get_token(server_name: str, server: Server) -> TokenBundle | None:
    """Resolve the bearer token for ``server`` if any.

    Order of precedence:
    1. ``MCPCALLER_TOKEN_<NAME>`` env var.
    2. Keychain entry.
    3. File fallback.
    Then refreshes the access token if it's expired and we have a refresh token.
    """
    if not isinstance(server, HttpServer) or server.auth != "oauth":
        return None
    bundle = keychain.load(server_name)
    if bundle is None:
        return None
    if bundle.is_expired() and bundle.refresh_token:
        bundle = await oauth.refresh(bundle)
        keychain.save(server_name, bundle)
    return bundle


@asynccontextmanager
async def session_for(
    server_name: str,
    server: Server,
    *,
    timeout_seconds: float = 60.0,
    auto_login: bool = True,
    config_path: Path | None = None,
) -> AsyncIterator[ClientSession]:
    """Open an MCP session, lazily running OAuth on a 401 if needed.

    Two-attempt structure:

    1. Try with whatever token is currently in the keychain (if any).
    2. If that returns ``CLIError(AUTH_ERROR)``, run :func:`oauth.browser_flow`
       once, persist the new token + flip ``server.auth`` to ``"oauth"``, and
       retry. ``auto_login=False`` (used by ``--no-login``) skips the retry.

    Single-yield contract: the function ``yield``s the session exactly once.
    The retry path resolves the new bearer token *before* entering the second
    transport context manager, so any failure setting up that second session
    surfaces as a normal ``CLIError`` to the caller — never as
    "generator didn't yield".
    """
    bundle = await get_token(server_name, server)
    token = bundle.access_token if bundle else None

    # First attempt — capture a CLIError so we can decide whether to retry.
    first_error: CLIError | None = None
    www_authenticate: str | None = None
    try:
        async with transport.open_session(
            server, timeout_seconds=timeout_seconds, bearer_token=token
        ) as session:
            yield session
            return
    except CLIError as e:
        if e.exit_code != AUTH_ERROR or not auto_login or not isinstance(server, HttpServer):
            raise
        first_error = e
        # Forward the 401's WWW-Authenticate header so browser_flow can use the
        # ``resource_metadata`` URL + ``scope`` parameter from the challenge.
        www_authenticate = e.www_authenticate

    # Auth retry. We're outside the first ``async with`` here: that context
    # manager has already cleaned up. The browser_flow + token-save below run
    # synchronously to completion before we open the second session, so any
    # exception they raise propagates cleanly to the caller without ever
    # entering the second ``async with``.
    assert first_error is not None  # narrowing for type-checkers
    new_bundle = await oauth.browser_flow(server.url, www_authenticate=www_authenticate)
    keychain.save(server_name, new_bundle)

    # Persist auth=oauth so future invocations remember to look in the keychain.
    # Fix-forward: read the current config from disk (it might have changed
    # between our load and now) and re-write only the ``auth`` field.
    server.auth = "oauth"
    _persist_auth_oauth(server_name, config_path)

    async with transport.open_session(
        server, timeout_seconds=timeout_seconds, bearer_token=new_bundle.access_token
    ) as session:
        yield session


def _persist_auth_oauth(server_name: str, config_path: Path | None) -> None:
    """Write ``auth="oauth"`` for ``server_name`` back to the on-disk config.

    Best-effort: if the config has been deleted out from under us (rare), we
    log and move on rather than crashing the user's command.
    """
    try:
        on_disk = cfg.load(config_path)
    except Exception:
        return
    server = on_disk.servers.get(server_name)
    if not isinstance(server, HttpServer) or server.auth == "oauth":
        return
    server.auth = "oauth"
    try:
        cfg.save(on_disk, config_path)
    except OSError:
        pass


# --- Schema fetch + cache ----------------------------------------------------

# JSON-RPC -32601 = method not found. Servers that advertise resources/prompts
# capabilities in `initialize` but don't implement the list method occasionally
# return this. We treat it as "no entries" silently because that's exactly what
# the spec says it means. Anything else (transport drops, auth churn, malformed
# response) propagates so the caller sees a real error instead of a phantom
# empty list silently cached for 24h.
_METHOD_NOT_FOUND = -32601


async def fetch_schemas(session: ClientSession) -> dict[str, list[dict[str, Any]]]:
    """Fetch ``tools/list``, plus resources & prompts if advertised."""
    tools_resp = await session.list_tools()
    tools = [t.model_dump(mode="json") for t in tools_resp.tools]

    capabilities = session.get_server_capabilities()
    resources: list[dict[str, Any]] = []
    prompts: list[dict[str, Any]] = []
    if capabilities and capabilities.resources is not None:
        try:
            r = await session.list_resources()
            resources = [x.model_dump(mode="json") for x in r.resources]
        except McpError as e:
            if e.error.code != _METHOD_NOT_FOUND:
                raise
    if capabilities and capabilities.prompts is not None:
        try:
            p = await session.list_prompts()
            prompts = [x.model_dump(mode="json") for x in p.prompts]
        except McpError as e:
            if e.error.code != _METHOD_NOT_FOUND:
                raise
    return {"tools": tools, "resources": resources, "prompts": prompts}


async def refresh_schema(server_name: str, server: Server) -> schema_cache.CachedSchema:
    """Fetch schemas and persist them.

    The lock only covers the local ``schema_cache.save`` call — *not* the
    network round trip. Holding it across the MCP session would block any
    parallel ``mcpcaller`` invocation that wants to read the cache (potentially
    for minutes during an OAuth login), without actually preventing
    concurrent fetches: ``os.replace`` is atomic on the same filesystem so
    the worst-case is one redundant fetch, not a corrupt cache.
    """
    async with session_for(server_name, server) as session:
        payloads = await fetch_schemas(session)
        server_version = _server_version(session)

    try:
        with schema_cache.lock_for(server_name):
            return schema_cache.save(
                server_name,
                tools=payloads["tools"],
                resources=payloads["resources"],
                prompts=payloads["prompts"],
                server_version=server_version,
            )
    except schema_cache.LockTimeout as e:
        raise CLIError(
            f"timed out waiting for schema lock on {server_name}",
            exit_code=TRANSPORT_ERROR,
            hint="another mcpcaller process may be writing the cache",
        ) from e


def _server_version(session: ClientSession) -> str | None:
    """Best-effort lookup of the server's reported version.

    We poke at a private attribute because the public API doesn't yet expose
    the negotiated server info. Wrapped in try/except so an SDK bump that
    renames or removes the attribute degrades gracefully (no version → cache
    just doesn't gain a version stamp this round).
    """
    try:
        return session._server_version  # type: ignore[attr-defined]
    except AttributeError:
        return None


def load_or_empty(server_name: str) -> schema_cache.CachedSchema | None:
    """Return cached schema if any. Caller decides whether to refresh."""
    return schema_cache.load(server_name)


async def ensure_schema(
    server_name: str,
    config: Config,
    *,
    force: bool = False,
) -> schema_cache.CachedSchema:
    """Return a cached schema, refreshing if stale, missing, or forced."""
    server = config.servers[server_name]
    cached = schema_cache.load(server_name)
    if force or schema_cache.is_stale(cached, config.defaults.schema_ttl_hours):
        return await refresh_schema(server_name, server)
    return cached  # type: ignore[return-value]
