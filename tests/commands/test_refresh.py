"""Tests for ``mcpcaller refresh`` (schema refresh)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from mcpcaller import schema_cache


def test_refresh_current_server(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    cached = schema_cache.load("mock")
    assert cached is not None
    # Force-stale the timestamp so refresh actually re-fetches.
    cached.fetched_at = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    schema_cache.save(
        "mock",
        tools=cached.tools,
        resources=cached.resources,
        prompts=cached.prompts,
    )

    out, err, code = run_cli("refresh")
    assert code == 0
    assert "refreshed" in err.lower()
    cached2 = schema_cache.load("mock")
    assert cached2 is not None


def test_refresh_named_server(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    out, err, code = run_cli("refresh", "a")
    assert code == 0


def test_refresh_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("refresh", "missing", expect_exit=2)
    assert "unknown" in err.lower()


def test_refresh_no_current_no_arg_errors(run_cli) -> None:
    out, err, code = run_cli("refresh", expect_exit=2)
    assert "no server" in err.lower()


def test_refresh_all(run_cli, add_mock_server) -> None:
    add_mock_server("a")
    add_mock_server("b")
    out, err, code = run_cli("refresh", "--all")
    assert code == 0
    err_l = err.lower()
    assert "refreshed 'a'" in err_l
    assert "refreshed 'b'" in err_l


def test_refresh_all_no_servers(run_cli) -> None:
    out, err, code = run_cli("refresh", "--all")
    assert code == 0
    assert "no servers" in err.lower()
