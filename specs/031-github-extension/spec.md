# Feature Specification: Shipped GitHub Extension

**Feature Branch**: `feature-031-github-extension`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the shipped GitHub extension command for publishing feature tasks as issues."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Publish the selected feature's tasks to its repository (Priority: P1)

A project member turns a feature task list into issues in the repository configured as the project's GitHub origin.

**Why this priority**: Tasks should be published to the expected repository without guessing from the checkout name or another remote.

**Independent Test**: Use a fixture with an explicit feature selection, a plan and task list, and a stubbed issue service. Compare GitHub, non-GitHub, and absent origins.

**Acceptance Scenarios**:

1. **Given** a selected feature with a plan and tasks and a GitHub origin, **When** `speckit.github.taskstoissues` runs, **Then** it processes the feature's tasks in list order against the repository identified by that origin.
2. **Given** a missing plan or task list, **When** conversion starts, **Then** it reports the missing prerequisite without creating issues.
3. **Given** a missing or non-GitHub origin, **When** conversion checks the target, **Then** it stops without creating issues in any repository.

### User Story 2 - Rerun conversion without duplicating tracked tasks (Priority: P1)

A project member reruns conversion and sees which tasks were skipped because an issue already exists.

**Why this priority**: Previously published tasks should not generate duplicates, even if their issues are closed or appear on later pages.

**Independent Test**: Supply multiple issue pages with open and closed matches, including `T1000` alongside an unmatched `T100`, then repeat conversion after the first run.

**Acceptance Scenarios**:

1. **Given** existing issue titles with exact task IDs on different pages, **When** conversion checks for duplicates, **Then** it skips and reports those tasks regardless of issue state.
2. **Given** only an existing issue titled `T1000: Longer ID`, **When** the list also contains `T100`, **Then** `T100` remains eligible for creation.
3. **Given** an unmatched task with checkbox, parallel, or user-story annotations, **When** it is published, **Then** its title contains one task ID followed by a colon and the description, with none of those annotations.

### Edge Cases

- `spec.md` is not a prerequisite if the selected feature already has `plan.md` and `tasks.md`.
- The explicit feature-directory override takes precedence over the persisted selection and is persisted unless persistence is disabled. No branch-name fallback selects the task list.
- IDs have at least three digits and match whole tokens in issue titles; `ST001` does not count as `T001`. Lookup stops when all IDs match or no pages remain.
- `before_taskstoissues` and `after_taskstoissues` are consumer hook points. The extension itself does not register callbacks for them.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `speckit.github.taskstoissues`**: Resolve the selected feature's absolute task path and require both its plan and its task list before issue creation.
- **FR-002**: Use the repository identified by the GitHub `origin` for issue lookup and creation. Stop before issue operations if `origin` is absent or is not a GitHub URL.
- **FR-003**: Before creation, check both open and closed issues across pages for whole task-ID tokens. Stop lookup when all IDs are matched or the issue pages are exhausted.
- **FR-004**: Report already-matched tasks as skipped. Create issues only for unmatched tasks, in task-list order, with titles in the form `T001: description` and task-list annotations removed.
- **FR-005**: Expose before and after conversion hook points using the shared command-hook conventions.
- **FR-006 — Task resolver**: In Bash, Windows PowerShell 5.1, and Python, return `FEATURE_DIR` and `TASKS` as absolute paths and `AVAILABLE_DOCS` as an ordered list of present optional inputs followed by `tasks.md`. On missing prerequisites, fail without emitting a successful result. The resolver itself MUST NOT contact GitHub.

### Key Entities

- **Selected task list**: The active feature's ordered tasks, each identified by its task ID.
- **Destination repository**: The repository identified by the project's GitHub `origin`.
- **Existing issue match**: An issue title in the destination repository containing a whole task ID.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Missing prerequisites or a missing or non-GitHub origin result in zero issue writes; a valid conversion writes to exactly one repository, the origin.
- **SC-002**: A rerun with all task IDs present in existing issue titles creates zero new issues and reports every matched task as skipped.
- **SC-003**: Each published task has exactly one canonical ID prefix, with distinct IDs such as `T100` and `T1000` handled independently.
- **SC-004**: Each resolver variant returns the same three JSON fields and document order for the same inputs, and emits no successful result when the plan or task list is absent.

## Assumptions

- Issue operations require the GitHub tools and access to the resolved repository. Dependency order comes from the task list; this baseline does not promise separate issue dependency links. See the [extension guide](../../extensions/github/README.md) and [extension runtime baseline](../016-extension-runtime/spec.md).
