"""Explicit MCP dispositions for ``specify integration`` leaves.

No integration command has a shared typed operation or an MCP adapter yet, so
nothing here is registered with the server. Only ``refresh`` is recorded; the
other integration leaves predate this inventory.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

IntegrationDisposition = Literal["available", "unavailable", "excluded"]
IntegrationCapability = Literal["local-read", "project-write", "execution"]
IntegrationNetworkAccess = Literal["none", "optional", "required"]


@dataclass(frozen=True)
class IntegrationToolInventory:
    """One hierarchy-owned MCP disposition for an integration CLI leaf."""

    operation_id: str
    cli_path: str
    mcp_tool_name: str
    contract_version: str | None
    disposition: IntegrationDisposition
    disposition_reason: str | None
    capabilities: frozenset[IntegrationCapability]
    network_access: IntegrationNetworkAccess


INTEGRATION_TOOLS = (
    IntegrationToolInventory(
        operation_id="integration.refresh",
        cli_path="specify integration refresh",
        mcp_tool_name="specify_integration_refresh",
        contract_version=None,
        disposition="unavailable",
        disposition_reason=(
            "Re-registration, partial-failure reporting and lifecycle rollback remain "
            "CLI-owned; no shared typed refresh operation or MCP adapter."
        ),
        # Loading an installed external adapter executes its Python package.
        capabilities=frozenset({"local-read", "project-write", "execution"}),
        network_access="none",
    ),
)
