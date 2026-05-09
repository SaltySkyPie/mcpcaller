"""Tests for ``mcpcaller remove``."""

from __future__ import annotations

from mcpcaller import config as cfg
from mcpcaller import schema_cache
from mcpcaller.auth import keychain
from mcpcaller.auth.keychain import TokenBundle


def test_remove_wipes_config_cache_and_tokens(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    keychain.save("mock", TokenBundle(access_token="x"))
    assert "mock" in cfg.load().servers

    out, err, code = run_cli("remove", "mock", "--yes")
    assert code == 0

    assert "mock" not in cfg.load().servers
    assert schema_cache.load("mock") is None
    assert keychain.load("mock") is None


def test_remove_unknown_server_errors(run_cli) -> None:
    out, err, code = run_cli("remove", "missing", "--yes", expect_exit=2)
    assert "unknown" in err.lower()


def test_remove_clears_current_when_appropriate(run_cli, add_mock_server) -> None:
    add_mock_server("mock")
    assert cfg.load().current == "mock"
    run_cli("remove", "mock", "--yes")
    assert cfg.load().current is None


def test_remove_idempotent_after_partial_state(run_cli, add_mock_server) -> None:
    """A second remove should error with 'unknown', not crash."""
    add_mock_server("mock")
    run_cli("remove", "mock", "--yes")
    out, err, code = run_cli("remove", "mock", "--yes", expect_exit=2)
    assert code == 2
