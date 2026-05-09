"""Top-level Typer app + dynamic dispatch entry point.

There are two distinct categories of commands:

1. **Static** — ``add``, ``remove``, ``servers``, ``status``, ``tools``,
   ``read``, ``prompt``, etc. Standard typer commands.
2. **Dynamic** — ``mcpcaller [<server>] <tool> [--flags]``. The tool name
   isn't known to typer at decoration time. We resolve it ourselves before
   handing control off to typer, so users get the same ``mcpcaller`` binary
   for everything.

The flow:

    sys.argv → preprocess() → either:
       * matches a static command → typer handles it
       * looks like a tool/prompt invocation → we dispatch directly via
         :mod:`mcpcaller.commands.invoke` and exit

This way the user types one binary name; the harness underneath knows when
to call typer and when to bypass it.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Annotated

import typer

from mcpcaller import config as cfg
from mcpcaller import output, schema_cache
from mcpcaller.commands import (
    add as cmd_add,
)
from mcpcaller.commands import (
    completion as cmd_completion,
)
from mcpcaller.commands import (
    help_topics,
)
from mcpcaller.commands import (
    inspect as cmd_inspect,
)
from mcpcaller.commands import (
    invoke as cmd_invoke,
)
from mcpcaller.commands import (
    login as cmd_login,
)
from mcpcaller.commands import (
    logout as cmd_logout,
)
from mcpcaller.commands import (
    refresh as cmd_refresh,
)
from mcpcaller.commands import (
    remove as cmd_remove,
)
from mcpcaller.commands import (
    servers as cmd_servers,
)
from mcpcaller.exit_codes import (
    OK,
    USAGE_ERROR,
    CLIError,
)

app = typer.Typer(
    name="mcpcaller",
    help="Native CLI for any MCP server.",
    no_args_is_help=True,
    add_completion=True,
    pretty_exceptions_enable=False,
)


# Register all static commands.
cmd_add.register(app)
cmd_remove.register(app)
cmd_login.register(app)
cmd_logout.register(app)
cmd_logout.register_refresh_token(app)
cmd_servers.register(app)
cmd_refresh.register(app)
cmd_inspect.register(app)
cmd_invoke.register_read(app)
cmd_invoke.register_prompt(app)
help_topics.register(app)
cmd_completion.register(app)


@app.callback()
def _root(
    ctx: typer.Context,
    json_mode: Annotated[bool, typer.Option("--json", help="Emit raw JSON results.")] = False,
    raw: Annotated[
        bool, typer.Option("--raw", help="Emit only the first text content block.")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress progress + status.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show wire-level JSON-RPC.")
    ] = False,
    no_color: Annotated[bool, typer.Option("--no-color", help="Disable colour output.")] = False,
    timeout: Annotated[
        float | None, typer.Option("--timeout", help="Override default 60s call timeout.")
    ] = None,
) -> None:
    """Configure global output flags before commands run."""
    output.configure(
        json_mode=json_mode,
        raw=raw,
        quiet=quiet,
        verbose=verbose,
        no_color=no_color,
    )
    ctx.obj = {"timeout": timeout if timeout is not None else 60.0}


# --- Dynamic dispatch -------------------------------------------------------


# Names of static commands we register on the typer app. Anything *not* in
# this set is treated as a dynamic tool invocation.
_STATIC_COMMANDS = {
    "add",
    "remove",
    "login",
    "logout",
    "refresh-token",
    "servers",
    "use",
    "current",
    "status",
    "refresh",
    "tools",
    "resources",
    "prompts",
    "describe",
    "describe-prompt",
    "search",
    "read",
    "prompt",
    "help",
    "completion",
    "--help",
    "-h",
    "--version",
}


_KNOWN_GLOBAL_BOOL = {"--json", "--raw", "--quiet", "-q", "--verbose", "-v", "--no-color"}
_KNOWN_GLOBAL_VALUE = {"--timeout", "--config"}


def _split_global_flags(argv: list[str]) -> tuple[list[str], list[str]]:
    """Pull the leading global flags out of ``argv``.

    Only the *leading* portion is consumed here. Globals interleaved with tool
    args are handled separately by :func:`_extract_globals_anywhere` so the
    dynamic dispatcher sees the right argv too.
    """
    leading: list[str] = []
    rest = list(argv)
    while rest:
        token = rest[0]
        if token in _KNOWN_GLOBAL_BOOL:
            leading.append(rest.pop(0))
            continue
        if token in _KNOWN_GLOBAL_VALUE:
            leading.append(rest.pop(0))
            if rest:
                leading.append(rest.pop(0))
            continue
        if any(token.startswith(p + "=") for p in _KNOWN_GLOBAL_VALUE):
            leading.append(rest.pop(0))
            continue
        break
    return leading, rest


def _extract_globals_anywhere(argv: list[str]) -> tuple[list[str], list[str]]:
    """Pull global flags out of any position in ``argv``.

    Used inside the dynamic dispatch path so users can write
    ``mcpcaller mock echo --message "x" --json`` without ``--json`` being
    mistaken for a tool flag.
    """
    pulled: list[str] = []
    remainder: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in _KNOWN_GLOBAL_BOOL:
            pulled.append(token)
            i += 1
            continue
        if token in _KNOWN_GLOBAL_VALUE:
            pulled.append(token)
            if i + 1 < len(argv):
                pulled.append(argv[i + 1])
                i += 2
            else:
                i += 1
            continue
        if any(token.startswith(p + "=") for p in _KNOWN_GLOBAL_VALUE):
            pulled.append(token)
            i += 1
            continue
        remainder.append(token)
        i += 1
    return pulled, remainder


def _extract_value(flags: list[str], name: str) -> str | None:
    """Pull a ``--name VAL`` or ``--name=VAL`` from ``flags``. Returns None if absent."""
    for i, f in enumerate(flags):
        if f == name and i + 1 < len(flags):
            return flags[i + 1]
        if f.startswith(name + "="):
            return f.split("=", 1)[1]
    return None


def _extract_server_flag(rest: list[str]) -> tuple[str | None, list[str]]:
    """Look for ``--server NAME`` anywhere in the remaining argv.

    We need it before the typer parser would otherwise see it, so dynamic
    dispatch can pick the right server.
    """
    out: list[str] = []
    server: str | None = None
    i = 0
    while i < len(rest):
        token = rest[i]
        if token == "--server":
            if i + 1 < len(rest):
                server = rest[i + 1]
                i += 2
                continue
            i += 1
            continue
        if token.startswith("--server="):
            server = token.split("=", 1)[1]
            i += 1
            continue
        out.append(token)
        i += 1
    return server, out


def _resolve_server_from_argv(
    argv_after_globals: list[str],
    config_path: Path | None,
) -> tuple[str | None, list[str], bool]:
    """Resolve which server a dynamic invocation refers to.

    Returns ``(server_name, remaining_argv, collision_warned)``. The remaining
    argv excludes the consumed server token (if any) and the ``--server`` flag.

    Resolution order matches the spec (highest first):
        positional > --server flag > MCPCALLER_SERVER env > current
    """
    server, rest = _extract_server_flag(argv_after_globals)

    config = cfg.load(config_path)

    # First positional could itself be a server name → consume it.
    collision_warned = False
    if rest and not rest[0].startswith("--") and rest[0] in config.servers:
        candidate = rest[0]
        # Check for tool/server collision.
        if config.current and candidate != config.current:
            cached = schema_cache.load(config.current)
            if cached and schema_cache.find_tool(cached, candidate) is not None:
                output.warn(
                    f"'{candidate}' resolved as server name (also a tool on "
                    f"'{config.current}'). Use --server to disambiguate. "
                    "See `mcpcaller help selection`."
                )
                collision_warned = True
        if server and server != candidate:
            output.warn(f"--server={server} ignored; positional '{candidate}' wins")
        return candidate, rest[1:], collision_warned

    if server:
        return server, rest, collision_warned

    env_server = os.environ.get("MCPCALLER_SERVER")
    if env_server:
        return env_server, rest, collision_warned

    return config.current, rest, collision_warned


def main(argv: list[str] | None = None) -> int:
    """Entry point used by both the binary and the test harness.

    Returns the desired exit code; ``app()`` is the only thing that calls
    ``sys.exit`` directly.
    """
    if argv is None:
        argv = sys.argv[1:]

    leading, rest = _split_global_flags(argv)

    # Apply --json/--raw/--quiet/--verbose/--no-color *before* dispatching so
    # commands see the right output state regardless of whether typer or our
    # dynamic dispatcher runs them.
    output.configure(
        json_mode="--json" in leading,
        raw="--raw" in leading,
        quiet=("--quiet" in leading or "-q" in leading),
        verbose=("--verbose" in leading or "-v" in leading),
        no_color="--no-color" in leading,
    )

    config_path: Path | None = None
    cv = _extract_value(leading, "--config")
    if cv:
        config_path = Path(cv).expanduser()
    timeout_str = _extract_value(leading, "--timeout")
    timeout = float(timeout_str) if timeout_str else 60.0

    # If there's nothing after the globals, just defer to typer (will print help).
    if not rest:
        return _run_typer(leading + rest)

    head = rest[0]

    # Static command — typer handles it.
    if head in _STATIC_COMMANDS:
        return _run_typer(leading + rest)

    # Dynamic dispatch path: head is either a server name or a tool name.
    # Pull any globals that appear *after* the head and re-apply them, so users
    # can sprinkle --json / --quiet anywhere on the line.
    extra_globals, dispatch_argv = _extract_globals_anywhere(rest)
    if extra_globals:
        # Re-honour globals that appear after the head.
        output.configure(
            json_mode=("--json" in (leading + extra_globals)),
            raw=("--raw" in (leading + extra_globals)),
            quiet=("--quiet" in (leading + extra_globals) or "-q" in (leading + extra_globals)),
            verbose=("--verbose" in (leading + extra_globals) or "-v" in (leading + extra_globals)),
            no_color=("--no-color" in (leading + extra_globals)),
        )
        cv2 = _extract_value(extra_globals, "--config")
        if cv2:
            config_path = Path(cv2).expanduser()
        timeout_str2 = _extract_value(extra_globals, "--timeout")
        if timeout_str2:
            timeout = float(timeout_str2)

    server, after, _ = _resolve_server_from_argv(dispatch_argv, config_path)
    if server is None:
        output.error(
            "no server selected and no static command matched",
            hint="run `mcpcaller use <name>` or `mcpcaller --help` for usage",
        )
        return USAGE_ERROR
    if not after:
        # `mcpcaller <server>` with no tool name — show that server's tools.
        return _run_typer(leading + extra_globals + ["tools", server])

    tool_name = after[0]
    tool_argv = after[1:]
    try:
        return asyncio.run(
            cmd_invoke.call_tool_async(
                server,
                tool_name,
                tool_argv,
                config_path=config_path,
                timeout_seconds=timeout,
            )
        )
    except CLIError as e:
        output.error(e.message, hint=e.hint)
        return e.exit_code
    except KeyboardInterrupt:
        return 130


def _run_typer(argv: list[str]) -> int:
    """Run typer.click and translate its SystemExit into an int code.

    With ``standalone_mode=False``, click.main returns the value of
    ``invoke()`` for normal completion *and* for explicit ``ctx.exit(N)``
    calls. So a typer command that raises ``typer.Exit(code=N)`` results in
    ``app(...)`` returning ``N``. Anything else (CLIError, click usage error)
    is caught here so we can render a friendly message + the right exit code.
    """
    import click

    try:
        rv = app(args=argv, standalone_mode=False)
        return int(rv) if isinstance(rv, int) else OK
    except SystemExit as e:  # pragma: no cover - defensive
        return int(e.code) if e.code is not None else OK
    except typer.Exit as e:
        return int(e.exit_code) if e.exit_code is not None else OK
    except CLIError as e:
        output.error(e.message, hint=e.hint)
        return e.exit_code
    except click.exceptions.UsageError as e:
        output.error(str(e))
        return USAGE_ERROR
    except click.exceptions.ClickException as e:
        output.error(e.format_message())
        return USAGE_ERROR
    except KeyboardInterrupt:
        return 130


def cli() -> None:
    """Console entry point that the ``mcpcaller`` binary calls."""
    sys.exit(main())


# Make ``app(args=...)`` directly callable from main(). Typer normally uses
# ``standalone_mode=True`` which calls ``sys.exit`` — we set it false above so
# we can return real exit codes.

# Only define the script entrypoint when explicitly invoked, but pyproject
# refers to ``mcpcaller.cli:app`` for backward compat with PyPI tooling. Both
# work — calling ``app()`` returns nothing, and ``main()`` is the canonical
# way to drive the CLI from tests.
__all__ = ["app", "main", "cli"]
