# Feature Specification: `specify version` command

**Feature Branch**: `feature-011-specify-version`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify version` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Identify the CLI and its environment (Priority: P1)

A contributor checks which Specify version is running and gathers local environment information for a support report.

**Why this priority**: Knowing the running version and environment helps explain differences between installations.

**Independent Test**: Run the command outside a project with controlled local version and environment values, both with and without OpenSSL information.

**Acceptance Scenarios**:

1. **Given** a known CLI version, **When** a contributor runs `specify version`, **Then** the report shows the CLI version, Python version, platform, architecture, OS version, and loaded OpenSSL version when available.
2. **Given** no OpenSSL version is available, **When** the contributor runs the default report, **Then** it omits the OpenSSL row and still succeeds.
3. **Given** the contributor only needs the CLI version, **When** they run the top-level `specify --version` or `specify -V`, **Then** either prints one `specify <version>` line and exits successfully instead of printing the detailed report.
4. **Given** a top-level version flag and a subcommand in the same invocation, **When** Specify processes the flag, **Then** it prints the shortcut version line and exits without running the subcommand.

### User Story 2 - Inspect local CLI capabilities (Priority: P2)

A contributor checks whether the running CLI advertises the features they need without contacting a release service.

**Why this priority**: Users can distinguish a CLI capability from project configuration or the availability of an external tool.

**Independent Test**: Run `specify version --features` outside a project with no network access or OpenSSL version information.

**Acceptance Scenarios**:

1. **Given** the running CLI, **When** the contributor requests `--features` without `--json`, **Then** the command displays the CLI version followed by readable `yes` or `no` capability entries, without collecting runtime or operating-system details.
2. **Given** different projects or no project at all, **When** the same CLI reports capabilities, **Then** it reports what that CLI supports rather than which integrations or workflows the project has installed.

### User Story 3 - Consume a machine-readable version report (Priority: P2)

An automation author reads one predictable report and can distinguish success from a diagnostic failure without parsing terminal text.

**Why this priority**: A stable report lets automation compare environments without depending on presentation formatting.

**Independent Test**: Compare both JSON invocations in the same controlled environment, then repeat with unavailable OpenSSL information and with an unexpected collection failure.

**Acceptance Scenarios**:

1. **Given** normal collection, **When** automation invokes `version --json` or combines it with `--features`, **Then** either invocation produces the same complete JSON object on standard output, with no banner, terminal formatting, or standard error output.
2. **Given** no OpenSSL version is available, **When** automation requests JSON, **Then** `runtime.openssl` is present with a `null` value and the command succeeds.
3. **Given** an unexpected collection or formatting failure while preparing the JSON report, **When** the command exits, **Then** it returns `1`, leaves standard output empty, and emits a single sanitized error object on standard error without a traceback or exception details.

### Edge Cases

- Installed version information takes precedence. If installed metadata is missing, or the runtime reports it as malformed, the command tries the source checkout's declared version. If that fallback cannot supply a version, the command reports `unknown` instead of contacting a release service.
- `--features` changes the text report only; it does not narrow the data when `--json` is also present.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Specify MUST expose `version` as a standalone command with `--features` and `--json` and no nested commands. Version reporting MUST work without an initialized project, use local information only, and leave the installation and project unchanged.
- **FR-002**: The default report MUST show the running CLI version, Python version, platform, architecture, and OS version, plus the loaded OpenSSL version if available. The top-level `--version` and `-V` shortcuts MUST print only `specify <version>` and take precedence over an accompanying subcommand.
- **FR-003**: `version --features` without `--json` MUST report the CLI version and readable `yes` or `no` capability values without collecting system or runtime information. It MUST display the capabilities in this order: `controlled_multi_install_integrations`, `integration_use_command`, `multi_install_safe_registry_metadata`, `integration_upgrade_command`, `self_check_command`, `workflow_catalog`, and `bundled_templates`. The text labels use spaces in place of underscores; this baseline reports all seven as enabled.
- **FR-004**: A successful JSON report MUST emit one object on standard output with `cli_version`, `runtime` (`python`, `openssl`), `system` (`platform`, `architecture`, `os_version`), and `features` (the capability keys and boolean values). Missing OpenSSL information MUST be `null`. `--features` MUST NOT change or filter the JSON result.
- **FR-005**: An unexpected failure preparing a JSON report MUST exit `1` with empty standard output and one JSON object on standard error. Its `error` object MUST have `code` set to `internal_error`, `message` set to `Unable to collect version information.`, and `details` set to an empty object.

### Key Entities *(include if feature involves data)*

- **Version report**: The running CLI version and, in the full report, its local runtime and operating-system information.
- **Capability entry**: A named boolean describing a capability of the running CLI, not a project's installed components.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Outside an initialized project and with no network access, the detailed report identifies the running version and the supplied environment values; both shortcuts return the same version in one line each.
- **SC-002**: The capability-only report displays all seven current capability entries and zero runtime or system entries.
- **SC-003**: In a fixed environment, both machine-readable invocations produce byte-for-byte identical output, with no diagnostics on success. Missing OpenSSL information preserves the field without preventing success.
- **SC-004**: A controlled failure while preparing the machine-readable report produces exactly one sanitized diagnostic, zero standard-output bytes, and a nonzero exit status.

## Assumptions

- This specifies current CLI behavior, not a redesign. Release comparisons and upgrades belong to `specify self`; MCP delivery is outside this baseline.
- Acceptance cases can supply controlled local version and environment values. Capability reporting describes the CLI itself and does not prove an external integration is ready to run.
