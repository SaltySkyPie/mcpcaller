"""Map a JSON Schema to CLI flags and back to a typed argument object.

The MCP server gives us each tool's ``inputSchema`` (JSON Schema). We need to:

1. Show ``--help`` derived from that schema.
2. Parse a list of ``argv``-style tokens into the right Python object to
   feed into ``session.call_tool``.

We deliberately *don't* lean on typer's automatic param handling for tool
arguments — typer wants types known at decoration time, but tool schemas are
discovered at runtime. So we walk argv ourselves.

Mapping rules (see README "Calling tools"):

| Schema type          | CLI form                                    |
|---|---|
| string               | --name <value>                              |
| number / integer     | --name <value>                              |
| boolean              | --name (presence=true) or --name=false      |
| array                | repeated --name OR comma split OR JSON list |
| enum                 | --name <value> (validated)                  |
| object               | --parent__child <value> (nested via __)     |
| any                  | --name '<json>' (escape hatch)              |

Plus ``@-`` and ``@file`` indirection for stdin/file values.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema

from mcpcaller.exit_codes import USAGE_ERROR, CLIError


@dataclass
class ParamInfo:
    """Flat description of a single flag derived from a JSON Schema."""

    flag: str  # e.g. "--filter__status"
    path: tuple[str, ...]  # e.g. ("filter", "status")
    type: str  # "string" | "number" | "integer" | "boolean" | "array" | "object" | "any" | "enum"
    item_type: str | None  # element type for arrays (None otherwise)
    enum: list[Any] | None
    required: bool
    description: str
    default: Any = None


# --- Schema flattening -------------------------------------------------------


def _resolve_type(schema: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Resolve a node's effective JSON Schema type.

    Returns ``(type_name, schema)``. ``"any"`` is the fallback when the schema
    omits a type (which JSON Schema technically allows) — we treat it as a free
    string + JSON escape hatch.
    """
    t = schema.get("type")
    if isinstance(t, list):
        # Pick the first non-null type for display; the JSON validator still
        # accepts the union when we hand the value back.
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if non_null else "any"
    if t is None:
        # Look at common composite keywords
        if "enum" in schema:
            return "enum", schema
        if "properties" in schema:
            return "object", schema
        if "items" in schema:
            return "array", schema
        return "any", schema
    return t, schema


def flatten(schema: dict[str, Any] | None) -> list[ParamInfo]:
    """Walk a tool ``inputSchema`` and yield one flag per leaf field.

    Nested objects produce ``__``-joined names (``--filter__status``). We only
    expand objects that declare ``properties`` — opaque object schemas keep a
    single ``--name`` flag with the JSON escape hatch.
    """
    # Some servers describe a flat wrapper; if there are properties at the
    # top, we still want them. Otherwise, no flags.
    if (not schema or schema.get("type") != "object") and (
        not schema or "properties" not in schema
    ):
        return []
    return list(_flatten_object(schema, prefix=()))


def _flatten_object(schema: dict[str, Any], *, prefix: tuple[str, ...]) -> list[ParamInfo]:
    out: list[ParamInfo] = []
    properties: dict[str, Any] = schema.get("properties") or {}
    required: set[str] = set(schema.get("required") or [])
    for name, sub in properties.items():
        path = (*prefix, name)
        flag = "--" + "__".join(path)
        kind, sub = _resolve_type(sub)
        is_required = (name in required) and (len(prefix) == 0)
        description = sub.get("description") or ""
        default = sub.get("default")
        enum = sub.get("enum")

        if kind == "object" and "properties" in sub:
            out.extend(_flatten_object(sub, prefix=path))
            # Also expose the parent as an escape-hatch flag for callers who
            # want to send a full object.
            out.append(
                ParamInfo(
                    flag=flag,
                    path=path,
                    type="object",
                    item_type=None,
                    enum=None,
                    required=is_required,
                    description=description or "(object; pass JSON or use the nested flags)",
                    default=default,
                )
            )
            continue

        item_type: str | None = None
        if kind == "array":
            items = sub.get("items") or {}
            item_kind, _ = _resolve_type(items)
            item_type = item_kind

        if enum is not None:
            kind = "enum"

        out.append(
            ParamInfo(
                flag=flag,
                path=path,
                type=kind,
                item_type=item_type,
                enum=enum,
                required=is_required,
                description=description,
                default=default,
            )
        )
    return out


# --- Value coercion ----------------------------------------------------------


def _read_indirect(value: str) -> str:
    """Resolve ``@-`` / ``@file`` indirection.

    A literal ``@@`` at the start escapes to a single ``@``.
    """
    if value.startswith("@@"):
        return value[1:]
    if value == "@-":
        return sys.stdin.read()
    if value.startswith("@") and len(value) > 1:
        path = Path(value[1:]).expanduser()
        return path.read_text(encoding="utf-8")
    return value


def _coerce_scalar(raw: str, kind: str, *, enum: list[Any] | None) -> Any:
    """Turn a single string token into the right Python type."""
    if kind == "boolean":
        low = raw.lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
        raise CLIError(f"expected boolean, got {raw!r}", USAGE_ERROR)
    if kind == "integer":
        try:
            return int(raw)
        except ValueError as e:
            raise CLIError(f"expected integer, got {raw!r}", USAGE_ERROR) from e
    if kind == "number":
        try:
            # Prefer int for whole numbers so JSON output looks tidy.
            if "." in raw or "e" in raw.lower():
                return float(raw)
            return int(raw)
        except ValueError as e:
            raise CLIError(f"expected number, got {raw!r}", USAGE_ERROR) from e
    if kind == "enum":
        # Try to match by JSON-decoded value first (e.g. enum of integers),
        # then fall back to the raw string.
        candidates = enum or []
        try:
            decoded = json.loads(raw)
            if decoded in candidates:
                return decoded
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
        if raw in candidates:
            return raw
        raise CLIError(
            f"value {raw!r} not in enum {candidates}",
            USAGE_ERROR,
            hint="case is significant",
        )
    if kind in ("object", "array", "any"):
        # Try parse as JSON; otherwise return the string verbatim.
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            if kind == "any":
                return raw
            raise CLIError(
                f"expected JSON {kind}, got {raw!r}",
                USAGE_ERROR,
            ) from None
    # string and anything else
    return raw


def _set_nested(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """Insert ``value`` into ``target`` at ``path``, creating dicts on the way."""
    cursor = target
    for key in path[:-1]:
        existing = cursor.get(key)
        if not isinstance(existing, dict):
            cursor[key] = {}
        cursor = cursor[key]
    cursor[path[-1]] = value


def _get_nested(target: dict[str, Any], path: tuple[str, ...]) -> Any:
    cursor: Any = target
    for key in path:
        if not isinstance(cursor, dict) or key not in cursor:
            return None
        cursor = cursor[key]
    return cursor


# --- argv parsing -----------------------------------------------------------


def parse(
    argv: list[str],
    schema: dict[str, Any] | None,
    *,
    allow_unknown: bool = False,
) -> dict[str, Any]:
    """Convert ``argv`` (already stripped of the tool name) into a dict.

    The result is what we pass as ``arguments`` to ``tools/call``.

    Behaviour notes:
    - Booleans accept ``--name``, ``--name=true``, ``--name true``,
      ``--no-name``, ``--name=false``.
    - Arrays accept either repeated ``--name X`` or a single ``--name a,b,c``.
    - Objects accept ``--name '{json}'`` *or* ``--name__sub value`` (mixed is
      fine — we deep-merge).
    - Anything starting with ``@`` reads from stdin/file.
    - Unknown flags raise ``CLIError`` unless ``allow_unknown`` is True.
    """
    params = flatten(schema)
    by_flag = {p.flag: p for p in params}

    result: dict[str, Any] = {}
    array_acc: dict[tuple[str, ...], list[Any]] = {}

    i = 0
    while i < len(argv):
        token = argv[i]
        if not token.startswith("--"):
            raise CLIError(
                f"unexpected positional argument {token!r}",
                USAGE_ERROR,
                hint="all tool arguments must be passed as --flags",
            )

        # --no-foo style negation for booleans
        if token.startswith("--no-") and (token in by_flag or "--" + token[5:] in by_flag):
            target_flag = "--" + token[5:] if token not in by_flag else token
            param = by_flag.get(target_flag)
            if param and param.type == "boolean":
                _set_nested(result, param.path, False)
                i += 1
                continue

        if "=" in token:
            name, _, value = token.partition("=")
        else:
            name = token
            value = None

        param = by_flag.get(name)
        if param is None:
            if allow_unknown:
                # Skip the flag *and* any non-flag value that follows.
                if value is None and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                    i += 2
                else:
                    i += 1
                continue
            raise CLIError(
                f"unknown flag {name!r}",
                USAGE_ERROR,
                hint="run with --help to see supported flags",
            )

        # Pull the value (or None for boolean presence).
        if value is None:
            if param.type == "boolean":
                # Look ahead — if the next token looks like true/false, consume it;
                # otherwise treat as presence=true.
                if i + 1 < len(argv) and argv[i + 1].lower() in {
                    "true",
                    "false",
                    "1",
                    "0",
                    "yes",
                    "no",
                    "on",
                    "off",
                }:
                    value = argv[i + 1]
                    i += 2
                else:
                    value = "true"
                    i += 1
            else:
                if i + 1 >= len(argv):
                    raise CLIError(
                        f"flag {name!r} requires a value",
                        USAGE_ERROR,
                    )
                value = argv[i + 1]
                i += 2
        else:
            i += 1

        # Indirection (@- and @file) only applies to non-boolean values.
        if param.type != "boolean" and isinstance(value, str):
            value = _read_indirect(value)

        # Arrays: accumulate either via repetition or comma split.
        if param.type == "array":
            existing = array_acc.setdefault(param.path, [])
            # If the value is JSON list, replace.
            stripped = value.strip() if isinstance(value, str) else value
            if isinstance(stripped, str) and stripped.startswith("["):
                try:
                    decoded = json.loads(stripped)
                    if isinstance(decoded, list):
                        existing[:] = decoded
                        _set_nested(result, param.path, list(existing))
                        continue
                except (json.JSONDecodeError, ValueError):
                    pass
            # Comma-split if we got commas and no caller has appended yet.
            if isinstance(stripped, str) and "," in stripped and not existing:
                parts = [s.strip() for s in stripped.split(",") if s.strip()]
                coerced = [_coerce_scalar(p, param.item_type or "string", enum=None) for p in parts]
                existing.extend(coerced)
            else:
                existing.append(_coerce_scalar(value, param.item_type or "string", enum=None))
            _set_nested(result, param.path, list(existing))
            continue

        coerced = _coerce_scalar(value, param.type, enum=param.enum)

        # Objects pass through — _set_nested deep-merges with dict children, so
        # mixing --filter and --filter__status works correctly.
        if param.type == "object" and isinstance(coerced, dict):
            existing = _get_nested(result, param.path)
            if isinstance(existing, dict):
                merged = {**coerced, **existing}  # nested flags win
                _set_nested(result, param.path, merged)
                continue
        _set_nested(result, param.path, coerced)

    # Required-field check.
    missing = []
    for p in params:
        if p.required and _get_nested(result, p.path) is None:
            missing.append(p)
    if missing:
        formatted = ", ".join(f"{m.flag}" for m in missing)
        raise CLIError(
            f"missing required flag(s): {formatted}",
            USAGE_ERROR,
            hint="run --help for details",
        )

    # JSON Schema validation. We run this even though we did per-flag coercion
    # so type unions, format constraints, etc. catch issues early.
    if schema:
        try:
            jsonschema.validate(result, schema)
        except jsonschema.ValidationError as e:
            # Strip the Python representation noise — show just the path + reason.
            location = ".".join(str(p) for p in e.absolute_path) or "<root>"
            raise CLIError(
                f"validation failed at {location}: {e.message}",
                USAGE_ERROR,
            ) from None

    return result


# --- Help rendering ---------------------------------------------------------


def render_help(tool_name: str, schema: dict[str, Any] | None, description: str = "") -> str:
    """Render ``--help`` text for one tool, derived from its inputSchema."""
    params = flatten(schema)
    lines: list[str] = []
    headline = tool_name
    if description:
        headline = f"{tool_name} — {description.splitlines()[0]}"
    lines.append(headline)
    lines.append("")
    if not params:
        lines.append("(this tool takes no arguments)")
        return "\n".join(lines)
    lines.append("Arguments:")
    width = max(len(p.flag) for p in params) + 2
    for p in params:
        bits = []
        bits.append(p.type)
        if p.enum:
            bits.append("one of: " + ", ".join(json.dumps(e) for e in p.enum))
        if p.required:
            bits.append("required")
        if p.default is not None:
            bits.append(f"default: {p.default!r}")
        meta = "  ".join(bits)
        flag = p.flag.ljust(width)
        desc = p.description.replace("\n", " ")
        lines.append(f"  {flag} {meta}")
        if desc:
            lines.append(" " * (width + 4) + desc)
    return "\n".join(lines)
