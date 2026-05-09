from __future__ import annotations

import json

import pytest

from mcpcaller import output


def test_configure_resets_state() -> None:
    output.configure(json_mode=True, raw=True, quiet=True, verbose=True, no_color=True)
    s = output.state()
    assert s.json_mode and s.raw and s.quiet and s.verbose and s.no_color
    output.configure()
    assert output.state().json_mode is False


def test_emit_json_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    output.emit_json({"a": 1})
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"a": 1}


def test_emit_text_appends_newline_if_missing(capsys: pytest.CaptureFixture[str]) -> None:
    output.emit_text("hello")
    captured = capsys.readouterr()
    assert captured.out == "hello\n"


def test_emit_text_keeps_trailing_newline(capsys: pytest.CaptureFixture[str]) -> None:
    output.emit_text("hi\n")
    captured = capsys.readouterr()
    assert captured.out == "hi\n"


def test_emit_raw_no_newline(capsys: pytest.CaptureFixture[str]) -> None:
    output.emit_raw("xyz")
    captured = capsys.readouterr()
    assert captured.out == "xyz"


def test_print_table_emits_tab_separated_when_not_tty(
    capsys: pytest.CaptureFixture[str],
) -> None:
    output.configure(no_color=True)
    output.print_table("t", ["A", "B"], [["1", "2"], ["3", "4"]])
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert lines[0] == "A\tB"
    assert lines[1] == "1\t2"
    assert lines[2] == "3\t4"


def test_info_silent_when_quiet(capsys: pytest.CaptureFixture[str]) -> None:
    output.configure(quiet=True)
    output.info("nope")
    output.success("nope")
    captured = capsys.readouterr()
    assert captured.err == ""


def test_warn_writes_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    output.configure(no_color=True)
    output.warn("careful")
    captured = capsys.readouterr()
    assert "careful" in captured.err
    assert captured.out == ""


def test_error_with_hint(capsys: pytest.CaptureFixture[str]) -> None:
    output.configure(no_color=True)
    output.error("boom", hint="fix it")
    captured = capsys.readouterr()
    assert "boom" in captured.err
    assert "fix it" in captured.err


def test_debug_only_when_verbose(capsys: pytest.CaptureFixture[str]) -> None:
    output.configure()
    output.debug("not shown")
    out1 = capsys.readouterr()
    assert "not shown" not in out1.err
    output.configure(verbose=True)
    output.debug("shown")
    out2 = capsys.readouterr()
    assert "shown" in out2.err


def test_no_color_env_respected(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    output.configure()
    assert output.state().no_color is True
