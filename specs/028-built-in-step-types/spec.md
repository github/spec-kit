# Feature Specification: Built-in Workflow Step Types

**Feature Branch**: `feature-028-built-in-step-types`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the fourteen built-in workflow step types."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Dispatch work or perform a bounded operation (Priority: P1)

A workflow author selects a built-in type for a known action and consumes its outcome.

**Why this priority**: A named command, inline prompt, local operation, and remote label write have different inputs and results.

**Independent Test**: Exercise command and prompt through a fixture integration, a failing local shell command, initialization in a disposable project, and a mocked label operation against an already-labeled issue.

**Acceptance Scenarios**:

1. **Given** a command and an inline prompt, **When** dispatched, **Then** only the former needs a named command; each reports dispatch and exit results.
2. **Given** strict shell mode with an expression in the script body, **When** validated, **Then** it is rejected. A valid command's nonzero exit exposes diagnostics and fails the step.
3. **Given** valid init settings and an already-present GitHub label, **When** their corresponding steps run, **Then** init reports its bootstrap result and the label step performs no write.

### User Story 2 - Decide what work proceeds (Priority: P2)

A workflow author routes work using a review decision, condition, case, or bounded loop, and offers an optional slot.

**Why this priority**: Unselected work must not start and loops must be bounded.

**Independent Test**: Exercise a headless gate, false conditions, a switch miss, a loop cap, and an unfilled slot.

**Acceptance Scenarios**:

1. **Given** no verdict in a headless run, **When** the gate is reached, **Then** it pauses; a nonempty invalid verdict fails instead.
2. **Given** false loop conditions from the start, **When** `while` and `do-while` run, **Then** they execute zero and one body iterations respectively.
3. **Given** an unfilled slot, a false `if`, and a switch with no matching case, **When** evaluated, **Then** the slot is skipped, only the supplied else branch runs, and only the supplied default case runs.

### User Story 3 - Combine repeated and nested work (Priority: P3)

A workflow author fans out independent work, joins ordered results, and calls a reusable child workflow.

**Why this priority**: Parallel or nested work must not leak internal state into its caller.

**Independent Test**: Complete two fan-out items out of order, join with their declared parent ID, and call a child that uses one private alias and exports one value.

**Acceptance Scenarios**:

1. **Given** two independently scoped items, **When** joined, **Then** their outputs follow input order; a generated occurrence ID is not a valid join target.
2. **Given** a valid installed child and input mapping, **When** called, **Then** its declared output is published without private input, aliases, or logs.

### Edge Cases

- `requires` is not a capability sandbox. Local shell execution uses the caller's privileges.
- Invalid configuration cannot be treated as an unset optional field merely to dispatch on defaults.
- Saved selections and completed outputs follow the shared workflow checkpoint rules; step type and execution occurrence are different identities.

## Requirements *(mandatory)*

### Functional Requirements

| ID | Built-in type | Input, result, and failure contract |
| --- | --- | --- |
| FR-001 | `command` | Default when `type` is omitted. Invoke the named command with resolved arguments through the selected integration. Report dispatch and exit state; fail for an unavailable integration or a nonzero exit. Captured commands default to a 600-second timeout; streamed commands do not time out. |
| FR-002 | `prompt` | Send resolved prompt text without a named command file. Report dispatch and exit state; fail when dispatch is unavailable or exits unsuccessfully. The default timeout is 300 seconds in both capture and streaming modes. For both agent step types, opt-in capture exposes bounded text and truncation and timeout indicators; the default capture limit is 1 MiB per stream. |
| FR-003 | `shell` | Execute `run` with optional environment bindings, capturing exit code and streams. Default timeout is 300 seconds. Strict mode rejects interpolation in `run`; explicit output encoding rejects malformed output, and JSON mode exposes parsed `data` or fails without treating invalid output as data. Nonzero exit or timeout fails. |
| FR-004 | `github` | Accept only an explicit `add-label` request with `owner/repo`, target kind, positive number, and an existing label. Use the caller's existing authentication, check target and label state, and report the target and whether the label was added. An already-present label is a no-op; invalid, unauthorized, or unverifiable requests do not report success. |
| FR-005 | `init` | Bootstrap the selected project noninteractively with its configured integration and setup options. Record the selected target and initialization output with exit status; propagate initialization failure as step failure. |
| FR-006 | `slot` | Require a named anchor for overlays. When left unfilled, report skipped with its slot name rather than performing work. |
| FR-007 | `gate` | Take review options and optionally a declared verdict input. Match a supplied verdict case-insensitively and report the configured spelling as `choice`; reject invalid verdicts, prompt or pause when none is supplied, and honor configured rejection handling. |
| FR-008 | `if` | Evaluate `condition` and run only the corresponding `then` or optional `else` steps. Report `condition_result`; an invalid branch shape is an error. |
| FR-009 | `switch` | Match the evaluated expression to a case or the optional default, reporting `expression_value` and `matched_case`. With no match or default steps, perform no branch work; reject malformed branches. |
| FR-010 | `while` | Evaluate the condition before the first body and between iterations; it may do no work. Bound repetition by a positive integer `max_iterations`, default 10. Reject invalid loop definitions. |
| FR-011 | `do-while` | Run a valid body at least once before testing whether to repeat. Use the same positive iteration cap and default as `while`; reject invalid definitions. |
| FR-012 | `fan-out` | Resolve a list and run one template per item with isolated context and configurable concurrency, defaulting to 1. Report the original items, count, concurrency, and ordered results; reject an invalid item collection or template. |
| FR-013 | `fan-in` | Resolve `wait_for` from declared prior step IDs and expose their aggregate, optionally with configured output values. Fail on absent or invalid references rather than treating generated item aliases as join IDs. |
| FR-014 | `workflow` | Bind an installed enabled child using explicit input mappings and child defaults. Return declared child outputs and call status without exposing private inputs or aliases; surface binding and finalization failures rather than publishing a successful output. |

### Key Entities

- **Step definition**: A declared type, inputs, and options.
- **Step result**: The observable status and output available to subsequent steps.
- **Branch or item context**: The data scope in which selected or repeated work executes.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All 14 step types have distinct contracts, and the dispatch fixture differentiates launch, exit failure, and no-op labeling.
- **SC-002**: False initial conditions produce zero `while` and one `do-while` iterations; a paused gate starts zero downstream steps.
- **SC-003**: The join fixture returns both items in input order; the nested call exports zero private aliases.

## Assumptions

- This specifies shipped types, not custom package loading or the entire expression language. See the [step runtime baseline](../020-workflow-step-runtime/spec.md), [built-in type reference](../../docs/workflow-steps/types.md), and [workflow runtime baseline](../019-workflow-runtime/spec.md).
