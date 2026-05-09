"""``mcpcaller remove`` — wipe a server from config + cache + tokens."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, schema_cache
from mcpcaller.auth import keychain
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("remove", help="Remove a server from config + cache + tokens.")
    def remove(
        name: Annotated[str, typer.Argument(help="Server name to remove.")],
        yes: Annotated[
            bool, typer.Option("--yes", "-y", help="Skip the confirmation prompt.")
        ] = False,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            _run(name, yes=yes, config_path=config_path)
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


def _run(name: str, *, yes: bool, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    if name not in config.servers:
        raise CLIError(
            f"unknown server '{name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    if not yes and sys.stdin.isatty():
        confirm = input(f"Really remove server '{name}'? [y/N] ").strip().lower()
        if confirm not in ("y", "yes"):
            output.info("aborted")
            return
    cfg.remove_server(config, name)
    cfg.save(config, config_path)
    schema_cache.remove(name)
    keychain.delete(name)
    output.success(f"removed '{name}'")
