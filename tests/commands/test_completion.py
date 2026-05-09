"""Tests for ``mcpcaller completion <shell>``."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish", "powershell"])
def test_completion_emits_script(run_cli, shell: str) -> None:
    out, err, code = run_cli("completion", shell)
    assert code == 0
    assert "mcpcaller" in out.lower()


def test_completion_unknown_shell_errors(run_cli) -> None:
    out, err, code = run_cli("completion", "tcsh", expect_exit=2)
    assert "unsupported" in err.lower()
