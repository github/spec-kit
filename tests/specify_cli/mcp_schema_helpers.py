"""Helpers for asserting MCP JSON Schema contracts across SDK versions."""

from typing import Any

_SCHEMA_MAP_KEYS = {
    "$defs",
    "allOf",
    "anyOf",
    "definitions",
    "oneOf",
    "patternProperties",
    "prefixItems",
    "properties",
    "dependentSchemas",
}
_SCHEMA_SINGLE_KEYS = {
    "additionalItems",
    "additionalProperties",
    "contentSchema",
    "contains",
    "else",
    "if",
    "items",
    "not",
    "propertyNames",
    "then",
    "unevaluatedItems",
    "unevaluatedProperties",
}


def without_titles(schema: Any) -> Any:
    """Drop schema metadata titles without changing data named ``title``."""
    if not isinstance(schema, dict):
        return schema

    normalized = dict(schema)
    normalized.pop("title", None)
    for key in _SCHEMA_MAP_KEYS & normalized.keys():
        value = normalized[key]
        if isinstance(value, dict):
            normalized[key] = {
                name: without_titles(child) for name, child in value.items()
            }
        elif isinstance(value, list):
            normalized[key] = [without_titles(child) for child in value]
    for key in _SCHEMA_SINGLE_KEYS & normalized.keys():
        value = normalized[key]
        if isinstance(value, dict):
            normalized[key] = without_titles(value)
        elif isinstance(value, list):
            normalized[key] = [without_titles(child) for child in value]
    return normalized
