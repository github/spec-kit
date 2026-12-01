"""Strict JSON loading helpers for workflow code.

Centralizes ``json.loads`` / ``json.load`` error normalization so callers
relying on ``ValueError`` (for example step failure handling and
``continue_on_error``) do not crash on ``RecursionError`` from deeply nested
documents or accept Python's non-JSON numeric constants (``NaN``, ``Infinity``,
``-Infinity``).
"""

from __future__ import annotations

import json
from typing import Any, NoReturn


def safe_json_loads(
    text: str,
    *,
    strict_constants: bool = True,
    context: str | None = None,
) -> Any:
    """Parse JSON *text*, normalizing ``RecursionError`` to ``ValueError``.

    When *strict_constants* is ``True`` (the default), non-JSON numeric
    constants (``NaN``, ``Infinity``, ``-Infinity``) are rejected as
    ``ValueError``. Optional *context* prefixes every raised ``ValueError``
    (e.g. ``"from_json"`` → ``"from_json: invalid JSON: ..."``).
    """
    prefix = f"{context}: " if context else ""
    kwargs: dict[str, Any] = {}
    if strict_constants:
        def _reject(value: str) -> NoReturn:
            raise ValueError(f"{prefix}invalid JSON constant: {value}")

        kwargs["parse_constant"] = _reject
    try:
        return json.loads(text, **kwargs)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{prefix}invalid JSON: {exc}") from exc
    except RecursionError:
        raise ValueError(f"{prefix}invalid JSON: nested too deeply") from None
