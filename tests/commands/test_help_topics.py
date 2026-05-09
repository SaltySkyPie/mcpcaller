"""Tests for ``mcpcaller help <topic>``."""

from __future__ import annotations


def test_help_lists_topics(run_cli) -> None:
    out, err, code = run_cli("help")
    assert code == 0
    for topic in ("auth", "transports", "scripting", "selection"):
        assert topic in out


def test_help_topic_renders_body(run_cli) -> None:
    out, err, code = run_cli("help", "selection")
    assert "positional" in out.lower()
    assert "--server" in out


def test_help_unknown_topic_errors(run_cli) -> None:
    out, err, code = run_cli("help", "nope", expect_exit=2)
    assert "unknown topic" in err.lower()


def test_help_each_topic_has_content(run_cli) -> None:
    for topic in ("auth", "transports", "scripting", "selection"):
        out, err, code = run_cli("help", topic)
        assert code == 0
        assert len(out.strip()) > 50
