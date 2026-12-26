"""Comparison and coercion semantics for workflow expression operators."""

from __future__ import annotations

import pytest

from specify_cli.workflows.base import StepContext
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
from specify_cli.workflows.expressions import evaluate_condition, evaluate_expression


class TestBooleanNumericStringComparisons:
    """Booleans must not trigger numeric-string coercion in comparisons.

    Because ``bool`` subclasses ``int`` in Python, treating ``bool`` as a
    number in ``_coerce_numeric_pair`` silently coerced strings such as
    ``"0"`` and ``"1"`` into integers when paired with ``false`` / ``true``.
    """

    @pytest.mark.parametrize(
        ("expr", "value"),
        [
            ("{{ inputs.v == true }}", "1"),
            ("{{ inputs.v == true }}", "1.0"),
            ("{{ true == inputs.v }}", "1"),
            ("{{ inputs.v == false }}", "0"),
            ("{{ inputs.v == false }}", "0.0"),
            ("{{ false == inputs.v }}", "0"),
        ],
    )
    def test_numeric_strings_do_not_equal_booleans(self, expr: str, value: str):
        ctx = StepContext(inputs={"v": value})
        assert evaluate_expression(expr, ctx) is False

    @pytest.mark.parametrize(
        ("expr", "value"),
        [
            ("{{ inputs.v != true }}", "1"),
            ("{{ inputs.v != true }}", "1.0"),
            ("{{ true != inputs.v }}", "1"),
            ("{{ inputs.v != false }}", "0"),
            ("{{ inputs.v != false }}", "0.0"),
            ("{{ false != inputs.v }}", "0"),
        ],
    )
    def test_numeric_strings_are_not_equal_to_booleans(self, expr: str, value: str):
        ctx = StepContext(inputs={"v": value})
        assert evaluate_expression(expr, ctx) is True

    @pytest.mark.parametrize(
        ("expr", "value"),
        [
            ("{{ inputs.v > true }}", "2"),
            ("{{ inputs.v < true }}", "0"),
            ("{{ inputs.v >= true }}", "1"),
            ("{{ inputs.v <= true }}", "1"),
            ("{{ inputs.v >= false }}", "0"),
            ("{{ inputs.v <= false }}", "0"),
            ("{{ inputs.v < false }}", "-1"),
            ("{{ true < inputs.v }}", "2"),
            ("{{ false >= inputs.v }}", "0"),
        ],
    )
    def test_numeric_strings_do_not_order_against_booleans(self, expr: str, value: str):
        ctx = StepContext(inputs={"v": value})
        assert evaluate_expression(expr, ctx) is False

    def test_if_step_does_not_match_zero_stdout_as_false(self, tmp_path):
        """A captured numeric stdout string must not take a ``== false`` branch."""
        (tmp_path / ".specify").mkdir()
        wf = WorkflowDefinition.from_string(
            """
schema_version: "1.0"
workflow:
  id: bool-vs-str
  name: Bool vs Str
  version: "1.0.0"
inputs:
  raw:
    type: string
steps:
  - id: branch
    type: if
    condition: "{{ inputs.raw == false }}"
    then:
      - id: matched-false
        type: shell
        run: "echo wrong"
    else:
      - id: not-false
        type: shell
        run: "echo right"
"""
        )
        state = WorkflowEngine(tmp_path).execute(wf, {"raw": "0"})
        assert state.status.value == "completed"
        assert "not-false" in state.step_results
        assert "matched-false" not in state.step_results

    def test_numeric_string_and_bool_int_controls_unchanged(self):
        """Real numeric comparisons and non-string bool/int semantics stay intact."""
        ctx = StepContext(inputs={"s0": "0", "s1": "1", "s10": "10", "s9": "9", "n": 1})
        # Numeric strings still compare as numbers against ints and other numeric strings.
        assert evaluate_condition("{{ inputs.s0 == 0 }}", ctx) is True
        assert evaluate_condition("{{ inputs.s1 == 1 }}", ctx) is True
        assert evaluate_condition("{{ inputs.s10 > inputs.s9 }}", ctx) is True
        # Plain boolean equality is unchanged.
        assert evaluate_condition("{{ true == true }}", ctx) is True
        assert evaluate_condition("{{ false == false }}", ctx) is True
        assert evaluate_condition("{{ true != false }}", ctx) is True
        # Non-string bool vs int preserves documented `(a == b) > 0` behavior.
        assert evaluate_condition("{{ (inputs.n == 1) > 0 }}", ctx) is True
        assert evaluate_condition("{{ (inputs.n == 2) > 0 }}", ctx) is False


class TestNumericStringCoercion:
    """Reject underscore string IDs and support decimal-less scientific notation."""

    def test_underscore_separated_strings_are_not_coerced_to_numbers(self):
        ctx = StepContext(inputs={"a": "1_0", "b": "10", "tag": "2026_01", "num": "202601"})
        assert evaluate_expression("{{ inputs.a == inputs.b }}", ctx) is False
        assert evaluate_expression("{{ inputs.tag == inputs.num }}", ctx) is False
        assert evaluate_expression("{{ inputs.a == 10 }}", ctx) is False
        # Lexicographic string comparison: "1_0" < "2" (not numeric 10 > 2).
        assert evaluate_expression("{{ inputs.a > '2' }}", ctx) is False

    def test_scientific_notation_strings_without_decimal_point_coerce(self):
        ctx = StepContext(inputs={"sci": "1e5", "neg": "1E-2"})
        assert evaluate_expression("{{ inputs.sci == 1e5 }}", ctx) is True
        assert evaluate_expression("{{ inputs.sci == 100000 }}", ctx) is True
        assert evaluate_expression("{{ inputs.sci > 10 }}", ctx) is True
        assert evaluate_expression("{{ inputs.neg == 0.01 }}", ctx) is True

