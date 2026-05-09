"""``mcpcaller help <topic>`` — long-form docs that don't fit on a usage line."""

from __future__ import annotations

from typing import Annotated

import typer

from mcpcaller import output

_TOPICS: dict[str, str] = {
    "selection": """
Server selection precedence (highest first):

  1. Explicit positional   mcpcaller prod list_issues
  2. --server flag         mcpcaller list_issues --server prod
  3. MCPCALLER_SERVER env     MCPCALLER_SERVER=prod mcpcaller list_issues
  4. Current server        (set via `mcpcaller use <name>`)

If a positional name matches both a server *and* a tool on the current
server, the server interpretation wins. Use --server to disambiguate.
""",
    "auth": """
Auth modes:

  - none     — stdio servers, or HTTP servers that don't require auth.
  - header   — static header(s) supplied via `mcpcaller add --header K=V`.
  - oauth    — OAuth 2.1 with discovery + DCR + PKCE. `mcpcaller add` triggers
               the browser flow automatically. Tokens are stored in your
               OS keychain (macOS Keychain / libsecret / Windows Credential
               Manager) with a chmod-600 file fallback in headless setups.

Useful commands:
  mcpcaller login <name>           re-run OAuth (e.g. for a scope change)
  mcpcaller logout <name>          wipe tokens
  mcpcaller refresh-token <name>   force a refresh

Override the keychain in CI by setting MCPCALLER_TOKEN_<NAME>=<token>.
""",
    "transports": """
Transports:

  - stdio  — local subprocess. Specify the command after the server name:
             mcpcaller add fs -- npx -y @modelcontextprotocol/server-filesystem ~
  - http   — streamable HTTP. Default for any URL that doesn't end in /sse.
  - sse    — Server-Sent Events. Used when the URL ends in /sse, or you
             pass --transport sse.

Override autodetection with --transport stdio|http|sse.
""",
    "scripting": """
Scripting tips:

  - --json gives you a structured result you can pipe through jq.
  - --raw drops the framing and emits only the first text content block.
  - --quiet suppresses progress and status lines.
  - All commands accept --config <path> for sandboxed configs.
  - MCPCALLER_SERVER=<name> picks the server in CI.
  - MCPCALLER_TOKEN_<NAME>=<token> overrides the keychain.

Multi-server flows use shell pipes:
  mcpcaller a get_x --json | jq .id | xargs mcpcaller b lookup --id
""",
}


def register(app: typer.Typer) -> None:
    @app.command("help", help="Show long-form help on a topic.")
    def help_command(
        topic: Annotated[
            str | None,
            typer.Argument(help=f"Topic. One of: {', '.join(sorted(_TOPICS))}."),
        ] = None,
    ) -> None:
        if topic is None:
            output.emit_text("Topics:\n  " + "\n  ".join(sorted(_TOPICS)))
            return
        if topic not in _TOPICS:
            output.error(f"unknown topic '{topic}'")
            raise typer.Exit(code=2)
        output.emit_text(_TOPICS[topic].strip())
