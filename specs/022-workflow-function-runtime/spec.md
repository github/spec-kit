# Feature Specification: Workflow Function Runtime

**Feature Branch**: `feature-022-workflow-function-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Add a standalone runtime specification for workflow functions."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Transform a value inside a workflow expression (Priority: P1)

A workflow author applies a project-defined filter to an input or earlier result without adding another workflow step.

**Why this priority**: A workflow function transforms a value within the expression that uses it; it is not a separately executed step or agent invocation.

**Independent Test**: Chain a custom filter that returns a list with a built-in filter, then use the custom filter in a standalone expression and in mixed text.

**Acceptance Scenarios**:

1. **Given** a loaded filter and a valid expression, **When** it is evaluated, **Then** the filter receives the value from its left followed by the evaluated explicit arguments, and its return value feeds the next filter or the expression consumer.
2. **Given** a filter returning a list, **When** its result is used as a standalone expression, **Then** the consumer receives the list rather than text. In mixed text, the result follows ordinary interpolation rules.
3. **Given** an unknown filter or an invalid argument count in a wrapped expression, **When** that expression is evaluated, **Then** it reports the invalid call without invoking a handler for it. Passing workflow validation alone does not prove the call is valid.

### User Story 2 - Load only the intended project's functions (Priority: P2)

A project member can tell when a package's executable code may run and which project supplies a filter.

**Why this priority**: Inspecting or copying a package has different effects from loading it for a workflow.

**Independent Test**: Use a package with an observable load marker. Install and list it, run and resume a workflow, then load a second project without that package.

**Acceptance Scenarios**:

1. **Given** a valid package file set, **When** the package is installed or listed, **Then** its executable code is not loaded. Running, resuming, adding, or updating a workflow can load the package before workflow validation, even if the workflow never calls its filter.
2. **Given** a filter available only in the first project, **When** functions are loaded for a second project, **Then** the first project's filter is no longer available there and built-in filters remain available.
3. **Given** a valid package placed directly in the project's function directory without an inventory record, **When** a workflow uses its filter, **Then** the runtime can load it even though package listing does not show it.

### User Story 3 - Diagnose collisions and distinguish broken packages from failing calls (Priority: P3)

A workflow author can identify competing filter names and diagnose errors without silently invoking a different transformation.

**Why this priority**: The same filter name must not change meaning based on package installation order.

**Independent Test**: Use packages with a duplicate export, a package with a non-callable export, and a registered filter that raises an ordinary execution error.

**Acceptance Scenarios**:

1. **Given** successfully read declarations that claim the same filter name or a built-in name, **When** the project loads its functions, **Then** it reports the conflicting name and sources before loading any function package code.
2. **Given** a package with an invalid declaration, failed load, or non-callable export and a separate healthy package, **When** the project loads functions, **Then** the broken package contributes no filters, the healthy package remains usable, and a later reference to an unavailable filter reports it as unknown.
3. **Given** a successfully loaded filter whose handler raises an ordinary exception, **When** the expression calls it, **Then** the expression reports the failure with the filter name rather than producing a replacement value.

### Edge Cases

- A bare filter call is valid only when its minimum explicit argument count is zero. Parentheses require at least one argument within the declared bounds; the piped value does not count toward those bounds.
- An absent function directory adds no custom filters; a directory that cannot be inspected is a load error, not an empty inventory.
- A handler's result receives no extra function-specific type restriction, but the consuming expression, step, or persistence boundary can still reject it.
- Fan-out can evaluate a handler concurrently. Resume loads the project's current function packages: completed occurrences are not replayed, but a filter invoked by unfinished work can run again or find that its package has changed.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Expose project functions as named expression filters, not step types. Validate the filter name, call form, and declared explicit argument count before evaluating the arguments or invoking the handler.
- **FR-002**: Pass the piped value followed by evaluated arguments in order. Feed the returned value into ordinary filter chaining, interpolation, and downstream validation. Report ordinary handler exceptions with the filter name through the expression error path.
- **FR-003**: Load eligible project packages before workflow validation on run, resume, add, and update without loading package code merely to install or list it. Replace custom filters from a previously loaded project, retaining built-ins. Runtime discovery MUST NOT require a package inventory record.
- **FR-004**: Use one namespace for built-in and custom filters. Detect collisions among valid declarations before importing any function packages, identify both sources, and never allow a custom filter to shadow a built-in.
- **FR-005**: Keep each package's exports all-or-nothing. Skip an invalid or broken package without exposing any partial registration, retain other valid packages, and report a failure to inspect the function directory itself.

### Key Entities

- **Function package**: A project-local executable contribution declaring one or more named filters.
- **Filter export**: A name, handler, and permitted range of explicit arguments.
- **Expression consumer**: The next filter or workflow field that receives the returned value.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The chaining, standalone, and mixed-text fixtures each produce the expected value and type. Unknown filters and invalid calls invoke zero handlers for the rejected call.
- **SC-002**: Installation and listing each produce zero package loads; workflow loading exposes a valid filter in its own project and not in another.
- **SC-003**: Both collision fixtures report the expected conflicting sources and load zero package code. A broken package exposes zero of its filters while the separate healthy package remains usable.
- **SC-004**: The failing-handler fixture identifies the filter by name and provides no successful replacement result.

## Assumptions

- Users review executable packages before loading workflows. Authors keep handlers stateless and safe for concurrent evaluation and do not assume exactly-once execution.
- This baseline covers custom filters, not the full expression language or package management. See the [workflow function reference](../../docs/workflows/functions.md), [expression reference](../../docs/workflows/expressions.md), and [workflow CLI baseline](../008-specify-workflow/spec.md).
