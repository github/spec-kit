# Feature Specification: Agent Workflow Runtime

**Feature Branch**: `feature-019-workflow-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how workflows are used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run a workflow with defined inputs and review gates (Priority: P1)

A project member runs a saved workflow rather than manually performing the same agent commands.

**Why this priority**: A run makes sequencing, decisions, and stopping points observable.

**Independent Test**: Run a local definition with one required input and two review gates, first without the input and then with valid inputs and one withheld verdict.

**Acceptance Scenarios**:

1. **Given** a valid local or enabled installed definition with valid inputs, **When** invoked, **Then** it creates a run, follows the effective step sequence, and makes completed step outputs available to subsequent steps.
2. **Given** a required input is missing, **When** the run is requested, **Then** input validation fails before run artifacts are created or replaced.
3. **Given** separate specification and plan review gates, **When** a run reaches a gate, **Then** a valid supplied verdict decides it; without one the gate prompts interactively or pauses without a terminal. Subsequent work does not start while paused.

### User Story 2 - Resume without repeating completed work (Priority: P2)

A project member resumes after a pause or failure without having to redo completed work.

**Why this priority**: Replaying side effects or changing a previously selected path can invalidate the result.

**Independent Test**: Pause a workflow after a recorded side effect in a selected branch, edit the definition, then resume with the required verdict.

**Acceptance Scenarios**:

1. **Given** a paused or failed run with completed occurrences, **When** it is resumed, **Then** results are restored without invoking those occurrences again, and unfinished work continues.
2. **Given** a saved branch, loop iteration, fan-out expansion, or bound child workflow, **When** inputs or installed definitions change after selection, **Then** resume retains the already selected work and uses the saved definitions.
3. **Given** a failed checkpoint, **When** the workflow cannot save progress, **Then** it stops rather than starting further work from unrecorded state.

### User Story 3 - Compose workflows without leaking child state (Priority: P3)

A workflow author customizes an installed definition and calls another installed workflow as an isolated unit.

**Why this priority**: Project-specific sequencing should compose without creating ambiguous names or hidden changes to inputs and outputs.

**Independent Test**: Apply two competing overlays to an installed workflow, then call a child that uses a private step name and publishes one declared output.

**Acceptance Scenarios**:

1. **Given** applicable overlays on a base step, **When** the installed definition resolves, **Then** lower priority numbers apply last; at equal priority the alphabetically later ID applies last. An invalid base anchor fails resolution.
2. **Given** an enabled child workflow with mapped inputs, **When** the call completes, **Then** its declared outputs are available through the call, but its internal step aliases and defaults do not enter the caller.
3. **Given** a nested gate in the child, **When** it pauses, **Then** run reporting identifies that gate's scope so the caller can resolve the decision.

### Edge Cases

- Completed and aborted runs do not support resume. A side effect interrupted before its completion checkpoint can repeat; the engine does not guarantee exactly-once execution.
- Resume with explicit inputs can rebind reached, incomplete calls using their original input mappings; completed calls retain their results. Failed output finalization can retry without running completed children again.
- Saved definitions freeze selected work, not step implementations or supporting files. A not-yet-bound call still checks the current installed target and its enablement.
- Overlay operations target existing base steps, not inputs, outputs, defaults, steps added by another overlay, or fan-out templates.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Resolve the requested workflow, validate its effective definition and inputs, and run it under a distinct run identity. Manual invocation of an agent command does not itself create a workflow run.
- **FR-002**: Expose prior outputs within their proper scope; hold gated downstream work until a decision, honor the gate's configured handling, and report invalid verdicts as failures.
- **FR-003**: Persist decisions, expansions, and results before relying on them. Resume paused or failed runs using saved completed results and bound definitions; stop on a failed checkpoint.
- **FR-004**: Resolve applicable installed-workflow overlays using documented ordering and base anchors. Bind child calls with their own inputs and defaults and return only declared child outputs as the child payload.
- **FR-005**: Expose enough run status to distinguish completed, paused, failed, and aborted outcomes and locate any active gate in a nested workflow.

### Key Entities

- **Workflow definition**: Inputs, defaults, ordered steps, and declared outputs.
- **Run**: One execution identity with saved definition, progress, and status.
- **Workflow call**: An occurrence that binds a child workflow with a private scope.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: No downstream occurrence begins before either outstanding review decision is resolved; invalid required input produces zero new run artifacts.
- **SC-002**: Every completed occurrence in the resume fixture retains its result with zero repeat invocations; failed checkpoints start no subsequent work.
- **SC-003**: The overlay fixture matches the documented order and the nested-call fixture exposes its declared output and gate scope with zero private aliases exported.

## Assumptions

- The caller serializes resume attempts for the same run. Step package implementation and external resource availability are outside the saved definition contract.
- See the [workflow CLI baseline](../008-specify-workflow/spec.md), [execution reference](../../docs/workflows/api.md), and [overlay reference](../../docs/workflows/overlays.md).
