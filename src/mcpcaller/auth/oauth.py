"""OAuth 2.1 client targeting the MCP authorization spec (2025-11-25).

Spec: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization

Architectural notes — the things that aren't obvious from reading
:func:`browser_flow` top-to-bottom:

- **Resource indicator (RFC 8707).** Every authorize, token, refresh, and
  device-code request carries the canonical MCP server URI as the
  ``resource`` parameter. This binds the issued token's audience to *this*
  MCP server, so a phished/leaked token cannot be replayed against a
  sibling MCP service hosted by the same AS.

- **PKCE S256 only.** :func:`_require_pkce_s256` refuses to proceed unless
  the AS advertises ``S256`` in ``code_challenge_methods_supported``. The
  ``plain`` method is not acceptable per the spec's security
  considerations.

- **Scope selection.** A ``scope`` parameter on the 401's
  ``WWW-Authenticate`` challenge is authoritative when present
  (:func:`_select_scopes`). It falls through to the protected-resource
  metadata's ``scopes_supported``, then the AS metadata's, then nothing.

- **Path-aware discovery.** :func:`_resource_metadata_urls` and
  :func:`_as_metadata_urls` try the path-insertion well-known forms first
  so a single host can route different MCP servers behind different paths.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.server
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from mcpcaller import output
from mcpcaller.auth.keychain import TokenBundle
from mcpcaller.exit_codes import AUTH_ERROR, CLIError

USER_AGENT = "mcpcaller/1.0"


class OAuthMetadata(BaseModel):
    """Subset of RFC 8414 metadata we actually use."""

    model_config = ConfigDict(extra="ignore")

    issuer: str | None = None
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None = None
    device_authorization_endpoint: str | None = None
    grant_types_supported: list[str] = Field(default_factory=list)
    code_challenge_methods_supported: list[str] = Field(default_factory=list)
    scopes_supported: list[str] = Field(default_factory=list)
    client_id_metadata_document_supported: bool = False


# --- Discovery ---------------------------------------------------------------


def _parse_www_authenticate(www_authenticate: str | None) -> dict[str, str]:
    """Parse the parameters out of a ``WWW-Authenticate`` header.

    Splits on commas that are *not* inside a double-quoted string, so values
    like ``scope="files:read,files:write"`` survive intact. Strips the
    leading scheme (``Bearer``, ``DPoP``, etc) before parsing.
    """
    if not www_authenticate:
        return {}
    header = www_authenticate.strip()
    if " " in header:
        header = header.split(" ", 1)[1]
    out: dict[str, str] = {}
    for part in _split_top_level_commas(header):
        kv = part.strip().split("=", 1)
        if len(kv) == 2:
            value = kv[1].strip()
            # Unquote a fully-quoted value; leave unquoted values alone.
            if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
                value = value[1:-1]
            out[kv[0].strip().lower()] = value
    return out


def _split_top_level_commas(s: str) -> list[str]:
    """Split ``s`` on commas that aren't inside double-quoted segments.

    Hand-rolled rather than regex so the quoted-comma handling is obvious to
    a future reader.
    """
    parts: list[str] = []
    buf: list[str] = []
    in_quote = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
        elif ch == "," and not in_quote:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _www_auth_resource(www_authenticate: str | None) -> str | None:
    """``resource_metadata`` (or legacy ``resource``) URL from the challenge."""
    params = _parse_www_authenticate(www_authenticate)
    return params.get("resource_metadata") or params.get("resource")


def _www_auth_scope(www_authenticate: str | None) -> str | None:
    """``scope`` parameter from the challenge — authoritative when present.

    Per the MCP authorization spec's scope-selection rule: a ``scope`` value
    advertised in the ``WWW-Authenticate`` 401 wins over anything the
    protected-resource or AS metadata documents say.
    """
    params = _parse_www_authenticate(www_authenticate)
    scope = params.get("scope")
    return scope or None


def canonical_resource_uri(server_url: str) -> str:
    """Return the canonical RFC 8707 resource identifier for ``server_url``.

    Per the MCP authorization spec §6:
    - Use lowercase scheme + host.
    - Strip any fragment.
    - Strip a trailing slash unless the path is exactly ``/``.
    - Keep the path component (it can be load-bearing for sub-server routing).
    """
    parsed = urllib.parse.urlsplit(server_url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path
    if path.endswith("/") and path != "/":
        path = path.rstrip("/")
    # We deliberately drop the fragment and reuse query verbatim.
    return urllib.parse.urlunsplit((scheme, netloc, path, parsed.query, ""))


class DiscoveryResult(BaseModel):
    """Everything ``discover()`` learned about a server's auth surface."""

    model_config = ConfigDict(extra="ignore")

    metadata: OAuthMetadata
    resource_metadata_scopes: list[str] = Field(default_factory=list)
    challenge_scope: str | None = None


async def discover(
    server_url: str,
    *,
    www_authenticate: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> DiscoveryResult:
    """Run protected-resource + authorization-server discovery.

    Order:
    1. Find the protected-resource metadata document. If the WWW-Authenticate
       header carries ``resource_metadata=<url>``, use it. Otherwise probe
       the path-aware ``/.well-known/oauth-protected-resource/<path>`` first
       and fall back to the host root (RFC 9728 + the MCP authorization
       spec's protected-resource discovery rules).
    2. Take the first ``authorization_servers`` entry, then probe its
       metadata in the order required by RFC 8414 + OIDC compatibility.
    3. Fall back to host-level AS discovery if the resource metadata lookup
       failed (common for combined resource+AS deployments).
    """
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=10.0, headers={"User-Agent": USER_AGENT})
    try:
        # --- Step 1: protected-resource metadata --------------------------
        rdata: dict[str, Any] | None = None
        explicit = _www_auth_resource(www_authenticate)
        if explicit:
            rdata = await _try_json(client, explicit)
        if rdata is None:
            for url in _resource_metadata_urls(server_url):
                rdata = await _try_json(client, url)
                if rdata is not None:
                    break

        auth_server_url: str | None = None
        resource_scopes: list[str] = []
        if rdata:
            servers = rdata.get("authorization_servers") or []
            if servers:
                auth_server_url = servers[0]
            scopes = rdata.get("scopes_supported") or []
            if isinstance(scopes, list):
                resource_scopes = [s for s in scopes if isinstance(s, str)]

        # --- Step 2: AS metadata -----------------------------------------
        as_candidates: list[str] = []
        if auth_server_url:
            as_candidates.extend(_as_metadata_urls(auth_server_url))
        as_candidates.extend(_as_metadata_urls(server_url))

        for url in as_candidates:
            payload = await _try_json(client, url)
            if payload is None:
                continue
            try:
                metadata = OAuthMetadata.model_validate(payload)
            except Exception:
                continue
            return DiscoveryResult(
                metadata=metadata,
                resource_metadata_scopes=resource_scopes,
                challenge_scope=_www_auth_scope(www_authenticate),
            )
        raise CLIError(
            "could not discover OAuth metadata",
            exit_code=AUTH_ERROR,
            hint="server may not advertise the .well-known endpoints",
        )
    finally:
        if own_client:
            await client.aclose()


async def _try_json(client: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    """GET ``url`` and parse JSON, or return ``None`` on any failure."""
    try:
        r = await client.get(url)
    except httpx.RequestError:
        return None
    if r.status_code != 200:
        return None
    try:
        payload = r.json()
    except (json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _resource_metadata_urls(server_url: str) -> list[str]:
    """Well-known URLs to try for protected-resource metadata.

    Per the MCP authorization spec, when the MCP server lives at
    ``/path/mcp`` clients must try
    ``/.well-known/oauth-protected-resource/path/mcp`` *before* the host
    root. The path-aware form lets a single host route different MCP
    servers behind different paths.
    """
    parsed = urllib.parse.urlsplit(server_url)
    scheme = parsed.scheme
    netloc = parsed.netloc
    path = parsed.path or ""
    urls: list[str] = []
    if path and path != "/":
        urls.append(
            urllib.parse.urlunsplit(
                (
                    scheme,
                    netloc,
                    "/.well-known/oauth-protected-resource" + path.rstrip("/"),
                    "",
                    "",
                )
            )
        )
    urls.append(
        urllib.parse.urlunsplit((scheme, netloc, "/.well-known/oauth-protected-resource", "", ""))
    )
    return urls


def _as_metadata_urls(issuer_url: str) -> list[str]:
    """Spec-mandated priority order for AS metadata discovery.

    For issuers with a path (``https://auth.example.com/tenant1``):
      1. ``https://auth.example.com/.well-known/oauth-authorization-server/tenant1``
      2. ``https://auth.example.com/.well-known/openid-configuration/tenant1``
      3. ``https://auth.example.com/tenant1/.well-known/openid-configuration``

    For path-less issuers (``https://auth.example.com``):
      1. ``https://auth.example.com/.well-known/oauth-authorization-server``
      2. ``https://auth.example.com/.well-known/openid-configuration``
    """
    parsed = urllib.parse.urlsplit(issuer_url)
    scheme = parsed.scheme
    netloc = parsed.netloc
    path = (parsed.path or "").rstrip("/")
    if path:
        return [
            urllib.parse.urlunsplit(
                (scheme, netloc, "/.well-known/oauth-authorization-server" + path, "", "")
            ),
            urllib.parse.urlunsplit(
                (scheme, netloc, "/.well-known/openid-configuration" + path, "", "")
            ),
            urllib.parse.urlunsplit(
                (scheme, netloc, path + "/.well-known/openid-configuration", "", "")
            ),
        ]
    return [
        urllib.parse.urlunsplit(
            (scheme, netloc, "/.well-known/oauth-authorization-server", "", "")
        ),
        urllib.parse.urlunsplit((scheme, netloc, "/.well-known/openid-configuration", "", "")),
    ]


def _select_scopes(disc: DiscoveryResult, metadata: OAuthMetadata) -> str | None:
    """Pick scopes per the MCP spec's strategy.

    Priority:
    1. ``scope`` from the WWW-Authenticate challenge.
    2. ``scopes_supported`` from the protected-resource metadata.
    3. ``scopes_supported`` from the AS metadata.
    4. None (omit ``scope`` entirely).
    """
    if disc.challenge_scope:
        return disc.challenge_scope
    if disc.resource_metadata_scopes:
        return " ".join(disc.resource_metadata_scopes)
    if metadata.scopes_supported:
        return " ".join(metadata.scopes_supported)
    return None


def _require_pkce_s256(metadata: OAuthMetadata) -> None:
    """Refuse to proceed if the AS doesn't advertise PKCE S256.

    The MCP authorization spec's security-considerations section requires
    clients to verify that ``code_challenge_methods_supported`` is present
    and includes ``S256`` before kicking off the auth-code grant. ``plain``
    is not acceptable.
    """
    methods = metadata.code_challenge_methods_supported
    if not methods:
        raise CLIError(
            "authorization server does not advertise PKCE support",
            exit_code=AUTH_ERROR,
            hint="`code_challenge_methods_supported` is missing from server metadata",
        )
    if "S256" not in methods:
        raise CLIError(
            "authorization server does not support PKCE S256",
            exit_code=AUTH_ERROR,
            hint=f"server only advertises: {', '.join(methods)}",
        )


# --- Dynamic Client Registration ---------------------------------------------


async def register_client(
    metadata: OAuthMetadata,
    *,
    redirect_uris: list[str],
    client_name: str = "mcpcaller",
    client: httpx.AsyncClient | None = None,
    scope: str | None = None,
) -> tuple[str, str | None]:
    """Run DCR. Returns ``(client_id, client_secret_or_None)``.

    The MCP spec lists DCR third in the client-registration priority order
    (after pre-registered ``--client-id`` and Client ID Metadata Documents),
    so we only call this when neither of those is available.
    """
    if not metadata.registration_endpoint:
        raise CLIError(
            "server doesn't advertise dynamic client registration",
            exit_code=AUTH_ERROR,
            hint="pass --client-id to use a pre-registered client",
        )
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT})
    try:
        effective_scope = scope or (
            " ".join(metadata.scopes_supported) if metadata.scopes_supported else ""
        )
        body = {
            "redirect_uris": redirect_uris,
            "client_name": client_name,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",  # PKCE-only public client
            "scope": effective_scope,
        }
        r = await client.post(metadata.registration_endpoint, json=body)
        if r.status_code not in (200, 201):
            raise CLIError(
                f"registration failed ({r.status_code}): {r.text[:200]}",
                exit_code=AUTH_ERROR,
            )
        data = r.json()
        cid = data.get("client_id")
        if not cid:
            raise CLIError("registration returned no client_id", exit_code=AUTH_ERROR)
        return cid, data.get("client_secret")
    finally:
        if own_client:
            await client.aclose()


# --- PKCE --------------------------------------------------------------------


def make_pkce() -> tuple[str, str]:
    """Return ``(verifier, S256 challenge)`` per RFC 7636."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


# --- Localhost callback server ----------------------------------------------


class _CallbackServer(http.server.HTTPServer):
    """``HTTPServer`` that records the redirect's query string."""

    received_query: dict[str, list[str]] | None = None
    expected_state: str | None = None


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (stdlib API)
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/cb":
            self.send_response(404)
            self.end_headers()
            return
        query = urllib.parse.parse_qs(parsed.query)
        server: _CallbackServer = self.server  # type: ignore[assignment]
        server.received_query = query
        if "error" in query:
            self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Authentication failed. You can close this tab.")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<html><body><h2>Authentication complete</h2>"
            b"<p>You can close this tab and return to your terminal.</p>"
            b"</body></html>"
        )

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Don't pollute stderr with the default access log.
        return


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _can_open_browser() -> bool:
    if os.environ.get("SSH_TTY") or os.environ.get("SSH_CONNECTION"):
        return False
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        return False
    return True


# --- Browser-based authorization-code grant ---------------------------------


async def browser_flow(
    server_url: str,
    *,
    client_id: str | None = None,
    www_authenticate: str | None = None,
    timeout_seconds: float = 120.0,
    open_browser: bool | None = None,
    metadata_override: OAuthMetadata | None = None,
) -> TokenBundle:
    """Run the full discovery → DCR → PKCE → browser → token flow.

    Returns a ``TokenBundle`` ready to be persisted via ``keychain.save``.
    """
    resource = canonical_resource_uri(server_url)
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": USER_AGENT}) as client:
        if metadata_override is not None:
            disc = DiscoveryResult(
                metadata=metadata_override,
                challenge_scope=_www_auth_scope(www_authenticate),
            )
        else:
            disc = await discover(server_url, www_authenticate=www_authenticate, client=client)
        metadata = disc.metadata
        _require_pkce_s256(metadata)
        scope = _select_scopes(disc, metadata)

        # 1. Localhost server.
        port = _free_port()
        redirect_uri = f"http://127.0.0.1:{port}/cb"
        state = secrets.token_urlsafe(16)
        verifier, challenge = make_pkce()

        # 2. Client registration (if needed).
        cid = client_id
        client_secret: str | None = None
        if cid is None:
            cid, client_secret = await register_client(
                metadata, redirect_uris=[redirect_uri], client=client, scope=scope
            )

        # 3. Build authorize URL. ``resource`` (RFC 8707) MUST be sent on
        # both authorize and token requests per MCP spec §6.
        params: list[tuple[str, str]] = [
            ("response_type", "code"),
            ("client_id", cid),
            ("redirect_uri", redirect_uri),
            ("state", state),
            ("code_challenge", challenge),
            ("code_challenge_method", "S256"),
            ("resource", resource),
        ]
        if scope:
            params.append(("scope", scope))
        authorize_url = (
            metadata.authorization_endpoint
            + ("&" if "?" in metadata.authorization_endpoint else "?")
            + urllib.parse.urlencode(params)
        )

        # 4. Spin up callback server in a thread.
        srv = _CallbackServer(("127.0.0.1", port), _CallbackHandler)
        srv.expected_state = state
        srv.received_query = None
        srv.timeout = 1.0
        srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
        srv_thread.start()

        # 5. Open browser + tell user the URL.
        output.info(
            f"Opening browser for OAuth login. If it doesn't open, visit:\n  {authorize_url}"
        )
        will_open = open_browser if open_browser is not None else _can_open_browser()
        if will_open:
            try:
                webbrowser.open(authorize_url, new=2)
            except Exception:
                pass

        # 6. Wait for callback.
        try:
            deadline = time.monotonic() + timeout_seconds
            while srv.received_query is None and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        finally:
            srv.shutdown()
            srv.server_close()
            srv_thread.join(timeout=1.0)

        if srv.received_query is None:
            raise CLIError(
                f"timed out waiting for OAuth callback after {int(timeout_seconds)}s",
                exit_code=AUTH_ERROR,
                hint="rerun and complete the browser flow within the timeout",
            )

        query = srv.received_query
        if "error" in query:
            err = query.get("error", ["?"])[0]
            desc = query.get("error_description", [""])[0]
            raise CLIError(
                f"OAuth error: {err}{(' — ' + desc) if desc else ''}",
                exit_code=AUTH_ERROR,
            )
        if query.get("state", [None])[0] != state:
            raise CLIError(
                "OAuth state mismatch (possible CSRF)",
                exit_code=AUTH_ERROR,
            )
        code_list = query.get("code")
        if not code_list:
            raise CLIError("OAuth callback missing code", exit_code=AUTH_ERROR)
        code = code_list[0]

        # 7. Token exchange — resource parameter required again.
        token_payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": cid,
            "code_verifier": verifier,
            "resource": resource,
        }
        if client_secret:
            token_payload["client_secret"] = client_secret
        return await _exchange_token(
            metadata,
            token_payload,
            client=client,
            client_id=cid,
            client_secret=client_secret,
            resource=resource,
        )


# --- Refresh + device code ---------------------------------------------------


async def refresh(bundle: TokenBundle) -> TokenBundle:
    """Refresh ``bundle`` using its ``refresh_token``.

    Raises ``CLIError(AUTH_ERROR)`` if there's no refresh token, no token
    endpoint, or the server rejects the request — caller should prompt the
    user to re-run ``mcpcaller login``.
    """
    if not bundle.refresh_token or not bundle.token_endpoint:
        raise CLIError(
            "no refresh token available",
            exit_code=AUTH_ERROR,
            hint="run `mcpcaller login <server>` to re-authenticate",
        )
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": bundle.refresh_token,
    }
    if bundle.client_id:
        payload["client_id"] = bundle.client_id
    if bundle.client_secret:
        payload["client_secret"] = bundle.client_secret
    # Re-bind to the same audience on refresh so the AS issues a token that
    # the MCP server will accept (RFC 8707 + MCP spec §6).
    if bundle.resource:
        payload["resource"] = bundle.resource

    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT}) as client:
        try:
            r = await client.post(bundle.token_endpoint, data=payload)
        except httpx.RequestError as e:
            raise CLIError(f"token endpoint unreachable: {e}", exit_code=AUTH_ERROR) from e
        if r.status_code != 200:
            raise CLIError(
                f"refresh failed ({r.status_code}): {r.text[:200]}",
                exit_code=AUTH_ERROR,
                hint="run `mcpcaller login <server>` to re-authenticate",
            )
        data = r.json()

    return _bundle_from_token(
        data,
        previous=bundle,
        token_endpoint=bundle.token_endpoint,
        registration_endpoint=bundle.registration_endpoint,
        authorization_endpoint=bundle.authorization_endpoint,
        client_id=bundle.client_id,
        client_secret=bundle.client_secret,
        issuer=bundle.issuer,
        resource=bundle.resource,
    )


async def device_code_flow(
    server_url: str,
    *,
    client_id: str | None = None,
    metadata_override: OAuthMetadata | None = None,
    poll_interval: float = 5.0,
    timeout_seconds: float = 600.0,
) -> TokenBundle:
    """Run the device-code grant for SSH/CI environments."""
    resource = canonical_resource_uri(server_url)
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": USER_AGENT}) as client:
        if metadata_override is not None:
            disc = DiscoveryResult(metadata=metadata_override)
        else:
            disc = await discover(server_url, client=client)
        metadata = disc.metadata
        if not metadata.device_authorization_endpoint:
            raise CLIError(
                "server does not support the device-code grant",
                exit_code=AUTH_ERROR,
                hint="run `mcpcaller add` from a desktop machine",
            )
        # PKCE doesn't apply to device-code (no auth-code interception
        # surface), so we skip the S256 check here.

        scope = _select_scopes(disc, metadata)
        cid = client_id
        client_secret: str | None = None
        if cid is None:
            cid, client_secret = await register_client(
                metadata, redirect_uris=[], client=client, scope=scope
            )

        # Request device + user codes. ``resource`` MUST be sent (RFC 8707).
        body: dict[str, str] = {"client_id": cid, "resource": resource}
        if scope:
            body["scope"] = scope
        r = await client.post(metadata.device_authorization_endpoint, data=body)
        if r.status_code not in (200, 201):
            raise CLIError(
                f"device authorization failed ({r.status_code}): {r.text[:200]}",
                exit_code=AUTH_ERROR,
            )
        d = r.json()
        device_code = d["device_code"]
        user_code = d["user_code"]
        verification_uri = d.get("verification_uri") or d.get("verification_url")
        verification_uri_complete = d.get("verification_uri_complete")
        interval = float(d.get("interval", poll_interval))

        output.info(
            f"Open this URL on any device:\n  {verification_uri}\nand enter code: {user_code}"
        )
        if verification_uri_complete:
            output.info(f"Or open the combined link directly:\n  {verification_uri_complete}")

        # Poll the token endpoint.
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            payload = {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": device_code,
                "client_id": cid,
                "resource": resource,
            }
            if client_secret:
                payload["client_secret"] = client_secret
            tr = await client.post(metadata.token_endpoint, data=payload)
            if tr.status_code == 200:
                return _bundle_from_token(
                    tr.json(),
                    token_endpoint=metadata.token_endpoint,
                    registration_endpoint=metadata.registration_endpoint,
                    authorization_endpoint=metadata.authorization_endpoint,
                    client_id=cid,
                    client_secret=client_secret,
                    issuer=metadata.issuer,
                    resource=resource,
                )
            try:
                err = tr.json().get("error", "")
            except json.JSONDecodeError:
                err = ""
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                interval *= 2
                continue
            raise CLIError(
                f"device-code exchange failed: {err or tr.text[:200]}",
                exit_code=AUTH_ERROR,
            )
        raise CLIError(
            "device-code login timed out",
            exit_code=AUTH_ERROR,
        )


# --- Helpers used by all flows ---------------------------------------------


async def _exchange_token(
    metadata: OAuthMetadata,
    payload: dict[str, Any],
    *,
    client: httpx.AsyncClient,
    client_id: str | None,
    client_secret: str | None,
    resource: str | None = None,
) -> TokenBundle:
    try:
        r = await client.post(metadata.token_endpoint, data=payload)
    except httpx.RequestError as e:
        raise CLIError(f"token endpoint unreachable: {e}", exit_code=AUTH_ERROR) from e
    if r.status_code != 200:
        raise CLIError(
            f"token exchange failed ({r.status_code}): {r.text[:200]}",
            exit_code=AUTH_ERROR,
        )
    data = r.json()
    return _bundle_from_token(
        data,
        token_endpoint=metadata.token_endpoint,
        registration_endpoint=metadata.registration_endpoint,
        authorization_endpoint=metadata.authorization_endpoint,
        client_id=client_id,
        client_secret=client_secret,
        issuer=metadata.issuer,
        resource=resource,
    )


def _bundle_from_token(
    data: dict[str, Any],
    *,
    previous: TokenBundle | None = None,
    token_endpoint: str,
    registration_endpoint: str | None,
    authorization_endpoint: str | None,
    client_id: str | None,
    client_secret: str | None,
    issuer: str | None,
    resource: str | None = None,
) -> TokenBundle:
    expires_in = data.get("expires_in")
    expires_at: str | None = None
    if expires_in:
        try:
            seconds = int(expires_in)
            expires_at = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
        except (TypeError, ValueError):
            pass
    return TokenBundle(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token") or (previous.refresh_token if previous else None),
        token_type=data.get("token_type", "Bearer"),
        expires_at=expires_at,
        scope=data.get("scope"),
        token_endpoint=token_endpoint,
        registration_endpoint=registration_endpoint,
        authorization_endpoint=authorization_endpoint,
        client_id=client_id,
        client_secret=client_secret,
        issuer=issuer,
        resource=resource or (previous.resource if previous else None),
    )
