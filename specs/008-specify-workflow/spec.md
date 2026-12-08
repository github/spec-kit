# Feature Specification: `specify workflow` command hierarchy

**Feature Branch**: `feature-008-specify-workflow`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify workflow` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run, review, and resume a workflow (Priority: P1)

A contributor starts a workflow, supplies inputs, and resumes the same run after a review gate or recoverable failure without repeating completed work.

**Why this priority**: A workflow is useful only if the contributor can run it and continue reliably after an interruption.

**Independent Test**: Run a local fixture with typed inputs, a step that records its execution, and a review gate. Resume the paused run and check that the completed step was not rerun.

**Acceptance Scenarios**:

1. **Given** an enabled installed workflow or a local definition, **When** the contributor starts a run with valid inputs, **Then** it receives its own run ID and persisted state. A local definition can be run outside an initialized project, with state stored under the invocation directory.
2. **Given** a review gate that needs a decision, **When** the workflow reaches it, **Then** it prompts interactively or pauses if a decision cannot be obtained. A rejected or failed step is reported as configured by the workflow.
3. **Given** a paused or failed run, **When** the contributor resumes it with updated root inputs, **Then** known values are merged and validated, unknown names are ignored, and only unfinished work continues under the stored execution state. A running run is not resumable.
4. **Given** JSON mode for `run` or `resume`, **When** the command reports a run outcome, **Then** standard output contains one outcome object, progress stays off standard output, and failed or aborted outcomes include the error when available.
5. **Given** a `run` or `resume` invocation that reaches a workflow outcome, **When** it exits in text or JSON mode, **Then** completed and paused outcomes exit `0`, and failed and aborted outcomes exit `1`. A pause means the run is waiting, not that it failed or finished.
6. **Given** a paused run started from an installed workflow, **When** that workflow is disabled, **Then** `resume` refuses to continue despite the frozen definition. Re-enabling the workflow allows the same run to continue if its other prerequisites still hold.
7. **Given** a resume request rejected before execution, such as for an invalid input value, **When** called with `--json`, **Then** it exits `1` with a diagnostic on standard error and no outcome object on standard output. The rejected request does not replace a previously recorded run error.
8. **Given** an invocation missing a required input, **When** `run --json` cannot obtain that input, **Then** it exits `1` with a diagnostic on standard error, no outcome on standard output, and no persisted run state.

### User Story 2 - Inspect progress and the definition a run used (Priority: P1)

A maintainer checks the current run state and identifies the exact definition behind a review gate, even after the installed workflow changes.

**Why this priority**: Reviewing a live run against a different definition can misrepresent what the run will do.

**Independent Test**: Pause a fixture run inside a called workflow, edit or remove the installed definitions, then compare `status` and `definition` for the same run.

**Acceptance Scenarios**:

1. **Given** persisted run data, **When** the maintainer calls `status` with or without a run ID, **Then** it reports the selected run or the runs list. A selected paused run can identify its gate, and a failed or aborted run can report its saved error.
2. **Given** a run started with overlays and a reached workflow call, **When** the maintainer requests `definition <run_id> --json`, **Then** the result contains the frozen root definition and reached, bound call definitions in execution order. Editing or removing the installed source does not change the result.
3. **Given** a gate in a call nested inside a control-flow step, **When** the maintainer compares its reported scope with the frozen definitions, **Then** the enclosing definition can be identified by the longest matching call-scope prefix. An unreached call or dynamically generated step does not receive an exported definition.
4. **Given** an unknown run, a missing snapshot, corrupted state, or a definition that cannot be represented safely, **When** the maintainer requests its definition in JSON mode, **Then** the command fails with a single error object on standard error and no success data.
   The export allows up to 100,000 expanded nodes and 5 MiB of encoded JSON per definition, and up to 32 MiB of encoded definitions in total across the root and bound calls. If any limit is exceeded, export exits `1` without partial JSON on standard output, even if the run itself exists.
5. **Given** an invalid or unknown run ID in `status --json`, **When** the maintainer checks the run, **Then** the command exits `1` with a text diagnostic on standard error and no JSON on standard output.

### User Story 3 - Discover and maintain workflow packages (Priority: P2)

A project contributor finds reviewed workflows, installs them, and manages their installed state without losing a working copy to a bad update.

**Why this priority**: Contributors need to select releases deliberately and distinguish installed workflows from catalog entries.

**Independent Test**: Use a project with controlled catalogs, a local package with companion files, and an installed workflow facing an invalid update.

**Acceptance Scenarios**:

1. **Given** several catalogs, **When** the contributor searches with a query, tag, or author filter or runs `info`, **Then** matching workflows and their details are visible. `info --versions` reports current and historical releases and the winning source's installation eligibility.
2. **Given** a valid catalog entry, direct URL, or supported local source, **When** the contributor runs `add`, **Then** the workflow is installed and complete packages retain their companion files. An exact version is a catalog selection only; an absent release or discovery-only winning entry is not bypassed with another catalog.
3. **Given** a newer eligible release for an installed catalog workflow, **When** the contributor checks that workflow or all installed workflows for updates, **Then** the command asks for confirmation before applying the update and keeps the existing copy if download or validation fails.
   The command warns and skips malformed registry entries, invalid installed or catalog versions, workflows absent from the catalog, and releases from discovery-only sources. With no eligible workflows it reports that outcome and exits `0` without prompting; a catalog lookup error instead exits `1`.
   If saving the updated registry fails, the prior installed workflow and version are restored. After confirmation, a failed update does not stop attempts for the other selected workflows; the command lists the failed IDs and exits `1` if any failed.
4. **Given** an installed workflow, **When** the contributor disables, enables, or removes it, **Then** it is respectively kept but not runnable by ID, made runnable again, or uninstalled. `list` distinguishes disabled and enabled installations.
   `list` reports valid entries and warnings for malformed individual entries in registry order without applying the MCP entry limit. It exits `1` if the registry itself cannot be read, rather than reporting an empty inventory.

### User Story 4 - Manage custom steps and expression functions (Priority: P2)

A project maintainer installs reviewed packages for additional workflow behavior and inspects or removes them without running package code merely to list what is installed.

**Why this priority**: Step and function packages can execute code with the caller's privileges and need clear source and replacement rules.

**Independent Test**: Use inert custom step and function packages and controlled catalog entries to exercise installation, listing, discovery, replacement, and removal.

**Acceptance Scenarios**:

1. **Given** an initialized project, **When** a maintainer lists step types, searches step catalogs, or inspects a step, **Then** built-in and installed step types are distinguishable, catalog details are available, and `info --versions` shows releases from the winning catalog.
2. **Given** a valid step package, **When** it is added from a complete local directory, an approved archive URL, or an install-enabled catalog, **Then** it is installed. Declining a direct URL trust prompt leaves it uninstalled without a network request. A version-pinned catalog install verifies identity, version, and required file integrity.
3. **Given** an installed custom step and a replacement being forced, **When** replacement staging or validation fails, **Then** the installed package is untouched. Failure after the old package is removed can leave an incomplete install and does not promise automatic rollback.
4. **Given** a valid function package, **When** it is added with exactly one local directory or archive URL source, **Then** it is installed without importing package code. Listing installed functions, including JSON export metadata, also does not import package code; removal deletes the installed package and its metadata.
   An existing package requires `--force` to replace it. For direct archive URLs, an invalid URL or an existing package without `--force` fails before the trust prompt. Declining the prompt exits `0` without downloading or installing the package.
   `function list --json` returns an array (empty when no packages are installed). Each package reports `id`, `name`, `version`, `source`, `description`, and `functions`. Function entries appear in declaration order, each with `name`, `handler`, `min_args`, `max_args`, `description`, and `usage`.
5. **Given** an installed custom step, **When** the maintainer removes it, **Then** it no longer appears among installed custom step types. Built-in types do not require or support custom package removal.
6. **Given** a step or function package that exceeds the installation limits, **When** the maintainer adds it, **Then** the command rejects it. The package limits are 512 counted files and directories combined, 50 MiB of file contents in total, and 32 directory levels.

### User Story 5 - Apply overlays and manage catalog sources (Priority: P3)

A project administrator controls project-specific workflow changes and the sources from which workflows and steps can be installed.

**Why this priority**: The effective workflow and the source that supplies a package should both be visible before use.

**Independent Test**: Add two overlays with competing priorities and separate project sources for workflows and steps; inspect the resulting layers and both catalog stacks.

**Acceptance Scenarios**:

1. **Given** a valid project overlay, **When** the administrator adds it, changes its priority, disables or enables it, or removes it, **Then** `overlay list` reflects the resulting state in resolver order. Disabled overlays stay listed but are excluded from resolution.
2. **Given** a workflow with several layers, **When** the administrator runs `resolve`, **Then** the base and overlay stack and step source attribution are shown without presenting the report as a complete execution-code review.
   The report lists overlays by ascending priority number, then alphabetically by source, with the base last. A lower priority number wins conflicting edits; on equal priority, the alphabetically last overlay ID wins even though it is listed later.
3. **Given** workflow and step catalog configuration at several levels, **When** the administrator lists either catalog stack, **Then** the first usable environment, project, user, or built-in level supplies that stack, ordered by source priority. Workflow and step stacks are independent.
4. **Given** a vetted HTTPS source, **When** the administrator adds it to either catalog, **Then** the project gains an installation-enabled source after existing priorities. Identical re-adds succeed unchanged; a conflicting name or plain HTTP source is rejected. A project source can be removed by its displayed index, but an environment override cannot.
5. **Given** an overlay whose filename differs from its manifest ID, **When** the administrator changes its priority or enabled state or removes it, **Then** the command selects it by manifest ID, not filename. If multiple project overlay files declare that ID for the workflow, the command reports the ambiguity and exits `1` without selecting one.

### Edge Cases

- Installed workflow and package management uses the current directory or the project explicitly selected by `SPECIFY_INIT_DIR`. Relative overrides are resolved from the current directory. An invalid override fails without fallback, and the default lookup does not search ancestors.

- `run` and `resume` accept repeated `--input key=value` options. Each entry splits at the first `=`, trims surrounding whitespace from the key and value, and replaces an earlier entry with the same trimmed key. An entry without `=` produces a diagnostic and exits `1` before workflow execution.

- Resuming reuses completed checkpoints, not a guarantee of exactly-once side effects. An interrupted side effect that was not checkpointed can repeat; callers serialize concurrent resume attempts for the same run.
- Run state progresses through `created`, `running`, `completed`, `paused`, `failed`, or `aborted`. Errors before state is available can have no workflow or step context; a failed save can leave the last successful persisted status.
- `definition` requires `--json`, preserves saved fields without evaluating expressions or inventing defaults, and emits portable JSON. Recursive or oversized expansions and keys that would collide in JSON fail rather than returning incomplete output.
- A legacy run without a saved execution tree can still export its persisted root definition, with `workflow_scopes: []`. A missing root snapshot is an error; the installed workflow is not used as a substitute.
- A winning discovery-only entry or missing version cannot fall through to a lower-priority catalog. A source that is unavailable even after eligible cache fallback contributes no entries; if all sources fail, lookup reports an error.
- If `remove` cannot save the registry change, it attempts to restore the workflow directory and reports failure. If the registry change commits but the staged files cannot be deleted, `remove` warns and exits `0`; the workflow remains uninstalled even if staged files remain on disk.
- Custom step and expression-function code can load before execution of a specific step. Catalog discovery and package inventory are not endorsements; inspect code and effective overlays before use.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify workflow` MUST expose `run`, `resume`, `status`, `definition`, `list`, `add`, `remove`, `update`, `enable`, `disable`, `search`, `info`, and `resolve`, plus the `catalog`, `step`, `function`, and `overlay` groups. Project-scoped operations MUST enforce their project prerequisites; `run` MUST also accept a local definition outside a project.
- **FR-002**: `run` MUST accept an enabled installed ID or a local definition, accept and validate declared inputs, and persist a distinct run ID, state, and starting definition. It MUST support interactive inputs and pausing at a gate awaiting a decision.
- **FR-003**: `resume` MUST continue a paused or failed run from persisted state, validate updates to known root inputs, and reconstruct completed context without rerunning completed occurrences. It MUST reject a running run and refuse to continue a run whose originating installed workflow is currently disabled.
- **FR-004**: When `run` or `resume` has a run outcome in JSON mode, emit one outcome object on standard output and send step progress and gate prompts to standard error. A rejection before execution, such as an invalid definition or malformed input, MUST report a diagnostic on standard error and leave standard output empty. `status` MUST report a selected run or all runs, including persisted failure information and active review details where available for a selected run. In JSON mode, no ID MUST return a `runs` array of summaries with `run_id`, `workflow_id`, `status`, and `updated_at`. For a selected run, JSON MUST add `created_at`, `updated_at`, and a `steps` map from recorded top-level step IDs to statuses to the common run outcome fields; that map does not include steps inside called workflows. For an invalid or unknown run ID, `status --json` MUST exit `1`, emit a text diagnostic on standard error, and leave standard output empty.
- **FR-005**: `definition --json` MUST return `run_id`, `definition`, and `workflow_scopes` from persisted data. `workflow_scopes` MUST always be present, with one `{scope_path, workflow_id, definition}` entry per reached and bound call occurrence in execution order. It MUST preserve saved definition fields and MUST NOT use current installed definitions or include runtime-generated steps. With `--json`, runtime failures MUST exit `1` and usage errors MUST exit `2`, writing one `{"error":"..."}` object to standard error and nothing to standard output. Omitting `--json` MUST exit `2` with a text usage diagnostic on standard error.
- **FR-006**: Workflow `search` and `info` MUST expose discovery filters, metadata, and advertised releases. Workflow `add` MUST support catalog, direct URL, and local sources and preserve complete packages. Reinstalling a disabled workflow with `add` MUST leave it disabled. Direct URL installs MUST require confirmation before downloading; declining MUST print `Cancelled` and exit `0` without installing. Exact catalog installs MUST use the winning install-enabled release and validate package identity, version, and applicable integrity evidence.
- **FR-007**: Workflow `list`, `enable`, `disable`, and `remove` MUST report or change installed state as requested. `update` MUST support one or all eligible catalog workflows, require confirmation before applying available updates, preserve the installed copy on a failed download or validation, and preserve the enabled or disabled state on success. It MUST skip noncatalog installations and tell the user to re-add them to update.
- **FR-008**: `step list`, `search`, and `info` MUST distinguish built-in, installed, and catalog information as applicable. `step add` MUST support local directories, approved archive URLs, and eligible catalog releases; `step remove` MUST uninstall a custom step. Forced replacement MUST validate the new package before removing the old one.
- **FR-009**: `function add`, `list`, and `remove` MUST manage project expression-function packages. Add MUST require exactly one supported source, explicit approval before downloading a direct archive, and `--force` to replace an installed package. Add and list MUST NOT import package code; list MUST report installed metadata in ascending package ID order.
- **FR-010**: `overlay add`, `list`, `set-priority`, `enable`, `disable`, and `remove` MUST manage project overlays. `overlay add` MUST use the CLI priority in place of the source file's priority, defaulting to `10` when the flag is omitted. `resolve` MUST report the effective base and overlay stack and step attribution; disabled overlays MUST NOT contribute.
- **FR-011**: Both `workflow catalog` and `workflow step catalog` MUST expose `list`, `add`, and `remove`. They MUST maintain separate stacks, enforce HTTPS for configured catalog URLs, leave identical re-adds unchanged, and allow removal by displayed index only for project sources.
- **FR-012**: For workflow outcomes, `run` and `resume` MUST exit `0` on completed or paused and `1` on failed or aborted, regardless of output format.

### Key Entities *(include if feature involves data)*

- **Workflow package**: A definition and any companion files, with an ID, version, enabled state, and source.
- **Workflow run**: A single execution with inputs, checkpoints, status, error or review state, and a frozen root definition.
- **Workflow call scope**: One reached call occurrence and its frozen definition, identified within the run.
- **Custom package**: An installed workflow step type or expression-function package with source and package metadata.
- **Overlay and catalog source**: A prioritized project customization of a workflow, or a prioritized discovery and installation source for workflows or steps.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The paused and failed fixture runs resume under the same run IDs and execute zero already-completed occurrences again.
- **SC-002**: In the nested-call fixture, the active gate can be matched to the correct frozen definition after both installed sources are changed or removed.
- **SC-003**: Across install, disable, re-enable, failed update, and removal fixtures, the contributor can distinguish each outcome and retains the working copy after a failed update validation.
- **SC-004**: In the declined step archive case, no download occurs; in the function-list fixture, no installed package code is imported.
- **SC-005**: Across overlay and catalog fixtures, the reported layer order, ignored overlays, active source, and installation policy match the expected choices.
- **SC-006**: For both `run` and `resume`, each of the four workflow outcomes produces its documented exit status in both text and JSON modes.

## Assumptions

- This specifies the existing CLI hierarchy, not a redesign. Workflow authoring schemas, individual step-type contracts, MCP transport, and bundle-driven installation are out of scope except where their effects are observable through these commands.
- Most operations use an initialized project. Acceptance scenarios use inert workflows and packages and controlled catalog fixtures; users are responsible for vetting third-party definitions, code, and sources.
