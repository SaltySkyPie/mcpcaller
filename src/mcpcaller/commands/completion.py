"""``mcpcaller completion <shell>`` — emit shell completion script.

Typer ships ``--install-completion`` / ``--show-completion`` flags, but
the spec also mentions ``mcpcaller completion bash`` for parity with other
CLIs. This wraps the same machinery in a subcommand.
"""

from __future__ import annotations

from typing import Annotated

import typer
from typer._completion_shared import Shells, get_completion_script

from mcpcaller import output
from mcpcaller.exit_codes import USAGE_ERROR


def register(app: typer.Typer) -> None:
    @app.command("completion", help="Print shell completion script for the given shell.")
    def completion(
        shell: Annotated[
            str,
            typer.Argument(
                help="One of: bash, zsh, fish, powershell.",
            ),
        ],
    ) -> None:
        try:
            shell_enum = Shells(shell.lower())
        except ValueError as e:
            output.error(
                f"unsupported shell {shell!r}",
                hint="one of: " + ", ".join(s.value for s in Shells),
            )
            raise typer.Exit(code=USAGE_ERROR) from e
        script = get_completion_script(
            prog_name="mcpcaller",
            complete_var="_MCPCALLER_COMPLETE",
            shell=shell_enum.value,
        )
        output.emit_text(script)
