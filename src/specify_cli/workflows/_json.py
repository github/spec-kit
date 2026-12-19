"""Strict, recursion-safe JSON decoding helpers for workflow modules."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, NoReturn


def _reject_json_constant(value: str) -> NoReturn:
    """Reject non-standard JSON constants accepted by Python's decoder."""
    raise ValueError(f"Invalid JSON constant: {value}")


def _nested_too_deep_error(label: str | None) -> ValueError:
    msg = (
        f"Invalid {label}: nested too deeply"
        if label
        else "Invalid JSON: nested too deeply"
    )
    return ValueError(msg)


def safe_json_loads(
    raw: str,
    *,
    label: str | None = None,
    strict_constants: bool = True,
    object_pairs_hook: Callable[[list[tuple[str, Any]]], Any] | None = None,
) -> Any:
    """Decode a JSON string, normalizing ``RecursionError`` to ``ValueError``.

    When *strict_constants* is True (default), non-JSON numeric constants
    (``NaN``, ``Infinity``, ``-Infinity``) are rejected with ``ValueError``.
    """
    parse_constant = _reject_json_constant if strict_constants else None
    try:
        return json.loads(
            raw,
            parse_constant=parse_constant,
            object_pairs_hook=object_pairs_hook,
        )
    except RecursionError:
        raise _nested_too_deep_error(label) from None


def safe_json_load(
    stream: Any,
    *,
    label: str | None = None,
    strict_constants: bool = True,
    object_pairs_hook: Callable[[list[tuple[str, Any]]], Any] | None = None,
) -> Any:
    """Decode a JSON stream, normalizing ``RecursionError`` to ``ValueError``."""
    parse_constant = _reject_json_constant if strict_constants else None
    try:
        return json.load(
            stream,
            parse_constant=parse_constant,
            object_pairs_hook=object_pairs_hook,
        )
    except RecursionError:
        raise _nested_too_deep_error(label) from None
