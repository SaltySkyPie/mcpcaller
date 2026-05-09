"""Tests for ``mcpcaller servers``, ``use``, ``current``, ``status``."""

from __future__ import annotations

from mcpcaller import config as cfg


def test_servers_empty(run_cli) -> None:
    out, err, code = run_cli("servers")
    assert code == 0
    assert "no servers" in err.lower()


def test_servers_lists_added(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    add_mock_server("b")
    out, err, code = run_cli("servers")
    assert "a" in out
    assert "b" in out


def test_use_sets_current(run_cli, add_mock_server) -> None:
    add_mock_server("first")
    add_mock_server("second")
    assert cfg.load().current == "first"
    run_cli("use", "second")
    assert cfg.load().current == "second"


def test_use_unknown_errors(run_cli) -> None:
    out, err, code = run_cli("use", "missing", expect_exit=2)
    assert "unknown" in err.lower()


def test_current_prints_name(run_cli, add_mock_server) -> None:
    add_mock_server("x")
    out, err, code = run_cli("current")
    assert "x" in out


def test_current_with_no_server(run_cli) -> None:
    out, err, code = run_cli("current")
    assert "no current" in err.lower() or "no current" in out.lower()


def test_status_no_servers(run_cli) -> None:
    out, err, code = run_cli("status")
    assert "no servers" in err.lower()


def test_status_describes_state(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    out, err, code = run_cli("status")
    assert "mock" in out
    assert "schema cached" in out
