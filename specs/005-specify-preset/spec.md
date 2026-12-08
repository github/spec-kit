# Feature Specification: `specify preset` command hierarchy

**Feature Branch**: `feature-005-specify-preset`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specifiy preset` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Discover, install, and inspect a preset (Priority: P1)

A contributor selects a preset that adapts Spec Kit to their project, checks its source and releases, and verifies what was installed.

**Why this priority**: Contributors need to distinguish an installed preset from an available listing and a reviewed source from a discovery-only one.

**Independent Test**: Use an initialized project with bundled and local presets and controlled install-enabled and discovery-only catalogs.

**Acceptance Scenarios**:

1. **Given** several active catalogs, **When** a contributor runs `search` with or without a query and applies tag or author filters, **Then** they see matching entries, including discovery-only results, without granting permission to install those results by ID.
2. **Given** an installed or catalog-listed preset, **When** the contributor runs `info`, **Then** installed details take precedence over catalog details. The `--versions` view instead shows the winning catalog's advertised current and historical releases.
3. **Given** a valid preset, **When** the contributor runs `add` by ID, from a local development directory, or from an explicit archive URL, **Then** the selected source supplies the install. An unpinned ID selects a locally bundled preset first when available; otherwise it uses the winning install-enabled catalog's current release. Commands are registered for the active integration where supported; unmet extension dependencies are reported without installing them.
4. **Given** an exact version request, **When** the winning catalog advertises an eligible release whose package matches the requested identity and version and passes applicable integrity checks, **Then** that release is installed. If the release is absent, discovery-only, mismatched, or fails integrity checks, no lower-priority catalog is used and the release is not installed.
5. **Given** enabled and disabled installed presets, **When** the contributor uses `list` or installed `info` in JSON mode, **Then** they receive one installed inventory or detail result with the expected state and source; a failed lookup returns a structured error instead of successful data.

### User Story 2 - Maintain presets and understand their effects (Priority: P2)

A maintainer changes the active preset stack, checks what a command or template will resolve to, and replaces or removes presets with a clear understanding of the effect.

**Why this priority**: Changing precedence can alter project behavior, and a failed replacement can leave the old preset removed.

**Independent Test**: Install two fixture presets that contribute to the same name, inspect resolution before and after changing state or priority, and exercise removal and failed replacement.

**Acceptance Scenarios**:

1. **Given** two installed presets that contribute to the same name, **When** the maintainer changes priority or disables one, **Then** later resolution uses enabled presets in priority order, with preset ID breaking ties. Re-enabling restores eligibility. These state changes do not themselves regenerate previously delivered agent commands or skills.
2. **Given** a command, template, or fallback script with preset contributions, **When** the maintainer runs `resolve`, **Then** the command identifies the highest-priority layer and its source, and shows an effective composition chain when applicable. A project-local override takes precedence and identifies the preset layers it hides.
3. **Given** an installed preset with recorded outputs, **When** the maintainer removes it, **Then** the preset is no longer installed, its recorded outputs are cleaned up, and affected names are reconciled against the surviving stack.
4. **Given** an installed preset and a valid replacement, **When** the maintainer runs `update`, **Then** it removes the old installation and installs the replacement as enabled, using the supplied priority or the default of `10`.
5. **Given** an update with conflicting or empty source options, an invalid priority, or an unknown installed ID, **When** invoked, **Then** it fails before removing anything. If removal succeeds but replacement installation fails, the command reports that the old preset is gone and supplies a retry command; it does not restore the old preset.

### User Story 3 - Govern preset catalog sources (Priority: P3)

A project administrator decides which catalogs are visible, which may supply installs, and which take precedence when they advertise the same preset.

**Why this priority**: A team can share vetted install sources without treating public discovery as an endorsement.

**Independent Test**: Add and remove named HTTPS catalog fixtures, list their permissions, and compare results with and without a higher-priority configuration layer.

**Acceptance Scenarios**:

1. **Given** a new named HTTPS source, **When** an administrator runs `catalog add`, **Then** it is discovery-only unless installation is explicitly enabled, and `catalog list` reports its priority and permission. Re-adding identical settings succeeds unchanged; conflicting settings for that name fail.
2. **Given** a project catalog entry, **When** an administrator removes it by name, **Then** it no longer appears in the project configuration. A missing project entry produces an error.
   Removing the last project catalog reports that none remain and identifies the fallback order: environment override, user configuration, then built-in defaults.
3. **Given** multiple catalog configuration levels, **When** a catalog operation runs, **Then** it uses the first usable environment, project, user, or built-in level, in that order. Sources at that level are checked by priority, and a lower-priority source cannot override a winning discovery-only entry.

### Edge Cases

- `set-priority` repairs an invalid stored priority instead of taking the unchanged-value path, including a stored `true` when the requested priority is `1`. A repair triggers the usual constitution reconciliation; a valid same-value request does not.

- `search` can return matches from readable catalogs when another catalog has a recoverable fetch failure. If no catalog can be read because of such failures, it reports no matches and exits `0`. Invalid catalog configuration or a catalog validation error still produces an error and exit status `1`.

- `add` does not overwrite an already-installed preset and offers no `--force`. Exact-version selection applies only to ID-based catalog installs; `update` does not accept `--version`.
- `update` does not inspect the replacement before removing the old preset beyond its option and installed-ID checks. An explicit local or archive source can install a different preset ID. Local edits inside the removed preset directory are not carried forward.
- `resolve` accepts extensionless names with lowercase letters, digits, and hyphens, and dotted command names with nonempty segments. For a nondotted name, a template takes precedence over a script of the same name. A missing name is reported as not found, and invalid composition is diagnosed rather than presented as a valid result.
- `resolve` checks only layers that contribute to the effective composition. An invalid section replacement hidden by a winning project override does not fail inspection. When a composition chain is shown, it excludes layers below the effective replacement base and lists contributing layers from lowest to highest precedence.
- `info --json` is installed-only and cannot be combined with `--versions`. The latter does not make a discovery-only release installable.
- A catalog configuration without usable entries can fall through; malformed catalog configuration or invalid configured URLs or priorities produces an error.
- Direct archive downloads over 50 MiB fail before the preset is installed.
- With constitution synchronization enabled, applicable lifecycle operations reconcile the generated constitution against the resulting stack. `enable`, `disable`, and `set-priority` do not create a missing constitution; if reconciliation fails, they warn without failing the preset change. A failed replacement can leave the constitution reconciled without the removed preset, but hand edits remain protected by the generated-file guard.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: In an initialized Spec Kit project, the hierarchy MUST expose `list`, `add`, `remove`, `update`, `search`, `resolve`, `info`, `set-priority`, `enable`, and `disable`, plus `catalog list`, `catalog add`, and `catalog remove`. The project may be selected from the working directory or with `SPECIFY_INIT_DIR`.
- **FR-002**: `search` MUST support an optional query and tag and author filters. Human-readable `info` MUST prefer installed details; `info --versions` MUST show the current and historical releases advertised by the winning catalog.
- **FR-003**: `add` MUST support an ID, a local development directory, or an explicit archive URL. The installed preset MUST use priority `10` when `--priority` is omitted; an explicit priority MUST be a positive integer. Unpinned ID installs MUST prefer a bundled preset when available. Direct URL installs MUST bypass catalog lookup, require HTTPS except for loopback HTTP, and disclose failures without recording a successful install.
- **FR-004**: A version-pinned catalog install MUST use only the winning install-enabled entry, validate the incoming preset ID and version, and verify the required digest for historical releases. Discovery-only catalog entries MUST NOT supply an installation by ID.
- **FR-005**: Successful `add` MUST record the preset and register contributed commands for the active integration where supported. It MUST warn about unmet extension dependencies without installing them or failing solely because they are unmet.
- **FR-006**: `list` MUST include enabled and disabled installed presets, ordered by ascending priority and then preset ID. Successful JSON output MUST be one array for `list` or one installed-preset object for `info` on standard output. Both MUST include `id`, `name`, `description`, `version`, `author` (nullable), `priority`, `enabled`, and `source`. `source` MUST be `{"kind":"catalog","catalog":"<name>"}` for valid catalog provenance and `{"kind":"local"}` otherwise.
- **FR-007**: `enable` and `disable` MUST change eligibility for later resolution without uninstalling the preset, and repeating the current state MUST succeed unchanged. `set-priority` MUST require a positive integer, with lower values winning and preset ID breaking ties. Setting the same valid priority MUST succeed unchanged. A change in enablement or stored priority MUST trigger constitution reconciliation when synchronization is enabled. These operations MUST NOT regenerate already delivered commands or skills.
- **FR-008**: `resolve` MUST show the top layer's path and source for a valid name, report the effective composition chain when applicable, and identify preset layers hidden by a project override. It MUST NOT represent a contributing file as the composed output. A valid name with no match MUST report `not found` and exit `0`. Composition without a replacement base MUST warn without failing the inspection, except when a section validation error is reported; section validation errors MUST be written to standard error and exit `1`.
- **FR-009**: `remove` MUST delete the installed preset and reconcile affected recorded outputs against the surviving stack, including recorded outputs from previously active integrations where applicable.
- **FR-010**: `update` MUST validate the installed ID and basic options before removing the old preset, then use ordinary removal and installation behavior. A replacement failure after removal MUST report the loss of the previous installation and provide a retry command without claiming rollback.
- **FR-011**: Catalog commands MUST list active sources with priorities and installation permissions, add named HTTPS project sources with discovery-only permission by default, and remove project sources by name. Identical re-adds MUST be harmless; conflicting re-adds MUST fail.
- **FR-012**: Catalog selection MUST apply environment, project, user, and built-in configuration in precedence order and check sources within the selected level by ascending priority. Catalog priority MUST remain distinct from installed-preset resolution priority.
- **FR-013**: JSON `list` MUST report `commands`, `templates`, and `scripts` counts under `provides`. JSON `info` MUST instead return top-level arrays of those names in manifest declaration order, each with `name`, `description` (empty if absent), `source` as `{"layer":"preset","presetId":"<id>"}`, relative `sourcePath`, and `strategy` (default `replace`). The reported strategies include `replace`, `prepend`, `append`, `wrap`, and `replace-section` where valid for the contribution kind. For command and template entries with `replace-section`, the summary MUST report the strategy without the section selector.
- **FR-014**: In JSON mode, runtime failures MUST exit `1`, and usage failures with the raw `--json` option MUST preserve the usage exit status (normally `2`), including the combination with `info --versions`. Both MUST write one `{"error":"..."}` object to standard error and leave standard output empty.
- **FR-015 — Install filtering**: When copying a preset package, apply Git-style patterns from the package-root `.presetignore` and never copy the ignore file itself, even if a negation would include it. Accept UTF-8 with or without a byte-order mark and normalize pattern path separators. A child of an excluded directory stays excluded unless the directory is also re-included. Reject an invalid ignore file before the installer copies files or removes a destination during a forced install. This does not change `update`'s remove-before-install behavior.

### Key Entities *(include if feature involves data)*

- **Preset**: A package with an ID, version, source, enabled state, priority, and contributions.
- **Contribution**: A named command, template, or script supplied by a preset, with a strategy such as replacement or composition.
- **Catalog source**: A named source with a priority, install permission, and advertised current and historical releases.
- **Resolution result**: The winning contribution, its source, and the chain of layers used to compose the effective content, if any.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The four source fixtures (bundled, approved catalog, local directory, and explicit archive) each install the expected preset, while discovery-only and invalid version fixtures leave nothing installed.
- **SC-002**: For the priority, enablement, composition, and project-override fixtures, the maintainer can identify the winning source and distinguish a composed result from a single contributing file.
- **SC-003**: The replacement fixtures distinguish three outcomes: successful replacement, validation failure before removal, and failed replacement after removal with a usable retry instruction.
- **SC-004**: Across the catalog fixtures, the administrator can identify the active source and its permission, and no install is sourced from a lower-priority catalog when the winning entry forbids it.
- **SC-005**: Both structured inspection commands return a single usable result on success and a single usable error on failure, without human-readable output mixed into the data.
- **SC-006**: A valid ignore fixture omits the ignore file and excluded paths. An invalid file prevents installation without adding preset contributions; if `update` already removed the old preset, it reports the failed replacement rather than promising restoration.

## Assumptions

- This specifies existing CLI behavior, not a redesign. Preset authoring and publishing, the separate `artifact` hierarchy, and preset installation through `init` or bundles are out of scope.
- Community catalog submissions are checked for metadata and form, not audited for code safety. Users must vet third-party presets before installing or using them.
- Acceptance cases use controlled sources. Bundled and local sources do not require internet access; remote catalog discovery and archives depend on source availability.
