"""Explicit MCP dispositions for ``specify integration`` leaves.

No integration command has a shared typed operation or an MCP adapter yet, so
nothing here is registered with the server. Unavailable entries keep their
prospective tool names for parity checks only.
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
    disposition_reason: str | None
    capabilities: frozenset[IntegrationCapability]
    network_access: IntegrationNetworkAccess
    contract_version: str | None = None
    disposition: IntegrationDisposition = "unavailable"


_LOCAL_READ: frozenset[IntegrationCapability] = frozenset({"local-read"})
_LOCAL_WRITE: frozenset[IntegrationCapability] = frozenset({"local-read", "project-write"})
# Loading an installed external adapter executes its Python package.
_READ_AND_EXECUTION: frozenset[IntegrationCapability] = frozenset({"local-read", "execution"})
_WRITE_AND_EXECUTION: frozenset[IntegrationCapability] = frozenset(
    {"local-read", "project-write", "execution"}
)

INTEGRATION_TOOLS = (
    IntegrationToolInventory(
        operation_id="integration.info",
        cli_path="specify integration info",
        mcp_tool_name="specify_integration_info",
        disposition_reason=(
            "Catalog lookup, version listing and result rendering remain in command_info; "
            "no shared typed info operation or MCP adapter."
        ),
        capabilities=_LOCAL_WRITE,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.install",
        cli_path="specify integration install",
        mcp_tool_name="specify_integration_install",
        disposition_reason=(
            "Option parsing, trust prompts, shared infrastructure setup and lifecycle "
            "rollback remain CLI-owned; no shared typed install operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.list",
        cli_path="specify integration list",
        mcp_tool_name="specify_integration_list",
        disposition_reason=(
            "Adapter loading, catalog browsing and table rendering remain in command_list; "
            "no shared typed list operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.refresh",
        cli_path="specify integration refresh",
        mcp_tool_name="specify_integration_refresh",
        disposition_reason=(
            "Re-registration, partial-failure reporting and lifecycle rollback remain "
            "CLI-owned; no shared typed refresh operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.scaffold",
        cli_path="specify integration scaffold",
        mcp_tool_name="specify_integration_scaffold",
        disposition_reason=(
            "Template selection, file creation and CLI error mapping remain in "
            "command_scaffold; no shared typed scaffold operation or MCP adapter."
        ),
        capabilities=_LOCAL_WRITE,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.search",
        cli_path="specify integration search",
        mcp_tool_name="specify_integration_search",
        disposition_reason=(
            "Catalog filtering and result rendering remain in command_search; no shared "
            "typed search operation or MCP adapter."
        ),
        capabilities=_LOCAL_WRITE,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.status",
        cli_path="specify integration status",
        mcp_tool_name="specify_integration_status",
        disposition_reason=(
            "build_integration_status_report supplies the data, but command_status owns its "
            "output and exit status; no shared typed status operation or MCP adapter."
        ),
        capabilities=_READ_AND_EXECUTION,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.switch",
        cli_path="specify integration switch",
        mcp_tool_name="specify_integration_switch",
        disposition_reason=(
            "Uninstall and install sequencing, trust prompts and lifecycle rollback remain "
            "CLI-owned; no shared typed switch operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.uninstall",
        cli_path="specify integration uninstall",
        mcp_tool_name="specify_integration_uninstall",
        disposition_reason=(
            "Modified-file handling, artifact cleanup and default selection remain "
            "CLI-owned; no shared typed uninstall operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.upgrade",
        cli_path="specify integration upgrade",
        mcp_tool_name="specify_integration_upgrade",
        disposition_reason=(
            "Modified-file checks, trust prompts and lifecycle rollback remain CLI-owned; "
            "no shared typed upgrade operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="optional",
    ),
    IntegrationToolInventory(
        operation_id="integration.use",
        cli_path="specify integration use",
        mcp_tool_name="specify_integration_use",
        disposition_reason=(
            "Default selection, shared template refresh and lifecycle rollback remain "
            "CLI-owned; no shared typed use operation or MCP adapter."
        ),
        capabilities=_WRITE_AND_EXECUTION,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.catalog.add",
        cli_path="specify integration catalog add",
        mcp_tool_name="specify_integration_catalog_add",
        disposition_reason=(
            "IntegrationCatalog.add_catalog mutates configuration, but the command owns its "
            "errors and output; no shared typed operation or MCP adapter."
        ),
        capabilities=_LOCAL_WRITE,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.catalog.list",
        cli_path="specify integration catalog list",
        mcp_tool_name="specify_integration_catalog_list",
        disposition_reason=(
            "Source precedence and result rendering remain in the command; no shared typed "
            "operation or MCP adapter."
        ),
        capabilities=_LOCAL_READ,
        network_access="none",
    ),
    IntegrationToolInventory(
        operation_id="integration.catalog.remove",
        cli_path="specify integration catalog remove",
        mcp_tool_name="specify_integration_catalog_remove",
        disposition_reason=(
            "IntegrationCatalog.remove_catalog mutates configuration, but the command owns "
            "its errors and output; no shared typed operation or MCP adapter."
        ),
        capabilities=_LOCAL_WRITE,
        network_access="none",
    ),
)
