"""MCP inventory dispositions for the ``specify integration`` hierarchy."""

import asyncio

from specify_cli.integrations import _commands, _mcp
from specify_cli.mcp_server.server import create_server


def test_refresh_has_one_unavailable_disposition(tmp_path):
    records = [item for item in _mcp.INTEGRATION_TOOLS if item.operation_id == "integration.refresh"]
    assert len(records) == 1
    record = records[0]
    assert record.cli_path == "specify integration refresh"
    assert record.mcp_tool_name == "specify_integration_refresh"
    assert record.disposition == "unavailable"
    assert record.disposition_reason and record.contract_version is None
    assert record.capabilities == {"local-read", "project-write", "execution"}
    assert record.network_access == "none"


def test_inventory_records_match_cli_leaves_and_are_not_registered(tmp_path):
    cli_paths = {
        f"specify integration {command.name}"
        for command in _commands.integration_app.registered_commands
    }
    tools = {
        tool.name
        for tool in asyncio.run(create_server(launch_directory=tmp_path).list_tools())
    }
    paths = [item.cli_path for item in _mcp.INTEGRATION_TOOLS]
    assert len(paths) == len(set(paths))
    assert set(paths) <= cli_paths
    for item in _mcp.INTEGRATION_TOOLS:
        assert item.operation_id == item.cli_path.removeprefix("specify ").replace(" ", ".")
        assert item.mcp_tool_name not in tools
