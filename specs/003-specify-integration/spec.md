# Feature Specification: `specify integration` command hierarchy

**Feature Branch**: `feature-003-specify-integration`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify integration` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Discover and install a coding agent integration (Priority: P1)

A project contributor finds an integration, checks its requirements and source, and installs it without unexpectedly changing the project's current default.

**Why this priority**: A contributor needs a usable integration and enough information to decide whether it belongs in the project.

**Independent Test**: In an initialized project, inspect the local list and controlled catalogs, then attempt built-in and external installations with different compatibility and trust decisions.

**Acceptance Scenarios**:

1. **Given** an initialized project with an installed default, **When** the contributor runs `list`, **Then** built-in and trusted installed integrations show their installed or default status, tool requirements, and multi-install safety; `list --catalog` also browses catalog entries.
2. **Given** active catalogs with current and historical records, **When** the contributor uses `search` with an optional query, tag, or author filter, or requests `info` and its `--versions` view, **Then** matching entries and the winning source are identifiable, historical records are shown as metadata only, and discovery-only sources are not presented as install sources.
3. **Given** two integrations declared safe to install alongside each other, **When** the contributor installs the second built-in integration, **Then** it is installed without replacing the current default. An unsafe combination is refused unless the contributor explicitly opts in.
4. **Given** a compatible current external release from an install-enabled catalog, **When** the contributor approves that package, **Then** installation can proceed. If they decline or no approval is available, the package is not downloaded or executed. A discovery-only source remains ineligible even with trust or force flags.
5. **Given** an attempted install with missing required tools, invalid setup options, or a setup failure, **When** the contributor runs `install`, **Then** the failure is reported and the previous project setup remains in place.

### User Story 2 - Set the default, maintain installed integrations, and check project health (Priority: P2)

A project maintainer changes the active agent, refreshes or removes integrations, and checks for missing or edited files without losing unrelated work.

**Why this priority**: Projects need to change agents and apply updates without treating all generated and user-edited files the same.

**Independent Test**: With two installed integrations, an edited managed file, and an enabled extension or preset, exercise `use`, both `switch` paths, `upgrade`, `uninstall`, and `status` against separate copies of the fixture state.

**Acceptance Scenarios**:

1. **Given** an installed target, **When** the maintainer runs `use` or `switch` to it, **Then** it becomes the default without removing other integrations, and enabled extension and preset contributions are registered for it. A plain switch to the current default does nothing.
   With `use`, customized shared templates stay intact unless the maintainer passes `--force`. If the shared infrastructure refresh fails, the command reports the failure without saving the new default or updating the initialization options.
2. **Given** an uninstalled target, **When** the maintainer switches to it, **Then** the previous default is replaced, other installed integrations remain, and the new target receives enabled extension and preset contributions. Shared customizations are preserved unless the applicable overwrite option is supplied.
3. **Given** an installed integration with edited managed files, **When** the maintainer requests `upgrade`, **Then** it reports the conflict and does not overwrite those edits without `--force`. A successful upgrade removes obsolete managed files and refreshes enabled extension and preset contributions only when the target is the default.
4. **Given** an installed integration with unmodified and edited manifest-tracked files, **When** the maintainer runs `uninstall`, **Then** the unmodified files are removed and edited files are preserved unless forced. If the default is removed, a remaining integration becomes the default and receives enabled contributions; if none remains, no replacement is installed.
5. **Given** a project with missing or edited managed files, **When** the maintainer runs `status` in human-readable or JSON mode, **Then** the report distinguishes those findings, reports default and installed integrations and shared-file health, leaves project files unchanged, and exits successfully for an OK or warning report but fails for an error report.
6. **Given** an upgrade or switch fails during managed setup, **When** the command reports the failure, **Then** it rolls back its own changes without undoing unrelated work and reports conflicts that prevent safe restoration.
7. **Given** valid state with no installed integrations, **When** the maintainer runs `status`, **Then** it reports `no-installed-integrations` as a warning and still checks the shared `speckit` manifest. The report exits `0` if there are no errors; a missing shared manifest still makes it exit `1`. An absent integration state file is an error, not an empty installation.
8. **Given** a recorded installed list that omits the declared default, **When** the maintainer runs `status --json`, **Then** it reports `default-integration-not-installed` as an error. The default appears in the effective installed list, but its manifest is checked only if the recorded list is empty. A nonempty recorded list with no declared default instead reports `default-integration-missing`. A non-list `installed_integrations` field produces an `installed-integrations-invalid` warning rather than either of those errors by itself.

### User Story 3 - Govern the integration catalog (Priority: P3)

A project administrator manages where contributors discover integrations and distinguishes reviewed install sources from discovery-only listings.

**Why this priority**: A catalog entry should help users find an integration without granting it permission to run.

**Independent Test**: Use controlled environment, project, user, and built-in catalog configurations to check precedence, add an HTTPS source, list sources, and remove a project source by its displayed index.

**Acceptance Scenarios**:

1. **Given** catalog configuration at several levels, **When** the administrator lists or uses the active catalog, **Then** environment configuration takes precedence over project, user, and built-in configuration in that order, and sources in the winning layer are ordered by numeric priority.
2. **Given** a new HTTPS catalog URL, **When** the administrator adds it with or without a name, **Then** it becomes a project source. Re-adding the same URL and name succeeds unchanged; a conflicting name or plain HTTP URL is rejected.
3. **Given** a mixture of project and fallback source configurations, **When** the administrator lists catalogs and removes a displayed project source by its zero-based index, **Then** only that project entry is removed. A missing or non-removable index is rejected.
4. **Given** an external catalog entry whose adapter is not installed, **When** a contributor browses it with catalog commands, `list --catalog`, `search`, or `info`, **Then** no adapter code is executed.

### User Story 4 - Start a built-in integration contribution (Priority: P3)

A Spec Kit contributor generates the starter files and test skeleton for a new built-in integration.

**Why this priority**: The authoring command makes it easier to start an integration without hand-creating the standard starter files.

**Independent Test**: Run `scaffold` in a Spec Kit source checkout fixture using a new key, then retry with the same key and from an ordinary initialized project.

**Acceptance Scenarios**:

1. **Given** the root of a Spec Kit source checkout and a valid unused key, **When** a contributor runs `scaffold`, **Then** it generates starter integration and test files for the selected type, reports their locations, and explains what remains before registration. The default type is Markdown; Skills, TOML, and YAML are also supported.
2. **Given** an invalid key, unsupported type, existing target file, or a directory that is not the Spec Kit source root, **When** a contributor attempts to scaffold, **Then** the command fails with a diagnostic without overwriting files.
3. **Given** a scaffold that writes the integration starter but cannot write its test starter, **When** the command reports the write failure and exits `1`, **Then** it attempts to remove the partial starter files and any empty integration directory it created. Cleanup is best effort and does not replace the original error.

### Edge Cases

- Project-scoped integration commands use the current directory or the project explicitly selected by `SPECIFY_INIT_DIR`. Relative overrides are resolved from the current directory. An invalid override fails without fallback, and the default lookup does not search ancestors.

- `search` validates `.specify/integration.json` before querying the catalog. Malformed JSON or invalid UTF-8 in that file is reported and exits `1`, even if the catalog is available.

- `upgrade` and `uninstall` target the default when the key is omitted. An upgrade without a generated-file manifest reports that there is nothing to upgrade and leaves the existing installation unchanged, even when forced.
- `switch` rejects new integration options for an already-installed target. For an uninstalled target, `--force` controls removal of edited outgoing files; overwriting shared customizations requires `--refresh-shared-infra`. For an installed target, either flag can refresh shared infrastructure.
- `use --force` can refresh customized shared templates even if the target is already the default.
- With `use` or when switching to a different, already-installed target, a missing or unreadable target manifest does not block activation or contribution registration; it only prevents refreshing that manifest's hashes. A missing manifest remains absent without a warning; an unreadable manifest is left intact and reported. If the manifest can be refreshed, previously edited files remain marked as modified.
- Manifest-tracked file protection is the default; integration-specific legacy or global cleanup can differ. Removing an integration's registered contributions does not uninstall the contributing extensions or presets.
- `status` reports modified managed files as warnings and missing managed files or missing or unreadable manifests as errors. In JSON, an unreadable manifest has `readable: false` and empty `missing_files` and `modified_files` arrays because its files were not checked.
- Copying project metadata does not transfer trust for external code. Missing, changed, or incompatible installed adapters fail explicitly; forced recovery does not bypass trust requirements for replacement code.
- Historical catalog versions are for inspection. There is no `integration install --version`, and an older catalog record is not an installation candidate.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify integration` MUST expose `install`, `uninstall`, `switch`, `upgrade`, `list`, `status`, `use`, `search`, `info`, and `scaffold`, plus `catalog list`, `catalog add`, and `catalog remove`. Commands that manage project state MUST require an initialized project; `scaffold` MUST target a Spec Kit source checkout instead.
- **FR-002**: `list` MUST distinguish available, installed, and default integrations and disclose declared tool requirements and multi-install safety. Catalog discovery MUST support query, tag, and author filters and provide source, policy, and advertised version details without executing external adapter code.
- **FR-003**: `install` MUST support built-in integrations and compatible current releases of eligible external adapters, honor supported setup choices, and preserve the existing default when adding another integration. It MUST refuse an unsafe multi-install combination unless the user explicitly overrides that guard. Installing an already-installed integration MUST exit `0` without changing files or the default, and point to `upgrade` for refreshing files or options and `use` for activating a non-default integration.
- **FR-004**: A new or replacement external adapter MUST come from an install-enabled catalog and be approved before download or execution. Approval MUST be local to the user and bound to the project, integration, and verified package; force MUST NOT bypass catalog policy or package trust.
- **FR-005**: `use` MUST change the default to an installed integration without removing others. `switch` MUST do the same for an installed target and replace only the previous default when the target is not installed. Both MUST register enabled extension and preset contributions for a newly selected default. Switching to the current default MUST succeed without changes unless `--force` or `--refresh-shared-infra` is supplied; either flag refreshes only shared infrastructure, without reinstalling the integration or re-registering contributions.
- **FR-006**: `upgrade` MUST refresh the requested installed integration or the default, report edited-file conflicts before overwriting unless explicitly authorized, and remove obsolete managed files. Only an upgrade of the active integration MUST refresh its enabled extension and preset contributions. A built-in upgrade that changes between command and skill layouts MUST fail before changing files if an installed preset affects that integration, even if the preset is disabled, or if the preset registry cannot be read.
- **FR-007**: `uninstall` MUST remove the requested integration or the default, preserve edited manifest-tracked files unless forced, and leave the contributing extensions and presets installed. Removing a non-default integration MUST leave the default unchanged. Removing the default MUST promote the first remaining integration in recorded installed order and reconcile enabled contributions for it. If none remains, the command MUST NOT install a replacement.
- **FR-008**: Failed managed lifecycle changes MUST report the failure and restore covered state they changed, without undoing unrelated changes. If competing edits prevent safe restoration, the command MUST report the conflict and retain recovery information. A built-in `upgrade` may proceed without rollback protection when the layout cannot be safely covered, such as for certain symlinked locations or when expected output locations cannot be determined. A later failure in that case can leave partial changes.
- **FR-009**: `status` MUST provide read-only human-readable and JSON reports covering installed and default integrations, multi-install safety, and the health of managed integration and shared files. Reports with status `ok` or `warning` MUST exit `0`; reports with status `error` MUST exit `1`. JSON MUST distinguish `recorded_installed_integrations`, the effective `installed_integrations`, and `manifest_checked_integrations`. If the recorded installed set cannot be evaluated, including when it is empty, `multi_install_safe` MUST be `null` rather than `false`.
- **FR-010**: `catalog list` MUST show the active source layer and mark removable project entries. `catalog add` MUST require HTTPS and make repeated identical additions harmless. `catalog remove` MUST accept a displayed zero-based project index and reject entries that cannot be removed.
- **FR-011**: Catalog discovery MUST use the first configured layer in environment, project, user, and built-in order; lower numeric priorities take precedence inside that layer. Discovery-only catalog entries MUST NOT supply new external installations.
- **FR-012**: `scaffold` MUST generate starter integration and test files for an unused valid key and a supported type without replacing existing files or automatically registering the new integration.

### Key Entities *(include if feature involves data)*

- **Integration**: A built-in or external adapter that supplies Spec Kit capabilities for a coding agent, with a unique key and declared setup requirements.
- **Project integration state**: The installed integrations, their setup choices, and the current default, which receives enabled extension and preset contributions.
- **Managed file**: A generated integration or shared project file whose recorded ownership and current contents govern lifecycle operations.
- **Catalog source and release**: A prioritized discovery source with an install policy, current release, and optional historical metadata.
- **External adapter approval**: User-local permission to run a verified adapter package for a particular integration and project.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In the five install-policy cases (safe built-in, unsafe without override, approved external, unapproved external, and discovery-only external), each attempt produces the expected installation decision, and an existing default remains unchanged when adding an integration.
- **SC-002**: In all three activation paths (`use`, switch to an installed target, switch to an uninstalled target), exactly the intended integration becomes the default and unrelated integrations remain installed.
- **SC-003**: In the edited-file upgrade, default uninstall, forced uninstall, and failed switch cases, the maintainer can account for which files and integration state were kept, changed, or restored.
- **SC-004**: Both status formats identify the same default and report the expected health outcome without modifying the project across OK, warning, and error fixtures.
- **SC-005**: Across the catalog fixtures, users can identify the source in effect and remove only a project entry; browsing performs no external adapter execution.
- **SC-006**: A valid scaffold creates two starter files in one invocation, and rerunning against the existing target leaves both files unchanged.

## Assumptions

- This is a baseline for the existing CLI hierarchy, not a proposal to change behavior. `specify init`, external adapter publishing, runtime event execution, and workflow dispatch are out of scope.
- Project lifecycle commands assume an initialized project. Built-in setup uses the installed Spec Kit distribution; remote catalog discovery and external package downloads depend on source availability.
- Catalog listing is not an endorsement. External adapters are executable code; users review packages before authorizing them. Acceptance scenarios can use controlled catalog and adapter fixtures instead of executing third-party packages.
