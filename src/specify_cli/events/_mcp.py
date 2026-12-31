"""Explicit MCP dispositions for the complete ``specify event`` hierarchy.

Neither ``event.check`` nor ``event.run`` has a shared typed operation and
MCP adapter yet; unavailable records declare their conservative capability and
network-access union alongside concrete reasons per ``design/mcp.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer

EventOperationId = Literal["event.check", "event.run"]
EventCliPath = Literal["specify event check", "specify event run"]
EventToolName = Literal["specify_event_check", "specify_event_run"]
EventDisposition = Literal["available", "unavailable", "excluded"]
EventCapability = Literal[
    "local-read", "project-write", "execution", "self-modifying"
]
EventNetworkAccess = Literal["none", "optional", "required"]


@dataclass(frozen=True)
class EventToolInventory:
    """One hierarchy-owned MCP disposition for a registered event CLI leaf."""

    operation_id: EventOperationId
    cli_path: EventCliPath
    mcp_tool_name: EventToolName
    contract_version: str | None
    disposition: EventDisposition
    disposition_reason: str | None
    capabilities: frozenset[EventCapability]
    network_access: EventNetworkAccess


EVENT_TOOLS = (
    EventToolInventory(
        operation_id="event.check",
        cli_path="specify event check",
        mcp_tool_name="specify_event_check",
        contract_version=None,
        disposition="unavailable",
        disposition_reason=(
            "The event.check CLI leaf performs project resolution, adapter "
            "loading, and output rendering in command_check without a shared "
            "typed operation or MCP adapter yet."
        ),
        capabilities=frozenset({"local-read", "execution"}),
        network_access="none",
    ),
    EventToolInventory(
        operation_id="event.run",
        cli_path="specify event run",
        mcp_tool_name="specify_event_run",
        contract_version=None,
        disposition="unavailable",
        disposition_reason=(
            "The event.run CLI leaf reads raw stdin and executes project event "
            "command scripts directly from command_run; no shared typed "
            "operation or MCP adapter is defined."
        ),
        capabilities=frozenset({"local-read", "project-write", "execution"}),
        network_access="optional",
    ),
)


def register(server: MCPServer, *, launch_directory: Path) -> None:
    """Register available event tools from the explicit inventory (none yet)."""
    _ = (server, launch_directory)
    for item in EVENT_TOOLS:
        if item.disposition == "available":
            raise NotImplementedError(
                f"No MCP adapter registered for available event tool {item.operation_id!r}"
            )
