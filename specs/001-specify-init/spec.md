# Feature Specification: `specify init`

**Feature Branch**: `feature-001-specify-init`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the existing `specify init` command"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Initialize a new project (Priority: P1)

A developer starts a project with the Spec Kit files and guidance needed to begin spec-driven development, even without internet access.

**Why this priority**: A usable project is the primary outcome of initialization.

**Independent Test**: With Spec Kit already installed and the network disabled, initialize a new named directory and inspect the resulting project and next-step guidance.

**Acceptance Scenarios**:

1. **Given** a new target and a supported built-in integration, **When** the developer initializes the project offline, **Then** the target contains the core templates, selected scripts, integration commands or skills, starter constitution, and bundled workflow, and the command reports readiness and next steps.
2. **Given** an empty current directory, **When** the developer selects it explicitly, **Then** setup is written there without creating a nested project directory.
3. **Given** a developer who does not want agent-specific files, **When** they select shared scaffolding only, **Then** the shared project files are installed without agent commands or skills.
4. **Given** a successful setup, **When** the developer inspects the saved project preferences, **Then** they reflect the selected integration, script type, Spec Kit version, and project file policy.

---

### User Story 2 - Set up an existing project (Priority: P2)

A developer adds Spec Kit to a populated project or reruns setup without losing the project's existing constitution or unrelated work.

**Why this priority**: Existing projects need a clear decision before merging generated content and must retain their established project governance.

**Independent Test**: In a populated directory with an existing constitution and an unrelated file, decline a merge, then explicitly authorize it and compare both files before and after.

**Acceptance Scenarios**:

1. **Given** a populated current directory, **When** the developer declines the merge or cancels the interactive confirmation, **Then** setup reports cancellation, exits `0`, and leaves project files unchanged. Without `--force`, missing confirmation input or explicit `--non-interactive` exits `1` with guidance to use `--force`. Piped answers are accepted when `--non-interactive` is not set.
2. **Given** a populated current directory and unattended setup, **When** explicit merge authorization is absent, **Then** the command fails with instructions for authorizing the merge and leaves project files unchanged.
3. **Given** an initialized project with an existing constitution, a feature-numbering preference, a bundled workflow already installed, another installed integration, and unrelated files, **When** the developer explicitly authorizes setup with a different built-in integration, **Then** setup reports the merge, the selected integration is set up, and those existing items remain intact.
4. **Given** an existing directory specified by name, **When** setup is attempted without explicit merge authorization, **Then** the command reports a directory conflict instead of merging.
5. **Given** ordinary project directories with no symlinked setup paths, **When** a critical built-in setup step fails before completion, **Then** initialization reports failure and preserves the pre-existing project and its files. Cleanup normally removes a new target created by the failed run. When integration rollback handles the cleanup, files written independently during setup are preserved, so the new directory can remain.

---

### User Story 3 - Run unattended setup with explicit choices (Priority: P3)

An automation operator initializes a project reproducibly without interactive prompts and can include approved add-ons during setup.

**Why this priority**: Automated runs must not hang or make trust decisions on the operator's behalf.

**Independent Test**: Run unattended setup for separate new targets using defaults, explicit selections, and a direct extension URL without approval; compare the outcome and reported status of each run.

**Acceptance Scenarios**:

1. **Given** unattended setup with no integration or script selection, **When** the operator initializes a new target, **Then** setup completes without prompts using the default integration and host-appropriate scripts.
2. **Given** valid explicit integration and script selections and an available, compatible preset or extensions, **When** the operator requests them during setup, **Then** the selections are used and the status of each requested add-on is visible.
3. **Given** an unapproved direct extension URL in unattended setup, **When** initialization runs, **Then** that extension is skipped, the reason is reported, and core setup can still complete.
4. **Given** an unsupported selection, an integration missing required settings, or a missing required agent tool, **When** setup runs, **Then** it reports the issue before installing project scaffolding; an explicit tool-check bypass permits setup in the last case.
5. **Given** a selected external integration that requires trust, **When** unattended setup runs without authorization, **Then** it reports the missing authorization and does not execute that integration.
6. **Given** an older script that passes `--offline`, `--skip-tls`, or `--github-token`, **When** initialization runs, **Then** it accepts these hidden options without changing network behavior, TLS verification, or authentication, respectively.
7. **Given** an unexpected failure during built-in setup, **When** the operator passes `--debug`, **Then** the command adds Python version, platform, and current-directory diagnostics to the failure report. Successful runs and ordinary validation errors do not gain that diagnostic panel.
8. **Given** a selected integration whose required CLI is missing and an invalid `--script` value, **When** setup runs, **Then** it reports the missing CLI first. With `--ignore-agent-tools`, it instead reports the invalid script value and still does not write scaffolding.

### Edge Cases

- `init` uses its explicit destination instead of `SPECIFY_INIT_DIR`. For a named destination elsewhere, invalid project policy in the invoking directory does not block initialization of the destination.

- In interactive setup with no explicit integration, the integration picker starts on the same resolved default used for unattended setup.

- No target, a named target combined with current-directory mode, or a target that is an existing file results in an actionable error.
- A nonempty current directory without confirmation input is not merged implicitly. Explicit merge authorization warns that generated files may replace existing files.
- If the selected integration provides no command templates, successful setup recommends `specify integration list` and `specify integration switch <key>` instead of suggesting agent commands or skills.
- Reinitializing replaces the selected integration's stored options with those supplied for this invocation; omitting options does not carry forward its previous options. Other installed integrations retain their settings.
- A requested add-on may be unavailable, incompatible, or fail to install. Built-in setup reports optional preset or extension installation errors and can continue with later add-ons and core setup. When the external integration lifecycle is responsible for rollback, these installation exceptions instead fail setup and enter that lifecycle's failure handling. An unapproved extension URL is skipped rather than attempted.
- Managed project paths do not follow symlinks by default under the project file policy. `--allow-symlinks` records permission for contained links where the opt-in applies, not for writes outside the project. A successful reinitialization without the flag records the deny default again, even if the previous setup opted in.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify init` MUST accept a named destination or an explicit current-directory target (`.` or `--here`) and reject absent, conflicting, or non-directory targets with an actionable diagnostic.
- **FR-002**: Setup MUST require confirmation or explicit merge authorization for a populated current directory, require explicit merge authorization for an existing named directory, warn about potential replacement when merging into a populated target, and leave the target unchanged if consent is declined or unavailable.
- **FR-003**: Setup MUST honor supported explicit integration and script selections, offer choices when interactive and unspecified, and use documented defaults without prompting when unattended. With no explicit integration, unattended setup MUST use the registered integration named by `SPECKIT_INTEGRATION_DEFAULT`, or GitHub Copilot if the value is unset or blank. An unrecognized nonblank value MUST warn on standard error and fall back to Copilot. The default script is Shell on Unix-like hosts or PowerShell on Windows.
- **FR-004**: Setup MUST reject unsupported selections, missing required integration settings, and missing required agent tools before writing scaffolding. Users MUST be able to bypass the agent-tool check without bypassing selection validation.
- **FR-005**: Core setup with a bundled integration MUST work without internet access. It MUST install reusable templates and the selected scripts, deliver commands or skills when an agent integration is selected, and attempt to install the bundled workflow when present and not already installed. Selecting Python MUST also install the host's fallback scripts: Bash on Unix-like hosts or PowerShell on Windows. A skipped or failed workflow installation MUST be visible.
- **FR-006**: Setup MUST record the selected integration, script type, Spec Kit version, and project file policy for later use. Reinitialization MUST preserve the existing constitution, configured feature numbering, already-installed workflow, other installed integrations, and unrelated project files. If no constitution exists, setup MUST attempt to create one from the effective template and report if it cannot.
- **FR-007**: Setup MUST accept an optional preset and repeatable extension selections and report their individual outcomes. A direct extension URL MUST NOT be downloaded for installation without explicit trust; an external integration that requires trust MUST NOT be executed without authorization.
- **FR-008**: Setup MUST enforce the project file policy for managed paths. A critical failure during built-in setup MUST return a failure status and follow the covered rollback and new-target cleanup rules above. When an existing layout cannot be safely covered by rollback (for example, certain symlinked locations or an unreadable directory), setup may continue under the file policy without rollback protection; a subsequent failure may leave partial changes.
- **FR-009**: After core setup succeeds, the command MUST report project readiness and show next steps appropriate to the selected integration, distinguishing completed, skipped, and failed setup steps. It MUST print the PowerShell 5.1 support notice once on standard error regardless of script selection. The notice announces upcoming deprecation, not a failure or loss of current support.
- **FR-010**: Initialization MUST accept the hidden compatibility options `--offline`, `--skip-tls`, and `--github-token` as no-ops. The hidden `--debug` option MUST add environment diagnostics only on the unexpected built-in setup failure path.

### Key Entities *(include if feature involves data)*

- **Project destination**: The new or existing directory selected for setup, with its existing content and merge authorization.
- **Project setup preferences**: Integration, script type, Spec Kit version, feature numbering, and project file policy used by later commands.
- **Project scaffolding**: Shared templates, scripts, constitution, workflow, and any agent-specific commands or skills.
- **Optional add-on**: A requested preset or extension with a source, an applicable trust decision, and a reported installation outcome.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In both offline acceptance cases (new named project and empty current directory), one invocation produces the expected starter files and tells the developer how to begin their first spec-driven task.
- **SC-002**: In all three merge decisions tested (interactive decline, unattended without authorization, and explicit authorization), setup takes only the permitted action; the existing constitution and unrelated sample files remain unchanged.
- **SC-003**: In all unattended acceptance cases, setup produces zero interactive prompts and reports the expected success, rejection, or skipped add-on.
- **SC-004**: Critical-failure fixtures report failure, leave no new directory when cleanup succeeds and no unrelated files need preserving, retain independently written files when integration rollback handles a new target, and leave no unintended changes in the covered existing-target case.
- **SC-005**: All three no-op options are accepted without changing the corresponding setup behavior. Only the debug-enabled unexpected setup failure displays the additional environment diagnostic panel.
- **SC-006**: Successful Shell and PowerShell setup fixtures each emit exactly one PowerShell support notice on standard error and still exit `0`.

## Assumptions

- This is a baseline for the existing `specify init` command, not a proposal to change its behavior. CLI installation and upgrades, bundle initialization, and subsequent specification authoring are out of scope.
- Specify is already installed. Optional marketplace or URL-based add-ons may need network access; that is not a prerequisite for bundled project setup.
- The rollback acceptance cases refer to built-in initialization in ordinary project directories; they do not assert transactional behavior for third-party code or every symlink configuration.
