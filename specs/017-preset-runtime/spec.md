# Feature Specification: Agent Preset Runtime

**Feature Branch**: `feature-017-preset-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how presets are used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Resolve the project's effective artifact (Priority: P1)

A project member requests a template or script and receives the project-specific result.

**Why this priority**: Different combinations of installed presets must not make the result depend on installation order.

**Independent Test**: Resolve a shared artifact with a local override, two presets, an extension, and a core default; repeat with the override removed and a preset disabled.

**Acceptance Scenarios**:

1. **Given** eligible replacements in all layers, **When** the artifact is resolved, **Then** the project override wins, followed by enabled presets, eligible extensions, and core.
2. **Given** equally prioritized enabled presets, **When** both supply the same replacement, **Then** the earlier preset ID wins; disabled presets do not contribute.
3. **Given** a stack with a replacement base and compatible compositional layers, **When** the artifact is resolved, **Then** only the layers above the nearest replacement compose onto that base in precedence order.

### User Story 2 - Invoke a materialized preset command (Priority: P2)

A project member uses the effective customized command from the active agent's command or skill surface.

**Why this priority**: Runtime artifact resolution and previously delivered agent files can change at different times.

**Independent Test**: Install two overlapping presets in opposite orders in equivalent projects, then disable or reprioritize one and separately trigger reconciliation.

**Acceptance Scenarios**:

1. **Given** equivalent preset stacks and the same compatible active integration, **When** installation reconciles delivery, **Then** both projects expose the same effective command in the selected format.
2. **Given** an already delivered command, **When** a preset's enablement or priority changes, **Then** subsequent artifact resolution uses the new state but the existing agent file is not rewritten by that change alone.
3. **Given** a preset is removed or the project switches integrations, **When** reconciliation runs, **Then** surviving contributions supply the applicable delivered output; the generic integration does not register preset overrides.

### User Story 3 - Preserve an authored constitution (Priority: P3)

A project member adopts a preset without giving it permission to overwrite an authored constitution.

**Why this priority**: Generated agent customizations and project governance have different ownership rules.

**Independent Test**: Change the stack with automatic constitution sync off, then try guarded sync with both untouched generated and edited constitution copies.

**Acceptance Scenarios**:

1. **Given** default settings, **When** the preset stack changes, **Then** the constitution is not automatically rewritten.
2. **Given** opt-in sync and an authored or edited constitution, **When** the stack reconciles, **Then** the authored content is preserved.

### Edge Cases

- `replace-section` requires exactly one normalized Markdown heading match. Missing and ambiguous headings fail distinctly; neither falls back to an unchanged artifact.

- Templates and commands support replacement, prepend, append, wrap, and section replacement. Scripts support replacement and wrapping only.
- No replacement base means no composed result. A contributing wrapper without its required placeholder fails; an invalid lower section layer does not matter if a higher replacement cuts it off.
- A composed command retains the highest-priority available command metadata and inherits missing script and argument guidance from the base.
- Only projects with no initialization options use legacy detection for preset delivery; malformed options do not enable that fallback.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Resolve each requested artifact by name and kind independently using project override, enabled presets, eligible extensions, and core, in that order. Within the preset layer, lower priority wins and ID breaks ties.
- **FR-002**: Compose effective content only from the nearest replacement base and higher eligible layers; reject invalid contributing composition and never generate a usable command without a base.
- **FR-003**: Materialize preset commands and skills during delivery and reconciliation, not on each agent invocation. Respect the active integration's supported format and preserve the distinction between changing resolution state and regenerating files.
- **FR-004**: Resolve the constitution through its own lifecycle; opt-in synchronization MUST preserve authored changes.
- **FR-005 — Section replacement**: Allow `replace-section` for commands and templates, not executable scripts. Require a lowercase anchor selector without a leading `#`, and reject selectors on other strategies. Match headings in the artifact composed so far using the documented anchor rules, excluding headings in fenced code and initial metadata. Recognize a first heading or frontmatter after a leading UTF-8 BOM without removing the BOM from the composed document. Replace only the selected body, including subordinate sections, up to the next heading of the same or higher level or the end of the document. An empty replacement removes the body. Preserve the selected heading, surrounding text, and command frontmatter for section-only changes.
- **FR-006 — Section diagnostics**: Report `SECTION_NOT_FOUND` for zero matches and `SECTION_AMBIGUOUS` for multiple matches. Identify the preset, contribution, target artifact, selector, match count, and remediation; include candidate heading text and one-based line numbers for ambiguity. Do not return a successfully composed artifact.
- **FR-007 — Manifest validation**: Require a `preset.yml` mapping with `schema_version: "1.0"` and mapping sections `preset`, `requires`, and `provides`. Require string `id`, `name`, `version`, and `description`; validate the lowercase alphanumeric-and-hyphen ID and release version. Require a nonempty string `requires.speckit_version` and evaluate its constraint at compatibility checking. Require a nonempty template contribution list and validate each declared contribution's fields and allowed strategy.
- **FR-008 — Dependency declarations**: If present, `requires.extensions` MUST be a list of extension IDs or mappings with an ID and optional valid version constraint and boolean `required` flag. Reject malformed declarations with a field-specific diagnostic. A valid but unmet declaration does not install an extension or independently block preset installation.

### Key Entities

- **Preset layer**: A prioritized project customization for a named artifact.
- **Effective artifact**: The replacement or composition seen by a requester.
- **Materialized command**: The previously generated command or skill seen by the agent.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The priority, ID tie, and replacement-cutoff fixtures each produce the expected artifact regardless of install order.
- **SC-002**: A priority or enablement change alone rewrites zero materialized commands; reconciliation produces the expected surviving representation.
- **SC-003**: The authored constitution is unchanged in both the default and guarded-sync cases.
- **SC-004**: A unique selector changes only the expected body; an empty replacement removes that body; missing and duplicate selectors each return the expected diagnostic and no successful artifact.
- **SC-005**: A valid manifest with either dependency form is accepted without installing dependencies; invalid schema, compatibility, contribution, and dependency fixtures produce diagnostics rather than successful installs.

## Assumptions

- This describes the consumption of an existing stack, not preset management or dependency installation. See the [preset CLI baseline](../005-specify-preset/spec.md) and [preset authoring reference](../../docs/presets/api.md).
