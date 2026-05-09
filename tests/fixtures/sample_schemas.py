"""Canned tool/resource/prompt schemas for unit tests."""

from __future__ import annotations

SIMPLE_TOOL = {
    "name": "echo",
    "description": "Echo back input.",
    "inputSchema": {
        "type": "object",
        "properties": {"message": {"type": "string"}},
        "required": ["message"],
    },
}

COMPLEX_TOOL = {
    "name": "search_issues",
    "description": "Issue search with filters.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "default": 10},
            "status": {
                "type": "string",
                "enum": ["open", "closed", "all"],
            },
            "tags": {"type": "array", "items": {"type": "string"}},
            "filter": {
                "type": "object",
                "properties": {
                    "env": {"type": "string"},
                    "severity": {"type": "string"},
                },
            },
        },
        "required": ["query"],
    },
}

NESTED_TOOL = {
    "name": "deeply_nested",
    "inputSchema": {
        "type": "object",
        "properties": {
            "outer": {
                "type": "object",
                "properties": {
                    "inner": {
                        "type": "object",
                        "properties": {
                            "leaf": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
}

NUMERIC_TOOL = {
    "name": "math",
    "inputSchema": {
        "type": "object",
        "properties": {
            "x": {"type": "number"},
            "n": {"type": "integer"},
            "flag": {"type": "boolean", "default": False},
        },
        "required": ["x", "n"],
    },
}

EMPTY_TOOL = {"name": "noop", "inputSchema": {"type": "object", "properties": {}}}

SAMPLE_TOOLS = [SIMPLE_TOOL, COMPLEX_TOOL, NESTED_TOOL, NUMERIC_TOOL, EMPTY_TOOL]


SAMPLE_RESOURCES = [
    {
        "uri": "mock://config",
        "name": "config",
        "mimeType": "text/plain",
        "description": "Config blob",
    },
    {
        "uri": "mock://logs",
        "name": "logs",
        "mimeType": "application/json",
        "description": "Recent logs",
    },
]

SAMPLE_PROMPTS = [
    {
        "name": "summarise",
        "description": "Summarise a document.",
        "arguments": [
            {"name": "doc", "description": "Doc URI", "required": True},
            {"name": "style", "description": "Tone", "required": False},
        ],
    },
    {
        "name": "noargs",
        "description": "Has no arguments.",
        "arguments": [],
    },
]
