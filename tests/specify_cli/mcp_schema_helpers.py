"""Compare published MCP tool schemas across the supported MCP SDK range."""

from __future__ import annotations

from typing import Any


def _generated_title(name: str) -> str:
    """Return the title pydantic derives from a property name."""
    return name.title().replace("_", " ").strip()


def _without_generated_title(name: str, schema: Any) -> Any:
    if isinstance(schema, dict) and schema.get("title") == _generated_title(name):
        return {key: value for key, value in schema.items() if key != "title"}
    return schema


def without_generated_titles(schema: Any) -> Any:
    """Drop property titles that pydantic derives from the property name.

    MCP SDK 2.4 omits these generated titles from published tool schemas,
    while 2.2 and 2.3 still include them. Model titles, explicit
    ``Field(title=...)`` values, and every other keyword are kept, so the
    comparison stays exact apart from that SDK difference.
    """
    if isinstance(schema, list):
        return [without_generated_titles(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "properties" and isinstance(value, dict):
            result[key] = {
                name: _without_generated_title(name, without_generated_titles(sub))
                for name, sub in value.items()
            }
        else:
            result[key] = without_generated_titles(value)
    return result
