"""Tests for inspection commands (tools, resources, prompts, describe, search)."""

from __future__ import annotations

import json


def test_tools_lists_all(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("tools")
    assert code == 0
    assert "echo" in out
    assert "search_issues" in out


def test_tools_named_server(run_cli, add_mock_server) -> None:
    add_mock_server("first")
    add_mock_server("second")
    out, err, code = run_cli("tools", "second")
    assert "echo" in out


def test_tools_no_server_errors(run_cli) -> None:
    out, err, code = run_cli("tools", expect_exit=2)
    assert "no server" in err.lower()


def test_tools_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("tools", "missing", expect_exit=2)
    assert "unknown" in err.lower()


def test_tools_json_output(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "tools")
    data = json.loads(out)
    assert any(t["name"] == "echo" for t in data)


def test_resources_lists_all(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("resources")
    assert "mock://config" in out


def test_resources_json(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "resources")
    data = json.loads(out)
    assert any("config" in r.get("uri", "") for r in data)


def test_prompts_lists_all(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("prompts")
    assert "hello" in out


def test_prompts_json(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "prompts")
    data = json.loads(out)
    assert any(p["name"] == "hello" for p in data)


def test_describe_shows_arguments(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("describe", "search_issues")
    assert code == 0
    assert "--query" in out
    assert "--status" in out


def test_describe_unknown_tool_errors(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("describe", "nope", expect_exit=2)
    assert "no tool" in err.lower()


def test_describe_json(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("--json", "describe", "echo")
    data = json.loads(out)
    assert data["name"] == "echo"


def test_describe_prompt_shows_args(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("describe-prompt", "hello")
    assert code == 0
    assert "--name" in out


def test_describe_prompt_unknown_errors(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("describe-prompt", "missing", expect_exit=2)
    assert "no prompt" in err.lower()


def test_search_finds_matches(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("search", "issues")
    assert code == 0
    assert "search_issues" in out


def test_search_resource_match(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("search", "config")
    assert "mock://config" in out


def test_search_prompt_match(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("search", "hello")
    assert "hello" in out


def test_search_no_matches(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("search", "nothing-matches-xyz")
    assert code == 0
    assert "no matches" in err.lower()
