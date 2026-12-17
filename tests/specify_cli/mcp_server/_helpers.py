"""Shared helpers for MCP tool contract tests."""

from __future__ import annotations

from typing import Any

from specify_cli.mcp_server.server import TOOL_ERROR_SCHEMA


def result_output_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return the success branch of a published tool outputSchema."""
    assert "anyOf" in schema, "outputSchema lacks the error-envelope branch"
    assert schema["anyOf"][1] == TOOL_ERROR_SCHEMA
    result = dict(schema["anyOf"][0])
    if "$defs" in schema:
        result["$defs"] = schema["$defs"]
    return result
