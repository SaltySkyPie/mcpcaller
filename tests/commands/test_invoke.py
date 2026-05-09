"""Tests for tool invocation, ``read``, ``prompt``."""

from __future__ import annotations

import json
from pathlib import Path

# --- tool calls -----------------------------------------------------------


def test_call_tool_dynamic_dispatch(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("echo", "--message", "hello world")
    assert code == 0
    assert out.strip() == "hello world"


def test_call_tool_via_explicit_server(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    add_mock_server("b")
    out, err, code = run_cli("a", "echo", "--message", "from-a")
    assert out.strip() == "from-a"


def test_call_tool_via_server_flag(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    add_mock_server("b")
    out, err, code = run_cli("--server", "b", "echo", "--message", "from-b")
    assert out.strip() == "from-b"


def test_call_tool_via_env(run_cli, add_mock_server, monkeypatch) -> None:
    add_mock_server("a")
    add_mock_server("b")
    monkeypatch.setenv("MCPCALLER_SERVER", "b")
    out, err, code = run_cli("echo", "--message", "from-env")
    assert out.strip() == "from-env"


def test_call_tool_missing_required(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("echo", expect_exit=2)
    assert "missing" in err.lower()


def test_call_tool_unknown(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("nonexistent_tool", expect_exit=2)
    assert "no tool" in err.lower()


def test_call_tool_json_output(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "echo", "--message", "x")
    data = json.loads(out)
    assert data["content"][0]["text"] == "x"
    assert data["isError"] is False


def test_call_tool_raw_output(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--raw", "echo", "--message", "raw-out")
    assert out == "raw-out"  # no trailing newline


def test_call_tool_help(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("search_issues", "--help")
    assert code == 0
    assert "--query" in out


def test_call_tool_error_returns_exit_1(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("boom", expect_exit=None)
    # The mock raises; mcp wraps as a transport error or returns isError.
    # Both yield non-zero.
    assert code != 0


def test_call_tool_with_complex_args(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli(
        "search_issues",
        "--query",
        "bug",
        "--status",
        "open",
        "--tags",
        "a",
        "--tags",
        "b",
        "--filter__env",
        "prod",
    )
    assert code == 0
    assert "bug" in out


def test_call_tool_via_server_alone_lists_tools(run_cli, add_mock_server) -> None:
    """`mcpcaller mock` with no tool should list tools."""
    add_mock_server("mock")
    out, err, code = run_cli("mock")
    assert "echo" in out


# --- read resource ------------------------------------------------------


def test_read_resource(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("read", "mock://config")
    assert code == 0
    assert "hello=world" in out


def test_read_resource_json(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "read", "mock://config")
    data = json.loads(out)
    assert "contents" in data


def test_read_resource_unknown_server(run_cli) -> None:
    out, err, code = run_cli("read", "x://y", "--server", "missing", expect_exit=2)
    assert "unknown" in err.lower()


# --- render prompt -------------------------------------------------------


def test_prompt_render(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "hello", "--name", "alice")
    assert code == 0
    assert "Hello, alice!" in out


def test_prompt_no_args(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "empty")
    assert code == 0
    assert "(no content)" in out


def test_prompt_unknown(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "missing", expect_exit=2)
    assert "no prompt" in err.lower()


def test_prompt_missing_required_arg(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "hello", expect_exit=2)
    assert "missing required" in err.lower()


def test_prompt_unknown_arg(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "hello", "--name", "x", "--bogus", "y", expect_exit=2)
    assert "unknown" in err.lower()


def test_prompt_json(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "prompt", "hello", "--name", "alice")
    data = json.loads(out)
    assert data["messages"][0]["content"]["text"] == "Hello, alice!"


def test_prompt_help(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompt", "hello", "--help")
    assert "--name" in out


# --- @file indirection ---------------------------------------------------


def test_call_tool_at_file(run_cli, add_mock_server, tmp_path: Path) -> None:
    add_mock_server("mock")
    f = tmp_path / "msg.txt"
    f.write_text("from-file", encoding="utf-8")
    out, err, code = run_cli("echo", "--message", f"@{f}")
    assert "from-file" in out
