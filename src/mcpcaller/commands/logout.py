"""``mcpcaller logout`` — wipe tokens for a server. Config stays."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, service
from mcpcaller.auth import keychain
from mcpcaller.auth import oauth as oauth_module
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("logout", help="Wipe tokens for a server (config stays).")
    def logout(
        name: Annotated[str, typer.Argument(help="Server name.")],
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            _run(name, config_path=config_path)
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


def _run(name: str, *, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    if name not in config.servers:
        raise CLIError(
            f"unknown server '{name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    keychain.delete(name)
    output.success(f"OK logged out of '{name}'")


def register_refresh_token(app: typer.Typer) -> None:
    """``mcpcaller refresh-token`` — force a refresh.

    Distinct from ``mcpcaller refresh`` which is the *schema* refresh — that
    naming clash was already noted in the spec, so we keep them separate.
    """

    @app.command("refresh-token", help="Force an OAuth token refresh (debugging).")
    def refresh_token(
        name: Annotated[str, typer.Argument(help="Server name.")],
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_refresh_token(name, config_path=config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    async def _refresh_token(name: str, *, config_path: Path | None) -> None:
        config = cfg.load(config_path)
        if name not in config.servers:
            raise CLIError(
                f"unknown server '{name}'",
                exit_code=USAGE_ERROR,
                hint="run `mcpcaller servers` to see what's configured",
            )
        bundle = keychain.load(name)
        if bundle is None:
            raise CLIError(
                f"no tokens stored for '{name}'",
                exit_code=USAGE_ERROR,
                hint=f"run `mcpcaller login {name}` first",
            )
        new = await oauth_module.refresh(bundle)
        keychain.save(name, new)
        # Touch the schema cache too — tools may have changed scope.
        await service.refresh_schema(name, config.servers[name])
        output.success(f"OK refreshed token for '{name}'")
