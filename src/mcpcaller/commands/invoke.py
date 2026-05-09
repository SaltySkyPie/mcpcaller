"""Invocation commands: tool dispatch, ``read``, ``prompt``.

Tool dispatch is the trickiest piece — typer can't statically know what
flags each tool accepts (they come from JSON Schema at runtime). So we
register placeholder commands at the typer level and intercept the rest of
``argv`` manually inside :mod:`mcpcaller.cli`.
"""

from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path
from typing import Any

from mcp.shared.exceptions import McpError
from pydantic import AnyUrl

from mcpcaller import config as cfg
from mcpcaller import flags as flags_mod
from mcpcaller import output, schema_cache, service
from mcpcaller.exit_codes import (
    SCHEMA_MISMATCH,
    TOOL_ERROR,
    USAGE_ERROR,
    CLIError,
    server_error,
)

# --- Tool call --------------------------------------------------------------


async def call_tool_async(
    server_name: str,
    tool_name: str,
    argv: list[str],
    *,
    config_path: Path | None,
    timeout_seconds: float = 60.0,
) -> int:
    """Execute one tool call. Returns the process exit code."""
    config = cfg.load(config_path)
    if server_name not in config.servers:
        raise CLIError(
            f"unknown server '{server_name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )

    cached = schema_cache.load(server_name)
    if cached is None or schema_cache.is_stale(cached, config.defaults.schema_ttl_hours):
        cached = await service.refresh_schema(server_name, config.servers[server_name])

    tool = schema_cache.find_tool(cached, tool_name)
    if tool is None:
        # Tool not in cache — could be schema drift since we last refreshed.
        # One forced refresh + retry before giving up.
        cached = await service.refresh_schema(server_name, config.servers[server_name])
        tool = schema_cache.find_tool(cached, tool_name)
    if tool is None:
        raise CLIError(
            f"no tool '{tool_name}' on server '{server_name}'",
            exit_code=USAGE_ERROR,
            hint=f"run `mcpcaller tools {server_name}` to see what's available",
        )

    if "--help" in argv or "-h" in argv:
        output.emit_text(
            flags_mod.render_help(
                tool.get("name", tool_name),
                tool.get("inputSchema"),
                description=tool.get("description") or "",
            )
        )
        return 0

    arguments = flags_mod.parse(argv, tool.get("inputSchema"))

    server = config.servers[server_name]
    try:
        async with service.session_for(
            server_name, server, timeout_seconds=timeout_seconds
        ) as session:
            try:
                result = await session.call_tool(tool_name, arguments=arguments)
            except McpError as e:
                # Schema drift retry once.
                if e.error.code == -32602:
                    new_cached = await service.refresh_schema(server_name, server)
                    new_tool = schema_cache.find_tool(new_cached, tool_name)
                    if new_tool is None:
                        raise CLIError(
                            f"tool '{tool_name}' no longer exists after refresh",
                            exit_code=SCHEMA_MISMATCH,
                        ) from e
                    arguments = flags_mod.parse(argv, new_tool.get("inputSchema"))
                    result = await session.call_tool(tool_name, arguments=arguments)
                else:
                    raise CLIError(
                        f"server error ({e.error.code}): {e.error.message}",
                        exit_code=server_error(e.error.code),
                    ) from e
    except CLIError:
        raise

    return _emit_call_result(result)


# --- Read resource ----------------------------------------------------------


async def read_resource_async(
    server_name: str,
    uri: str,
    *,
    config_path: Path | None,
    output_file: Path | None = None,
    timeout_seconds: float = 60.0,
) -> int:
    config = cfg.load(config_path)
    if server_name not in config.servers:
        raise CLIError(
            f"unknown server '{server_name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )

    server = config.servers[server_name]
    async with service.session_for(server_name, server, timeout_seconds=timeout_seconds) as session:
        try:
            result = await session.read_resource(AnyUrl(uri))
        except McpError as e:
            raise CLIError(
                f"read failed ({e.error.code}): {e.error.message}",
                exit_code=server_error(e.error.code),
            ) from e

    if output.state().json_mode:
        output.emit_json(result.model_dump(mode="json"))
        return 0

    return _emit_resource_contents(result.contents, output_file)


# --- Prompt rendering -------------------------------------------------------


async def render_prompt_async(
    server_name: str,
    prompt_name: str,
    argv: list[str],
    *,
    config_path: Path | None,
    timeout_seconds: float = 60.0,
) -> int:
    config = cfg.load(config_path)
    if server_name not in config.servers:
        raise CLIError(
            f"unknown server '{server_name}'",
            exit_code=USAGE_ERROR,
            hint="run `mcpcaller servers` to see what's configured",
        )

    cached = schema_cache.load(server_name)
    if cached is None or schema_cache.is_stale(cached, config.defaults.schema_ttl_hours):
        cached = await service.refresh_schema(server_name, config.servers[server_name])
    prompt = schema_cache.find_prompt(cached, prompt_name)
    if prompt is None:
        cached = await service.refresh_schema(server_name, config.servers[server_name])
        prompt = schema_cache.find_prompt(cached, prompt_name)
    if prompt is None:
        raise CLIError(
            f"no prompt '{prompt_name}' on server '{server_name}'",
            exit_code=USAGE_ERROR,
        )

    if "--help" in argv or "-h" in argv:
        from mcpcaller.commands.inspect import _describe_prompt  # avoid cycles

        await _describe_prompt(prompt_name, server_name, config_path)
        return 0

    arguments = _parse_prompt_args(argv, prompt.get("arguments") or [])

    server = config.servers[server_name]
    async with service.session_for(server_name, server, timeout_seconds=timeout_seconds) as session:
        try:
            result = await session.get_prompt(prompt_name, arguments=arguments or None)
        except McpError as e:
            raise CLIError(
                f"prompt failed ({e.error.code}): {e.error.message}",
                exit_code=server_error(e.error.code),
            ) from e

    if output.state().json_mode:
        output.emit_json(result.model_dump(mode="json"))
        return 0

    chunks: list[str] = []
    for msg in result.messages:
        content = msg.content
        text = _content_text(content)
        if text is not None:
            chunks.append(text)
    output.emit_text("\n\n".join(chunks))
    return 0


def _parse_prompt_args(argv: list[str], schema_args: list[dict[str, Any]]) -> dict[str, str]:
    by_name = {a["name"]: a for a in schema_args}
    out: dict[str, str] = {}
    i = 0
    while i < len(argv):
        token = argv[i]
        if not token.startswith("--"):
            raise CLIError(
                f"unexpected positional argument {token!r}",
                exit_code=USAGE_ERROR,
            )
        name = token[2:]
        if "=" in name:
            key, _, value = name.partition("=")
            out[key] = flags_mod._read_indirect(value)
            i += 1
            continue
        if i + 1 >= len(argv):
            raise CLIError(f"flag {token!r} requires a value", exit_code=USAGE_ERROR)
        out[name] = flags_mod._read_indirect(argv[i + 1])
        i += 2

    missing = [a["name"] for a in schema_args if a.get("required") and a["name"] not in out]
    unknown = [k for k in out if schema_args and k not in by_name]
    if missing:
        raise CLIError(
            f"missing required prompt arg(s): {', '.join('--' + m for m in missing)}",
            exit_code=USAGE_ERROR,
        )
    if unknown and schema_args:
        raise CLIError(
            f"unknown prompt arg(s): {', '.join('--' + u for u in unknown)}",
            exit_code=USAGE_ERROR,
        )
    return out


# --- Result emission --------------------------------------------------------


def _emit_call_result(result) -> int:
    if output.state().json_mode:
        output.emit_json(result.model_dump(mode="json"))
        return TOOL_ERROR if getattr(result, "isError", False) else 0

    text_chunks: list[str] = []
    for content in result.content or []:
        text = _content_text(content)
        if text is not None:
            text_chunks.append(text)

    if output.state().raw and text_chunks:
        output.emit_raw(text_chunks[0])
    elif text_chunks:
        output.emit_text("\n".join(text_chunks))

    if getattr(result, "structuredContent", None) and not text_chunks:
        # Some tools return structured content only — emit as JSON.
        output.emit_json(result.structuredContent)

    return TOOL_ERROR if getattr(result, "isError", False) else 0


def _emit_resource_contents(contents: list, output_file: Path | None) -> int:
    """Emit one or more resource content items.

    Text → stdout. Binary → base64 stdout when piped, or a hint when on a TTY,
    or write to ``output_file`` if given.
    """
    if not contents:
        output.info("(empty resource)")
        return 0
    for item in contents:
        text = getattr(item, "text", None)
        blob = getattr(item, "blob", None)
        if text is not None:
            output.emit_text(text)
            continue
        if blob is not None:
            try:
                raw = base64.b64decode(blob)
            except (ValueError, base64.binascii.Error):
                raw = blob.encode("utf-8") if isinstance(blob, str) else blob
            if output_file:
                Path(output_file).write_bytes(raw)
                output.info(f"OK wrote {len(raw)} bytes to {output_file}")
                continue
            if not sys.stdout.isatty():
                sys.stdout.buffer.write(raw)
                continue
            output.info(
                f"binary content ({len(raw)} bytes); "
                "pass --output <file> or pipe to a file to keep it"
            )
    return 0


def _content_text(content) -> str | None:
    """Extract a string from a tool/prompt content block.

    Returns ``None`` if the block isn't textual (e.g. an image).
    """
    text = getattr(content, "text", None)
    if isinstance(text, str):
        return text
    # Resource embed — try resource.text first.
    resource = getattr(content, "resource", None)
    if resource is not None:
        rtext = getattr(resource, "text", None)
        if isinstance(rtext, str):
            return rtext
    return None


# --- typer registration -----------------------------------------------------

import typer  # noqa: E402 (avoid cycles)


def register_read(app: typer.Typer) -> None:
    @app.command("read", help="Read a resource by URI.")
    def read(
        uri: str = typer.Argument(..., help="Resource URI."),
        server: str | None = typer.Option(None, "--server", help="Override server."),
        output_file: Path | None = typer.Option(
            None, "--output", help="Write binary content here."
        ),
        timeout: float = typer.Option(60.0, "--timeout", help="Call timeout (seconds)."),
        config_path: Path | None = typer.Option(None, "--config", help="Alternate config path."),
    ) -> None:
        try:
            target = _resolve(server, config_path)
            code = asyncio.run(
                read_resource_async(
                    target,
                    uri,
                    config_path=config_path,
                    output_file=output_file,
                    timeout_seconds=timeout,
                )
            )
            raise typer.Exit(code=code)
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


def register_prompt(app: typer.Typer) -> None:
    @app.command(
        "prompt",
        help="Render a prompt by name. Pass prompt args after the name as --flags.",
        context_settings={
            "allow_extra_args": True,
            "ignore_unknown_options": True,
            # Don't let typer steal --help — we route it through to our own
            # describe-prompt rendering so callers see the prompt's args.
            "help_option_names": [],
        },
    )
    def prompt(
        ctx: typer.Context,
        name: str = typer.Argument(..., help="Prompt name."),
        server: str | None = typer.Option(None, "--server", help="Override server."),
        timeout: float = typer.Option(60.0, "--timeout", help="Call timeout (seconds)."),
        config_path: Path | None = typer.Option(None, "--config", help="Alternate config path."),
    ) -> None:
        try:
            target = _resolve(server, config_path)
            code = asyncio.run(
                render_prompt_async(
                    target,
                    name,
                    list(ctx.args),
                    config_path=config_path,
                    timeout_seconds=timeout,
                )
            )
            raise typer.Exit(code=code)
        except CLIError as e:
            output.error(e.message, hint=e.hint)
            raise typer.Exit(code=e.exit_code) from e


def _resolve(server: str | None, config_path: Path | None) -> str:
    config = cfg.load(config_path)
    if server is not None:
        if server not in config.servers:
            raise CLIError(
                f"unknown server '{server}'",
                exit_code=USAGE_ERROR,
            )
        return server
    if config.current:
        return config.current
    raise CLIError(
        "no server selected",
        exit_code=USAGE_ERROR,
        hint="run `mcpcaller use <name>` or pass --server",
    )
