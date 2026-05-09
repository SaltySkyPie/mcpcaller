"""``mcpcaller login`` — re-run OAuth for a server."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, service
from mcpcaller.auth import keychain, oauth
from mcpcaller.config import HttpServer
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("login", help="Run OAuth login for a server (refreshes scope/tokens).")
    def login(
        name: Annotated[str, typer.Argument(help="Server name to login to.")],
        device_code: Annotated[
            bool, typer.Option("--device-code", help="Force device-code grant.")
        ] = False,
        client_id: Annotated[
            str | None, typer.Option("--client-id", help="Pre-registered OAuth client ID.")
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(
                _run(
                    name,
                    device_code=device_code,
                    client_id=client_id,
                    config_path=config_path,
                )
            )
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


async def _run(
    name: str,
    *,
    device_code: bool,
    client_id: str | None,
    config_path: Path | None,
) -> None:
    config = cfg.load(config_path)
    if name not in config.servers:
        raise CLIError(
            f"unknown server '{name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    server = config.servers[name]
    if not isinstance(server, HttpServer):
        raise CLIError(
            f"server '{name}' is not an HTTP server (auth doesn't apply)",
            exit_code=USAGE_ERROR,
        )

    if device_code:
        bundle = await oauth.device_code_flow(server.url, client_id=client_id)
    else:
        bundle = await oauth.browser_flow(server.url, client_id=client_id)
    keychain.save(name, bundle)
    server.auth = "oauth"
    cfg.save(config, config_path)

    # Refresh schema since the new token may unlock more tools.
    await service.refresh_schema(name, server)

    output.success(f"OK logged in to '{name}'")
