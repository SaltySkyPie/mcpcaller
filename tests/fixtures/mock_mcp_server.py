"""In-process MCP server used for end-to-end tests.

Run as a subprocess (``python -m tests.fixtures.mock_mcp_server``). Exposes a
canned set of tools, resources, and prompts that exercise every code path in
``flags.py`` and the inspection commands.

Behaviour can be tweaked at startup time via env vars so tests can switch
between the "happy" server, an "auth required" server, etc:

- ``MCP_MOCK_NAME``   override the server name
- ``MCP_MOCK_NO_RESOURCES=1`` hides the resources capability
- ``MCP_MOCK_NO_PROMPTS=1`` hides the prompts capability
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
from mcp.types import (
    GetPromptResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    Resource,
    TextContent,
    Tool,
)
from pydantic import AnyUrl


def _build_server() -> Server:
    name = os.environ.get("MCP_MOCK_NAME", "mock")
    server: Server = Server(name)

    tools = [
        Tool(
            name="echo",
            description="Echo back the input string.",
            inputSchema={
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "Text to echo."},
                },
                "required": ["message"],
            },
        ),
        Tool(
            name="add",
            description="Add two integers.",
            inputSchema={
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
            },
        ),
        Tool(
            name="search_issues",
            description="Search issues with assorted filters.",
            inputSchema={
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
        ),
        Tool(
            name="boom",
            description="Always errors. Useful for testing error paths.",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]

    resources = [
        Resource(
            uri=AnyUrl("mock://config"),
            name="config",
            mimeType="text/plain",
            description="The mock config blob.",
        ),
        Resource(
            uri=AnyUrl("mock://greeting"),
            name="greeting",
            mimeType="text/plain",
            description="A friendly hello.",
        ),
    ]

    prompts = [
        Prompt(
            name="hello",
            description="Greet someone by name.",
            arguments=[
                PromptArgument(name="name", description="Who to greet.", required=True),
            ],
        ),
        Prompt(
            name="empty",
            description="Prompt with no arguments.",
            arguments=[],
        ),
    ]

    @server.list_tools()
    async def _list_tools() -> list[Tool]:
        return tools

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict | None):
        arguments = arguments or {}
        if name == "echo":
            return [TextContent(type="text", text=arguments["message"])]
        if name == "add":
            total = int(arguments["a"]) + int(arguments["b"])
            return [TextContent(type="text", text=str(total))]
        if name == "search_issues":
            return [
                TextContent(
                    type="text",
                    text=f"results for {arguments.get('query')!r}: 0 issues",
                )
            ]
        if name == "boom":
            raise RuntimeError("kaboom")
        raise ValueError(f"unknown tool {name}")

    @server.list_resources()
    async def _list_resources() -> list[Resource]:
        if os.environ.get("MCP_MOCK_NO_RESOURCES"):
            return []
        return resources

    @server.read_resource()
    async def _read_resource(uri: AnyUrl):
        s = str(uri)
        if s == "mock://config":
            return [ReadResourceContents(content="hello=world\n", mime_type="text/plain")]
        if s == "mock://greeting":
            return [ReadResourceContents(content="hi there", mime_type="text/plain")]
        raise FileNotFoundError(s)

    @server.list_prompts()
    async def _list_prompts() -> list[Prompt]:
        if os.environ.get("MCP_MOCK_NO_PROMPTS"):
            return []
        return prompts

    @server.get_prompt()
    async def _get_prompt(name: str, arguments: dict | None):
        arguments = arguments or {}
        if name == "hello":
            who = arguments.get("name", "world")
            return GetPromptResult(
                description="A greeting",
                messages=[
                    PromptMessage(
                        role="user",
                        content=TextContent(type="text", text=f"Hello, {who}!"),
                    )
                ],
            )
        if name == "empty":
            return GetPromptResult(
                description="Empty prompt",
                messages=[
                    PromptMessage(
                        role="user", content=TextContent(type="text", text="(no content)")
                    )
                ],
            )
        raise ValueError(f"unknown prompt {name}")

    # Quiet down the unused-var warning when the resources/prompts capabilities
    # are intentionally hidden.
    _ = (_list_resources, _read_resource, _list_prompts, _get_prompt)

    return server


async def _amain() -> None:
    server = _build_server()
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main() -> int:
    try:
        asyncio.run(_amain())
    except (KeyboardInterrupt, SystemExit):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
