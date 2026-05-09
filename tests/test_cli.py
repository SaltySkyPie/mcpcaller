"""Tests for the top-level CLI dispatcher in ``mcpcaller.cli``."""

from __future__ import annotations

from mcpcaller import cli


def test_no_args_shows_help(run_cli) -> None:
    out, err, code = run_cli(expect_exit=None)
    # Typer prints usage info; we accept either in stdout or stderr.
    text = out + err
    assert "Usage" in text or "Native CLI" in text


def test_split_global_flags_leading_only() -> None:
    leading, rest = cli._split_global_flags(["--json", "tools", "--server", "x"])
    assert leading == ["--json"]
    assert rest == ["tools", "--server", "x"]


def test_split_global_flags_value_form() -> None:
    leading, rest = cli._split_global_flags(["--config", "p.json", "tools"])
    assert leading == ["--config", "p.json"]
    assert rest == ["tools"]


def test_split_global_flags_equals_form() -> None:
    leading, rest = cli._split_global_flags(["--config=p.json", "tools"])
    assert leading == ["--config=p.json"]
    assert rest == ["tools"]


def test_extract_globals_anywhere() -> None:
    pulled, remainder = cli._extract_globals_anywhere(["echo", "--message", "x", "--json"])
    assert pulled == ["--json"]
    assert remainder == ["echo", "--message", "x"]


def test_extract_globals_with_value() -> None:
    pulled, remainder = cli._extract_globals_anywhere(["echo", "--timeout", "30", "--message", "x"])
    assert pulled == ["--timeout", "30"]
    assert remainder == ["echo", "--message", "x"]


def test_extract_value_long_flag() -> None:
    assert cli._extract_value(["--config", "p.json"], "--config") == "p.json"


def test_extract_value_equals_form() -> None:
    assert cli._extract_value(["--config=p.json"], "--config") == "p.json"


def test_extract_value_missing() -> None:
    assert cli._extract_value(["--json"], "--config") is None


def test_resolve_server_positional_wins(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    add_mock_server("b")
    # First positional is a known server name → used.
    server, remaining, _ = cli._resolve_server_from_argv(["b", "echo", "--message", "x"], None)
    assert server == "b"
    assert remaining == ["echo", "--message", "x"]


def test_resolve_server_flag_wins_when_no_positional_match(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    server, remaining, _ = cli._resolve_server_from_argv(
        ["echo", "--message", "x", "--server", "a"], None
    )
    assert server == "a"
    # --server consumed
    assert "--server" not in remaining


def test_resolve_server_falls_back_to_current(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    server, remaining, _ = cli._resolve_server_from_argv(["echo", "--message", "x"], None)
    assert server == "mock"


def test_resolve_server_env_overrides_current(run_cli, add_mock_server, monkeypatch) -> None:
    add_mock_server("a")
    add_mock_server("b")
    # Current is "a"; env says "b".
    monkeypatch.setenv("MCPCALLER_SERVER", "b")
    server, _, _ = cli._resolve_server_from_argv(["echo"], None)
    assert server == "b"


def test_dispatch_with_collision_warning(run_cli, add_mock_server) -> None:
    """When the first positional matches both a server *and* a current-server
    tool, the server interpretation wins and we print a warning."""
    add_mock_server("first")
    add_mock_server("echo")  # weird but valid: server named after a tool
    # `mcpcaller echo echo --message x` → server=echo, tool=echo.
    out, err, code = run_cli("echo", "echo", "--message", "x")
    assert code == 0
    assert "x" in out
    assert "disambiguate" in err.lower()


def test_dispatch_help_static_command_recognised(run_cli) -> None:
    out, err, code = run_cli("--help", expect_exit=None)
    text = out + err
    assert "Usage" in text


def test_main_returns_int(run_cli) -> None:
    code = cli.main(["servers"])
    assert isinstance(code, int)


def test_main_with_no_server_dispatch_errors(run_cli) -> None:
    """Dynamic dispatch with no server selected should return USAGE_ERROR."""
    out, err, code = run_cli("nonexistent_tool", expect_exit=2)
    assert "no server" in err.lower()
