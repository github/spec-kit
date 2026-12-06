"""Parity between real ``specify event`` CLI registration and its explicit MCP inventory."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from dataclasses import FrozenInstanceError, replace

import pytest
from mcp.types import Tool
from typer.core import TyperGroup
from typer.main import get_command

from specify_cli import app
from specify_cli.events import _mcp, event_app
from specify_cli.mcp_server.server import create_server


def _event_cli_paths() -> list[str]:
    """Walk the registered ``specify event`` CLI tree without executing handlers."""
    root = get_command(app)

    def walk(group: TyperGroup, prefix: str) -> list[str]:
        paths: list[str] = []
        for name, command in group.commands.items():
            path = f"{prefix} {name}"
            if isinstance(command, TyperGroup):
                paths.extend(walk(command, path))
            else:
                paths.append(path)
        return paths

    return walk(root.commands["event"], "specify event")


def _assert_inventory(
    records: Sequence[_mcp.EventToolInventory],
    cli_paths: Sequence[str],
    tools: Sequence[Tool],
) -> None:
    for label, values in (
        ("operation IDs", [item.operation_id for item in records]),
        ("CLI paths", [item.cli_path for item in records]),
        ("tool names", [item.mcp_tool_name for item in records]),
    ):
        duplicates = sorted(
            value for value, count in Counter(values).items() if count > 1
        )
        assert not duplicates, f"Duplicate {label}: {duplicates}"

    inventory_paths = {item.cli_path for item in records}
    missing = sorted(set(cli_paths) - inventory_paths)
    stale = sorted(inventory_paths - set(cli_paths))
    assert not missing, f"Missing CLI paths: {missing}"
    assert not stale, f"Stale CLI paths: {stale}"

    for item in records:
        assert item.cli_path.startswith("specify event "), item.cli_path
        expected_id = item.cli_path.removeprefix("specify ").replace(" ", ".")
        assert item.operation_id == expected_id, (
            f"Invalid operation ID: {item.operation_id}"
        )
        expected_tool = "specify_" + expected_id.replace(".", "_").replace("-", "_")
        assert item.mcp_tool_name == expected_tool, (
            f"Invalid tool name: {item.mcp_tool_name}"
        )
        assert item.disposition in {"available", "unavailable", "excluded"}, (
            f"Invalid disposition: {item.operation_id}"
        )
        assert isinstance(item.capabilities, frozenset) and item.capabilities, (
            f"Invalid capabilities: {item.operation_id}"
        )
        assert item.capabilities <= {
            "local-read",
            "project-write",
            "execution",
            "self-modifying",
        }, f"Invalid capabilities: {item.operation_id}"
        assert item.network_access in {"none", "optional", "required"}, (
            f"Invalid network access: {item.operation_id}"
        )
        assert item.contract_version is None or (
            isinstance(item.contract_version, str) and item.contract_version.strip()
        ), f"Invalid contract version: {item.operation_id}"

        matching = [tool for tool in tools if tool.name == item.mcp_tool_name]
        if item.disposition == "available":
            assert item.contract_version, f"Missing contract: {item.operation_id}"
            assert item.disposition_reason is None, (
                f"Available reason: {item.operation_id}"
            )
            assert len(matching) == 1, f"Expected registered tool: {item.operation_id}"
        else:
            assert item.contract_version is None, (
                f"Nonavailable tool has contract version: {item.operation_id}"
            )
            assert (
                isinstance(item.disposition_reason, str)
                and item.disposition_reason.strip()
            ), f"Missing disposition reason: {item.operation_id}"
            assert not matching, f"Nonavailable tool registered: {item.operation_id}"

    inventory_names = {item.mcp_tool_name for item in records}
    unexpected = sorted(
        tool.name
        for tool in tools
        if tool.name.startswith("specify_event_")
        and tool.name not in inventory_names
    )
    assert not unexpected, f"Uninventoried event tools: {unexpected}"


def test_event_inventory_matches_actual_cli_and_server(tmp_path):
    server = create_server(launch_directory=tmp_path)
    tools = asyncio.run(server.list_tools())

    _assert_inventory(_mcp.EVENT_TOOLS, _event_cli_paths(), tools)


def test_event_inventory_records_are_immutable():
    with pytest.raises(FrozenInstanceError):
        _mcp.EVENT_TOOLS[0].disposition = "available"


def test_event_check_and_run_capabilities_and_dispositions():
    by_id = {item.operation_id: item for item in _mcp.EVENT_TOOLS}
    assert set(by_id) == {"event.check", "event.run"}

    check = by_id["event.check"]
    assert check.cli_path == "specify event check"
    assert check.mcp_tool_name == "specify_event_check"
    assert check.disposition == "unavailable"
    assert check.contract_version is None
    assert check.disposition_reason and "event.check" in check.disposition_reason
    assert check.capabilities == frozenset({"local-read", "execution"})
    assert check.network_access == "none"

    run = by_id["event.run"]
    assert run.cli_path == "specify event run"
    assert run.mcp_tool_name == "specify_event_run"
    assert run.disposition == "unavailable"
    assert run.contract_version is None
    assert run.disposition_reason and "event.run" in run.disposition_reason
    assert run.capabilities == frozenset({"local-read", "project-write", "execution"})
    assert run.network_access == "optional"


def test_new_event_cli_leaf_requires_inventory_disposition(monkeypatch):
    monkeypatch.setattr(
        event_app, "registered_commands", list(event_app.registered_commands)
    )

    @event_app.command("inventory-probe")
    def probe():
        raise AssertionError("CLI traversal must not execute handlers")

    paths = _event_cli_paths()
    assert "specify event inventory-probe" in paths
    with pytest.raises(AssertionError, match="Missing CLI paths"):
        _assert_inventory(_mcp.EVENT_TOOLS, paths, [])


def test_missing_or_stale_or_unexplained_event_inventory_is_rejected():
    with pytest.raises(AssertionError, match="Missing CLI paths"):
        _assert_inventory(_mcp.EVENT_TOOLS[1:], _event_cli_paths(), [])

    stale = replace(
        _mcp.EVENT_TOOLS[0],
        operation_id="event.removed",
        cli_path="specify event removed",
        mcp_tool_name="specify_event_removed",
    )
    with pytest.raises(AssertionError, match="Stale CLI paths"):
        _assert_inventory((*_mcp.EVENT_TOOLS, stale), _event_cli_paths(), [])

    no_reason = replace(_mcp.EVENT_TOOLS[0], disposition_reason="")
    with pytest.raises(AssertionError, match="Missing disposition reason"):
        _assert_inventory([no_reason], [no_reason.cli_path], [])
