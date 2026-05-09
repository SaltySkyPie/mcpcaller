"""OAuth flow tests.

We mock every HTTP call with ``pytest-httpx`` and drive the localhost
callback by hand — no real browser, no real keyring.

In addition to happy-path coverage these tests pin down the MCP-spec-
mandated behaviours:

- the ``resource`` parameter (RFC 8707) is sent on authorize + token
  requests + refresh + device-code,
- ``scope`` from the WWW-Authenticate challenge wins over ``scopes_supported``,
- the AS-metadata discovery order matches RFC 8414 + OIDC compatibility
  (path-insertion before path-appending),
- the ``/.well-known/oauth-protected-resource`` sub-path lookup is tried
  before the host root,
- PKCE S256 must be advertised in ``code_challenge_methods_supported``
  before we'll proceed.
"""

from __future__ import annotations

import asyncio
import time
import urllib.parse

import httpx
import pytest

from mcpcaller.auth import oauth
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.exit_codes import AUTH_ERROR, CLIError


def _should_mock(request: httpx.Request) -> bool:
    """Skip mocking for the localhost OAuth callback so real GETs pass through."""
    return request.url.host not in ("127.0.0.1", "localhost")


# Apply ``should_mock`` to every test in the module via autouse marker.
pytestmark = pytest.mark.httpx_mock(should_mock=_should_mock)


# --- helpers --------------------------------------------------------------


def _well_known(host: str, name: str) -> str:
    return f"{host}/.well-known/{name}"


def _setup_discovery(httpx_mock, host: str = "https://srv.test") -> dict[str, str]:
    """Register the standard well-known endpoints. Returns endpoint URLs."""
    auth_url = f"{host}/auth/authorize"
    token_url = f"{host}/auth/token"
    register_url = f"{host}/auth/register"

    httpx_mock.add_response(
        url=_well_known(host, "oauth-protected-resource"),
        json={"authorization_servers": [host], "scopes_supported": ["read", "write"]},
    )
    httpx_mock.add_response(
        url=_well_known(host, "oauth-authorization-server"),
        json={
            "issuer": host,
            "authorization_endpoint": auth_url,
            "token_endpoint": token_url,
            "registration_endpoint": register_url,
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": ["read", "write"],
            "device_authorization_endpoint": f"{host}/auth/device",
        },
    )
    return {
        "authorize": auth_url,
        "token": token_url,
        "register": register_url,
        "device": f"{host}/auth/device",
    }


# --- canonical resource URI (RFC 8707 + MCP spec §6) ----------------------


def test_canonical_uri_strips_fragment_and_lowercases() -> None:
    assert oauth.canonical_resource_uri("HTTPS://MCP.Example.com/Mcp#fragment") == (
        "https://mcp.example.com/Mcp"
    )


def test_canonical_uri_strips_trailing_slash() -> None:
    assert oauth.canonical_resource_uri("https://mcp.example.com/") == "https://mcp.example.com/"
    assert oauth.canonical_resource_uri("https://mcp.example.com/path/") == (
        "https://mcp.example.com/path"
    )


def test_canonical_uri_keeps_port() -> None:
    assert oauth.canonical_resource_uri("https://mcp.example.com:8443") == (
        "https://mcp.example.com:8443"
    )


# --- discovery ------------------------------------------------------------


async def test_discover_uses_well_known(httpx_mock) -> None:
    _setup_discovery(httpx_mock)
    disc = await oauth.discover("https://srv.test")
    assert disc.metadata.token_endpoint == "https://srv.test/auth/token"
    assert disc.metadata.registration_endpoint == "https://srv.test/auth/register"
    assert disc.resource_metadata_scopes == ["read", "write"]


async def test_discover_with_www_authenticate_header(httpx_mock) -> None:
    httpx_mock.add_response(
        url="https://example.com/resource-meta",
        json={"authorization_servers": ["https://srv.test"]},
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-authorization-server"),
        json={
            "authorization_endpoint": "https://srv.test/auth/authorize",
            "token_endpoint": "https://srv.test/auth/token",
        },
    )
    disc = await oauth.discover(
        "https://srv.test",
        www_authenticate=(
            'Bearer resource_metadata="https://example.com/resource-meta", scope="files:read"'
        ),
    )
    assert disc.metadata.token_endpoint == "https://srv.test/auth/token"
    # Spec §6.1 — the scope from the challenge is authoritative.
    assert disc.challenge_scope == "files:read"


async def test_discover_falls_back_to_openid_configuration(httpx_mock) -> None:
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-protected-resource"),
        status_code=404,
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-authorization-server"),
        status_code=404,
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "openid-configuration"),
        json={
            "authorization_endpoint": "https://srv.test/openid/authorize",
            "token_endpoint": "https://srv.test/openid/token",
        },
    )
    disc = await oauth.discover("https://srv.test")
    assert disc.metadata.token_endpoint == "https://srv.test/openid/token"


async def test_discover_failure_raises_clierror(httpx_mock) -> None:
    httpx_mock.add_response(status_code=404, is_reusable=True)
    with pytest.raises(CLIError) as ctx:
        await oauth.discover("https://srv.test")
    assert ctx.value.exit_code == AUTH_ERROR


async def test_discover_tries_subpath_protected_resource_metadata(httpx_mock) -> None:
    """Per MCP spec §3.2.1 — the path-aware well-known URI is tried first."""
    httpx_mock.add_response(
        url="https://srv.test/.well-known/oauth-protected-resource/public/mcp",
        json={"authorization_servers": ["https://srv.test"]},
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-authorization-server"),
        json={
            "authorization_endpoint": "https://srv.test/authorize",
            "token_endpoint": "https://srv.test/token",
        },
    )
    disc = await oauth.discover("https://srv.test/public/mcp")
    assert disc.metadata.token_endpoint == "https://srv.test/token"


async def test_discover_path_aware_as_metadata_priority(httpx_mock) -> None:
    """For an issuer with a path, path-insertion comes before path-appending."""
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-protected-resource"),
        json={"authorization_servers": ["https://srv.test/tenant1"]},
    )
    # Per spec, the *first* AS metadata URL we should try is the path-insertion
    # form: /.well-known/oauth-authorization-server/tenant1.
    httpx_mock.add_response(
        url="https://srv.test/.well-known/oauth-authorization-server/tenant1",
        json={
            "authorization_endpoint": "https://srv.test/tenant1/authorize",
            "token_endpoint": "https://srv.test/tenant1/token",
        },
    )
    disc = await oauth.discover("https://srv.test")
    assert disc.metadata.token_endpoint == "https://srv.test/tenant1/token"


def test_resource_metadata_urls_path_first() -> None:
    urls = oauth._resource_metadata_urls("https://srv.test/public/mcp")
    assert urls == [
        "https://srv.test/.well-known/oauth-protected-resource/public/mcp",
        "https://srv.test/.well-known/oauth-protected-resource",
    ]


def test_resource_metadata_urls_root_only_when_no_path() -> None:
    urls = oauth._resource_metadata_urls("https://srv.test")
    assert urls == ["https://srv.test/.well-known/oauth-protected-resource"]


def test_as_metadata_urls_pathful_priority_order() -> None:
    urls = oauth._as_metadata_urls("https://auth.example.com/tenant1")
    assert urls == [
        "https://auth.example.com/.well-known/oauth-authorization-server/tenant1",
        "https://auth.example.com/.well-known/openid-configuration/tenant1",
        "https://auth.example.com/tenant1/.well-known/openid-configuration",
    ]


def test_as_metadata_urls_pathless_priority_order() -> None:
    urls = oauth._as_metadata_urls("https://auth.example.com")
    assert urls == [
        "https://auth.example.com/.well-known/oauth-authorization-server",
        "https://auth.example.com/.well-known/openid-configuration",
    ]


# --- DCR -----------------------------------------------------------------


async def test_register_client_succeeds(httpx_mock) -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="https://srv.test/auth/authorize",
        token_endpoint="https://srv.test/auth/token",
        registration_endpoint="https://srv.test/auth/register",
    )
    httpx_mock.add_response(
        url="https://srv.test/auth/register",
        json={"client_id": "abc123"},
    )
    cid, secret = await oauth.register_client(metadata, redirect_uris=["http://127.0.0.1:1234/cb"])
    assert cid == "abc123"
    assert secret is None


async def test_register_client_returns_secret(httpx_mock) -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="https://srv.test/auth/authorize",
        token_endpoint="https://srv.test/auth/token",
        registration_endpoint="https://srv.test/auth/register",
    )
    httpx_mock.add_response(
        url="https://srv.test/auth/register",
        json={"client_id": "abc", "client_secret": "shh"},
    )
    cid, secret = await oauth.register_client(metadata, redirect_uris=[])
    assert cid == "abc"
    assert secret == "shh"


async def test_register_client_no_endpoint_raises() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="https://srv.test/auth/authorize",
        token_endpoint="https://srv.test/auth/token",
        registration_endpoint=None,
    )
    with pytest.raises(CLIError):
        await oauth.register_client(metadata, redirect_uris=[])


async def test_register_client_failure_raises(httpx_mock) -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="https://srv.test/auth/authorize",
        token_endpoint="https://srv.test/auth/token",
        registration_endpoint="https://srv.test/auth/register",
    )
    httpx_mock.add_response(url="https://srv.test/auth/register", status_code=500, text="boom")
    with pytest.raises(CLIError) as ctx:
        await oauth.register_client(metadata, redirect_uris=[])
    assert ctx.value.exit_code == AUTH_ERROR


# --- PKCE ----------------------------------------------------------------


def test_make_pkce_returns_base64_url_safe() -> None:
    verifier, challenge = oauth.make_pkce()
    assert "=" not in verifier and "=" not in challenge
    assert "+" not in verifier and "/" not in verifier
    assert len(verifier) >= 43  # RFC 7636 minimum
    assert len(challenge) == 43


def test_require_pkce_s256_passes_when_supported() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="x",
        token_endpoint="y",
        code_challenge_methods_supported=["S256", "plain"],
    )
    oauth._require_pkce_s256(metadata)  # no raise


def test_require_pkce_s256_raises_when_missing() -> None:
    metadata = oauth.OAuthMetadata(authorization_endpoint="x", token_endpoint="y")
    with pytest.raises(CLIError) as ctx:
        oauth._require_pkce_s256(metadata)
    assert ctx.value.exit_code == AUTH_ERROR


def test_require_pkce_s256_raises_when_only_plain() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="x",
        token_endpoint="y",
        code_challenge_methods_supported=["plain"],
    )
    with pytest.raises(CLIError):
        oauth._require_pkce_s256(metadata)


# --- browser flow --------------------------------------------------------


async def _drive_callback(
    captured: list[str], *, code: str = "C", state_override: str | None = None
) -> dict[str, str]:
    """Wait for browser_flow to open the URL, then drive the callback.

    Returns the parsed query-params dict so the test can assert on what
    was sent to the authorize endpoint.
    """
    deadline = time.monotonic() + 5
    while not captured and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert captured, "browser was never opened"
    qs = urllib.parse.urlparse(captured[0]).query
    params = urllib.parse.parse_qs(qs)
    redirect = params["redirect_uri"][0]
    state = state_override or params["state"][0]
    cb = httpx.AsyncClient(timeout=2.0)
    try:
        await cb.get(f"{redirect}?code={code}&state={state}")
    finally:
        await cb.aclose()
    return {k: v[0] for k, v in params.items()}


async def test_browser_flow_full_path(httpx_mock, monkeypatch) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(
        url=endpoints["token"],
        json={
            "access_token": "ATOK",
            "refresh_token": "RTOK",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": "read write",
        },
    )

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(oauth.browser_flow("https://srv.test", open_browser=True))
    await _drive_callback(captured, code="AUTHCODE")

    bundle = await task
    assert bundle.access_token == "ATOK"
    assert bundle.refresh_token == "RTOK"
    assert bundle.expires_at is not None
    # New: bundle records the resource it was issued for, so refresh can
    # re-bind the audience.
    assert bundle.resource == "https://srv.test"


async def test_browser_flow_sends_resource_param_on_authorize(httpx_mock, monkeypatch) -> None:
    """RFC 8707 + MCP spec §6: ``resource`` MUST be on the authorize request."""
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(url=endpoints["token"], json={"access_token": "X"})

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(oauth.browser_flow("https://srv.test", open_browser=True))
    params = await _drive_callback(captured)
    await task

    assert params["resource"] == "https://srv.test"
    assert params["code_challenge_method"] == "S256"


@pytest.mark.httpx_mock(should_mock=_should_mock, assert_all_requests_were_expected=False)
async def test_browser_flow_sends_resource_param_on_token(httpx_mock, monkeypatch) -> None:
    """For a path-bearing server URL, the resource on the token request matches."""
    # The path-aware sub-path probe will fire before the host-root one — let
    # both miss (404), so discovery falls back to the AS-only path.
    httpx_mock.add_response(
        url="https://srv.test/.well-known/oauth-protected-resource/api",
        status_code=404,
    )
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(url=endpoints["token"], json={"access_token": "X"})

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(oauth.browser_flow("https://srv.test/api", open_browser=True))
    await _drive_callback(captured)
    await task

    # Walk through requests httpx_mock saw to find the token POST.
    token_requests = [r for r in httpx_mock.get_requests() if str(r.url) == endpoints["token"]]
    assert token_requests, "expected a POST to the token endpoint"
    body = urllib.parse.parse_qs(token_requests[0].read().decode())
    assert body["resource"] == ["https://srv.test/api"]
    assert body["code_verifier"]  # PKCE verifier was sent
    assert body["grant_type"] == ["authorization_code"]


async def test_browser_flow_uses_challenge_scope(httpx_mock, monkeypatch) -> None:
    """When the WWW-Authenticate header carries scope, that wins over scopes_supported."""
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(url=endpoints["token"], json={"access_token": "X"})

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(
        oauth.browser_flow(
            "https://srv.test",
            open_browser=True,
            www_authenticate='Bearer scope="files:read"',
        )
    )
    params = await _drive_callback(captured)
    await task

    # scope from the challenge wins, not the discovery scopes_supported list.
    assert params["scope"] == "files:read"


async def test_browser_flow_refuses_when_no_pkce_s256(httpx_mock, monkeypatch) -> None:
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-protected-resource"),
        json={"authorization_servers": ["https://srv.test"]},
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-authorization-server"),
        json={
            "authorization_endpoint": "https://srv.test/auth",
            "token_endpoint": "https://srv.test/token",
            # No code_challenge_methods_supported!
        },
    )
    monkeypatch.setattr(oauth.webbrowser, "open", lambda *a, **k: True)
    with pytest.raises(CLIError) as ctx:
        await oauth.browser_flow("https://srv.test", open_browser=False, timeout_seconds=1.0)
    assert ctx.value.exit_code == AUTH_ERROR
    assert "pkce" in ctx.value.message.lower()


async def test_browser_flow_state_mismatch_raises(httpx_mock, monkeypatch) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(oauth.browser_flow("https://srv.test", open_browser=True))
    await _drive_callback(captured, code="C", state_override="WRONG")
    with pytest.raises(CLIError) as ctx:
        await task
    assert "state mismatch" in ctx.value.message.lower()


async def test_browser_flow_oauth_error_raises(httpx_mock, monkeypatch) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})

    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(oauth.browser_flow("https://srv.test", open_browser=True))
    deadline = time.monotonic() + 5
    while not captured and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    qs = urllib.parse.urlparse(captured[0]).query
    redirect = urllib.parse.parse_qs(qs)["redirect_uri"][0]
    state = urllib.parse.parse_qs(qs)["state"][0]

    cb = httpx.AsyncClient(timeout=2.0)
    try:
        await cb.get(f"{redirect}?error=access_denied&error_description=user+said+no&state={state}")
    finally:
        await cb.aclose()

    with pytest.raises(CLIError) as ctx:
        await task
    assert "access_denied" in ctx.value.message


async def test_browser_flow_timeout_raises(httpx_mock, monkeypatch) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    monkeypatch.setattr(oauth.webbrowser, "open", lambda *a, **k: True)
    with pytest.raises(CLIError) as ctx:
        await oauth.browser_flow("https://srv.test", timeout_seconds=0.5)
    assert ctx.value.exit_code == AUTH_ERROR
    assert "timed out" in ctx.value.message.lower()


async def test_browser_flow_with_existing_client_id_skips_dcr(httpx_mock, monkeypatch) -> None:
    _setup_discovery(httpx_mock)
    # Note: no register_client mock — if we hit it, pytest-httpx will fail.
    httpx_mock.add_response(
        url="https://srv.test/auth/token",
        json={"access_token": "X", "expires_in": 60},
    )
    captured: list[str] = []
    monkeypatch.setattr(oauth.webbrowser, "open", lambda url, *a, **k: captured.append(url) or True)

    task = asyncio.create_task(
        oauth.browser_flow("https://srv.test", client_id="my-prereg-client", open_browser=True)
    )
    params = await _drive_callback(captured)
    bundle = await task
    assert params["client_id"] == "my-prereg-client"
    assert bundle.access_token == "X"


# --- refresh -------------------------------------------------------------


async def test_refresh_succeeds(httpx_mock) -> None:
    httpx_mock.add_response(
        url="https://srv.test/token",
        json={"access_token": "NEW", "refresh_token": "NEWR", "expires_in": 60},
    )
    bundle = TokenBundle(
        access_token="OLD",
        refresh_token="OLDR",
        token_endpoint="https://srv.test/token",
        client_id="cid",
    )
    new = await oauth.refresh(bundle)
    assert new.access_token == "NEW"
    assert new.refresh_token == "NEWR"
    assert new.expires_at is not None


async def test_refresh_keeps_old_refresh_token_if_server_omits_one(httpx_mock) -> None:
    httpx_mock.add_response(
        url="https://srv.test/token",
        json={"access_token": "NEW", "expires_in": 60},
    )
    bundle = TokenBundle(
        access_token="OLD",
        refresh_token="KEEP_ME",
        token_endpoint="https://srv.test/token",
    )
    new = await oauth.refresh(bundle)
    assert new.refresh_token == "KEEP_ME"


async def test_refresh_sends_resource_when_present(httpx_mock) -> None:
    httpx_mock.add_response(
        url="https://srv.test/token",
        json={"access_token": "NEW"},
    )
    bundle = TokenBundle(
        access_token="OLD",
        refresh_token="R",
        token_endpoint="https://srv.test/token",
        resource="https://mcp.example.com/api",
    )
    await oauth.refresh(bundle)
    posts = [r for r in httpx_mock.get_requests() if str(r.url) == "https://srv.test/token"]
    body = urllib.parse.parse_qs(posts[0].read().decode())
    assert body["resource"] == ["https://mcp.example.com/api"]
    assert body["grant_type"] == ["refresh_token"]


async def test_refresh_no_token_raises() -> None:
    bundle = TokenBundle(access_token="x")
    with pytest.raises(CLIError) as ctx:
        await oauth.refresh(bundle)
    assert ctx.value.exit_code == AUTH_ERROR


async def test_refresh_failure_raises(httpx_mock) -> None:
    httpx_mock.add_response(url="https://srv.test/token", status_code=400, text="bad")
    bundle = TokenBundle(
        access_token="OLD",
        refresh_token="R",
        token_endpoint="https://srv.test/token",
    )
    with pytest.raises(CLIError) as ctx:
        await oauth.refresh(bundle)
    assert ctx.value.exit_code == AUTH_ERROR


# --- device code ---------------------------------------------------------


async def test_device_code_flow_succeeds(httpx_mock) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(
        url=endpoints["device"],
        json={
            "device_code": "DC",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://srv.test/device",
            "interval": 0,
        },
    )
    httpx_mock.add_response(
        url=endpoints["token"],
        json={"access_token": "TOK", "expires_in": 60},
    )
    bundle = await oauth.device_code_flow("https://srv.test", poll_interval=0, timeout_seconds=5)
    assert bundle.access_token == "TOK"
    assert bundle.resource == "https://srv.test"


@pytest.mark.httpx_mock(should_mock=_should_mock, assert_all_requests_were_expected=False)
async def test_device_code_flow_sends_resource_param(httpx_mock) -> None:
    httpx_mock.add_response(
        url="https://srv.test/.well-known/oauth-protected-resource/api",
        status_code=404,
    )
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(
        url=endpoints["device"],
        json={
            "device_code": "DC",
            "user_code": "X",
            "verification_uri": "https://srv.test/device",
            "interval": 0,
        },
    )
    httpx_mock.add_response(url=endpoints["token"], json={"access_token": "T"})
    await oauth.device_code_flow("https://srv.test/api", poll_interval=0, timeout_seconds=5)
    device_posts = [r for r in httpx_mock.get_requests() if str(r.url) == endpoints["device"]]
    assert urllib.parse.parse_qs(device_posts[0].read().decode())["resource"] == [
        "https://srv.test/api"
    ]
    token_posts = [r for r in httpx_mock.get_requests() if str(r.url) == endpoints["token"]]
    assert urllib.parse.parse_qs(token_posts[0].read().decode())["resource"] == [
        "https://srv.test/api"
    ]


async def test_device_code_flow_polls_until_authorized(httpx_mock) -> None:
    endpoints = _setup_discovery(httpx_mock)
    httpx_mock.add_response(url=endpoints["register"], json={"client_id": "cid"})
    httpx_mock.add_response(
        url=endpoints["device"],
        json={
            "device_code": "DC",
            "user_code": "X",
            "verification_uri": "https://srv.test/device",
            "interval": 0,
        },
    )
    # First poll: pending. Second: success.
    httpx_mock.add_response(
        url=endpoints["token"],
        status_code=400,
        json={"error": "authorization_pending"},
    )
    httpx_mock.add_response(
        url=endpoints["token"],
        json={"access_token": "TOK"},
    )
    bundle = await oauth.device_code_flow("https://srv.test", poll_interval=0, timeout_seconds=5)
    assert bundle.access_token == "TOK"


async def test_device_code_no_endpoint_raises(httpx_mock) -> None:
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-protected-resource"),
        json={"authorization_servers": ["https://srv.test"]},
    )
    httpx_mock.add_response(
        url=_well_known("https://srv.test", "oauth-authorization-server"),
        json={
            "authorization_endpoint": "https://srv.test/auth",
            "token_endpoint": "https://srv.test/token",
            # No device_authorization_endpoint!
        },
    )
    with pytest.raises(CLIError) as ctx:
        await oauth.device_code_flow("https://srv.test")
    assert "device" in ctx.value.message.lower()


# --- WWW-Authenticate header parsing ------------------------------------


def test_www_auth_resource_extracts_url() -> None:
    header = 'Bearer realm="x", resource_metadata="https://srv.test/meta"'
    assert oauth._www_auth_resource(header) == "https://srv.test/meta"


def test_www_auth_resource_returns_none_when_absent() -> None:
    assert oauth._www_auth_resource("Bearer realm=x") is None
    assert oauth._www_auth_resource(None) is None


def test_www_auth_scope_extracts_scope() -> None:
    header = 'Bearer scope="files:read files:write", resource_metadata="https://x.test/m"'
    assert oauth._www_auth_scope(header) == "files:read files:write"


def test_www_auth_scope_none_when_absent() -> None:
    assert oauth._www_auth_scope("Bearer realm=x") is None
    assert oauth._www_auth_scope(None) is None


def test_www_auth_parser_handles_commas_inside_quoted_values() -> None:
    """Regression: a comma inside a quoted scope value used to corrupt parsing."""
    header = 'Bearer scope="files:read,files:write", resource_metadata="https://srv.test/m"'
    params = oauth._parse_www_authenticate(header)
    assert params["scope"] == "files:read,files:write"
    assert params["resource_metadata"] == "https://srv.test/m"


def test_split_top_level_commas_respects_quotes() -> None:
    assert oauth._split_top_level_commas('a="x,y", b=z') == ['a="x,y"', " b=z"]
    assert oauth._split_top_level_commas("a,b,c") == ["a", "b", "c"]
    assert oauth._split_top_level_commas("") == [""]


def test_can_open_browser_negative_when_ssh(monkeypatch) -> None:
    monkeypatch.setenv("SSH_TTY", "1")
    assert oauth._can_open_browser() is False


def test_can_open_browser_negative_when_no_display_on_linux(monkeypatch) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    import sys

    if sys.platform.startswith("linux"):
        assert oauth._can_open_browser() is False


# --- scope selection -----------------------------------------------------


def test_select_scopes_challenge_wins() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="x",
        token_endpoint="y",
        scopes_supported=["a", "b"],
    )
    disc = oauth.DiscoveryResult(
        metadata=metadata,
        resource_metadata_scopes=["c", "d"],
        challenge_scope="files:read",
    )
    assert oauth._select_scopes(disc, metadata) == "files:read"


def test_select_scopes_falls_back_to_resource_metadata() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="x",
        token_endpoint="y",
        scopes_supported=["a"],
    )
    disc = oauth.DiscoveryResult(metadata=metadata, resource_metadata_scopes=["c", "d"])
    assert oauth._select_scopes(disc, metadata) == "c d"


def test_select_scopes_falls_back_to_as_scopes_supported() -> None:
    metadata = oauth.OAuthMetadata(
        authorization_endpoint="x",
        token_endpoint="y",
        scopes_supported=["a", "b"],
    )
    disc = oauth.DiscoveryResult(metadata=metadata)
    assert oauth._select_scopes(disc, metadata) == "a b"


def test_select_scopes_omits_when_no_signal() -> None:
    metadata = oauth.OAuthMetadata(authorization_endpoint="x", token_endpoint="y")
    disc = oauth.DiscoveryResult(metadata=metadata)
    assert oauth._select_scopes(disc, metadata) is None
