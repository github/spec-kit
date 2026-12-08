# Feature Specification: Agent Workflow Step Runtime

**Feature Branch**: `feature-020-workflow-step-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how workflow steps are used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Select and validate a step type (Priority: P1)

A workflow author chooses a step for agent dispatch, deterministic work, review, or control flow.

**Why this priority**: A step declares what will happen; not every step calls the coding agent.

**Independent Test**: Run a workflow with an implicit command and an explicit non-agent step, then validate one with an unknown type.

**Acceptance Scenarios**:

1. **Given** a command step without an explicit type, **When** the workflow executes it, **Then** it uses the built-in `command` behavior.
2. **Given** a recognized non-agent step, **When** executed, **Then** it performs its defined role without implicitly dispatching an agent command.
3. **Given** an unknown or unavailable type, **When** its definition is validated for execution, **Then** it is reported rather than treated as the default command.

### User Story 2 - Use and isolate a project-local custom step (Priority: P2)

A workflow author installs a vetted custom type and consumes its output without coupling it to other projects or steps.

**Why this priority**: A custom step extends execution with local code, not just configuration.

**Independent Test**: Install a type with an observable load marker, validate or run a workflow that uses it, and then resolve the type from a different project.

**Acceptance Scenarios**:

1. **Given** an installable package declaring one type, **When** it is installed, **Then** installation can validate and copy it without loading its code; workflow validation or execution can load it before the step is reached.
2. **Given** a custom type installed in one project only, **When** a workflow uses it in another project, **Then** the first project's type does not carry over.
3. **Given** a custom step returning a result with serializable output or a nested expansion, **When** it runs, **Then** the engine exposes the result or runs the expansion and owns all checkpoint transitions.

### User Story 3 - Combine step outcomes and isolate parallel items (Priority: P3)

A workflow author fans out independent work and joins results without mixing item state.

**Why this priority**: Concurrent items must not overwrite each other's values or make aggregate ordering unpredictable.

**Independent Test**: Run two items that finish out of order and report distinct values; gather by the declared fan-out ID and separately try a generated item alias.

**Acceptance Scenarios**:

1. **Given** two fan-out items that use the same step type, **When** they execute concurrently, **Then** each gets its own item and result context and the aggregate stays in input order.
2. **Given** a fan-in step, **When** it requests the declared fan-out ID, **Then** it can access the aggregate; a generated occurrence ID is not a valid reference.
3. **Given** an expected failed result and a step that instead raises an unhandled error, **When** each is run with continue-on-error enabled, **Then** only the returned failure can continue under that policy.

### Edge Cases

- A step instance can serve concurrent occurrences. Per-occurrence values belong in its execution context, not shared mutable state.
- Returned pending or running statuses do not hold a run open; a step must return a pause to stop execution for resume.
- The engine does not enforce a custom step's `can_resume()` as an execution gate. An unfinished occurrence may retry, including side effects not durably recorded.
- [Workflow function packages](../022-workflow-function-runtime/spec.md) extend expression evaluation, not the inventory of executable step types. Workflow calls use their own binding rules.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Resolve the declared step type, default omission to `command`, and reject unavailable or invalid types without silently changing their behavior.
- **FR-002**: Keep custom type discovery project-local; install packages without executing their code, and load compatible installed types for workflow validation or execution. A custom type MUST NOT replace a built-in.
- **FR-003**: Supply each occurrence with resolved inputs, visible prior results, and its workflow and project context. Accept serializable results, failure or pause outcomes, and nested expansions while retaining engine ownership of lifecycle and checkpoints.
- **FR-004**: Distinguish a returned failure eligible for continue-on-error from an unhandled execution error that stops the run.
- **FR-005**: Keep fan-out item data and result scopes independent, preserve the aggregate's input order, and let fan-in refer to declared step IDs rather than generated occurrence IDs.

### Key Entities

- **Step type**: A built-in or installed reusable execution behavior.
- **Step occurrence**: One execution of a declared step, with its own context and outcome.
- **Step result**: The reported outcome, outputs, or child definitions consumed by the workflow engine.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The implicit command, explicit non-agent step, and unknown type produce three distinct expected outcomes.
- **SC-002**: Installing the custom fixture executes its code zero times; validation or execution sees it only in the project where it is installed.
- **SC-003**: Both fan-out items retain their own distinct output in input order; fan-in accepts the declared ID and rejects a generated occurrence ID.
- **SC-004**: The returned-failure fixture can continue when configured, while the unhandled-error fixture starts zero subsequent steps.

## Assumptions

- Users vet third-party executable step packages before installation and use. Package distribution and workflow-level resume are covered separately.
- See the [workflow CLI baseline](../008-specify-workflow/spec.md), [step type reference](../../docs/workflow-steps/types.md), [step authoring contract](../../docs/workflow-steps/api.md), and [step design](../../design/workflow-step.md).
