"""Server selection / inspection: ``servers``, ``use``, ``current``, ``status``."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, schema_cache
from mcpcaller.auth import keychain
from mcpcaller.config import HttpServer, StdioServer
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("servers", help="List configured servers.")
    def servers(
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        config = cfg.load(config_path)
        if not config.servers:
            output.info("no servers configured (try `mcpcaller add <name> <target>`)")
            return
        rows: list[list[str]] = []
        for name, server in config.servers.items():
            transport = server.transport
            auth = _auth_label(name, server)
            cached = schema_cache.load(name)
            tools = str(len(cached.tools)) if cached else "?"
            resources = str(len(cached.resources)) if cached else "?"
            prompts = str(len(cached.prompts)) if cached else "?"
            current_marker = "*" if config.current == name else ""
            rows.append([name, transport, auth, tools, resources, prompts, current_marker])
        output.print_table(
            "servers",
            ["NAME", "TRANSPORT", "AUTH", "TOOLS", "RESOURCES", "PROMPTS", "CURRENT"],
            rows,
        )

    @app.command("use", help="Set the current server.")
    def use(
        name: Annotated[str, typer.Argument(help="Server name to make current.")],
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            config = cfg.load(config_path)
            if name not in config.servers:
                raise CLIError(
                    f"unknown server '{name}'",
                    exit_code=USAGE_ERROR,
                    hint="run `mcpcaller servers` to see what's configured",
                )
            config.current = name
            cfg.save(config, config_path)
            output.success(f"OK current server is now '{name}'")
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("current", help="Print the current server name.")
    def current(
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        config = cfg.load(config_path)
        if not config.current:
            output.info("(no current server)")
            raise typer.Exit(code=0)
        output.emit_text(config.current)

    @app.command("status", help="Show auth + schema state per server.")
    def status(
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        config = cfg.load(config_path)
        if not config.servers:
            output.info("no servers configured")
            return
        for name, server in config.servers.items():
            output.emit_text(_status_line(name, server))


def _auth_label(name: str, server) -> str:
    if isinstance(server, StdioServer):
        return "none"
    if not isinstance(server, HttpServer):
        return "?"
    if server.auth == "header":
        return "header"
    if server.auth == "oauth":
        bundle = keychain.load(name)
        if bundle is None:
            return "oauth (?)"
        return "oauth (OK)" if not bundle.is_expired() else "oauth (expired)"
    return "none"


def _status_line(name: str, server) -> str:
    parts = [f"{name}".ljust(12)]
    auth_part: str
    if isinstance(server, StdioServer):
        auth_part = "no auth required"
    elif isinstance(server, HttpServer):
        if server.auth == "header":
            auth_part = "OK static header"
        elif server.auth == "oauth":
            bundle = keychain.load(name)
            if bundle is None:
                auth_part = f"FAIL no token (run `mcpcaller login {name}`)"
            elif bundle.is_expired() and not bundle.refresh_token:
                auth_part = "FAIL refresh token expired"
            elif bundle.is_expired():
                auth_part = "OK token expired but refreshable"
            elif bundle.expires_at:
                exp = datetime.fromisoformat(bundle.expires_at)
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=UTC)
                delta = exp - datetime.now(UTC)
                mins = max(0, int(delta.total_seconds() // 60))
                auth_part = f"OK authenticated (token expires in {mins}m)"
            else:
                auth_part = "OK authenticated"
        else:
            auth_part = "no auth"
    else:
        auth_part = "?"
    parts.append(auth_part.ljust(40))
    cached = schema_cache.load(name)
    if cached is None:
        schema_part = "no schema cached"
    else:
        try:
            fetched = datetime.fromisoformat(cached.fetched_at)
            if fetched.tzinfo is None:
                fetched = fetched.replace(tzinfo=UTC)
            delta = datetime.now(UTC) - fetched
            hrs = int(delta.total_seconds() // 3600)
            schema_part = f"schema cached {hrs}h ago"
        except ValueError:
            schema_part = "schema cached"
    parts.append(schema_part)
    return "  ".join(parts) + "\n"
