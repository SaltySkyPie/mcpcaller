"""``mcpcaller refresh`` — re-fetch schema for one server or all of them."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, service
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("refresh", help="Re-fetch the schema cache for a server.")
    def refresh(
        name: Annotated[
            str | None,
            typer.Argument(help="Server name. Defaults to current."),
        ] = None,
        all_servers: Annotated[
            bool, typer.Option("--all", help="Refresh every configured server.")
        ] = False,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_run(name, all_servers=all_servers, config_path=config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


async def _run(name: str | None, *, all_servers: bool, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    if all_servers:
        if not config.servers:
            output.info("no servers configured")
            return
        for server_name in list(config.servers):
            await _refresh_one(server_name, config)
        return

    target = name or config.current
    if not target:
        raise CLIError(
            "no server specified and no current server set",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller use <name>` or pass <name> to refresh",
        )
    await _refresh_one(target, config)


async def _refresh_one(name: str, config) -> None:
    if name not in config.servers:
        raise CLIError(
            f"unknown server '{name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    cached = await service.refresh_schema(name, config.servers[name])
    output.success(
        f"OK refreshed '{name}' "
        f"({len(cached.tools)} tools, "
        f"{len(cached.resources)} resources, "
        f"{len(cached.prompts)} prompts)"
    )
