# Feature Specification: Shipped Workflows

**Feature Branch**: `feature-027-shipped-workflows`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the three workflows packaged with Specify."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Review a feature before advancing SDD (Priority: P1)

A project member runs the packaged `speckit` workflow with a feature description.

**Why this priority**: Specification and design are separate decisions.

**Independent Test**: Run headlessly with a description and approve only the first gate, then approve the second in the same run.

**Acceptance Scenarios**:

1. **Given** a `spec` input, **When** `speckit` runs, **Then** it dispatches specify, reviews the spec, dispatches plan, reviews the plan, then dispatches tasks and implement in that order.
2. **Given** only the spec verdict is approved, **When** planning finishes, **Then** the plan review still requires its own decision; rejecting either review aborts the remaining run.

### User Story 2 - Review a diagnosis before any fix (Priority: P2)

A maintainer runs `bugfix` against a report and slug with the bug commands available.

**Why this priority**: The fix must not start before the assessment review.

**Independent Test**: Run twice with the same input shape and distinct fixture slugs, once approving and once rejecting the assessment.

**Acceptance Scenarios**:

1. **Given** `report` and `slug`, **When** the run is approved, **Then** it passes both to assessment and the same slug to fix and test, running assess, review, fix, and test in order.
2. **Given** a rejected assessment review, **When** the run settles, **Then** neither fix nor test starts.

### User Story 3 - Review an idea verdict without launching SDD (Priority: P3)

A project member runs `assess` against an idea and slug with the assessment commands available.

**Why this priority**: Discovery can end without committing to delivery.

**Independent Test**: Produce a go verdict and approve the final review; inspect the dispatch trace.

**Acceptance Scenarios**:

1. **Given** `idea` and `slug`, **When** the workflow runs, **Then** it dispatches intake, research, define, shape, and decide for that slug before presenting the verdict review.
2. **Given** a go verdict and an approved review, **When** the workflow completes, **Then** it does not dispatch `specify`; the user may hand it off separately.

### Edge Cases

- `speckit` and `bugfix` bind verdict inputs with empty defaults; `assess` has no declared verdict input. Without a verdict, the workflow prompts for a human verdict in interactive mode or pauses in headless mode; approval of a different gate is not reused.
- Required descriptions, reports, ideas, or slugs must be supplied before dispatch. A selected integration must be able to dispatch the named commands; the compatibility hint in `speckit` is not a closed allowlist.
- Packaging or installing a definition does not start it. An existing run retains its saved definition after a packaged workflow is updated.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Package `speckit`, `bugfix`, and `assess`; ordinary project initialization installs `speckit`, while the other two are opt-in. A separate run invocation is required.
- **FR-002**: `speckit` MUST require `spec`, forward it to the four command steps, and hold planning and task generation behind `speckit_review_spec_verdict` and `speckit_review_plan_verdict` respectively.
- **FR-003**: `bugfix` MUST require `report` and `slug`, pass the slug through its three commands, and hold fix and test behind `bug_review_assessment_verdict`.
- **FR-004**: `assess` MUST require `idea` and `slug`, run the five stages then `review-verdict`, and stop without automatically starting feature specification.
- **FR-005**: All three MUST use the selected integration, defaulting the `integration` input to `auto` to use the recorded project default when available, and abort remaining work after a rejected gate.

### Key Entities

- **Packaged definition**: A named set of inputs, dispatches, and decision gates.
- **Verdict input**: The optional input bound to one particular gate.
- **Handoff**: A separately initiated progression from assessment to SDD.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The three approved dispatch traces contain exactly four, three, and five command steps respectively, in definition order.
- **SC-002**: Rejecting either SDD gate or the bug assessment gate dispatches zero subsequent commands.
- **SC-003**: The approved `assess` trace contains zero specification dispatches, even with a go verdict.

## Assumptions

- This specifies shipped definitions, not command internals or execution machinery. See the [workflow runtime baseline](../019-workflow-runtime/spec.md), [workflow guide](../../docs/workflows/overview.md), and [bundle runtime baseline](../018-bundle-runtime/spec.md).
