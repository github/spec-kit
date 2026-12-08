# Feature Specification: `specify artifact` command hierarchy

**Feature Branch**: `feature-006-specify-artifact`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specific artifact` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Inventory what a project exposes (Priority: P1)

A maintainer or automation caller sees which commands, templates, scripts, and hooks Spec Kit exposes without changing the project.

**Why this priority**: A complete inventory is the starting point for understanding project customization.

**Independent Test**: List artifacts in a fixture project with untouched built-ins, a preset, an extension, a local override, and generated agent skills.

**Acceptance Scenarios**:

1. **Given** an initialized project, **When** the caller runs `artifact list --json`, **Then** one JSON array contains one row per visible kind and name, including built-ins without overrides but excluding generated agent skills. Commands, templates, and scripts are grouped in that order and sorted by name; hooks follow, ordered by event and first declaration priority.
2. **Given** several layers for a named artifact, **When** the caller inspects its inventory row, **Then** the row includes a round-trip ID, name, kind, the highest-precedence layer's available description, and its full stack. If no layer supplies a description, the row uses an empty string.
3. **Given** an invocation outside the intended project, **When** the caller sets `SPECIFY_INIT_DIR` to a valid project and lists artifacts, **Then** the inventory describes the selected project without changing its files.

### User Story 2 - Explain how one artifact is resolved (Priority: P2)

A maintainer traces why a particular definition is selected, which other layers contribute, and whether a declared hook is registered.

**Why this priority**: Seeing only the winning file does not explain composition or why a hook is visible but inactive.

**Independent Test**: Inspect one artifact by its inventory ID and by name; repeat for a collision between kinds, a composed artifact, and an event-command pair declared by two extensions.

**Acceptance Scenarios**:

1. **Given** an inventory row, **When** the caller passes its `id` to `artifact info --json`, **Then** the command returns one object matching that row. A bare name returns the same result if unique, and `--kind` can disambiguate a shared name. Conflicting kind selectors fail rather than selecting another artifact.
   A project override that resolves as both a command and a template appears under both kind-qualified IDs even without underlying definitions. Either ID selects its own row; the bare name is ambiguous.
2. **Given** a command, template, or script with several layers, **When** the caller inspects its stack, **Then** the highest-precedence layer appears first and is the only active layer. Layers below the first replacement are hidden; a lower layer retained by composition is not hidden just because it is inactive.
3. **Given** several declarations for the same hook event and target, **When** the caller inspects the hook, **Then** one artifact groups the declarations in priority order, with none marked hidden. Each enabled runtime binding marks its matching declaration active, and the artifact is registered if any declaration is active. Conditions are not evaluated.
4. **Given** a hook whose event or target includes reserved characters, **When** the caller copies its inventory ID into `info`, **Then** the encoded ID selects the same hook while the event and target fields retain their original values.

### User Story 3 - Trace a stack entry to its effective declaration (Priority: P3)

A maintainer follows a stack entry to the declaration Spec Kit actually uses, without having to infer it from the authored file.

**Why this priority**: The effective declaration can differ from the source text after normalization and default values are applied.

**Independent Test**: Look up manifest-backed preset and extension contributions and compare them with an override or a contribution lacking a declaration.

**Acceptance Scenarios**:

1. **Given** a manifest-backed preset or extension stack entry, **When** the caller passes its `lookupId` to `artifact lookup --json`, **Then** the result identifies the installed provider, gives the manifest and source paths where applicable, and contains the effective validated declaration, including applicable normalization and defaults.
2. **Given** a built-in stack entry, a project override, or a convention-only contribution, **When** the caller inspects its provenance, **Then** a built-in entry has no lookup ID, and an override or convention-only lookup does not return a manifest declaration.
3. **Given** a malformed lookup ID, a missing declaration, or a project that cannot be inspected, **When** the caller runs the applicable command with valid usage, **Then** it fails with one JSON error on standard error and no success data on standard output.

### Edge Cases

- `id` identifies the artifact across all layers and is accepted by `info`; `lookupId` identifies a specific contribution and is used by `lookup`. Contribution identifiers use the installed provider ID, which can differ from the ID declared in its manifest.
- For a command, template, or script, `active` describes selection, not successful content validation or composition. `active` and `hidden` are independent.
- Hooks still appear as unregistered when eligible declarations exist but runtime configuration is missing, malformed, or unreadable. Registry-disabled extensions and invalid individual extension manifests are not included by the resolver.
- Built-in and synthetic layers can have null source paths. Missing files or unreadable resolution state must not be confused with a valid empty inventory.
- A corrupt extension registry causes `list --json` and `info --json` to exit `1` with `{"error":"artifact resolution failed"}` on standard error and no standard output.
- If a resolved `lookup` declaration cannot be represented as valid UTF-8 JSON, the command exits `1` with `{"error":"artifact resolution failed"}` on standard error and no partial result on standard output.
- `lookup --json` validates project file policy before loading installed integrations or inspecting the artifact catalog. Even with a valid contribution ID, invalid project policy results in exit `1`, one JSON error on standard error identifying the policy problem, and no standard output.
- Omitting `--json`, passing an invalid `--kind`, or supplying other invalid CLI usage returns a usage error rather than a runtime JSON error.
- With `--json`, `info --kind` rejects an unsupported kind before resolving the project, writes a plain-text diagnostic to standard error, and exits `2`.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify artifact` MUST expose `list`, `info`, and `lookup`. All three MUST inspect the selected Spec Kit project without modifying it, and MUST require `--json` for normal execution.
- **FR-002**: `list` MUST return one row per visible kind and logical name, covering commands, templates, scripts, and hooks. It MUST include unmodified built-ins, exclude generated integration skills as a separate artifact family, and order rows as specified in the inventory acceptance scenario.
- **FR-003**: Each inventory row MUST include a stable artifact ID, name, kind, description, and stack. The description MUST come from the highest-precedence layer that supplies one, or be empty when none does. `info` MUST return the matching row by ID or unambiguous name, accept a kind filter, and reject ambiguous names and conflicting selectors.
- **FR-004**: A command, template, or script stack MUST show every discovered layer in resolution order. Its `strategy` MUST distinguish `replace`, `wrap`, `prepend`, `append`, and `replace-section`. Entries MUST include nullable `layer`, `sourceId`, `presetId`, `presetName`, `manifestPath`, `lookupId`, and `sourcePath` fields; unavailable provenance is `null`. Non-null `manifestPath` and `sourcePath` MUST be relative to the project root and use forward slashes. An active preset or extension command MUST prefer its existing tracked agent command or skill as `sourcePath`; if none is found, it uses the installed package source when available. Only the top layer is active, and only layers below the first replacement are hidden. The stack MUST NOT imply that content or composition has been validated.
- **FR-005**: A hook row MUST group declarations by event and target and use an ID that preserves their round trip even when the names contain reserved characters. Its stack MUST be ordered by declaration priority with a deterministic tie order and report enabled bindings rather than evaluated conditions. Each stack entry MUST have `strategy: "additive"` and `sourcePath: null`, and report the declaration's `priority` and `optional` values.
- **FR-006**: `lookup` MUST return a manifest-backed preset or extension's effective validated declaration in `contribution`, with `layer`, `sourceId`, `kind`, `name`, `manifestPath`, and `sourcePath`. The result's `id` MUST echo the input `lookupId`, not the inventory row's ID. It MUST reject identifiers with no corresponding declaration and MUST NOT present authored manifest text as the effective declaration. When both the project and the supplied contribution ID are invalid, it MUST report the project error first.
- **FR-007**: Successful `list` MUST write one JSON array to standard output; successful `info` and `lookup` MUST each write one object. Runtime failures MUST return exit status `1` with one `{"error":"..."}` object on standard error and no standard output. Usage errors MUST return exit status `2` with a plain-text diagnostic on standard error.

### Key Entities *(include if feature involves data)*

- **Artifact**: A command, template, script, or hook with a logical name, kind, stable ID, description, and composition stack.
- **Stack layer**: A built-in, project, preset, or extension contribution with a strategy, state, and applicable provenance.
- **Hook declaration and binding**: A declared event-target pair and the corresponding runtime registration, if enabled.
- **Contribution lookup result**: The installed provider and validated declaration associated with a manifest-backed stack entry.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The inventory fixture lists each expected kind-name pair exactly once, includes every untouched built-in expected by the fixture, and lists zero generated skills as artifacts.
- **SC-002**: Every inventory ID in the round-trip fixture returns the same row in detail view, including the hook whose event and target contain reserved characters.
- **SC-003**: In the composition, replacement, and hook-registration fixtures, the maintainer can distinguish active, hidden, contributing, and declared-but-unregistered entries using the reported stack alone.
- **SC-004**: Both manifest-backed provider fixtures return the expected effective declaration; none of the project-only, convention-only, or unknown identifiers yields a false match.
- **SC-005**: All three commands produce exactly one structured result on success, no success output on failure, and no change to fixture project files.

## Assumptions

- This specifies the existing CLI hierarchy, not a redesign. Artifact execution, rendering composed output, `specify preset resolve`, and MCP transport are out of scope.
- Inspection uses the selected project's local assets and registration state. It requires no network access and does not execute artifacts or evaluate hook conditions.
