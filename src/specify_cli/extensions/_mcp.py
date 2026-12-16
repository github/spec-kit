"""MCP dispositions for extension-owned CLI operations."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ExtensionToolInventory:
    operation_id: str
    cli_path: str
    mcp_tool_name: str
    disposition: Literal["unavailable"]
    disposition_reason: str
    capabilities: frozenset[str]
    network_access: Literal["required"]
    contract_version: None = None


EXTENSION_TOOLS = (
    ExtensionToolInventory(
        operation_id="extension.github-milestones",
        cli_path="specify extension github-milestones",
        mcp_tool_name="specify_extension_github_milestones",
        disposition="unavailable",
        disposition_reason="Publishing executes gh and has no shared MCP contract.",
        capabilities=frozenset({"local-read", "project-write", "execution"}),
        network_access="required",
    ),
)
