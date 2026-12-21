"""Helpers for asserting MCP JSON Schema contracts across SDK versions."""

from typing import Any


def without_titles(value: Any) -> Any:
    """Drop optional JSON Schema titles while preserving all contract keywords."""
    if isinstance(value, dict):
        return {
            key: without_titles(item)
            for key, item in value.items()
            if key != "title"
        }
    if isinstance(value, list):
        return [without_titles(item) for item in value]
    return value
