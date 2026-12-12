"""Validation for values passed through a process environment."""

import os
from typing import Any


def environment_value_error(label: str, value: Any) -> str | None:
    """Return an error without including the value itself."""
    if not isinstance(value, str):
        return f"{label} must be a string, got {type(value).__name__}."
    if "\x00" in value:
        return f"{label} must not contain NUL characters."
    if os.name == "posix":
        try:
            os.fsencode(value)
        except UnicodeEncodeError:
            return f"{label} cannot be encoded for the process environment."
    return None
