"""Direct calls: ``name(value, args)`` is ``value | name(args)``."""

from __future__ import annotations

import pytest

from specify_cli.workflows.base import StepContext
from specify_cli.workflows.expressions import (
    _collect_leaves,
    _evaluator_rejects,
    _has_incomplete_operand,
    _unresolvable_term,
    evaluate_condition,
    evaluate_expression,
    format_condition_remediation,
    register_custom_filter,
)

pytestmark = pytest.mark.usefixtures("reset_custom_functions")

CTX = StepContext(
    inputs={
        "name": "  Ada ",
        "text": "my spec",
        "tags": "a,b",
        "items": [1, 2],
        "rows": [{"id": 1}, {"id": 2}],
        "blank": "",
        "payload": '{"n": 1}',
    }
)


def error(expression):
    with pytest.raises(ValueError) as caught:
        evaluate_expression("{{ " + expression + " }}", CTX)
    return str(caught.value)


@pytest.mark.parametrize(
    ("call", "pipe"),
    [
        ("upper(inputs.text)", "inputs.text | upper"),
        ("lower('ABC')", "'ABC' | lower"),
        ("length(inputs.items)", "inputs.items | length"),
        ("length([1, 2, 3])", "[1, 2, 3] | length"),
        ("contains(inputs.text, 'spec')", "inputs.text | contains('spec')"),
        ("split(inputs.tags, ',')", "inputs.tags | split(',')"),
        ("map(inputs.rows, 'id')", "inputs.rows | map('id')"),
        ("join(inputs.items, '-')", "inputs.items | join('-')"),
        ("default(inputs.blank)", "inputs.blank | default"),
        ("default(inputs.missing, 'x')", "inputs.missing | default('x')"),
        ("from_json(inputs.payload)", "inputs.payload | from_json"),
        ("to_json(inputs.rows)", "inputs.rows | to_json"),
        ("length(split(inputs.tags, ','))", "inputs.tags | split(',') | length"),
        ("upper(inputs.blank | default('x'))", "inputs.blank | default('x') | upper"),
        ("split(inputs.tags, ',') | length", "inputs.tags | split(',') | length"),
        ("inputs.blank | default(upper('x'))", "inputs.blank | default('X')"),
        ("upper (inputs.text)", "inputs.text | upper"),
    ],
)
def test_call_equals_pipe(call, pipe):
    assert evaluate_expression("{{ " + call + " }}", CTX) == evaluate_expression(
        "{{ " + pipe + " }}", CTX
    )


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("length(inputs.items) > 0", True),
        ("0 < length(inputs.items) <= 1", False),
        ("not contains(inputs.text, 'spec')", False),
        ("contains(inputs.text, 'spec') and length(inputs.items) == 2", True),
        ("inputs.blank != '' and from_json(inputs.blank)", False),
        ("not(inputs.blank)", True),
    ],
)
def test_call_is_an_operand(condition, expected):
    assert evaluate_condition("{{ " + condition + " }}", CTX) is expected


def test_custom_functions():
    register_custom_filter("trim", lambda value: value.strip())
    register_custom_filter("pad_to", lambda value, width: value.ljust(width, "."), 1, 1)
    assert evaluate_expression("{{ trim(inputs.name) }}", CTX) == "Ada"
    assert evaluate_expression("{{ pad_to(trim(inputs.name), 5) }}", CTX) == "Ada.."
    assert evaluate_expression("Hi {{ trim(inputs.name) }}!", CTX) == "Hi Ada!"


@pytest.mark.parametrize(
    ("call", "pipe"),
    [
        ("nope(inputs.text)", "inputs.text | nope"),
        ("nope(inputs.text, 1)", "inputs.text | nope(1)"),
        ("contains(inputs.text)", "inputs.text | contains"),
        ("split(inputs.tags, ',', 1)", "inputs.tags | split(',', 1)"),
        ("upper(inputs.text, 'x')", "inputs.text | upper('x')"),
        ("upper(inputs.items)", "inputs.items | upper"),
    ],
)
def test_call_errors_equal_pipe_errors(call, pipe):
    assert error(call) == error(pipe)
    assert _evaluator_rejects(call) == _evaluator_rejects(pipe)


@pytest.mark.parametrize("expression", ["now()", "length(now()) > 0", "upper(inputs.text) == now()"])
def test_empty_call_names_the_function(expression):
    message = "'now()' needs at least one argument"
    assert message in error(expression)
    assert message in _unresolvable_term(expression)
    assert not _has_incomplete_operand(expression)


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("inputs.text(1)", "unexpected '(' at column 12"),
        ("inputs.items[0](1)", "unexpected '(' at column 16"),
        ("'upper'(inputs.text)", "unexpected '(' at column 8"),
        ("upper(inputs.text", "unexpected end of text"),
        ("upper(inputs.text,)", "unexpected ')' at column 19"),
        ("inputs.items | length > 0", "ambiguous filter precedence"),
        ("inputs.text | upper()", "expected '| upper' with no arguments"),
    ],
)
def test_still_rejected(expression, message):
    assert message in error(expression)


def test_name_without_parentheses_is_still_a_path():
    assert evaluate_expression("{{ length }}", CTX) is None
    assert _collect_leaves("length") == ["length"]


@pytest.mark.parametrize("name", ["and", "or", "not", "in"])
def test_operator_words_are_never_direct_calls(name):
    register_custom_filter(name, lambda value: "called")
    assert evaluate_expression("{{ inputs.text | " + name + " }}", CTX) == "called"
    if name == "not":
        assert evaluate_expression("{{ not(inputs.text) }}", CTX) is False
    else:
        assert "invalid expression" in error(f"{name}(inputs.text)")


def test_deeply_nested_calls():
    expression = "upper(" * 1000 + "inputs.text" + ")" * 1000
    assert evaluate_expression("{{ " + expression + " }}", CTX) == "MY SPEC"
    assert _collect_leaves(expression) == ["inputs.text"]
    assert _evaluator_rejects(expression) is None


def test_static_checks_see_every_argument():
    assert _collect_leaves("contains(inputs.a, upper(inputs.b))") == ["inputs.a", "inputs.b"]
    assert "bogus" in _unresolvable_term("length(bogus) > 0")
    assert format_condition_remediation("length(inputs.items) > 0") == (
        'Wrap the expression: "{{ length(inputs.items) > 0 }}".'
    )
