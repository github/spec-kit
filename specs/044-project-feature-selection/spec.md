# Feature Specification: Project and Feature Selection

**Feature Branch**: `feature-044-project-feature-selection`
**Created**: 2026-12-08
**Status**: Draft
**Input**: Baseline project and feature selection across Specify and the shipped SDD helpers.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Select the intended project (Priority: P1)

A contributor can direct an operation to a particular project without unintentionally using the calling directory.

**Why this priority**: A silent fallback can apply an operation to a different checkout.

**Independent Test**: Invoke a project-scoped command and a core helper from a nested directory, with and without a valid or invalid explicit override.

**Acceptance Scenarios**:

1. **Given** an explicit project override, **When** a project-scoped caller resolves it, **Then** it uses that project or fails without falling back.
2. **Given** no override and a nested current directory, **When** comparing ordinary project-scoped CLI resolution with core helper resolution, **Then** the CLI requires a project in the current directory and the helper searches upward for its project marker.

### User Story 2 - Select an independent feature directory (Priority: P1)

A contributor can use a feature directory inside or outside a project while keeping that project's command and configuration context.

**Why this priority**: The project and feature identify different inputs to the same operation.

**Independent Test**: Compare an explicit feature path, a persisted feature path, and a label-only invocation.

**Acceptance Scenarios**:

1. **Given** a persisted selection and an explicit feature path, **When** a core helper resolves its feature, **Then** it uses the explicit path, including a valid path outside the project.
2. **Given** only an explicit feature label and no directory selection, **When** a helper needs the feature directory, **Then** it fails rather than inferring one from the label or Git.

### User Story 3 - Resolve paths without changing shared selection (Priority: P2)

A contributor or orchestrator can inspect a different feature without changing the feature selected for later operations.

**Why this priority**: A read or isolated task must not overwrite another invocation's selection.

**Independent Test**: Start with a recorded feature and invoke paths-only and no-persist modes with a different explicit feature path.

**Acceptance Scenarios**:

1. **Given** either non-persisting mode, **When** the helper returns paths for an override, **Then** the existing selection record remains byte-for-byte unchanged.
2. **Given** an explicit override with persistence enabled, **When** selection is recorded, **Then** a later invocation without an override resolves that feature.

### Edge Cases

- Empty overrides are unset. Invalid explicit project overrides do not fall back to another project.
- Missing, unreadable, malformed, or empty feature records cannot supply a selection without an explicit override.
- Resolving a feature path is not validating the directory or its contents; individual callers decide whether the path must already exist.
- Project paths through aliases can have different reported spellings across variants. The same spelling is not a parity requirement.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Explicit project selection**: For callers that honor `SPECIFY_INIT_DIR`, resolve relative values against the current directory and require an existing project root containing `.specify/`. Report an invalid explicit override without falling back. CLI callers apply project policy validation; `init` uses its own explicit destination rather than this override.
- **FR-002 — Default project selection**: Without an override, ordinary project-scoped CLI operations use the current directory, not an ancestor search. Projectless commands may permit a current directory without a project. Core helpers first search the current directory and its ancestors for the nearest `.specify` directory, then use their script-location fallback. The Python helper searches ancestors of its supplied script location before the installed-layout fallback and uses the current directory if no script location was supplied.
- **FR-003 — Feature path precedence**: After project selection, use nonempty `SPECIFY_FEATURE_DIRECTORY` before `.specify/feature.json`'s nonempty string `feature_directory`. Resolve relative paths against the project root and accept absolute or relative selections outside it. Report a missing or unusable selection rather than guessing a directory.
- **FR-004 — Selection record**: When persistence is enabled, store the explicit selection in the selected project's `.specify/feature.json`. Preserve relative selections as entered, represent absolute paths under the project root as relative paths, and retain external absolute paths. Do not rewrite an unchanged record. Paths-only mode, an explicit no-persist request, or `SPECIFY_FEATURE_NO_PERSIST=1` or `true` must prevent selection writes.
- **FR-005 — Feature label**: Treat `SPECIFY_FEATURE` as a label, not a directory selector. For resolved feature paths, report that label when present and otherwise use the feature directory basename. Core resolution does not infer feature state from Git or create or switch branches.
- **FR-006 — Observable parity**: Keep these precedence, persistence, and failure outcomes consistent across Bash, Windows PowerShell 5.1, and Python where their entry points support the same operation. Leave operation-specific validation and output shape to the owning command or helper.

### Key Entities

- **Project root**: The directory that supplies project configuration and command context.
- **Feature directory**: The independently selected location of feature artifacts.
- **Selection record**: The persisted feature directory for later invocations.
- **Feature label**: The reported identifier, independent of directory selection.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In override and nested-directory fixtures, each caller selects its documented root; an invalid explicit override selects zero fallback projects.
- **SC-002**: Explicit, persisted, external, and label-only fixtures produce the expected directory or error across the three core helper variants.
- **SC-003**: Each no-persist fixture makes zero selection writes. A successful persisted override is selected by the next invocation without an override.

## Assumptions

- The [environment variable reference](https://github.github.io/spec-kit/overview/core.html#environment-variables) is the delivered guidance. [FileHelper](../013-file-helper-access/spec.md) owns access rules after selection, [Specify Init](../001-specify-init/spec.md) owns initialization targets, and [Core SDD](../023-core-sdd-commands/spec.md) owns helper output and artifact validation.
