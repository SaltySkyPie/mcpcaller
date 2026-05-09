"""``mcpcaller add`` — register a server, run auth, cache schema."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, schema_cache, service
from mcpcaller.auth import keychain, oauth
from mcpcaller.config import HttpServer, StdioServer
from mcpcaller.exit_codes import AUTH_ERROR, USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("add", help="Add a server, run auth, cache its schema.")
    def add(
        name: Annotated[str, typer.Argument(help="Local name for the server.")],
        target: Annotated[str | None, typer.Argument(help="URL or stdio command.")] = None,
        no_login: Annotated[bool, typer.Option("--no-login", help="Skip OAuth on add.")] = False,
        device_code: Annotated[
            bool, typer.Option("--device-code", help="Force device-code grant.")
        ] = False,
        client_id: Annotated[
            str | None, typer.Option("--client-id", help="Pre-registered OAuth client ID.")
        ] = None,
        header: Annotated[
            list[str] | None,
            typer.Option(
                "--header", help="Static header K=V (repeatable). Sets auth=header on the server."
            ),
        ] = None,
        set_current: Annotated[
            bool | None,
            typer.Option(
                "--set-current/--no-set-current",
                help="Whether to switch the current server.",
            ),
        ] = None,
        transport: Annotated[
            str | None,
            typer.Option(
                "--transport",
                help="Override autodetection: stdio | http | sse.",
            ),
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
        stdio_args: Annotated[
            list[str] | None,
            typer.Argument(help="Stdio arg list after `--`.", show_default=False),
        ] = None,
    ) -> None:
        try:
            asyncio.run(
                _add_async(
                    name,
                    target,
                    stdio_args=stdio_args or [],
                    no_login=no_login,
                    device_code=device_code,
                    client_id=client_id,
                    headers=header or [],
                    set_current=set_current,
                    transport_override=transport,
                    config_path=config_path,
                )
            )
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


async def _add_async(
    name: str,
    target: str | None,
    *,
    stdio_args: list[str],
    no_login: bool,
    device_code: bool,
    client_id: str | None,
    headers: list[str],
    set_current: bool | None,
    transport_override: str | None,
    config_path: Path | None,
) -> None:
    if not target and not stdio_args:
        raise CLIError(
            "missing target (URL or stdio command)",
            exit_code=USAGE_ERROR,
            hint="see `mcpcaller help add` for examples",
        )

    parsed_headers = _parse_headers(headers)
    server = _build_server(target, stdio_args, transport_override, parsed_headers)

    config = cfg.load(config_path)
    if name in config.servers:
        existing = config.servers[name]
        if _server_targets_match(existing, server) and (no_login or _has_token(name, existing)):
            output.info(f"server '{name}' already configured — no change")
            return
        raise CLIError(
            f"server '{name}' already exists with a different target",
            exit_code=USAGE_ERROR,
            hint=f"run `mcpcaller remove {name}` first",
        )

    # If OAuth was forced via --device-code without --no-login we run login first
    # so the token's there before we try to fetch the schema.
    if isinstance(server, HttpServer) and not no_login and (device_code or client_id):
        if device_code:
            output.info(f"starting device-code login for {name}")
            bundle = await oauth.device_code_flow(server.url, client_id=client_id)
        else:
            output.info(f"starting browser login for {name}")
            bundle = await oauth.browser_flow(server.url, client_id=client_id)
        keychain.save(name, bundle)
        server.auth = "oauth"

    # Persist before probing — that way the user can `mcpcaller login` later if the
    # probe fails. We re-save after the probe sets `auth=oauth` if discovered.
    server.added_at = cfg.utcnow_iso()
    cfg.add_server(config, name, server, set_current=set_current)
    cfg.save(config, config_path)

    # Probe + cache schema.
    try:
        with output.status(f"probing {name}"):
            cached = await service.refresh_schema(name, server)
    except CLIError as e:
        if e.exit_code == AUTH_ERROR and isinstance(server, HttpServer) and not no_login:
            output.info("server requires authentication — starting login")
            bundle = await oauth.browser_flow(server.url, client_id=client_id)
            keychain.save(name, bundle)
            server.auth = "oauth"
            cfg.save(config, config_path)
            cached = await service.refresh_schema(name, server)
        else:
            # Roll back the config write so we don't leave a dud entry.
            cfg.remove_server(config, name)
            cfg.save(config, config_path)
            schema_cache.remove(name)
            raise

    summary = f"added '{name}' ({len(cached.tools)} tools"
    if cached.resources:
        summary += f", {len(cached.resources)} resources"
    if cached.prompts:
        summary += f", {len(cached.prompts)} prompts"
    summary += ")"
    output.success(f"OK {summary}")


def _parse_headers(raw: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in raw:
        if "=" not in item:
            raise CLIError(
                f"--header expects KEY=VALUE, got {item!r}",
                exit_code=USAGE_ERROR,
            )
        key, _, value = item.partition("=")
        if not key:
            raise CLIError(
                f"--header has empty key in {item!r}",
                exit_code=USAGE_ERROR,
            )
        out[key.strip()] = value
    return out


def _build_server(
    target: str | None,
    stdio_args: list[str],
    transport_override: str | None,
    headers: dict[str, str],
):
    if (
        transport_override == "stdio"
        or (target and not target.startswith(("http://", "https://")))
        or stdio_args
    ):
        # Stdio mode. ``target`` is the command, plus stdio_args.
        if not target and not stdio_args:
            raise CLIError(
                "stdio target requires a command",
                exit_code=USAGE_ERROR,
            )
        # If both target and stdio_args, target is the command; stdio_args are args.
        if target:
            command = target
            args = list(stdio_args)
        else:
            command = stdio_args[0]
            args = list(stdio_args[1:])
        return StdioServer(command=command, args=args)

    if target is None:
        raise CLIError(
            "missing target",
            exit_code=USAGE_ERROR,
        )

    auth = "header" if headers else "none"
    if transport_override == "sse":
        chosen = "sse"
    elif transport_override == "http":
        chosen = "http"
    else:
        chosen = "sse" if target.rstrip("/").endswith("/sse") else "http"
    return HttpServer(transport=chosen, url=target, auth=auth, headers=headers)  # type: ignore[arg-type]


def _server_targets_match(a, b) -> bool:
    if isinstance(a, StdioServer) and isinstance(b, StdioServer):
        return a.command == b.command and a.args == b.args
    if isinstance(a, HttpServer) and isinstance(b, HttpServer):
        return a.url == b.url and a.transport == b.transport
    return False


def _has_token(name: str, server) -> bool:
    if not isinstance(server, HttpServer):
        return True
    if server.auth != "oauth":
        return True
    return keychain.load(name) is not None
