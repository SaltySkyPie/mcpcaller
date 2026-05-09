"""Shared pytest fixtures.

Key design decisions:

- Every test gets its own ``MCPCALLER_HOME`` under ``tmp_path`` so we never
  touch the real user's config or keychain.
- The ``keyring`` backend is replaced with an in-memory dict — that way the
  OAuth tests, the keychain tests, and the command tests all behave
  deterministically without poking the host OS.
- ``mock_server_command`` returns the argv to launch our in-process MCP
  fixture as a subprocess. Tests can plug it into ``mcpcaller add``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

# Make the in-process mock server importable when pytest doesn't add the tests
# dir to sys.path automatically.
_TESTS_DIR = Path(__file__).parent
if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))


# --- In-memory keyring backend ---------------------------------------------


class _MemoryKeyring(keyring.backend.KeyringBackend):
    """Trivial in-memory keyring used by every test."""

    priority = 1.0  # ignored when set explicitly

    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self._store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self._store.pop((service, username), None)


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[_MemoryKeyring]:
    backend = _MemoryKeyring()
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    monkeypatch.setattr(keyring, "set_password", backend.set_password)
    monkeypatch.setattr(keyring, "get_password", backend.get_password)
    monkeypatch.setattr(keyring, "delete_password", backend.delete_password)
    yield backend


# --- Sandboxed config + cache root -----------------------------------------


@pytest.fixture(autouse=True)
def sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point everything mcpcaller writes at ``tmp_path/mcpcaller``."""
    home = tmp_path / "mcpcaller"
    monkeypatch.setenv("MCPCALLER_HOME", str(home))
    # Don't let MCPCALLER_TOKEN_* / MCPCALLER_SERVER leak from the parent env.
    for k in list(os.environ):
        if k.startswith("MCPCALLER_TOKEN_") or k == "MCPCALLER_SERVER":
            monkeypatch.delenv(k, raising=False)
    return home


# --- Mock server invocation -------------------------------------------------


@pytest.fixture
def mock_server_command() -> list[str]:
    """Return argv for launching the mock server as a subprocess."""
    return [sys.executable, "-m", "tests.fixtures.mock_mcp_server"]


@pytest.fixture
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


# --- Output capture --------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_output_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset the global output config between tests."""
    from mcpcaller import output

    output.configure()


# --- Helper: run the CLI in-process ----------------------------------------


@pytest.fixture
def run_cli(
    capfd: pytest.CaptureFixture[str],
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """Return a callable that drives the CLI in-process and captures output.

    Uses ``capfd`` (file-descriptor level capture) instead of ``capsys`` so
    subprocess stderr from stdio MCP servers gets captured too.
    """
    # Make sure tests.fixtures.mock_mcp_server is importable from a subprocess
    # too, since stdio servers re-exec Python.
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(filter(None, [str(repo_root), os.environ.get("PYTHONPATH", "")])),
    )

    def _run(*argv: str, expect_exit: int | None = 0) -> tuple[str, str, int]:
        from mcpcaller import cli

        code = cli.main(list(argv))
        captured = capfd.readouterr()
        if expect_exit is not None:
            assert code == expect_exit, (
                f"expected exit {expect_exit}, got {code}\n"
                f"stdout:\n{captured.out}\n"
                f"stderr:\n{captured.err}"
            )
        return captured.out, captured.err, code

    return _run


@pytest.fixture
def add_mock_server(run_cli, mock_server_command):
    """Helper that registers the mock MCP server under a name."""

    def _add(name: str = "mock", **kwargs: Any) -> None:
        argv = ["add", name, "--", *mock_server_command]
        run_cli(*argv)

    return _add


def cli_subprocess(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Convenience for tests that need a real ``mcpcaller`` binary in PATH.

    Most tests prefer the in-process ``run_cli`` helper, but the few
    concurrency tests need real processes.
    """
    return subprocess.run(
        ["mcpcaller", *args],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )
