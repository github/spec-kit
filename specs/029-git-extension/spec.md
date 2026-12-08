# Feature Specification: Shipped Git Extension

**Feature Branch**: `feature-029-git-extension`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the shipped Git extension commands and hooks."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Initialize and name feature branches (Priority: P1)

A project member uses Git setup and branching without making the Git branch the feature artifact selector.

**Why this priority**: Branch creation is optional to core Spec Kit, and explicit branch names must not be rewritten.

**Independent Test**: Initialize a disposable directory, repeat inside the resulting repository, and create generated and explicitly named branches.

**Acceptance Scenarios**:

1. **Given** Git and a new project, **When** `git.initialize` runs, **Then** it initializes the repository with its configured initial commit message; rerunning inside a repository skips initialization.
2. **Given** an explicit branch name and conflicting numbering settings, **When** `git.feature` runs, **Then** it uses the exact explicit name and reports the branch and feature number or label without choosing the spec directory.
3. **Given** no explicit name, **When** the command creates a branch, **Then** it follows configured numbering and the validated namespace template or default branch shape.

### User Story 2 - Check context and commit only when enabled (Priority: P2)

A project member checks branch and remote information and controls whether hooks commit outstanding changes.

**Why this priority**: Inspection is read-only, and an optional commit hook is not blanket permission to commit.

**Independent Test**: Validate a namespaced branch, examine a non-GitHub remote, and compare enabled and disabled commit events against a disposable repository.

**Acceptance Scenarios**:

1. **Given** a namespaced numbered feature branch and no matching spec directory, **When** `git.validate` runs, **Then** it recognizes the branch and separately warns about the absent directory.
2. **Given** a non-GitHub origin, **When** `git.remote` runs, **Then** it reports the remote without classifying it as GitHub.
3. **Given** dirty work and an event-specific opt-out that overrides a global opt-in, **When** `git.commit` runs, **Then** it skips. A configured eligible event can stage and commit work with the selected message style.

### Edge Cases

- Without Git or a repository, branch creation and remote lookup warn and skip. Validation can check `SPECIFY_FEATURE` if set; otherwise it skips.
- Branch validation reads the final path segment and recognizes a prefix of at least three digits or a timestamp; namespace segments do not change the corresponding spec prefix check.
- Branch numbering prefers extension configuration, then current initialization numbering, then legacy initialization numbering, then sequential. An explicit `GIT_BRANCH_NAME` bypasses generation.
- Git initialization and feature creation are declared automatic before constitution and specify respectively; commit bindings are optional. Commit skips by default and skips a clean repository.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `git.initialize`**: Initialize Git when available and not already in a repository, observe the configured initial commit message, and report a skip instead of reinitializing.
- **FR-002 — `git.feature`**: Create or select the branch using exact override or configured naming rules and report `BRANCH_NAME` and `FEATURE_NUM` without selecting or creating the feature spec directory.
- **FR-003 — `git.validate`**: Check feature naming and report the presence of a corresponding directory independently; use the documented non-Git fallback without modifying branch or artifacts.
- **FR-004 — `git.remote`**: Inspect `origin`, report only genuine `github.com` origins as GitHub, and degrade without Git or a remote.
- **FR-005 — `git.commit`**: Use the triggering event's setting before the default; skip when disabled or clean. When enabled, stage outstanding changes and use the configured fixed or generated conventional message, treating message content as data.
- **FR-006 — Script parity**: The Bash, Windows PowerShell 5.1, and Python helpers for initialization, branch creation, and auto-commit MUST agree on their supported outcomes, skip and failure behavior, and Git write boundaries. Branch creation MUST expose the same `BRANCH_NAME` and `FEATURE_NUM` fields in JSON. For supported initialization and auto-commit scalars in `git-config.yml`, ignore trailing YAML comments while preserving `#` inside quoted text or within an unquoted value when not preceded by whitespace.

### Key Entities

- **Feature branch**: Git branch identity, independent of selected feature artifacts.
- **Remote**: The configured `origin` and its recognized host.
- **Commit policy**: The default and event-specific choices for staging and commits.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Explicit naming changes zero characters of a valid requested name, and branch commands make zero feature-selector writes.
- **SC-002**: Branch and origin inspection make zero Git writes; a disabled or clean commit fixture creates zero commits.
- **SC-003**: Each of the five commands has an observable outcome under its configured prerequisites.
- **SC-004**: A branch-name override, an already initialized repository, and a disabled commit event produce equivalent results and Git state across all three script variants.

## Assumptions

- This documents shipped Git behavior, not core feature selection. See the [Git extension guide](../../extensions/git/README.md) and [core SDD commands baseline](../023-core-sdd-commands/spec.md).
