"""Explicit MCP dispositions for the extension command hierarchy."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ExtensionToolInventory:
    operation_id: str
    cli_path: str
    mcp_tool_name: str
    disposition: Literal['unavailable']
    disposition_reason: str
    capabilities: frozenset[str]
    network_access: Literal['none', 'optional', 'required']
    contract_version: None = None


# These commands remain CLI-owned until their behavior has shared MCP contracts.
_LEAVES = (
    'add', 'catalog add', 'catalog list', 'catalog remove', 'disable', 'enable',
    'github-milestones', 'info', 'list', 'remove', 'search', 'set-priority', 'update',
)
EXTENSION_TOOLS = tuple(
    ExtensionToolInventory(
        operation_id='extension.' + leaf.replace(' ', '.'),
        cli_path='specify extension ' + leaf,
        mcp_tool_name='specify_extension_' + leaf.replace(' ', '_').replace('-', '_'),
        disposition='unavailable',
        disposition_reason='The extension command has no shared MCP operation and adapter.',
        capabilities=frozenset({'local-read', 'project-write', 'execution'}),
        network_access='required' if leaf == 'github-milestones' else 'optional',
    )
    for leaf in _LEAVES
)
