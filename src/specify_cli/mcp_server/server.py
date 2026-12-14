"""MCP tool registration and stdio server lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from mcp.types import Tool as MCPTool

from ..artifacts._mcp import register as register_artifacts
from ..mcp_version import register as register_version
from ..workflows._mcp import register as register_workflows
from .catalog import (
    CommandAdapterError,
    CommandDescription,
    CommandList,
    VersionResult,
    describe_command,
    list_commands,
)
from .executor import run_command

CommandRunner = Callable[[str], VersionResult]


def _tool_error(exc: CommandAdapterError) -> CallToolResult:
    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=f"{exc.code}: {exc.message}",
            )
        ],
        structuredContent=exc.payload(),
        isError=True,
    )


# Every tool error is an MCP tool error whose structured content is the error
# envelope documented in docs/overview/mcp.md. The MCP spec requires structured
# content to match the tool's outputSchema, and clients that validate it on
# errors (TypeScript SDK 1.x) reject the call otherwise, so each published
# outputSchema accepts either the result or this envelope.
TOOL_ERROR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "error": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {"type": "object"},
                "retryable": {"type": "boolean"},
            },
            "required": ["code", "message", "details"],
        }
    },
    "required": ["error"],
}


def _with_error_branch(schema: dict[str, Any]) -> dict[str, Any]:
    result_schema = {k: v for k, v in schema.items() if k != "$defs"}
    published: dict[str, Any] = {
        "type": "object",
        "anyOf": [result_schema, TOOL_ERROR_SCHEMA],
    }
    if "$defs" in schema:
        published["$defs"] = schema["$defs"]
    return published


class _SpecifyMCPServer(MCPServer):
    # MCPServer has no public hook for the published schema; list_tools() is
    # what tools/list returns, and server-side result validation uses the
    # tool's return type, not this schema.
    async def list_tools(self) -> list[MCPTool]:
        return [
            tool
            if tool.output_schema is None
            else tool.model_copy(
                update={"output_schema": _with_error_branch(tool.output_schema)}
            )
            for tool in await super().list_tools()
        ]


def create_server(
    *,
    command_runner: CommandRunner = run_command,
    launch_directory: Path | None = None,
) -> MCPServer:
    """Create the experimental local stdio MCP server."""
    server_launch_directory = (
        Path.cwd() if launch_directory is None else Path(launch_directory)
    )
    if not server_launch_directory.is_absolute():
        raise ValueError("MCP server launch directory must be absolute")

    server = _SpecifyMCPServer(
        name="specify",
        title="Spec Kit CLI",
        description=(
            "Experimental stdio-only MCP adapter for stable Specify CLI JSON commands."
        ),
        version="experimental",
        log_level="ERROR",
    )

    @server.tool(
        name="specify_list_commands",
        description="List CLI commands supported by the Spec Kit MCP server.",
    )
    def specify_list_commands() -> CommandList:
        return list_commands()

    @server.tool(
        name="specify_describe_command",
        description="Describe one CLI command supported by the Spec Kit MCP server.",
    )
    def specify_describe_command(command: str) -> CommandDescription:
        try:
            return describe_command(command)
        except CommandAdapterError as exc:
            return _tool_error(exc)

    @server.tool(
        name="specify_run_command",
        description=(
            "Run one supported CLI command and return its direct stable JSON payload."
        ),
    )
    def specify_run_command(command: str) -> VersionResult:
        try:
            return command_runner(command)
        except CommandAdapterError as exc:
            return _tool_error(exc)

    register_version(server)
    register_artifacts(server, launch_directory=server_launch_directory)
    register_workflows(server, launch_directory=server_launch_directory)

    return server


def run_stdio_server() -> None:
    """Run the MCP server using stdio and no alternate transport."""
    create_server().run(transport="stdio")
