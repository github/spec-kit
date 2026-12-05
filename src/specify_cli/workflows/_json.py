"""Strict JSON text loading for workflow expressions.

Normalize excessive nesting to ``ValueError`` and reject Python's non-JSON
numeric constants (``NaN``, ``Infinity``, ``-Infinity``).
"""

from __future__ import annotations

import json
from typing import Any, NoReturn


def safe_json_loads(
    text: str,
    *,
    context: str | None = None,
) -> Any:
    """Parse JSON *text*, normalizing ``RecursionError`` to ``ValueError``.

    Non-JSON numeric constants (``NaN``, ``Infinity``, ``-Infinity``) are
    rejected as ``ValueError``. Optional *context* prefixes every raised
    ``ValueError`` (e.g. ``"from_json"`` → ``"from_json: invalid JSON: ..."``).
    """
    prefix = f"{context}: " if context else ""

    def _reject(value: str) -> NoReturn:
        raise ValueError(f"{prefix}invalid JSON constant: {value}")

    try:
        return json.loads(text, parse_constant=_reject)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{prefix}invalid JSON: {exc}") from exc
    except RecursionError:
        raise ValueError(f"{prefix}invalid JSON: nested too deeply") from None
