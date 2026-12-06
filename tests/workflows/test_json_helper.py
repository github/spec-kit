"""Tests for strict workflow JSON loading helpers."""

from __future__ import annotations

import pytest

from specify_cli.workflows._json import safe_json_loads


def test_safe_json_loads_parses_valid_json():
    assert safe_json_loads('{"a": [1, true, null, "x"]}') == {
        "a": [1, True, None, "x"]
    }


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_safe_json_loads_rejects_non_json_constants_by_default(constant):
    with pytest.raises(ValueError, match=f"invalid JSON constant: {constant}"):
        safe_json_loads(constant)


def test_safe_json_loads_prefixes_errors_with_context():
    with pytest.raises(ValueError, match="^from_json: invalid JSON:"):
        safe_json_loads("{bad", context="from_json")
    with pytest.raises(ValueError, match="^from_json: invalid JSON constant: NaN$"):
        safe_json_loads("NaN", context="from_json")


def test_safe_json_loads_normalizes_recursion_error_to_value_error(monkeypatch):
    def raise_recursion(*args, **kwargs):
        raise RecursionError("stack depth")

    monkeypatch.setattr("specify_cli.workflows._json.json.loads", raise_recursion)
    with pytest.raises(ValueError, match="^from_json: invalid JSON: nested too deeply$"):
        safe_json_loads("[[[]]]", context="from_json")
