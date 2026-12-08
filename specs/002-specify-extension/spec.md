# Feature Specification: `specify extension` command hierarchy

**Feature Branch**: `feature-002-specify-extension`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify extension` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Discover, inspect, and install an extension (Priority: P1)

A project contributor finds an extension, checks what it provides and where it comes from, then installs a release from a source they trust.

**Why this priority**: Discovery is only useful if the contributor can make an informed installation decision.

**Independent Test**: Use an initialized project and a catalog fixture with installable and discovery-only entries. Search, inspect both entries, and attempt an installation from each.

**Acceptance Scenarios**:

1. **Given** several active catalogs, **When** a contributor runs `search` with or without a query and applies the tag, author, or verified filter, **Then** they see matching catalog entries, their sources, and whether they can be installed from those sources.
2. **Given** a matching catalog entry, **When** the contributor runs `info` or asks for advertised versions, **Then** they see the available details or versions for the winning entry; for a discovery-only entry, candidate archive information is not presented as an approved install source.
3. **Given** a valid bundled extension, a local development directory, or an install-enabled catalog entry, **When** the contributor uses the corresponding `add` mode, **Then** the extension is recorded as installed and any contributed commands or skills are made available to the active integration where applicable. Bundled and local sources require no internet access.
4. **Given** a requested exact catalog version, **When** the winning entry advertises it and the package matches the requested identity and version, **Then** that release is installed. If the version is absent from the winning entry or the package does not match, setup refuses it without using another catalog's copy.
5. **Given** an entry found only in a discovery-only catalog, **When** the contributor attempts a catalog install, **Then** no installation occurs. If they instead supply a direct archive URL, the command warns that this bypasses catalog trust and does not proceed without confirmation.
6. **Given** an installed extension, **When** the contributor inspects `list` or `info`, **Then** the output reflects the installed version and state. Structured output lists only installed extensions, supports a single installed extension's details, and separates errors from successful data.

### User Story 2 - Maintain installed extensions without losing project work (Priority: P2)

A maintainer changes the active extensions, resolves overlapping contributions, updates releases, and removes extensions while retaining project configuration when needed.

**Why this priority**: Projects need to be able to maintain their extensions after installation without rebuilding the project.

**Independent Test**: Install two fixture extensions and exercise disable, enable, priority, update, and removal operations without changing the catalog configuration.

**Acceptance Scenarios**:

1. **Given** an enabled extension, **When** the maintainer disables it, **Then** it remains installed but is excluded from managed artifact resolution and its declarative hooks are disabled; re-enabling makes it eligible again. If native event refresh fails, the maintainer sees a warning.
   Enabling a disabled extension also attempts to create missing configuration files without replacing existing ones. Configuration scaffolding failures are reported without failing enablement. Requesting the current state reports it and exits `0` without changing registry or hook state, refreshing native events, or retrying configuration scaffolding.
2. **Given** two enabled extensions contributing the same template or script, **When** the maintainer changes their priorities, **Then** the lower number takes precedence, with extension ID breaking ties. A conflicting command or alias rejected during installation is not made valid by changing priorities.
3. **Given** one or more installed extensions with newer releases, **When** the maintainer runs `update` with a name or no name, **Then** it checks the selected extension or all installed extensions, respectively, and reports the outcomes. Bundled releases update from the installed Spec Kit distribution; a newer bundled release not shipped with that distribution requires upgrading Spec Kit first.
4. **Given** an installed extension and an incoming update that fails validation or installation, **When** the maintainer runs `update`, **Then** the failure is reported and the previous installation remains in place or is restored; it is not reported as updated.
5. **Given** an installed extension with configuration, **When** the maintainer runs `remove`, **Then** declining confirmation exits `0` and leaves the extension and its configuration unchanged. Confirming (or explicitly skipping confirmation) removes it and backs up its configuration by default; requesting configuration retention leaves the configuration in place.

### User Story 3 - Govern the project's catalog sources (Priority: P3)

A project administrator decides which catalogs are visible to contributors, which may supply installs, and which take precedence when entries overlap.

**Why this priority**: Teams can share reviewed install sources without turning public discovery into permission to install.

**Independent Test**: Add two named catalogs with different permissions and priorities, list them, and remove the last project-specific entry.

**Acceptance Scenarios**:

1. **Given** a catalog URL and a unique name, **When** the administrator adds it, **Then** it is discovery-only unless installation is explicitly allowed. Listing active catalogs shows source, priority, and install permission.
2. **Given** a catalog already configured under that name, **When** an administrator adds the identical definition again, **Then** the command succeeds without changing it; the same name with different settings is rejected.
3. **Given** a usable project catalog configuration and a lower-precedence fallback, **When** the administrator removes the last project catalog, **Then** the project override is removed and the next applicable source is used. Removing a name that is not defined in the project configuration fails with an explanation.
4. **Given** several possible catalog configurations, **When** a catalog-backed operation resolves sources, **Then** an environment override takes precedence over project configuration, then user configuration, then built-in defaults. An invalid selected configuration fails rather than silently switching to a different source.

### Edge Cases

- `list --json` orders installed extensions by ascending effective priority, then by extension ID. The text list follows registry order.

- Extension commands use the current directory or the project explicitly selected by `SPECIFY_INIT_DIR`. Relative overrides are resolved from the current directory. An invalid override fails without fallback, and running from a subdirectory without an override does not search ancestors.

- A local `add --dev` can succeed even if configuration templates cannot be scaffolded; it warns that configuration may still be required. `update` skips a catalog entry with no advertised version, warns, and leaves the installed release unchanged without treating that skip as a failure.

- `set-priority` exits `0` without changing the registry when the stored positive integer already matches. It repairs invalid stored priorities instead of treating them as unchanged, including a stored `true` when the requested priority is `1`.

- `list --available` and `list --all` still list installed extensions; `search` is the command for catalog discovery. `info --json` and `info --versions` cannot be combined.
- Installed extension lookup prefers an ID, then a unique display-name match, case-insensitively. An ambiguous name fails rather than picking an extension.
- An exact version cannot be combined with local development or direct archive installation. Equivalent version spellings can match the same advertised release.
- Invalid options, paths, packages, and unavailable sources produce errors or explicit status messages. Catalog lookups can use eligible cached results when a remote source is unavailable.
- Direct archive downloads over 50 MiB fail before the extension is installed.
- If a successful `update` cannot delete its backup or downloaded archive, it warns and exits `0` without rolling back the new release. If an update fails but successfully restores the prior release, failure to delete the rollback backup adds a cleanup warning; the update still fails, but the rollback is reported as successful.
- Disabling does not guarantee that every previously generated command is inaccessible. Some integrations can retain invocable files until reconciliation, and a failed native event refresh can leave previously configured native hooks active.
- Explicit reinstall has overwrite rules that depend on artifact ownership and the active integration; it is not permission to overwrite arbitrary project files.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: In an initialized Spec Kit project, the command hierarchy MUST expose `add`, `disable`, `enable`, `info`, `list`, `remove`, `search`, `set-priority`, and `update`, plus `catalog add`, `catalog list`, and `catalog remove`. Operations requiring a project MUST report a missing project rather than creating one.
- **FR-002**: `search` MUST support an optional query and tag, author, and verified filters across active catalogs. `info` MUST describe installed or available extensions and support viewing the current and historical releases advertised by the winning catalog.
- **FR-003**: `add` MUST support named bundled or catalog installs, local development directories, and direct archive URLs. Catalog installs require a name; direct URL installs can omit it and use the manifest's ID. Install priority defaults to `10` and MUST be a positive integer. Installed extensions MUST be recorded and their eligible contributions registered for the active integration. Installing an already-installed extension MUST require explicit reinstall authorization before replacing it.
- **FR-004**: A discovery-only catalog MUST NOT supply a catalog installation. A direct URL install MUST disclose that it bypasses the catalog trust policy and require affirmative confirmation before downloading. Declining the prompt MUST print `Cancelled` and exit `0` without downloading or installing the extension. Direct URLs MUST use HTTPS, except for loopback HTTP.
- **FR-005**: An exact `--version` request MUST reject `--dev` and `--from`, resolve only within the winning catalog entry, and validate that the incoming package matches the requested identity and version before installing it. Historical releases MUST declare a valid SHA-256 digest, and catalog downloads MUST match any declared digest before installation. Unpinned catalog installs use the advertised current release, not an arbitrary historical release. Unpinned catalog archives and direct URL archives still require valid manifests but are not checked against an expected catalog ID and version.
- **FR-006**: `list` MUST report installed extensions, and `info` MUST provide per-extension detail. With `--json`, success MUST be one array for `list` or one installed-extension object for `info` on standard output. Both MUST include `id`, `name`, `description`, `version`, `author` (nullable), `priority`, `enabled`, and `source`. `source` MUST be `{"kind":"catalog","catalog":"<name>"}` for valid catalog provenance and `{"kind":"local"}` otherwise, including legacy or malformed provenance.
- **FR-007**: `enable` and `disable` MUST change eligibility for managed contributions and declarative hooks without uninstalling the extension. A failed native event refresh MUST warn the user. `set-priority` MUST use lower numbers first and extension ID to break ties for eligible contributions.
- **FR-008**: `update` MUST support one installed extension or all installed extensions, report outcomes, and preserve or restore the prior installation when an incoming release cannot be installed. A successful update MUST retain the original installation timestamp, priority, enabled or disabled state, and existing configuration. It MUST attempt to create newly declared configuration files without overwriting existing files and report files it cannot create. It MUST report when a bundled update requires a newer Spec Kit distribution.
- **FR-009**: `remove` MUST explain the effects before asking for confirmation unless the user explicitly skips it. It MUST preserve configuration in place when requested and back it up by default.
- **FR-010**: `catalog add`, `catalog list`, and `catalog remove` MUST support adding a uniquely named project source, displaying active sources with their priorities and install permissions, and removing a named project source. Identical re-adds MUST be harmless and conflicting re-adds MUST fail.
- **FR-011**: Catalog resolution MUST follow environment, project, user, and built-in precedence, reject invalid selected configuration, and use lower numerical catalog priorities first within the selected stack. Catalog priority MUST be distinct from an installed extension's contribution priority.
- **FR-012**: JSON `list` MUST use `provides` for `commands`, `templates`, `scripts`, and `hooks` counts. JSON `info` MUST use those four names as top-level detail arrays instead. Command, template, and script entries MUST report `name`, `description` (empty if absent), `source` as `{"layer":"extension","extensionId":"<id>"}`, and relative `sourcePath`; scripts MUST include `runtimes` when declared. Hooks MUST report `trigger`, `targetCommand`, `optional` (default `true`), and `priority` (default `10`). The last declaration wins for a repeated command within the same event.
- **FR-013**: In JSON mode, runtime failures MUST exit `1`, and usage failures with the raw `--json` option MUST preserve the usage exit status (normally `2`), including the combination with `info --versions`. Both MUST write one `{"error":"..."}` object to standard error and leave standard output empty.
- **FR-014 — Install filtering**: When copying an extension package, apply Git-style patterns from the package-root `.extensionignore` and never copy the ignore file itself, even if a negation would include it. Accept UTF-8 with or without a byte-order mark and normalize pattern path separators. A child of an excluded directory stays excluded unless the directory is also re-included. Reject an invalid ignore file before copying or removing the existing installation during a forced reinstall.

### Key Entities *(include if feature involves data)*

- **Catalog source**: A named, prioritized source with an install policy and advertised extension releases.
- **Advertised release**: An extension identifier, version, and package source listed by a catalog.
- **Installed extension**: A project-scoped extension with identity, version, source, enabled state, priority, and configuration.
- **Extension contribution**: A command, template, script, or hook supplied by an installed extension and governed by the applicable resolution or registration rules.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All four installation paths in the fixture set (bundled, local, approved catalog, confirmed direct archive) install the expected release. Neither of the two blocked cases (discovery-only catalog and declined direct archive) installs anything.
- **SC-002**: In the maintenance acceptance run, disabling and re-enabling do not require reinstallation, a failed update leaves the prior release usable, and all three removal decisions produce the expected installation and configuration state.
- **SC-003**: In the duplicate-entry and exact-version acceptance cases, the contributor can identify the winning source and no release is silently taken from a lower-priority catalog.
- **SC-004**: In all catalog management acceptance cases, the administrator can tell which sources are active, which may supply installs, and what changes when the last project catalog is removed.
- **SC-005**: Both structured inspection commands return one usable result on success and one usable error on failure, without human-readable output mixed into the data.
- **SC-006**: A valid ignore fixture omits the ignore file and all excluded paths while retaining eligible files. An invalid ignore file on forced reinstall leaves the prior installation usable.

## Assumptions

- This is a baseline of the existing `specify extension` hierarchy, not a redesign. Extension authoring, publishing, hook execution internals, and installing extensions through `specify init` or bundles are out of scope.
- Users start from an initialized project. Remote discovery and archive downloads depend on source availability; installed-state inspection and local sources do not require an available remote catalog.
- Community catalog entries are for discovery, not a security endorsement. Maintainers check submission metadata, not extension code; the installing user is responsible for vetting third-party extensions.
- Acceptance cases use controlled sources and reversible fixture projects; they do not require downloading or executing a real third-party extension.
