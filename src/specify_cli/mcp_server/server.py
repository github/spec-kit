"""MCP tool registration and stdio server lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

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

    server = MCPServer(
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

    _allow_error_envelope_in_output_schemas(server)

    return server


_ERROR_ENVELOPE_SCHEMA: dict[str, object] = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
            },
        }
    },
}


def _allow_error_envelope_in_output_schemas(server: MCPServer) -> None:
    """Extend each tool's output_schema with the structured error envelope."""
    tool_manager = getattr(server, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", None)
    if not isinstance(tools, dict):
        return
    for tool in tools.values():
        schema = getattr(tool, "output_schema", None)
        if not isinstance(schema, dict) or "anyOf" in schema:
            continue
        defs = schema.get("$defs")
        success_branch = {k: v for k, v in schema.items() if k != "$defs"}
        wrapped: dict[str, object] = {
            "type": "object",
            "anyOf": [success_branch, _ERROR_ENVELOPE_SCHEMA],
        }
        if defs is not None:
            wrapped["$defs"] = defs
        tool.output_schema = wrapped


def run_stdio_server() -> None:
    """Run the MCP server using stdio and no alternate transport."""
    create_server().run(transport="stdio")
