"""Inspection commands: ``tools``, ``resources``, ``prompts``, ``describe``, ``search``."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import flags as flags_mod
from mcpcaller import output, schema_cache, service
from mcpcaller.exit_codes import USAGE_ERROR, CLIError


def register(app: typer.Typer) -> None:
    @app.command("tools", help="List tools available on a server.")
    def tools(
        name: Annotated[
            str | None,
            typer.Argument(help="Server name. Defaults to current."),
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_list_tools(name, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("resources", help="List resources advertised by a server.")
    def resources(
        name: Annotated[
            str | None,
            typer.Argument(help="Server name. Defaults to current."),
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_list_resources(name, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("prompts", help="List prompts exposed by a server.")
    def prompts(
        name: Annotated[
            str | None,
            typer.Argument(help="Server name. Defaults to current."),
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_list_prompts(name, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("describe", help="Show full schema for one tool.")
    def describe(
        tool: Annotated[str, typer.Argument(help="Tool name.")],
        server: Annotated[
            str | None, typer.Option("--server", help="Override server selection.")
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_describe(tool, server, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("describe-prompt", help="Show arguments for one prompt.")
    def describe_prompt(
        prompt: Annotated[str, typer.Argument(help="Prompt name.")],
        server: Annotated[
            str | None, typer.Option("--server", help="Override server selection.")
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_describe_prompt(prompt, server, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e

    @app.command("search", help="Grep across tool/resource/prompt names + descriptions.")
    def search(
        pattern: Annotated[str, typer.Argument(help="Pattern (case-insensitive substring).")],
        server: Annotated[
            str | None, typer.Option("--server", help="Override server selection.")
        ] = None,
        config_path: Annotated[
            Path | None, typer.Option("--config", help="Alternate config path.")
        ] = None,
    ) -> None:
        try:
            asyncio.run(_search(pattern, server, config_path))
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


# --- helpers ----------------------------------------------------------------


def _resolve(server: str | None, config) -> str:
    target = server or config.current
    if not target:
        raise CLIError(
            "no server selected",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller use <name>` or pass --server",
        )
    if target not in config.servers:
        raise CLIError(
            f"unknown server '{target}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )
    return target


async def _ensure_cache(server_name: str, config):
    cached = schema_cache.load(server_name)
    if cached is None or schema_cache.is_stale(cached, config.defaults.schema_ttl_hours):
        cached = await service.refresh_schema(server_name, config.servers[server_name])
    return cached


async def _list_tools(server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    name = _resolve(server, config)
    cached = await _ensure_cache(name, config)
    if output.state().json_mode:
        output.emit_json(cached.tools)
        return
    if not cached.tools:
        output.info(f"server '{name}' exposes no tools")
        return
    rows = [[t.get("name", "?"), _short_desc(t.get("description"))] for t in cached.tools]
    output.print_table(f"tools ({name})", ["NAME", "DESCRIPTION"], rows)


async def _list_resources(server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    name = _resolve(server, config)
    cached = await _ensure_cache(name, config)
    if output.state().json_mode:
        output.emit_json(cached.resources)
        return
    if not cached.resources:
        output.info(f"server '{name}' exposes no resources")
        return
    rows = [
        [
            r.get("uri", "?"),
            r.get("name", ""),
            r.get("mimeType", ""),
            _short_desc(r.get("description")),
        ]
        for r in cached.resources
    ]
    output.print_table(f"resources ({name})", ["URI", "NAME", "MIME", "DESCRIPTION"], rows)


async def _list_prompts(server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    name = _resolve(server, config)
    cached = await _ensure_cache(name, config)
    if output.state().json_mode:
        output.emit_json(cached.prompts)
        return
    if not cached.prompts:
        output.info(f"server '{name}' exposes no prompts")
        return
    rows = []
    for p in cached.prompts:
        args = p.get("arguments") or []
        arg_summary = (
            ", ".join((a.get("name", "?") + ("*" if a.get("required") else "")) for a in args)
            or "—"
        )
        rows.append([p.get("name", "?"), arg_summary, _short_desc(p.get("description"))])
    output.print_table(f"prompts ({name})", ["NAME", "ARGS", "DESCRIPTION"], rows)


async def _describe(tool: str, server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    name = _resolve(server, config)
    cached = await _ensure_cache(name, config)
    found = schema_cache.find_tool(cached, tool)
    if not found:
        # Try a forced refresh once.
        cached = await service.refresh_schema(name, config.servers[name])
        found = schema_cache.find_tool(cached, tool)
    if not found:
        raise CLIError(
            f"no tool '{tool}' on server '{name}'",
            exit_code=USAGE_ERROR,
        )
    if output.state().json_mode:
        output.emit_json(found)
        return
    output.emit_text(
        flags_mod.render_help(
            f"{found.get('name', tool)} ({name})",
            found.get("inputSchema"),
            description=found.get("description") or "",
        )
    )


async def _describe_prompt(prompt: str, server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    name = _resolve(server, config)
    cached = await _ensure_cache(name, config)
    found = schema_cache.find_prompt(cached, prompt)
    if not found:
        cached = await service.refresh_schema(name, config.servers[name])
        found = schema_cache.find_prompt(cached, prompt)
    if not found:
        raise CLIError(
            f"no prompt '{prompt}' on server '{name}'",
            exit_code=USAGE_ERROR,
        )
    if output.state().json_mode:
        output.emit_json(found)
        return
    lines = [f"{found.get('name', prompt)} ({name})", ""]
    desc = found.get("description")
    if desc:
        lines.append(desc)
        lines.append("")
    args = found.get("arguments") or []
    if not args:
        lines.append("(this prompt takes no arguments)")
    else:
        lines.append("Arguments:")
        for a in args:
            req = "required" if a.get("required") else "optional"
            lines.append(f"  --{a.get('name', '?')}  {req}  {a.get('description') or ''}")
    output.emit_text("\n".join(lines))


async def _search(pattern: str, server: str | None, config_path: Path | None) -> None:
    config = cfg.load(config_path)
    needle = pattern.lower()

    targets = (
        [server] if server else (list(config.servers) if not config.current else [config.current])
    )
    if server is None and not config.current and not config.servers:
        output.info("no servers configured")
        return

    rows: list[list[str]] = []
    for tname in targets:
        if tname not in config.servers:
            continue
        cached = await _ensure_cache(tname, config)
        for t in cached.tools:
            if needle in (t.get("name", "") + " " + (t.get("description") or "")).lower():
                rows.append([tname, "tool", t.get("name", "?"), _short_desc(t.get("description"))])
        for r in cached.resources:
            blob = (
                (r.get("name") or "")
                + " "
                + (r.get("uri") or "")
                + " "
                + (r.get("description") or "")
            )
            if needle in blob.lower():
                rows.append(
                    [tname, "resource", r.get("uri", "?"), _short_desc(r.get("description"))]
                )
        for p in cached.prompts:
            if needle in (p.get("name", "") + " " + (p.get("description") or "")).lower():
                rows.append(
                    [tname, "prompt", p.get("name", "?"), _short_desc(p.get("description"))]
                )
    if not rows:
        output.info("no matches")
        return
    output.print_table(f"search '{pattern}'", ["SERVER", "KIND", "NAME", "DESCRIPTION"], rows)


def _short_desc(value: str | None) -> str:
    if not value:
        return ""
    line = value.strip().splitlines()[0]
    return line[:100] + ("…" if len(line) > 100 else "")
