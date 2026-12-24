"""Lark (LALR) engine for workflow expressions.

The grammar replaces the former hand-written parser. Only the block body is
parsed here. The language is the same with these deliberate differences, all
documented in https://github.github.io/spec-kit/workflows/expressions.html:

* All comparison operators share one precedence level and chain like Python
  and Jinja2 (``0 <= n <= 10`` is ``0 <= n and n <= 10``, with ``n`` evaluated
  once and evaluation stopping at the first false pair). The former engine's
  operator scan order gave them accidental priorities and compared a boolean
  to the next operand; explicit parentheses still end a chain, so
  ``(0 <= n) <= 10`` compares the grouped result, exactly as in Python.
* Text that is not an expression -- prose inside ``{{ }}``, path keys with
  characters outside ``[\\w-]`` -- is a syntax error instead of a path lookup,
  which could resolve an existing key.

The rest of this docstring describes how the engine is built:

* **The grammar models filter chains everywhere; ``_parse`` rejects the
  misplaced ones.** ``|`` is a postfix operator that binds tighter than any
  other, so ``count > limit | default(5)``, ``not x | default(1)`` and
  ``x | default(0) > 5`` all parse, and the tree shows exactly which operator
  has a filter chain as its operand. ``_parse`` refuses such a tree before
  anyone sees it, naming the operator, so the message comes from the tree's
  structure and not from guessing at the parser's failure state. A chain is
  valid as a whole expression, in parentheses, as a list element or as a
  filter argument.
* **A direct call is a pipe.** ``name(value, args)`` builds the same node as
  ``value | name(args)``, so ``FILTER_TABLE`` lookup, argument bounds and
  static checks are shared. A call has its own parentheses, so it can be the
  operand of an operator (``length(items) > 0``) where a chain cannot.
* **The path terminal is derived from ``namespace``.** ``_PLAIN_SEGMENT`` and
  ``_INDEXED_SEGMENT`` are the one definition of a path segment; widening
  either rebuilds the parser (the cache is keyed on the patterns) and reaches
  evaluation and validation together. No second copy to drift.
* **The contract primitives are static.** ``_collect_leaves`` walks the parse
  tree for ``path`` nodes -- there is no probe run, no context variable, no
  placeholder namespace. ``_evaluator_rejects`` checks filter nodes against
  ``FILTER_TABLE``. ``_has_incomplete_operand`` classifies the parse failure:
  end of text or an operator token means a missing operand, anything else is a
  syntax error and reported with its position through ``_syntax_error``.
* **Template level unchanged.** The shared quote-aware scanner still decides
  what is one block and what is text; only the block body is parsed here.

Everything else -- namespace, filters, comparison semantics, diagnostics --
is the shared package, unchanged.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from lark import Lark, Token, Transformer_NonRecursive, Tree, v_args
from lark.exceptions import UnexpectedCharacters, UnexpectedInput, UnexpectedToken, VisitError

from . import namespace
from .filters import FILTER_TABLE, _expected_filters, call_form_ok
from .namespace import _resolve_dot_path
from .operators import _safe_compare, _safe_equals, _safe_membership
from .template import (
    _collapse_whitespace,
    _find_block_close,
    _first_unclosable_block,
    _is_single_expression,
)


__all__ = [
    "_COMPARISON_OPERATORS",
    "_WORD_OPERATORS",
    "_collect_leaves",
    "_evaluate_template",
    "_evaluator_rejects",
    "_first_unclosable_block",
    "_has_incomplete_operand",
    "_is_single_expression",
    "_syntax_error",
]


# Order matters -- multi-char operators first. The contract constant the
# diagnostics and the tests read; the grammar below implements the same set
# (``CMP_OP`` and the word terminals), so a new operator needs both lines.
_COMPARISON_OPERATORS = ("!=", "==", ">=", "<=", ">", "<", " not in ", " in ")

_WORD_OPERATORS = tuple(
    op for op in (" or ", " and ") + _COMPARISON_OPERATORS if op.startswith(" ")
)


def _path_terminal_pattern(plain_pattern: str, indexed_pattern: str) -> str:
    """The ``PATH`` regex, built from the namespace's own segment definitions.

    ``_PLAIN_SEGMENT`` (``^[\\w-]+$``) and ``_INDEXED_SEGMENT``
    (``^([\\w-]+)\\[(-?\\d+)\\]$``) are stripped of their anchors and combined:
    every segment is a plain or an indexed one. The *first* segment excludes a
    leading digit (so ``123`` keeps lexing as a number) and the reserved word
    operators (``and``, ``or``, ``not``, ``in``, so they never lex as a path
    where an operand is expected); that is the only difference from the
    namespace pattern, and it is why this derivation reads the pattern instead
    of re-describing the shape.

    ``_INDEXED_SEGMENT`` is read through ``namespace`` at call time, so the
    parser cache below rebuilds when it is widened -- the drift guard
    ``test_gate_reads_the_shared_indexed_segment_definition`` rests on that.
    """
    plain = plain_pattern.strip("^$")
    indexed = indexed_pattern.strip("^$")
    later = f"(?:{indexed}|{plain})"
    first = f"(?:{indexed}|(?!(?:and|or|not|in)(?![\\w-]))[^\\W\\d]{plain[:-1]}*)"
    return f"{first}(?:\\.{later})*"


def _grammar(path_pattern: str) -> str:
    return r"""
?start: expr

?expr: or_expr

?or_expr: and_expr
        | or_expr OR and_expr      -> or_op

?and_expr: not_expr
         | and_expr AND not_expr   -> and_op

?not_expr: NOT not_expr            -> not_op
         | comparison

?comparison: postfix
           | comparison CMP_OP cmp_rhs  -> cmp

?cmp_rhs: postfix
        | NOT cmp_rhs              -> not_op

?postfix: operand
        | postfix "|" filter       -> filtered

?operand: string
        | number
        | list_lit
        | path
        | group
        | call

group: "(" start ")"

call: CALL_NAME "(" [start ("," start)*] ")"

string: STRING
number: NUMBER
path: PATH

list_lit: "[" list_body? "]"
list_body: [start] ("," [start])*

?filter: filter_bare
       | filter_call

filter_bare: FILTER_NAME
filter_call: FILTER_NAME "(" [start ("," start)*] ")"

CMP_OP.2: "!=" | "==" | ">=" | "<=" | ">" | "<" | /(?<![\w-])not\s+in(?![\w-])/ | /(?<![\w-])in(?![\w-])/
NOT.2: /(?<![\w-])not(?![\w-])/
AND.2: /(?<![\w-])and(?![\w-])/
OR.2: /(?<![\w-])or(?![\w-])/
FILTER_NAME: /[A-Za-z_][\w-]*/
CALL_NAME.1: /(?!(?:and|or|not|in)(?![\w-]))[A-Za-z_][\w-]*(?=\s*\()/
PATH: /""" + path_pattern + r"""/
STRING: /'[^']*'/ | /"[^"]*"/
NUMBER: /[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?/
%import common.WS
%ignore WS
"""


@lru_cache(maxsize=None)
def _parser_for(plain_pattern: str, indexed_pattern: str) -> Lark:
    """Build the parser for one pair of namespace patterns, once.

    Keyed on the patterns (not a single cached instance) so widening
    ``namespace._INDEXED_SEGMENT`` builds a parser that accepts the wider form
    instead of serving a stale one.
    """
    return Lark(
        _grammar(_path_terminal_pattern(plain_pattern, indexed_pattern)),
        parser="lalr",
        maybe_placeholders=False,
    )


def _parser() -> Lark:
    return _parser_for(
        namespace._PLAIN_SEGMENT.pattern, namespace._INDEXED_SEGMENT.pattern
    )


@v_args(inline=True)
class _BuildAst(Transformer_NonRecursive):
    """Turn the parse tree into the tuple AST that ``_eval`` and ``_visit`` walk.

    Non-recursive, and each ``and``/``or`` chain becomes one node, so a long
    chain or deep parentheses do not exhaust Python's call stack while the tree
    is built, evaluated or validated. One small method per grammar rule;
    aliases (``-> cmp``, ``-> filter_call``) name the shape, and anonymous
    terminals (``"|"``, ``"("``, ``","``) are filtered out by Lark, so the
    children are exactly the operands.
    """

    def string(self, token: Token) -> tuple[str, str]:
        return ("lit", str(token)[1:-1])

    def number(self, token: Token) -> tuple[str, Any]:
        text = str(token)
        return ("lit", float(text) if "." in text or "e" in text.lower() else int(text))

    def path(self, token: Token) -> tuple[str, str]:
        return ("path", str(token))

    def group(self, inner: Any) -> Any:
        # Parentheses end a comparison chain: ``(0 <= n) <= 10`` compares the
        # grouped result instead of extending the chain, as in Python. The
        # marker is unwrapped by ``_eval`` and ``_visit``; every other node is
        # safe to splice in directly (re-grouping ``and``/``or`` operands does
        # not change their result).
        if inner[0] == "chain":
            return ("group", inner)
        return inner

    def call(self, name: Token, value: Any, *args: Any) -> tuple[str, Any, tuple[Any, ...]]:
        # ``upper(x)`` is ``x | upper``, not ``x | upper()``, which is invalid.
        # ``filtered`` flattens nested calls into one pipe, like a filter chain.
        return self.filtered(value, ("filter", str(name), args, bool(args)))

    def list_body(self, *items: Any) -> tuple[Any, ...]:
        return items

    def list_lit(self, body: tuple[Any, ...] | None = None) -> tuple[str, tuple[Any, ...]]:
        return ("list", body or ())

    def filter_bare(self, name: Token) -> tuple[str, str, tuple[Any, ...], bool]:
        return ("filter", str(name), (), False)

    def filter_call(self, name: Token, *args: Any) -> tuple[str, str, tuple[Any, ...], bool]:
        return ("filter", str(name), args, True)

    def filtered(self, head: Any, filt: Any) -> tuple[str, Any, tuple[Any, ...]]:
        # The grammar nests a chain to the left; flatten it into one pipe.
        if head[0] == "pipe":
            return ("pipe", head[1], head[2] + (filt,))
        return ("pipe", head, (filt,))

    def cmp(self, left: Any, op: Token, right: Any) -> tuple[str, ...]:
        # As for ``filtered`` and ``and_op``/``or_op``: the grammar nests a
        # chain to the left; flatten it into one node so ``a < b < c`` keeps
        # all its operands and operators side by side. ``("group", chain)``
        # does not flatten, so a parenthesized comparison is one operand.
        op_text = " ".join(str(op).split())
        if left[0] == "chain":
            return ("chain", left[1] + (right,), left[2] + (op_text,))
        return ("chain", (left, right), (op_text,))

    def or_op(self, left: Any, _op: Token, right: Any) -> tuple[str, tuple[Any, ...]]:
        # As for ``filtered``: the grammar nests a chain to the left; flatten it
        # so ``_eval`` loops over the operands instead of recursing per operator.
        operands = left[1] if left[0] == "or" else (left,)
        return ("or", operands + (right,))

    def and_op(self, left: Any, _op: Token, right: Any) -> tuple[str, tuple[Any, ...]]:
        operands = left[1] if left[0] == "and" else (left,)
        return ("and", operands + (right,))

    def not_op(self, _op: Token, inner: Any) -> tuple[str, Any]:
        return ("not", inner)


class _FilterPrecedenceError(Exception):
    """A filter chain is the operand of an operator.

    ``operator`` is the operator token. ``chain_first`` is true when the chain
    comes before the operator (``items | length > 0``) and false when the
    operator comes first (``count > limit | default(5)``, ``not x | f``).
    """

    def __init__(self, operator: Token, chain_first: bool) -> None:
        super().__init__(str(operator))
        self.operator = operator
        self.chain_first = chain_first


class _EmptyCallError(Exception):
    """A direct call without arguments, so without the value to pass on."""

    def __init__(self, name: Token) -> None:
        super().__init__(str(name))
        self.name = name


_OPERATOR_NODES = frozenset({"cmp", "and_op", "or_op", "not_op"})


def _misplaced_filter_chains(tree: Tree) -> list[_FilterPrecedenceError]:
    """Every operator in *tree* that has a filter chain as a direct operand.

    Parentheses keep their ``group`` node, so ``(items | length) > 0`` has a
    group operand, not a chain.
    """
    found: list[_FilterPrecedenceError] = []
    for node in tree.iter_subtrees():
        if node.data not in _OPERATOR_NODES:
            continue
        operator = node.children[0] if node.data == "not_op" else node.children[1]
        for index, child in enumerate(node.children):
            if isinstance(child, Tree) and child.data == "filtered":
                chain_first = node.data != "not_op" and index == 0
                found.append(_FilterPrecedenceError(operator, chain_first))
    return found


def _parse(text: str) -> Any:
    """Parse one block body into the tuple AST.

    Raises ``lark`` errors for text the grammar does not accept,
    ``_FilterPrecedenceError`` for the leftmost operator that has a filter
    chain as an operand, and ``_EmptyCallError`` for the leftmost direct call
    without arguments. Every caller parses through here, so no caller sees
    such a tree.
    """
    tree = _parser().parse(text)
    misplaced = _misplaced_filter_chains(tree)
    if misplaced:
        raise min(misplaced, key=lambda err: err.operator.start_pos)
    empty_calls = [node.children[0] for node in tree.find_data("call") if len(node.children) == 1]
    if empty_calls:
        raise _EmptyCallError(min(empty_calls, key=lambda name: name.start_pos))
    return _BuildAst().transform(tree)


# What a failed ``_parse`` raises. ``VisitError`` wraps ``ValueError`` from
# ``int()``/``float()`` inside ``_BuildAst.number`` (e.g. an integer exceeding
# Python's 4300-digit string conversion limit).
_PARSE_ERRORS = (UnexpectedInput, _FilterPrecedenceError, _EmptyCallError, VisitError)


def _parse_error_message(
    text: str, exc: UnexpectedInput | _FilterPrecedenceError | _EmptyCallError | VisitError
) -> str:
    """The author-facing message for a parse failure of *text*.

    Filter precedence is the one carried-over semantic. A filter chain cannot
    be an operand of an operator, in either direction: a ``|`` on an
    operator's operand (``count > limit | default(5)``), or an operator after a
    filter chain (``items | length > 0``). Everything else names the offending
    character and column.
    """
    if isinstance(exc, VisitError):
        return f"invalid expression '{text}': {exc.orig_exc}"
    if isinstance(exc, _EmptyCallError):
        return (
            f"invalid expression '{text}': '{exc.name}()' needs at least one "
            f"argument, the value to apply '{exc.name}' to"
        )
    if isinstance(exc, _FilterPrecedenceError):
        operator = " ".join(str(exc.operator).split())
        if not exc.chain_first:
            return (
                f"ambiguous filter precedence in '{text}': a filter cannot be an "
                f"operand of '{operator}'; parenthesize the filtered operand, "
                f"as in '(inputs.limit | default(5))'"
            )
        return (
            f"ambiguous filter precedence in '{text}': '{operator}' follows a "
            f"filter chain, and a filter chain cannot be an operand of an "
            f"operator; parenthesize the filtered operand, as in "
            f"'(inputs.items | length) > 0'"
        )
    token = getattr(exc, "token", None)
    if token is not None and token.type == "$END":
        return f"invalid expression '{text}': unexpected end of text"
    if isinstance(exc, UnexpectedCharacters):
        char = getattr(exc, "char", "?")
        column = getattr(exc, "column", "?")
        return f"invalid expression '{text}': unexpected character '{char}' at column {column}"
    if token is not None and token.value:
        column = getattr(token, "column", "?")
        return f"invalid expression '{text}': unexpected '{token.value}' at column {column}"
    return f"invalid expression '{text}'"


def _syntax_error(text: str) -> str | None:
    """The parser's complaint about *text*, or ``None`` when it parses.

    The diagnostics ask this before walking leaves: text that does not parse
    has no leaves, and "no unresolvable term" would tell the author their
    expression is fine when the evaluator will refuse it.
    """
    collapsed = _collapse_whitespace(text)
    if not collapsed:
        return None
    try:
        _parse(collapsed)
    except _PARSE_ERRORS as exc:
        return _parse_error_message(collapsed, exc)
    return None


# -- Evaluation ---------------------------------------------------------------

def _apply_filter(
    value: Any, filt: tuple[str, str, tuple[Any, ...], bool], namespace_: dict[str, Any]
) -> Any:
    """Apply one ``("filter", name, args, has_parens)`` node to *value*.

    The call form is checked against ``FILTER_TABLE`` before any argument is
    evaluated, so an unknown or misused filter is reported as such even when
    an argument would itself fail. The diagnostics walk the parse tree for
    argument leaves, so they do not need the arguments evaluated first. The
    error wording comes from the live ``FILTER_TABLE`` through
    ``_expected_filters()``: the same table the message lists, so adding a
    filter cannot leave the two disagreeing.
    """
    _, name, arg_nodes, has_parens = filt
    display = f"{name}(...)" if has_parens else name

    spec = FILTER_TABLE.get(name)
    if spec is None:
        raise ValueError(
            f"unknown filter '{name}': {_expected_filters()} (got '| {display}')"
        )
    if has_parens and spec.max_args == 0:
        # A zero-argument filter tolerates no parentheses and no trailing
        # tokens; `from_json()` and `from_json('x')` are the same mistake.
        raise ValueError(
            f"{name}: expected '| {name}' with no arguments or trailing "
            f"tokens, got '| {display}'"
        )
    if not call_form_ok(spec, len(arg_nodes), has_parens):
        raise ValueError(
            f"filter '{name}' used in an unsupported form (got '| {display}'): "
            f"{_expected_filters()}"
        )
    evaluated_args = [_eval(arg, namespace_) for arg in arg_nodes]
    return spec.function(value, *evaluated_args)


def _compare_pair(left: Any, right: Any, op: str) -> bool:
    """One comparison of a chain, with the shared operator semantics."""
    if op == "==":
        return _safe_equals(left, right, negate=False)
    if op == "!=":
        return _safe_equals(left, right, negate=True)
    if op == "in":
        return _safe_membership(left, right, negate=False)
    if op == "not in":
        return _safe_membership(left, right, negate=True)
    return _safe_compare(left, right, op)


def _eval(node: Any, namespace_: dict[str, Any]) -> Any:
    """Evaluate a tuple AST node against *namespace_*."""
    tag = node[0]
    if tag == "lit":
        return node[1]
    if tag == "path":
        text = node[1]
        # A bare word that is a literal keyword is a value, not a name; the
        # dot/bracket guard keeps `inputs.true` a path.
        if _is_literal_path(text):
            lowered = text.lower()
            if lowered == "true":
                return True
            if lowered == "false":
                return False
            return None
        return _resolve_dot_path(namespace_, text)
    if tag == "list":
        return [_eval(item, namespace_) for item in node[1]]
    if tag == "pipe":
        value = _eval(node[1], namespace_)
        for filt in node[2]:
            value = _apply_filter(value, filt, namespace_)
        return value
    if tag == "not":
        return not bool(_eval(node[1], namespace_))

    if tag == "group":
        return _eval(node[1], namespace_)

    if tag == "chain":
        # Python/Jinja2 chained-comparison semantics: ``a < b < c`` is
        # ``a < b and b < c`` with ``b`` evaluated once, left to right,
        # stopping at the first false pair, so a later operand is only
        # evaluated when every pair before it held. Validation walks the
        # parse tree instead, so it still visits every operand.
        operands, ops = node[1], node[2]
        left = _eval(operands[0], namespace_)
        for op, operand in zip(ops, operands[1:]):
            right = _eval(operand, namespace_)
            if not _compare_pair(left, right, op):
                return False
            left = right
        return True

    if tag in ("and", "or"):
        # Left to right, stopping at the first operand that decides the result,
        # so a guard protects the rest: a true operand decides `or`, a false one
        # `and`. Validation walks the parse tree instead, so it still visits
        # every operand.
        decides = tag == "or"
        for operand in node[1]:
            if bool(_eval(operand, namespace_)) is decides:
                return decides
        return not decides
    raise ValueError(f"unsupported expression node {tag!r}")


def _evaluate_simple_expression(expr: str, namespace_: dict[str, Any]) -> Any:
    """Evaluate the body of one ``{{ }}`` block against *namespace_*.

    A syntax error is raised as ``ValueError``, the type the evaluator already
    uses for a malformed expression, rather than leaking the parser's own
    exception. The message names the character and column.
    """
    collapsed = _collapse_whitespace(expr)
    if not collapsed:
        return None
    try:
        ast = _parse(collapsed)
    except _PARSE_ERRORS as exc:
        raise ValueError(_parse_error_message(collapsed, exc)) from exc
    return _eval(ast, namespace_)


def _interpolate_expressions(template: str, namespace_: dict[str, Any]) -> str:
    """Substitute every top-level ``{{ ... }}`` block, quote-aware.

    The template level is the shared scanner, unchanged: only the body handed
    to ``_evaluate_simple_expression`` goes through the parser.
    """
    out: list[str] = []
    i = 0
    n = len(template)
    while i < n:
        start = template.find("{{", i)
        if start == -1:
            out.append(template[i:])
            break
        out.append(template[i:start])
        close = _find_block_close(template, start)
        if close == -1:
            raw_close = template.find("}}", start + 2)
            if raw_close == -1:
                out.append(template[start:])
                break
            close = raw_close
        val = _evaluate_simple_expression(template[start + 2:close].strip(), namespace_)
        out.append(str(val) if val is not None else "")
        i = close + 2
    return "".join(out)


def _evaluate_template(template: str, namespace_: dict[str, Any]) -> Any:
    """Evaluate *template*: a single block stays typed, text is interpolated."""
    stripped = template.strip()
    if _is_single_expression(stripped):
        return _evaluate_simple_expression(stripped[2:-2].strip(), namespace_)
    return _interpolate_expressions(template, namespace_)


# -- Contract primitives --------------------------------------------------------

_LITERAL_WORDS = ("true", "false", "none", "null")


def _is_literal_path(text: str) -> bool:
    """True for a bare literal keyword, which the grammar lexes as a path.

    The evaluator resolves names, not literals; the diagnostics must report the
    same names the evaluator will look up, so both ask this one condition.
    A dot or bracket keeps ``inputs.true`` a path.
    """
    return "." not in text and "[" not in text and text.lower() in _LITERAL_WORDS


def _visit(node: Any, paths: list[str] | None = None, filters: list[Any] | None = None) -> None:
    """Walk *node* in evaluation order, collecting paths and filter nodes.

    One traversal serves both contract primitives: ``_collect_leaves`` asks for
    the names (``paths``), ``_evaluator_rejects`` asks for the filters to check
    against the table (``filters``). Parents are transparent -- every operand of
    ``and``/``or``, every list element and every filter argument is reached.
    Text that does not parse has neither names nor filters; ``_syntax_error``
    explains why separately.
    """
    tag = node[0]
    if tag == "path":
        if paths is not None and not _is_literal_path(node[1]):
            paths.append(node[1])
        return
    if tag == "list":
        for item in node[1]:
            _visit(item, paths, filters)
    elif tag == "pipe":
        _visit(node[1], paths, filters)
        for filt in node[2]:
            if filters is not None:
                filters.append(filt)
            for arg in filt[2]:
                _visit(arg, paths, filters)
    elif tag == "not":
        _visit(node[1], paths, filters)
    elif tag in ("and", "or"):
        for operand in node[1]:
            _visit(operand, paths, filters)
    elif tag == "group":
        _visit(node[1], paths, filters)
    elif tag == "chain":
        for operand in node[1]:
            _visit(operand, paths, filters)


def _collect_leaves(text: str) -> list[str]:
    """Every name *text* hands to the evaluator as a path to resolve.

    Walks the parse tree rather than re-running the evaluation: no probe, no
    placeholder namespace, no state to arm.
    """
    collapsed = _collapse_whitespace(text)
    if not collapsed:
        return []
    try:
        ast = _parse(collapsed)
    except _PARSE_ERRORS:
        return []
    leaves: list[str] = []
    _visit(ast, paths=leaves)
    return leaves


def _check_filter(filt: tuple[str, str, tuple[Any, ...], bool]) -> str | None:
    """Why *filt* would be refused at evaluation time, or ``None``."""
    _, name, args, has_parens = filt
    spec = FILTER_TABLE.get(name)
    if spec is None:
        return f"unknown filter '{name}'"
    if has_parens and spec.max_args == 0:
        # Same wording as the evaluator's zero-argument branch in `_apply_filter`.
        return f"{name}: expected '| {name}' with no arguments or trailing tokens"
    if call_form_ok(spec, len(args), has_parens):
        return None
    return f"filter '{name}' used in an unsupported form"


def _evaluator_rejects(text: str) -> str | None:
    """The evaluator's own complaint about how *text* wires its filters.

    Static: the parse tree is checked against ``FILTER_TABLE`` -- the same
    table the dispatcher uses -- so a filter used under an unknown name or in
    an unsupported form is reported by the code that will run it, without a
    probe evaluation. Text that does not parse is not a filter-wiring fault;
    ``_syntax_error`` covers it.
    """
    collapsed = _collapse_whitespace(text)
    if not collapsed:
        return None
    try:
        ast = _parse(collapsed)
    except _PARSE_ERRORS:
        return None
    filters: list[Any] = []
    _visit(ast, filters=filters)
    for filt in filters:
        problem = _check_filter(filt)
        if problem is not None:
            return problem
    return None


_OPERATOR_TOKENS = frozenset({"CMP_OP", "AND", "OR", "NOT"})

# Terminals the parser expects exactly where an operand (``PATH``) or a filter
# name (``FILTER_NAME``) is missing. An operator token that fails while one of
# these is expected lacks an operand; one that fails elsewhere (``not`` right
# after an operand, as in ``inputs.mode not 'done'``) is a plain syntax error.
_OPERAND_EXPECTED = frozenset({"PATH", "FILTER_NAME"})


def _has_incomplete_operand(text: str) -> bool:
    """True when an operator in *text* is missing an operand on either side.

    Reads the parse failure rather than restating the operator table: text
    that ends where an operand was expected (``inputs.a ==``, ``inputs.a and``,
    ``inputs.x |``) fails at the ``$END`` token; an operator or ``|`` where an
    operand or a filter name was expected (``inputs.a == == inputs.b``,
    ``inputs.a || inputs.b``, ``and inputs.x``, ``inputs.a == and``) fails on
    that token. An operator with a filter chain as an operand
    (``inputs.items | length > 0``) has both operands and is a filter
    precedence mistake, and any other failure (arithmetic, a stray character,
    a second literal) is a syntax error; both are reported by ``_syntax_error``.
    """
    stripped = text.strip()
    if not stripped:
        return True
    try:
        _parse(_collapse_whitespace(stripped))
    except UnexpectedToken as exc:
        token_type = str(exc.token.type)
        if token_type == "$END":
            return True
        if token_type in _OPERATOR_TOKENS or token_type == "VBAR":
            return bool(set(exc.expected) & _OPERAND_EXPECTED)
        return False
    except _PARSE_ERRORS:
        return False
    return False
