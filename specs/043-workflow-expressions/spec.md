# Feature Specification: Workflow Expressions

**Feature Branch**: `feature-043-workflow-expressions`
**Created**: 2026-12-08
**Status**: Draft
**Input**: Baseline the expression language shared by workflow steps and templates.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Read values and make workflow decisions (Priority: P1)

A workflow author can reason about which values an expression reads and which branch a condition selects.

**Why this priority**: An incorrect lookup or unexpected conversion can send work down the wrong branch.

**Independent Test**: Evaluate nested input and step values, a guarded failing expression, and mixed numeric and boolean comparisons.

**Acceptance Scenarios**:

1. **Given** a current input, previous output, and iteration value, **When** an expression references them, **Then** it resolves the values visible in that scope.
2. **Given** that the left operand decides an `and` or `or` result, **When** the right operand would fail, **Then** the expression returns a boolean without evaluating it.
3. **Given** a numeric string, **When** it is compared with a number or a boolean, **Then** numeric comparison applies to the number, not the boolean.

### User Story 2 - Transform values and render templates (Priority: P1)

An author can transform structured values and choose whether to pass a typed result or render text.

**Why this priority**: Consumers must be able to distinguish lists and numbers from their printed representations.

**Independent Test**: Pass a filtered list as a standalone expression, insert a null into text, and compare `default` on empty and falsy values.

**Acceptance Scenarios**:

1. **Given** the same value in standalone and mixed templates, **When** rendered, **Then** the standalone expression retains its type and the mixed template returns text.
2. **Given** a zero, false, empty string, or null, **When** applying `default`, **Then** only the empty string and null are replaced.

### User Story 3 - Diagnose invalid expressions (Priority: P2)

An author can distinguish invalid syntax from a lookup, indexing, or filter failure without mistaking the result for a valid value.

**Why this priority**: Silent substitution can conceal workflow authoring errors.

**Independent Test**: Use unsupported syntax, invalid indexing, a misused filter, and an ambiguous unparenthesized comparison.

**Acceptance Scenarios**:

1. **Given** an invalid expression in a reached field, **When** evaluated, **Then** the failure is reported instead of producing a successful result.
2. **Given** an ambiguous comparison with a filter chain, **When** the filtered operand is parenthesized, **Then** the comparison uses the filtered value.

### Edge Cases

- A missing path resolves to null; indexing a non-list or going past the end of a list is an error. Negative list indices are supported.
- Workflow definition validation does not guarantee that a wrapped expression or a filter call will succeed when reached.
- Interpolation does not quote or escape text. It is not a shell or terminal safety boundary.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Syntax and values**: Support strings, numbers including scientific notation, booleans, null, lists, dot paths, repeated list indices, grouping, comparisons, membership, boolean operators, and filter pipes. Reject unsupported expression syntax rather than evaluating general-purpose code or accepting arbitrary quoted keys.
- **FR-002 — Runtime scope**: Resolve `inputs`, `steps`, `item`, `fan_in`, and `context` according to the current execution scope. Expose `context.run_id` and the absolute `context.workflow_dir` when available; string-loaded workflows have no source directory, and resume retains the original source directory.
- **FR-003 — Operators**: Apply precedence from loosest to tightest as `or`, `and`, `not`, then comparisons and membership. Return booleans for logical operators and short-circuit when the result is decided. Evaluate shared operands in comparison chains once and stop at the first false pair. Coerce numeric strings only when both operands are numeric or numeric strings and neither is a boolean. Incompatible ordering comparisons yield false.
- **FR-004 — Filters**: Deliver `default`, `join`, `contains`, `map`, `from_json`, `to_json`, `upper`, `lower`, `split`, and `length` with their documented argument and type rules. `default` replaces only null or empty text. Parsing rejects bare `NaN` and infinity constants; serialization rejects non-finite numbers, requires string mapping keys, and preserves Unicode with deterministic key order. Require grouping when a filtered value is used as an operator operand.
- **FR-005 — Interpolation**: Return a typed value for a standalone expression and text for mixed interpolation, with embedded null rendered as empty text. Add no escaping. Keep shell strict-mode and other consumer restrictions in the [built-in step contracts](../028-built-in-step-types/spec.md).
- **FR-006 — Diagnostics**: Surface syntax, indexing, unsupported filter, argument, and evaluation failures when they are encountered. Do not convert them to fallback values unless the documented operation explicitly does so.

### Key Entities

- **Expression**: A supported operation on literals or values visible in the current scope.
- **Filter**: A value transformation in a pipe chain.
- **Template**: A standalone expression or text with embedded expression blocks.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In scope and operator fixtures, skipped operands are evaluated zero times and every reached comparison returns the documented result.
- **SC-002**: Each typed and mixed-template fixture returns the expected value and type, preserving zero and false when applying `default`.
- **SC-003**: Each invalid syntax, index, filter, or JSON fixture produces an evaluation failure and zero successful results.

## Assumptions

- The [expression reference](https://github.github.io/spec-kit/workflows/expressions.html) is the delivered authoring guide. [Workflow Definition](../040-workflow-definition-validation/spec.md) owns where expressions are allowed and [Workflow Function Runtime](../022-workflow-function-runtime/spec.md) owns custom filter packaging, loading, and invocation.
