"""Output formatting helpers.

Two principles drive everything here:

1. **Stdout is for data, stderr is for status.** That way, ``mcpcaller x | jq``
   pipes only the meaningful output and the spinner/log lines go where the
   user sees them on the terminal but they don't pollute the pipe.
2. **Honour TTY-ness automatically.** If stdout is a pipe, suppress colour
   and spinners so we don't emit ANSI escapes into a file.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.table import Table


@dataclass
class OutputConfig:
    json_mode: bool = False
    raw: bool = False
    quiet: bool = False
    verbose: bool = False
    no_color: bool = False


_state = OutputConfig()


def configure(
    *,
    json_mode: bool = False,
    raw: bool = False,
    quiet: bool = False,
    verbose: bool = False,
    no_color: bool = False,
) -> None:
    global _state
    _state = OutputConfig(
        json_mode=json_mode,
        raw=raw,
        quiet=quiet,
        verbose=verbose,
        no_color=no_color or os.environ.get("NO_COLOR") is not None,
    )


def state() -> OutputConfig:
    return _state


def stdout_console() -> Console:
    """Console bound to stdout. Honours pipe-detection + ``--no-color``."""
    return Console(
        file=sys.stdout,
        force_terminal=False,
        no_color=_state.no_color or not sys.stdout.isatty(),
        highlight=False,
        soft_wrap=True,
    )


def stderr_console() -> Console:
    return Console(
        file=sys.stderr,
        no_color=_state.no_color or not sys.stderr.isatty(),
        highlight=False,
        soft_wrap=True,
    )


# --- Status / progress ------------------------------------------------------


@contextmanager
def status(message: str) -> Iterator[None]:
    """Show a spinner if attached to a TTY and not quiet, otherwise no-op."""
    if _state.quiet or not sys.stderr.isatty():
        yield
        return
    with stderr_console().status(message):
        yield


def info(message: str) -> None:
    """Status line — goes to stderr."""
    if _state.quiet:
        return
    stderr_console().print(message)


def success(message: str) -> None:
    if _state.quiet:
        return
    stderr_console().print(f"[green]{message}[/green]" if not _state.no_color else message)


def warn(message: str) -> None:
    stderr_console().print(
        f"[yellow]warning:[/yellow] {message}" if not _state.no_color else f"warning: {message}"
    )


def error(message: str, *, hint: str | None = None) -> None:
    stderr_console().print(
        f"[red]mcpcaller:[/red] {message}" if not _state.no_color else f"mcpcaller: {message}"
    )
    if hint:
        stderr_console().print(f"  hint: {hint}")


def debug(message: str) -> None:
    if not _state.verbose:
        return
    stderr_console().print(f"[dim]{message}[/dim]" if not _state.no_color else message)


# --- Data emission ----------------------------------------------------------


def emit_json(data: Any) -> None:
    """Write JSON to stdout. Used by ``--json``."""
    sys.stdout.write(json.dumps(data, indent=2, default=_json_fallback) + "\n")


def emit_text(text: str) -> None:
    """Write raw text to stdout, no formatting."""
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")


def emit_raw(text: str) -> None:
    """Like emit_text but never adds a trailing newline (useful for binary)."""
    sys.stdout.write(text)


def print_table(title: str, columns: list[str], rows: list[list[str]]) -> None:
    """Print a tabular result on stdout.

    Falls back to a tab-separated dump when stdout isn't a TTY so it stays
    pipe-friendly.
    """
    if not sys.stdout.isatty() or _state.no_color:
        # Header + tab-separated rows.
        sys.stdout.write("\t".join(columns) + "\n")
        for row in rows:
            sys.stdout.write("\t".join(row) + "\n")
        return
    table = Table(title=title)
    for col in columns:
        table.add_column(col)
    for row in rows:
        table.add_row(*row)
    stdout_console().print(table)


def _json_fallback(obj: Any) -> Any:
    """Make pydantic / datetime / set objects serialisable."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if isinstance(obj, set):
        return sorted(obj)
    return str(obj)
