"""Tests for ``mcpcaller.flags`` — the JSON Schema → CLI mapper.

Per the spec, this module needs 100% line coverage. Most of the surface
is exercised through :func:`flags.parse` since that's the user-facing
entry point; the helpers ``flatten`` and ``render_help`` get their own
focused tests too.
"""

from __future__ import annotations

import sys
from io import StringIO
from pathlib import Path

import pytest

from mcpcaller import flags
from mcpcaller.exit_codes import CLIError
from tests.fixtures.sample_schemas import (
    COMPLEX_TOOL,
    EMPTY_TOOL,
    NESTED_TOOL,
    NUMERIC_TOOL,
    SIMPLE_TOOL,
)

# --- flatten ---------------------------------------------------------------


def test_flatten_simple() -> None:
    params = flags.flatten(SIMPLE_TOOL["inputSchema"])
    assert len(params) == 1
    assert params[0].flag == "--message"
    assert params[0].type == "string"
    assert params[0].required is True


def test_flatten_complex_nested() -> None:
    params = {p.flag: p for p in flags.flatten(COMPLEX_TOOL["inputSchema"])}
    # Top-level
    assert "--query" in params and params["--query"].required
    assert "--limit" in params and params["--limit"].type == "integer"
    assert params["--limit"].default == 10
    assert "--status" in params and params["--status"].type == "enum"
    assert params["--status"].enum == ["open", "closed", "all"]
    # Array
    assert "--tags" in params and params["--tags"].type == "array"
    assert params["--tags"].item_type == "string"
    # Nested object exposed both ways
    assert "--filter__env" in params and params["--filter__env"].type == "string"
    assert "--filter__severity" in params
    assert "--filter" in params and params["--filter"].type == "object"


def test_flatten_deeply_nested() -> None:
    params = {p.flag: p for p in flags.flatten(NESTED_TOOL["inputSchema"])}
    assert "--outer__inner__leaf" in params
    # Parent escape hatches exist too.
    assert "--outer__inner" in params
    assert "--outer" in params


def test_flatten_returns_empty_for_no_schema() -> None:
    assert flags.flatten(None) == []
    assert flags.flatten({}) == []
    assert flags.flatten({"type": "string"}) == []


# --- parse: scalar + boolean ----------------------------------------------


def test_parse_string_required() -> None:
    out = flags.parse(["--message", "hi"], SIMPLE_TOOL["inputSchema"])
    assert out == {"message": "hi"}


def test_parse_missing_required_raises() -> None:
    with pytest.raises(CLIError) as ctx:
        flags.parse([], SIMPLE_TOOL["inputSchema"])
    assert ctx.value.exit_code == 2
    assert "missing required" in ctx.value.message


def test_parse_unknown_flag_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--mystery", "v"], SIMPLE_TOOL["inputSchema"])


def test_parse_unknown_flag_allowed_when_requested() -> None:
    out = flags.parse(
        ["--message", "hi", "--extra", "x"],
        SIMPLE_TOOL["inputSchema"],
        allow_unknown=True,
    )
    assert out == {"message": "hi"}


def test_parse_boolean_presence_is_true() -> None:
    schema = {"type": "object", "properties": {"verbose": {"type": "boolean"}}}
    assert flags.parse(["--verbose"], schema) == {"verbose": True}


def test_parse_boolean_explicit_false() -> None:
    schema = {"type": "object", "properties": {"verbose": {"type": "boolean"}}}
    assert flags.parse(["--verbose=false"], schema) == {"verbose": False}
    assert flags.parse(["--verbose", "false"], schema) == {"verbose": False}


def test_parse_boolean_negation_with_no_prefix() -> None:
    schema = {"type": "object", "properties": {"verbose": {"type": "boolean"}}}
    assert flags.parse(["--no-verbose"], schema) == {"verbose": False}


def test_parse_boolean_invalid_value_raises() -> None:
    schema = {"type": "object", "properties": {"verbose": {"type": "boolean"}}}
    with pytest.raises(CLIError):
        flags.parse(["--verbose=banana"], schema)


def test_parse_integer_and_number() -> None:
    out = flags.parse(["--x", "1.5", "--n", "7"], NUMERIC_TOOL["inputSchema"])
    assert out == {"x": 1.5, "n": 7}


def test_parse_number_int_form() -> None:
    out = flags.parse(["--x", "3", "--n", "0"], NUMERIC_TOOL["inputSchema"])
    assert out["x"] == 3
    assert isinstance(out["x"], int)


def test_parse_integer_invalid_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--x", "1", "--n", "not-an-int"], NUMERIC_TOOL["inputSchema"])


def test_parse_number_invalid_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--x", "abc", "--n", "1"], NUMERIC_TOOL["inputSchema"])


# --- enum ------------------------------------------------------------------


def test_parse_enum_valid() -> None:
    out = flags.parse(["--query", "x", "--status", "open"], COMPLEX_TOOL["inputSchema"])
    assert out["status"] == "open"


def test_parse_enum_invalid_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--query", "x", "--status", "WRONG"], COMPLEX_TOOL["inputSchema"])


def test_parse_enum_with_int_values() -> None:
    schema = {
        "type": "object",
        "properties": {"size": {"enum": [1, 2, 3]}},
    }
    out = flags.parse(["--size", "2"], schema)
    assert out["size"] == 2


# --- arrays ---------------------------------------------------------------


def test_parse_array_repeated() -> None:
    out = flags.parse(["--query", "x", "--tags", "a", "--tags", "b"], COMPLEX_TOOL["inputSchema"])
    assert out["tags"] == ["a", "b"]


def test_parse_array_comma_split() -> None:
    out = flags.parse(["--query", "x", "--tags", "a,b,c"], COMPLEX_TOOL["inputSchema"])
    assert out["tags"] == ["a", "b", "c"]


def test_parse_array_json() -> None:
    out = flags.parse(["--query", "x", "--tags", '["a","b"]'], COMPLEX_TOOL["inputSchema"])
    assert out["tags"] == ["a", "b"]


# --- objects --------------------------------------------------------------


def test_parse_nested_object_via_flag_path() -> None:
    out = flags.parse(["--query", "x", "--filter__env", "prod"], COMPLEX_TOOL["inputSchema"])
    assert out["filter"] == {"env": "prod"}


def test_parse_nested_object_json_escape_hatch() -> None:
    out = flags.parse(
        ["--query", "x", "--filter", '{"env":"prod","severity":"high"}'],
        COMPLEX_TOOL["inputSchema"],
    )
    assert out["filter"] == {"env": "prod", "severity": "high"}


def test_parse_object_invalid_json_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--query", "x", "--filter", "not-json"], COMPLEX_TOOL["inputSchema"])


def test_parse_object_combined_with_nested_flags() -> None:
    out = flags.parse(
        [
            "--query",
            "x",
            "--filter",
            '{"env":"prod"}',
            "--filter__severity",
            "high",
        ],
        COMPLEX_TOOL["inputSchema"],
    )
    assert out["filter"] == {"env": "prod", "severity": "high"}


def test_parse_deeply_nested_path() -> None:
    out = flags.parse(["--outer__inner__leaf", "v"], NESTED_TOOL["inputSchema"])
    assert out == {"outer": {"inner": {"leaf": "v"}}}


# --- @file / @- indirection ----------------------------------------------


def test_parse_at_file(tmp_path: Path) -> None:
    p = tmp_path / "in.txt"
    p.write_text("hello world", encoding="utf-8")
    out = flags.parse(["--message", f"@{p}"], SIMPLE_TOOL["inputSchema"])
    assert out == {"message": "hello world"}


def test_parse_at_stdin(monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdin", StringIO("piped"))
    out = flags.parse(["--message", "@-"], SIMPLE_TOOL["inputSchema"])
    assert out == {"message": "piped"}


def test_parse_at_at_escapes_to_literal_at() -> None:
    out = flags.parse(["--message", "@@literal"], SIMPLE_TOOL["inputSchema"])
    assert out == {"message": "@literal"}


# --- escape hatches & misc -----------------------------------------------


def test_parse_positional_argument_rejected() -> None:
    with pytest.raises(CLIError):
        flags.parse(["positional"], SIMPLE_TOOL["inputSchema"])


def test_parse_flag_without_value_raises() -> None:
    with pytest.raises(CLIError):
        flags.parse(["--message"], SIMPLE_TOOL["inputSchema"])


def test_parse_no_schema_returns_empty_dict() -> None:
    assert flags.parse([], None) == {}


def test_parse_empty_tool_schema() -> None:
    assert flags.parse([], EMPTY_TOOL["inputSchema"]) == {}


def test_validation_runs_jsonschema() -> None:
    """If we manage to bypass our own coercion, jsonschema still rejects bad input."""
    schema = {
        "type": "object",
        "properties": {"x": {"type": "string", "pattern": "^foo"}},
        "required": ["x"],
    }
    with pytest.raises(CLIError):
        flags.parse(["--x", "bar"], schema)


def test_validation_passes_for_valid_input() -> None:
    schema = {
        "type": "object",
        "properties": {"x": {"type": "string", "pattern": "^foo"}},
        "required": ["x"],
    }
    out = flags.parse(["--x", "foobar"], schema)
    assert out == {"x": "foobar"}


# --- help rendering -------------------------------------------------------


def test_render_help_includes_arguments() -> None:
    text = flags.render_help(
        SIMPLE_TOOL["name"],
        SIMPLE_TOOL["inputSchema"],
        description=SIMPLE_TOOL["description"],
    )
    assert "echo" in text
    assert "--message" in text
    assert "required" in text


def test_render_help_complex_lists_enum_values() -> None:
    text = flags.render_help(
        COMPLEX_TOOL["name"],
        COMPLEX_TOOL["inputSchema"],
        description=COMPLEX_TOOL["description"],
    )
    assert "open" in text and "closed" in text
    assert "--limit" in text
    assert "default: 10" in text


def test_render_help_no_args_message() -> None:
    text = flags.render_help("noop", EMPTY_TOOL["inputSchema"])
    assert "no arguments" in text


# --- type union handling --------------------------------------------------


def test_flatten_handles_type_union() -> None:
    schema = {
        "type": "object",
        "properties": {"x": {"type": ["string", "null"]}},
    }
    params = flags.flatten(schema)
    assert params[0].type == "string"


def test_flatten_handles_no_type_treated_as_any() -> None:
    schema = {
        "type": "object",
        "properties": {"x": {"description": "no type"}},
    }
    params = flags.flatten(schema)
    assert params[0].type == "any"


def test_parse_any_accepts_json_or_string() -> None:
    schema = {"type": "object", "properties": {"x": {}}}
    assert flags.parse(["--x", '{"a":1}'], schema) == {"x": {"a": 1}}
    assert flags.parse(["--x", "raw"], schema) == {"x": "raw"}


def test_flatten_empty_input_returns_no_params() -> None:
    """flatten on a schema without 'object' type still returns []."""
    assert flags.flatten({"type": "string"}) == []


def test_parse_array_of_integers_via_repetition() -> None:
    schema = {
        "type": "object",
        "properties": {
            "ids": {"type": "array", "items": {"type": "integer"}},
        },
    }
    out = flags.parse(["--ids", "1", "--ids", "2"], schema)
    assert out["ids"] == [1, 2]


def test_at_file_indirection_for_object_value(tmp_path: Path) -> None:
    p = tmp_path / "f.json"
    p.write_text('{"env":"prod"}', encoding="utf-8")
    out = flags.parse(
        ["--query", "x", "--filter", f"@{p}"],
        COMPLEX_TOOL["inputSchema"],
    )
    assert out["filter"] == {"env": "prod"}


def test_render_help_with_no_description() -> None:
    text = flags.render_help(SIMPLE_TOOL["name"], SIMPLE_TOOL["inputSchema"])
    assert "echo" in text


def test_resolve_type_object_when_only_properties_present() -> None:
    """A schema with `properties` but no `type` should still flatten."""
    schema = {
        "type": "object",
        "properties": {
            "outer": {"properties": {"inner": {"type": "string"}}},
        },
    }
    params = {p.flag: p for p in flags.flatten(schema)}
    assert "--outer__inner" in params


def test_resolve_type_array_when_only_items_present() -> None:
    """A schema with `items` but no `type` infers array."""
    schema = {
        "type": "object",
        "properties": {
            "items_field": {"items": {"type": "string"}},
        },
    }
    params = {p.flag: p for p in flags.flatten(schema)}
    assert params["--items_field"].type == "array"


def test_array_with_invalid_json_falls_back_to_string() -> None:
    """A bracketed string that isn't valid JSON should be treated literally."""
    schema = {
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    }
    out = flags.parse(["--tags", "[not-json"], schema)
    assert out["tags"] == ["[not-json"]


def test_object_merge_when_existing_is_dict() -> None:
    """When --filter and --filter__sub are both passed, deep-merge wins."""
    schema = {
        "type": "object",
        "properties": {
            "filter": {
                "type": "object",
                "properties": {
                    "env": {"type": "string"},
                    "severity": {"type": "string"},
                },
            },
        },
    }
    out = flags.parse(["--filter__env", "prod", "--filter", '{"severity":"high"}'], schema)
    assert out["filter"]["env"] == "prod"
    assert out["filter"]["severity"] == "high"


def test_allow_unknown_consumes_value_too() -> None:
    """`--unknown value` (with allow_unknown) should skip both tokens."""
    out = flags.parse(
        ["--message", "hi", "--unknown", "skip-me"],
        SIMPLE_TOOL["inputSchema"],
        allow_unknown=True,
    )
    assert out == {"message": "hi"}


def test_allow_unknown_for_lone_flag_at_end() -> None:
    """`--unknown` at the end (no value) should still skip cleanly."""
    out = flags.parse(
        ["--message", "hi", "--unknown"],
        SIMPLE_TOOL["inputSchema"],
        allow_unknown=True,
    )
    assert out == {"message": "hi"}
