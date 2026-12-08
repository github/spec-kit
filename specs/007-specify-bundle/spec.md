# Feature Specification: `specify bundle` command hierarchy

**Feature Branch**: `feature-007-specify-bundle`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify bundle` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Discover and inspect a bundle (Priority: P1)

A contributor identifies a bundle, checks its source and installation policy, and previews the components it would require.

**Why this priority**: Contributors need to vet the bundle and understand its impact before installing.

**Independent Test**: Outside an initialized project, use controlled catalogs with overlapping, historical, and discovery-only entries and inspect a bundle that references another bundle.

**Acceptance Scenarios**:

1. **Given** several active catalogs, **When** the contributor searches with or without a query, **Then** each visible bundle appears once from its winning source, sorted by ID, with its trust label and install policy reported separately.
2. **Given** a resolvable bundle with references, **When** the contributor runs `info`, **Then** the preview shows the expanded components, their pins, origins and overrides where present, the bundle integration and policy, and overlaps with installed bundles where applicable. A discovery-only reference is inspectable but remains non-installable.
3. **Given** a bundle with historical releases, **When** the contributor requests `info --versions`, **Then** the current version appears first, followed by the historical releases newest first, without downloading a manifest. Ordinary inspection fails if its manifest cannot be expanded rather than substituting catalog counts.

### User Story 2 - Set up a project or install a bundle (Priority: P1)

A contributor initializes a project if necessary and installs the bundle's required components without adopting unrelated installations.

**Why this priority**: Bundles provide a repeatable project setup while respecting existing integrations, installations, and edits.

**Independent Test**: Install the same fixture bundle through `install` and `add` in separate projects, then repeat setup and compare installed components and ownership records.

**Acceptance Scenarios**:

1. **Given** an uninitialized target, **When** `install` or `add` is invoked for an eligible bundle, **Then** the command resolves the bundle and checks hard compatibility gates before initializing. Integration selection uses the explicit choice, the root bundle's choice, a recognized `SPECKIT_INTEGRATION_DEFAULT` value, or GitHub Copilot, in that order. If selection reaches an unrecognized nonblank environment default, it warns on standard error and uses Copilot. `init` also supports initialization without a bundle.
2. **Given** an initialized project, **When** a bundle is installed, **Then** the recorded active integration governs compatibility; an explicit option cannot switch it or bypass a mismatch. Ordinary reinstallation skips compatible installed components, preserves their edits, and does not adopt independently installed components.
   If the active integration cannot be determined, `install`, `add`, and `update` refuse an integration-specific bundle unless the caller supplies a matching `--integration`. The option confirms the target for the operation; it does not change project integration settings, and `update` cannot use it to override a known active integration.
3. **Given** a permitted catalog ID or a local bundle directory, manifest, or built ZIP, **When** installation succeeds, **Then** the project records one installed root bundle, the components it requires and contributed, and known actual versions separately from pins. `list` reports the installed bundle; referenced bundles are not installed as separate bundle records.
4. **Given** an exact bundle version request, **When** the winning catalog lacks it or disallows installation, **Then** installation fails without choosing a lower-priority source. An exact-version request cannot be combined with a local source or refresh.
   If a downloaded historical release fails its digest check or its manifest declares a different bundle ID or version, installation exits `1` before installing any components and creates no installed bundle record.
5. **Given** pinned references, **When** the bundle is expanded, **Then** compatible repeated requirements are installed at most once per component kind and ID. Cycles, conflicting versions of the same referenced bundle, or unresolved sibling conflicts fail; a declaring bundle can explicitly override a conflict in its own references.

### User Story 3 - Update or remove bundles without disturbing unrelated components (Priority: P2)

A maintainer applies a revised bundle or removes one while keeping independently installed components and components required by other bundles.

**Why this priority**: Shared ownership and partial failures can affect the project even when only one bundle is targeted.

**Independent Test**: Use two bundles sharing a component, one independently installed component, and a controlled failure during a lifecycle operation.

**Acceptance Scenarios**:

1. **Given** a changed local manifest or a newer catalog release, **When** the maintainer uses `install --refresh` or `update`, **Then** the command reapplies owned components, preserves applicable component-level overrides, and removes omitted owned components only if no other bundle needs them.
2. **Given** an installed historical release, **When** the maintainer updates it, **Then** the command reevaluates the current eligible catalog release and its references. `update --all` stops at the first failure without undoing completed updates.
3. **Given** two bundles sharing a component and another component installed independently, **When** the maintainer removes one bundle, **Then** only unshared contributed components are uninstalled. If necessary, ownership of a retained shared component moves to a remaining requiring bundle; independent components remain untouched.
4. **Given** a component failure, **When** installation, refresh, or removal cannot finish, **Then** the command reports failure and does not advance the bundle record. Installation attempts to remove newly installed components, but earlier refresh changes, partial removals, or initialization may remain.
5. **Given** an installed bundle, **When** the maintainer reinstalls without refresh, **Then** reordering unchanged components or adding compatible components is allowed. Changing the recorded bundle version, changing an owned component's recorded metadata, or removing an owned component requires refresh, even when the manifest retains the same bundle version.

### User Story 4 - Validate and build a bundle release (Priority: P3)

A bundle author checks a local manifest and creates a versioned file for distribution.

**Why this priority**: Authors need to distinguish correct packaging from a component plan that can actually be installed.

**Independent Test**: Validate a fixture bundle online against controlled sources and offline, then build it with and without the required README.

**Acceptance Scenarios**:

1. **Given** a local bundle source, **When** the author runs `validate`, **Then** it checks the manifest and component references. Online validation expands references and checks version, source, conflicts, and installation policy; offline validation warns about unexpanded references and does not assert the full graph is installable.
   Structural errors in a reference-bearing manifest stop validation before any reference is resolved or downloaded. For a structurally valid manifest, offline validation names each direct bundle reference and its requested version in a separate warning; these warnings alone do not cause failure.
   With no `--path`, validation uses the current directory; an explicit path may name a bundle directory or its manifest. In online mode, an unreachable component catalog can leave a component reference unverifiable and produce a warning, but failure to fetch a referenced bundle makes validation fail.
2. **Given** a structurally valid manifest and a regular, non-symlinked manifest and README, **When** the author runs `build`, **Then** a versioned ZIP containing the manifest, README, and local assets is written to the requested destination without resolving or downloading components. Missing or ineligible required files produce an error.
   The ZIP preserves whether each source file is executable: entries with any source execute bit use mode `0755`, and other entries use `0644`.
3. **Given** an eligible bundle in the current directory, **When** the author runs `build` with neither `--path` nor `--output`, **Then** it reads that directory and writes the ZIP there. With `--path` alone, it writes the ZIP in the selected bundle directory; with `--output`, it writes the ZIP in the specified output directory.

### User Story 5 - Govern the bundle catalog stack (Priority: P3)

A project administrator inspects or changes the sources that supply bundle metadata and eligible releases.

**Why this priority**: Project-specific sources can change what a bundle ID means and whether it can be installed.

**Independent Test**: Use built-in, user, and project sources with overlapping IDs, then list, add, and remove project sources.

**Acceptance Scenarios**:

1. **Given** sources at several scopes, **When** the administrator runs `catalog list`, **Then** sources with the same ID are resolved in project, user, built-in order, and surviving sources are sorted by ascending priority then ID. The report includes each active source's scope and policy.
2. **Given** an eligible catalog source, **When** the administrator adds it, **Then** the project saves its ID, priority and policy. Re-adding identical settings succeeds unchanged; conflicting settings or a plain HTTP source are rejected.
3. **Given** a project override of a built-in source, **When** the administrator removes that override by ID or URL, **Then** the next lower-scope source becomes visible. Built-in defaults cannot themselves be removed.

### Edge Cases

- Bundle commands that discover an active project honor `SPECIFY_INIT_DIR` first. An invalid override fails without falling back to the invoking directory or initializing a new project. Without an override, discovery starts in the current directory and uses the nearest ancestor with a `.specify` directory; an invalid marker or policy stops the search rather than skipping to an outer project. Local `build` and `validate` select the bundle from `--path` or the current directory, not from that override.

- `bundle init` leaves an initialized project in place. With a bundle argument it uses ordinary installation, not refresh, so an installed bundle whose definition requires refresh is rejected rather than updated by `init`.

- `search` and catalog `info` do not require project initialization. `list`, `update`, `remove`, and catalog management do. `validate` and `build` work on local bundle sources without initializing a project.
- `info` resolves its argument as a catalog ID even if a local path with that name exists. `install` and its alias `add` check for an existing local path first; an existing directory without `bundle.yml` fails rather than falling back to the catalog. If `--version` is supplied, an argument that names an existing local path is rejected before it is read.
- `--offline` prevents network access where supported. Packaged catalog snapshots support discovery, not catalog-manifest installation; local bundles can install packaged components offline but cannot use local assets as component payloads. Steps require a step catalog, and bundle references cannot be expanded offline.
- Referenced bundles keep their own trust and policy. Only the root bundle gates integration selection; differing referenced integrations and unmet tool or MCP requirements produce warnings. Install and update enforce the Spec Kit version requirement across the expanded graph; validation does not enforce that gate.
- An unqualified packaged extension, preset, or workflow may satisfy a pin with a newer stable patch in the same major/minor version, with a warning. Explicit sources retain their pin rules; legacy unversioned extension and preset catalog entries cannot verify a pin.
- Separate installed bundles may share an extension even if they specify different priorities. Shared preset priorities must agree. Within one expansion, sibling references compare extension priorities after applying the default, subject to the declaring bundle's override rules.
- A refresh refuses an unpinned component shared with another bundle. A pin is not satisfied by an independently installed component whose version is unknown; installation fails before changing components.
- `search`, `info`, and `list` support JSON success output. Ordinary bundler failures return a nonzero status; a uniform JSON error envelope is not part of this hierarchy's contract.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify bundle` MUST expose `search`, `info`, `list`, `install`, its alias `add`, `update`, `remove`, `validate`, `build`, and `init`, plus `catalog list`, `catalog add`, and `catalog remove`. Commands MUST enforce their project and source prerequisites.
- **FR-002**: `search` MUST optionally filter winning entries by ID, name, role, tags, or description and report each matching ID once. `info` MUST report the expanded component plan and provenance or, with `--versions`, the release inventory without downloading a manifest.
- **FR-003**: `install` and `add` MUST accept a catalog ID or a supported local source, enforce install policy and compatibility, and select an exact release only from the winning catalog when requested. On-demand initialization MUST follow the stated integration precedence without switching an existing project's active integration. `init` MUST also work without a bundle.
- **FR-004**: Bundle references MUST expand into one component plan, preserve provenance, deduplicate compatible declarations, and reject cycles, unresolved conflicts, incompatible reference versions, or graphs exceeding 10 nesting levels or 50 distinct referenced IDs. An explicit reference source asserts the winner rather than overriding precedence.
- **FR-005**: Ordinary install MUST preserve compatible existing components and their edits and MUST NOT adopt independent installations. Bundle records MUST distinguish required components from contributed components, and actual versions from requested pins where known.
- **FR-006**: Refresh and update MUST reapply owned components without changing independent installations or violating another bundle's shared requirements. `update` MUST use the current catalog release, support a single installed bundle or `--all`, and stop a batch at the first failure. `--all` MUST take precedence over a supplied bundle ID; with no installed bundles it MUST print a notice and exit `0`.
- **FR-007**: `remove` MUST uninstall only contributed components not required by another bundle and transfer ownership to another requiring bundle when needed. Lifecycle failures MUST be reported without advancing the bundle record; callers MUST NOT be promised full rollback.
- **FR-008**: In text mode, `list` MUST show installed IDs, versions, required-component counts, and installation timestamps. In JSON mode, `list` MUST return an array of records with `bundle_id`, `version`, `installed_at`, `required_components`, and `contributed_components`. Both component fields are arrays, not counts. `installed_versions` and `bundle_references` MUST be omitted when empty. With no bundles installed, `list` MUST exit `0` and report that fact in text mode or return `[]` in JSON mode. In JSON mode, `search` MUST also return an array and `info` MUST return an object.
- **FR-009**: `validate` MUST check manifest structure and resolvable references, distinguish errors from unverifiable references, and report the limits of offline checking. `build` MUST produce a byte-for-byte identical versioned ZIP on repeated builds from unchanged eligible inputs in the same environment, without resolving references. It MUST exclude prior release ZIPs for that bundle and the entire output directory when nested inside the source, while retaining otherwise eligible assets such as `<id>-assets.zip`. Its source MUST default to the current directory when `--path` is omitted, and its output MUST default to the selected bundle directory when `--output` is omitted.
- **FR-010**: Catalog commands MUST display the effective stack and persist project-scoped additions and removals only. Identical re-adds MUST be harmless. Conflicts and unsupported sources MUST fail, and a discovery-only winner MUST NOT be bypassed by falling through to another source.
- **FR-011**: `validate` MUST accept a bundle directory or manifest path and default to the current directory. Online validation MUST fail when a referenced bundle cannot be fetched, while an unverifiable component reference due to an unreachable component catalog can be reported as a warning.

### Key Entities *(include if feature involves data)*

- **Bundle release**: A named, versioned manifest declaring components, requirements, integration, and optional bundle references.
- **Catalog source**: A named source with scope, priority, install policy, and advertised releases.
- **Expanded component plan**: The flat list of required extensions, presets, workflow steps, and workflows, with pins and applicable origin and override details.
- **Installed bundle record**: The installed root release, original installation timestamp, requirements, contributed components, reference provenance, and known actual versions.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Each expected bundle ID appears once in the discovery fixture, and the reference-bearing preview names every expected component and its applicable origin or override.
- **SC-002**: In the new-project, existing-project, and repeated-install fixtures, only the expected components are added, the active integration follows the documented rules, and independent installations remain untouched.
- **SC-003**: In shared-ownership and failure fixtures, maintainers can distinguish components removed, retained, transferred, or partially changed; a failed operation does not advance the bundle record.
- **SC-004**: Each eligible build in the default and explicit-directory cases produces one correctly named ZIP in the expected directory. Offline and online validation produce the documented results without misrepresenting a partial check as a complete one.
- **SC-005**: Across overlapping-catalog fixtures, the reported winner and install policy are correct, and no installation falls through a discovery-only winner to a lower-priority source.

## Assumptions

- This specifies the existing hierarchy, not a redesign. Publishing, operating component catalogs, and the individual extension, preset, workflow, and workflow-step command hierarchies are out of scope.
- Users vet third-party bundles and component sources before installation. Community catalog review checks submitted metadata, not the bundle or component code.
- Acceptance scenarios use controlled local sources and catalog fixtures. Network availability affects remote inspection and installation, not local archive construction.
