# Feature Specification: Shipped Agent Context Extension

**Feature Branch**: `feature-030-agent-context-extension`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the shipped Agent Context extension command and hooks."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Point the agent at the active plan (Priority: P1)

A project member refreshes the agent's instructions so it can find the current plan rather than a newer but unrelated one.

**Why this priority**: Modification time alone cannot distinguish the current feature from another feature.

**Independent Test**: Create two plans, make the unselected plan newer, then exercise explicit, selected, fallback, and absent-plan cases.

**Acceptance Scenarios**:

1. **Given** an explicit plan path and an existing selected plan, **When** context is refreshed with that path, **Then** the managed instructions reference the explicit path.
2. **Given** an existing selected plan and a newer unrelated plan, **When** context is refreshed without an explicit path, **Then** the instructions reference the selected plan.
3. **Given** no usable selected plan, **When** context is refreshed, **Then** the most recently modified eligible plan under `specs/` is referenced, including nested feature layouts. If none exists, the instructions contain no plan path.

### User Story 2 - Refresh only managed instructions (Priority: P1)

A project member maintains the Spec Kit section in one or more agent instruction files without replacing handwritten instructions outside a complete marker pair.

**Why this priority**: Automated refresh should not own the whole context file.

**Independent Test**: Refresh a new file, a file without markers, and a file with handwritten text surrounding both markers. Repeat with an invalid target in the configured list.

**Acceptance Scenarios**:

1. **Given** configured targets and a complete marker pair, **When** context is refreshed twice with an unchanged plan, **Then** each target has one refreshed block and keeps the surrounding text.
2. **Given** an unsafe target path among otherwise valid targets, **When** context is refreshed, **Then** the command reports the invalid target before updating any context file.
3. **Given** no explicit targets and no target can be inferred, **When** context is refreshed, **Then** the command reports that there is nothing to update and writes no files.

### Edge Cases

- A target list with usable entries takes precedence over the single target. If neither supplies a target, the command tries the shipped default for the initialized integration.
- Targets must be project-relative without drive prefixes, backslashes, parent-traversal segments, or links that escape the project. A selected plan can be outside the project; it is a reference, not a write target.
- When only the start marker exists, refresh replaces from it through the end of the file. When only the end marker exists, refresh replaces through that marker and preserves the suffix.
- `after_specify` and `after_plan` are optional bindings; installing the extension does not make either refresh mandatory.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `speckit.agent-context.update`**: Resolve targets from the configured list, single target, or shipped default in that order. Report a no-op if none resolves and reject unsafe targets before writing.
- **FR-002**: Reference the explicit plan first, then the persisted feature's existing plan, then the newest eligible plan under `specs/`. Omit the path if no plan is available.
- **FR-003**: Create a missing target, append to an unmarked file, or replace the marked region using the configured markers (default `<!-- SPECKIT START -->` and `<!-- SPECKIT END -->`). Preserve text outside a complete marked region, subject to file-format normalization.
- **FR-004**: Support manual refresh and optional refresh after specification and planning.
- **FR-005 — Script parity**: The Bash, Windows PowerShell 5.1, and Python update helpers MUST agree on target and plan precedence, managed block updates, and no-op or rejection behavior. For a rejected target, each variant MUST report the failure before modifying any target.

### Key Entities

- **Context target**: Project-owned agent instruction file selected for refresh.
- **Managed section**: Marker-delimited Spec Kit instructions with an optional plan reference.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In conflicting-plan fixtures, the referenced path follows the stated precedence in every case.
- **SC-002**: Repeated refresh of a file with a valid marker pair retains one managed block and all surrounding handwritten instruction text.
- **SC-003**: A fixture containing any invalid target yields zero context-file updates.
- **SC-004**: Across all three script variants, the same valid inputs produce the same managed section, and the same invalid-target and unresolved-target fixtures produce no writes.

## Assumptions

- This baseline describes shipped refresh behavior, not how agents consume the instructions. See the [extension guide](../../extensions/agent-context/README.md) and [extension runtime baseline](../016-extension-runtime/spec.md).
