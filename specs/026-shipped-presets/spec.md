# Feature Specification: Shipped Presets

**Feature Branch**: `feature-026-shipped-presets`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the two presets shipped with Specify."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Choose a shorter SDD process with Lean (Priority: P1)

A project member opts into a shorter command set without changing the underlying workflow engine.

**Why this priority**: Lean intentionally replaces command behavior, not just its formatting.

**Independent Test**: Install Lean in a compatible project and run its five overridden commands on a small feature.

**Acceptance Scenarios**:

1. **Given** Lean wins resolution, **When** `specify` runs, **Then** it waits for a feature directory, records it as selected, and writes a concise spec there.
2. **Given** that selected feature, **When** `plan` and `tasks` run, **Then** they write a focused plan and dependency-ordered tasks in the same directory.
3. **Given** its task list, **When** `implement` runs, **Then** it runs tasks in order, marks completed ones, and halts on failure. A mixed request to Lean `constitution` defers non-governance work without doing it.

### User Story 2 - Materialize constitutional guidance selectively (Priority: P2)

A project member opts into synchronizing project-owned guidance without handing over ownership of authored content or package files.

**Why this priority**: The preset changes both automatic reconciliation and what the wrapped constitution command may write.

**Independent Test**: Install `constitution-sync` with an untouched generated constitution and again with an edited one, then run the wrapped command with package-managed and project-owned files present.

**Acceptance Scenarios**:

1. **Given** an untouched generated constitution or an edited one, **When** guarded reconciliation runs, **Then** the generated copy can refresh and the edited copy is preserved.
2. **Given** the wrapper contributes to the effective constitution command, **When** the command updates the constitution, **Then** it can align project-owned scaffolds and guidance and report updates, without hand-editing package-owned files or performing unrelated work.

### Edge Cases

- Lean does not provide overrides for `clarify`, `checklist`, `analyze`, or `converge`; their normal resolution remains in effect.
- The sync preset does not turn project copies into the source of truth for later phases. Stack precedence still determines which layers contribute.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Make `lean` and `constitution-sync` available as opt-in packaged presets without requiring a download of their package content.
- **FR-002**: Lean MUST replace only the five advertised commands: `specify`, `plan`, `tasks`, `implement`, and `constitution`. Its first four commands MUST use the explicitly selected feature across their streamlined handoffs, and its constitution command MUST defer unrelated delivery work.
- **FR-003**: `constitution-sync` MUST enable automatic seeding or refresh only where compatible with generated-content provenance, never automatically replacing authored changes.
- **FR-004**: The sync wrapper MUST retain the underlying constitution flow and add project-local propagation and impact reporting. It MUST NOT hand-edit package-managed artifacts or displace runtime reading of the live constitution.

### Key Entities

- **Lean command set**: Five replacement prompts with shorter deliverables.
- **Sync wrapper**: A propagation pass layered on the effective constitution command.
- **Provenance**: Evidence distinguishing unchanged generated content from authored content.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Lean contributes exactly five replacements, and its four delivery stages use one selected feature directory.
- **SC-002**: Guarded sync leaves the edited constitution unchanged; the propagation fixture makes zero direct edits to package-owned files.

## Assumptions

- This specifies shipped behavior, not general stack resolution. See the [preset runtime baseline](../017-preset-runtime/spec.md), [Lean guide](../../presets/lean/README.md), and [Constitution Sync guide](../../presets/constitution-sync/README.md).
