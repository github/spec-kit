"""Compare published MCP tool schemas across the supported MCP SDK range."""

from __future__ import annotations

from importlib.metadata import version
from typing import Any

from pydantic.json_schema import GenerateJsonSchema


class UntitledFieldsJsonSchema(GenerateJsonSchema):
    """Render a model schema the way MCP SDK 2.4 publishes it.

    MCP SDK 2.4 leaves out the field titles pydantic derives from field
    names. Model titles and explicit ``Field(title=...)`` values are kept.
    """

    def field_title_should_be_set(self, schema: Any) -> bool:
        return False


def _sdk_adds_generated_titles() -> bool:
    major, minor = (int(part) for part in version("mcp").split(".")[:2])
    return (major, minor) < (2, 4)


MCP_SDK_ADDS_GENERATED_TITLES = _sdk_adds_generated_titles()


# Keywords whose values are literal data, not subschemas, so their titles are kept.
_LITERAL_KEYWORDS = frozenset({"const", "default", "enum", "examples"})


def _generated_title(name: str) -> str:
    """Return the title pydantic derives from a property name."""
    return name.title().replace("_", " ").strip()


def _without_generated_title(name: str, schema: Any) -> Any:
    if isinstance(schema, dict) and schema.get("title") == _generated_title(name):
        return {key: value for key, value in schema.items() if key != "title"}
    return schema


def without_generated_titles(schema: Any) -> Any:
    """Drop property titles that equal the title pydantic derives from the name."""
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
        elif key in _LITERAL_KEYWORDS:
            result[key] = value
        else:
            result[key] = without_generated_titles(value)
    return result


def as_published_by_current_sdk(
    schema: Any, *, sdk_adds_generated_titles: bool = MCP_SDK_ADDS_GENERATED_TITLES
) -> Any:
    """Return a published tool schema in the form MCP SDK 2.4 publishes it.

    Expected schemas are written in the 2.4 form, and on MCP SDK 2.4 or later
    the published schema is returned unchanged, so the comparison is exact.
    MCP SDK 2.2 and 2.3 also publish generated field titles; only then are
    those removed from the published schema. That can only turn an explicit
    title equal to the generated one into a false failure, never a false pass.
    """
    if sdk_adds_generated_titles:
        return without_generated_titles(schema)
    return schema
