# Feature Specification: Workflow Definition and Validation

**Feature Branch**: `feature-040-workflow-definition-validation`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Specify the author-facing workflow definition schema and validation contract."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Author a valid workflow definition (Priority: P1)

A workflow author can declare a workflow's identity, inputs, steps, and outputs and know which values are accepted.

**Independent Test**: Validate a minimal definition, then one with typed inputs, defaults, advisory requirements, and a declared output.

**Acceptance Scenarios**:

1. **Given** a valid minimal definition without explicit versions, **When** it is loaded and validated, **Then** schema version `1.0` and workflow version `0.0.0` apply.
2. **Given** a definition with declared inputs, **When** it is validated, **Then** defaults are checked against the input type and allowed values before execution, subject to the documented `integration: auto` exception.
3. **Given** a valid declared output, **When** the definition is used as a child workflow, **Then** only declared output values are exported alongside engine-owned status fields, not private child state.

### User Story 2 - Diagnose invalid definitions before steps run (Priority: P1)

A workflow author receives an actionable diagnostic rather than a partial run or an unrelated failure.

**Independent Test**: Try definitions with an unsupported schema version, invalid workflow identity, bad input default, duplicate step ID, or reserved output name.

**Acceptance Scenarios**:

1. **Given** an invalid definition, **When** a command validates it, **Then** the diagnostic identifies the offending field or step and does not report the definition as valid.
2. **Given** a structurally invalid workflow, **When** execution is requested, **Then** no workflow step runs.

### User Story 3 - Author a valid overlay manifest (Priority: P2)

A workflow author can describe changes to existing workflow steps without editing the base definition.

**Independent Test**: Validate equivalent shorthand and explicit overlays, then try a mixed edit form and an invalid step payload.

**Acceptance Scenarios**:

1. **Given** one edit in either documented form, **When** the overlay is validated, **Then** it resolves to the same operation and anchor as the equivalent edit in the other form.
2. **Given** a missing anchor, multiple operation keys, a mixed shorthand and explicit operation, or a disallowed step payload, **When** the manifest is validated, **Then** it is rejected with an edit-specific diagnostic.

### Edge Cases

- A one-character lowercase alphanumeric workflow identifier is valid; non-string identifiers are not coerced.
- Advisory `requires` metadata is not a runtime permission grant. Unsupported keys are rejected.
- The `auto` default for the `integration` input defers the membership check during definition validation, not type checking.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Definition shape**: Accept a YAML mapping with workflow metadata, optional inputs and outputs, and a nonempty step list. Validate schema version separately from workflow release version and preserve the documented defaults.
- **FR-002 — Metadata**: Require a nonempty name and a lowercase alphanumeric workflow ID that may contain interior hyphens. Validate the `X.Y.Z` release version, dispatch defaults, and permitted advisory `requires` keys.
- **FR-003 — Inputs**: Support string, number, and boolean declarations with required status, optional prompts, defaults, and allowed values. Reject malformed declarations and invalid defaults before execution. At input binding, preserve exact integers and reject invalid or non-finite numeric values.
- **FR-004 — Steps and outputs**: Validate step identifiers and reject duplicates according to their definition scope. Require declared outputs to have a value expression, reject reserved output names, and export only documented output or status fields at workflow-call boundaries.
- **FR-005 — Diagnostics and reference**: Surface invalid definitions before workflow steps execute. Keep author-facing schema reference and examples aligned with validation and test accepted and rejected definitions.
- **FR-006 — Overlay manifests**: Require `id` and `extends` to use lowercase letters, digits, and interior hyphens and reject reserved identifiers. Require a nonempty `edits` list and a boolean `enabled` when supplied; default `enabled` to `true` and missing or invalid `priority` to `10`. Accept `insert_before`, `insert_after`, `replace`, and `remove` in either shorthand or explicit `operation` and `anchor` form, not both in one edit. Require a nonempty string anchor; inserts and replacements require a step mapping with a nonempty string `id` that contains no colon, while `remove` accepts no non-null step payload.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Every invalid fixture names the affected field or step and executes zero workflow steps.
- **SC-002**: Omitted version fields produce both documented defaults, and a valid child output fixture exposes zero private child inputs or step records.
- **SC-003**: Equivalent overlay forms produce identical edit descriptions; invalid combinations produce no valid overlay manifest.

## Assumptions

- This spec owns definition structure and authoring diagnostics. [Workflow Runtime](../019-workflow-runtime/spec.md) owns execution and resume, [Built-in Step Types](../028-built-in-step-types/spec.md) owns per-type behavior, and [Workflow Expressions](../043-workflow-expressions/spec.md) owns expression syntax and evaluation.
- The [workflow API reference](https://github.github.io/spec-kit/workflows/api.html) is the delivered author-facing reference.
- The [overlay reference](https://github.github.io/spec-kit/workflows/overlays.html) documents the manifest format. Runtime ordering and base-anchor resolution remain in [Workflow Runtime](../019-workflow-runtime/spec.md).
