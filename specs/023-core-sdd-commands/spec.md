# Feature Specification: Core Agentic SDD Commands

**Feature Branch**: `feature-023-core-sdd-commands`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the core SDD agent-facing commands in one specification."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Establish governance and feature intent (Priority: P1)

A project member records project principles, specifies a feature, and resolves material ambiguity before planning.

**Why this priority**: Later work needs approved requirements and governing constraints.

**Independent Test**: Use a mixed governance and delivery request, then specify and clarify a feature with one consequential ambiguity.

**Acceptance Scenarios**:

1. **Given** a constitution amendment mixed with a delivery request, **When** `constitution` runs, **Then** it writes only the constitution and reports the deferred request without carrying it out.
2. **Given** a substantive feature description, **When** `specify` runs, **Then** it writes the feature spec, selects that feature for downstream commands, and evaluates the built-in requirements checklist.
3. **Given** an existing spec with consequential gaps, **When** the user answers `clarify`, **Then** confirmed answers enter the spec, no more than five distinct questions are asked, and only changed markers in the existing built-in requirements checklist are toggled.

### User Story 2 - Turn requirements into a reviewable design and task list (Priority: P2)

A project member develops the design, checks requirement quality, and verifies that the tasks cover the intended behavior.

**Why this priority**: Design and execution gaps are cheaper to correct before implementation.

**Independent Test**: Use a spec with a constrained data field and an external interface; create the plan, checklist, and tasks, then remove the field citation and run analysis.

**Acceptance Scenarios**:

1. **Given** a specification and applicable governance, **When** `plan` runs, **Then** it resolves technical unknowns in research, produces the applicable design artifacts, and does not report success with an unjustified constitutional violation.
2. **Given** a review focus, **When** `checklist` runs, **Then** it writes reviewer-owned questions about requirement quality rather than implementation tests.
3. **Given** a spec and plan with a constrained field in the data model, **When** `tasks` runs, **Then** it produces story-based tasks in dependency order with a resolvable field citation in at least one implementing task.
4. **Given** a task list missing that citation, **When** `analyze` runs, **Then** it reports the gap by severity and makes no edits itself.

### User Story 3 - Implement with approval and reconcile remaining work (Priority: P3)

A project member executes tasks and identifies work still missing from the result.

**Why this priority**: Checklist approval is not task completion, and finding a gap is not permission to silently change the plan or code.

**Independent Test**: Run implementation with unchecked reviewer items, then inspect the result with one documented gap and again after it is addressed.

**Acceptance Scenarios**:

1. **Given** an unchecked checklist item, **When** `implement` starts, **Then** it reports checklist state and waits for a decision; declining starts no implementation and leaves checklist markers unchanged.
2. **Given** permission to proceed, **When** tasks execute, **Then** their dependencies govern order; only completed tasks are marked done, and an unsuccessful sequential task stops execution.
3. **Given** that implementation has run against the current task list, **When** `converge` finds current code that does not satisfy the artifacts, **Then** it appends traceable tasks without changing prior tasks or code. With no actionable gap it leaves all files unchanged.

### User Story 4 - Prepare and inspect feature artifacts safely (Priority: P1)

A command or automation can obtain selected feature paths and effective templates without overwriting existing artifacts.

**Why this priority**: Deterministic setup must give every script family the same inputs and write boundaries before an agent starts authoring.

**Independent Test**: Exercise paths-only and normal prerequisite checks on an incomplete feature, run plan setup twice, then request task setup and a composed template.

**Acceptance Scenarios**:

1. **Given** a resolvable feature and an explicit directory override, **When** prerequisites are queried in paths-only mode, **Then** absolute paths are returned without checking artifact existence or persisting the override.
2. **Given** a missing or empty plan or another missing explicitly required artifact, **When** normal prerequisites are checked, **Then** the helper fails with an actionable diagnostic rather than a successful result.
3. **Given** no plan and a valid composed plan template, **When** plan setup runs, **Then** it creates a plan with the local date substituted. A rerun preserves the existing plan without rereading the template.
4. **Given** a spec, a plan, and a resolvable tasks template, **When** task setup runs, **Then** it returns the available documents and effective template without writing `tasks.md`.
5. **Given** a missing template or an invalid contributing layer, **When** a helper needs that template, **Then** it fails rather than returning partial content. Plan setup also rejects an empty effective plan template.
6. **Given** a direct `create-new-feature` invocation, **When** it is run as a dry run, **Then** it reports the proposed feature name and spec path without writing files. A real invocation warns and chooses a free sequential number for a conflicting explicit number, rejects an existing target unless reuse is enabled, and preserves an existing spec on reuse.

### Edge Cases

- `specify` stops on an empty description or a failed template resolution. It creates one feature per invocation; optional branch creation belongs to a configured hook rather than feature selection itself.
- `clarify` does not create a missing spec, does not alter custom checklists, and reports deferred material questions rather than inventing answers. Skipping clarification is possible but increases downstream rework risk.
- `plan` does not invent external interface contracts for purely internal work. `tasks` uses optional research and design artifacts when present but requires the spec and plan. `analyze` and `converge` require the spec, plan, and tasks.
- The commands expose their declared before/after extension hook points; write boundaries below describe the command's own work, not actions of separately invoked hooks.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `constitution`**: Resolve the effective scaffold, preserve still-applicable principles, validate governance version and dates, and write only the project constitution. Defer unrelated requests with suggested next actions; do not rewrite dependent templates.
- **FR-002 — `specify`**: Turn one natural-language request into one selected feature spec using the effective template. Record user journeys, testable requirements, and measurable outcomes without choosing the technical design; evaluate and save the built-in requirements checklist.
- **FR-003 — `clarify`**: Ask at most five focused questions per invocation, one at a time. Record confirmed answers in the relevant requirements and clarification log; when the built-in checklist exists, change only markers whose status changes, never custom checklist content.
- **FR-004 — `plan`**: Derive a technical plan from the spec, resolve research questions, produce a data model, applicable interface contracts and a validation quickstart, and check constitutional gates before and after design.
- **FR-005 — `checklist`**: Generate or extend a topic-specific requirements-quality checklist with stable item identifiers, unchecked new items, and reviewer ownership. Do not turn it into a behavioral test plan.
- **FR-006 — `tasks`**: Generate a dependency-ordered list with setup, foundational work, prioritized story phases, and cross-cutting work. Give each task an ID, action, and file path; use parallel marks only for independent work and make constrained fields explicitly traceable to implementing tasks.
- **FR-007 — `analyze`**: Compare the spec, plan, and tasks under the constitution, reporting severity, evidence, and next actions for consistency or coverage findings without changing artifacts or applying remediations.
- **FR-008 — `implement`**: Treat checklist markers as read-only and obtain confirmation before proceeding past unchecked items. Execute the authorized task scope in dependency order, keep work on shared files sequential, and record completion only for work completed; report failed parallel work without marking it done.
- **FR-009 — `converge`**: Assess the current codebase against the feature artifacts after implementation has run, not against Git changes. Append one numbered phase containing fresh, traceable tasks for actionable findings, preserving every existing task; do not write anything when converged.

### Deterministic Helper Contracts

The helpers prepare or inspect artifacts; the agent-facing commands above own what the agent authors.

- **FR-010 — Prerequisites**: Paths-only mode returns `REPO_ROOT`, `BRANCH`, `FEATURE_DIR`, `FEATURE_SPEC`, `IMPL_PLAN`, and `TASKS` without persisting selection. Normal validation requires a feature directory and nonempty plan, honors explicit spec and tasks requirements, and returns `FEATURE_DIR` and `AVAILABLE_DOCS` in JSON. Include tasks in the document list and `TEMPLATE_CONTENT` in the result when respectively requested.
- **FR-011 — Plan setup**: Create a missing plan from the effective template, substituting the local date, and preserve existing plan contents. If the staged template cannot be read, exit unsuccessfully with a diagnostic and create no plan or successful JSON result. On success, return `FEATURE_SPEC`, `IMPL_PLAN`, `FEATURE_DIR`, and `BRANCH` in JSON.
- **FR-012 — Task setup**: Require the selected spec and plan; report `FEATURE_DIR`, `AVAILABLE_DOCS`, `TASKS_TEMPLATE`, and `TASKS_TEMPLATE_CONTENT` in JSON. Do not create or rewrite `tasks.md`.
- **FR-013 — Template resolution**: Return effective template text directly or as `TEMPLATE_NAME` and `TEMPLATE_CONTENT` in JSON. Fail on missing or invalid effective templates without substituting a single contributing layer. Apply the [Preset Runtime section replacement contract](../017-preset-runtime/spec.md#functional-requirements) across all shipped helper variants, including missing and ambiguous selector diagnostics.
- **FR-014 — Helper parity**: Match outcomes, output fields, and write boundaries across Bash, Windows PowerShell 5.1, and Python, including Unicode text and paths. Keep diagnostics out of successful machine-readable output and report failures with a nonzero exit.
- **FR-015 — Direct feature creation**: Return `BRANCH_NAME`, `SPEC_FILE`, and `FEATURE_NUM` in JSON, plus `DRY_RUN: true` for a preview. Treat `BRANCH_NAME` as the generated feature name; the helper does not create or switch a Git branch. In a real run, resolve the composed template for a missing spec, substitute the local date, and warn and create an empty spec if no template exists. Invalid composition fails instead. Persist the selected feature directory unless persistence is disabled.

### Key Entities

- **Constitution**: Project principles governing design and delivery.
- **Feature artifacts**: Specification, plan, research, design, tasks, and review checklists for the selected feature.
- **Checklist marker**: Review state; distinct from a task's implementation completion marker.
- **Convergence task**: Appended remediation traced to the applicable requirement, plan decision, task, or governing principle.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All nine commands have a distinct expected output or report and an independently observable acceptance case.
- **SC-002**: An unanswered clarification, denied implementation gate, and unjustified plan violation each prevent the corresponding downstream action.
- **SC-003**: The constrained-field fixture produces a traceable task; removing its citation produces a finding and zero analysis writes.
- **SC-004**: A convergence run adds only the expected tasks for actionable gaps, leaves the prior task list as an unchanged prefix, and writes zero bytes when nothing remains.
- **SC-005**: In all three helper implementations, paths-only fixtures make zero selection writes, rerunning plan setup makes zero changes to the existing plan, and task setup makes zero changes to the task file.
- **SC-006**: Each successful helper JSON fixture produces one parseable result with the documented fields; invalid prerequisite and template fixtures produce zero successful results.
- **SC-007**: Across all three direct creation variants, preview changes zero files, reuse leaves existing spec contents unchanged, and neither path changes the Git branch.

## Assumptions

- This documents core commands and their observable helper contracts, not helper internals, delivery formats, or workflow orchestration. [Project and Feature Selection](../044-project-feature-selection/spec.md) owns selection rules, and [Preset Runtime](../017-preset-runtime/spec.md) owns composition semantics. See the [agentic SDD reference](https://github.github.io/spec-kit/reference/agentic-sdd.html) and [workflow runtime baseline](../019-workflow-runtime/spec.md).
- Current command templates define the write boundary where older prose differs; the `constitution` command does not update template files.
