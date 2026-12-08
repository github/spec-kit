# Feature Specification: `specify self` command hierarchy

**Feature Branch**: `feature-009-specify-self`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify self` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Check for a newer CLI release (Priority: P1)

A CLI user checks whether a newer release is available without changing the installed tool or any project.

**Why this priority**: Users need to know whether to act before they change a working installation.

**Independent Test**: Supply controlled release responses for a newer release, an equal or older release, and an unavailable release. Compare the reported result and confirm the installation stays unchanged.

**Acceptance Scenarios**:

1. **Given** a known installed version, **When** `specify self check` finds a newer stable release, **Then** it shows both versions and provides the upgrade command and manual installation alternatives.
2. **Given** an installed version equal to or newer than the latest stable release, **When** the user checks, **Then** the command reports that the installation is up to date.
3. **Given** an unknown installed version and a valid latest release, **When** the user checks, **Then** the command reports that it cannot determine the current version, shows the latest release, and provides manual alternatives without claiming the installation is up to date.
4. **Given** a network failure (including timeout), authentication failure, HTTP error, or returned tag that is not a valid version, **When** the user checks, **Then** the command exits `0` with a diagnostic rather than a version comparison. The handled diagnostic MUST NOT expose raw request URLs, credential values, or a traceback. An invalid tag string is replaced by a placeholder in the output and manual examples. A malformed response body, such as invalid JSON or a missing tag field, fails the command instead of taking the handled exit-`0` path.

### User Story 2 - Preview or perform a CLI upgrade (Priority: P1)

A CLI user previews the proposed change or updates a supported installation to the latest stable release or a specific release.

**Why this priority**: Users need control over which version they install and whether an invocation changes anything.

**Independent Test**: Use isolated `uv tool` and `pipx` installations or controlled stand-ins. Compare a dry run, an implicit update, an explicit downgrade, and a repeat request for the installed version.

**Acceptance Scenarios**:

1. **Given** a detected `uv tool` or `pipx` installation, **When** the user runs `upgrade --dry-run` with a resolved target, **Then** it shows the method, current version, target version, and proposed installer command or why none is available, without launching the installer.
2. **Given** a supported installation and a usable installer, **When** the user runs `upgrade` and the latest stable release is newer, **Then** the command runs the matching installer without prompting and reports success only if a subsequent version check resolves to the target release.
3. **Given** a supported installation and a valid `--tag`, **When** the user runs `upgrade`, **Then** the command uses the requested release without looking up the latest release. If the target is older than the installed version, it announces and permits a downgrade.
4. **Given** a supported installation with a usable installer, **When** the installed version equals the pinned target or is at least as new as the unpinned target, **Then** a real upgrade exits successfully without reinstalling. If the installed version is unknown, the command cannot use this shortcut.

### User Story 3 - Understand why the CLI was not upgraded (Priority: P2)

A CLI user distinguishes a successful no-op from a real failure and knows whether to retry or follow manual instructions.

**Why this priority**: Exit status alone does not always tell the user whether the installed version changed.

**Independent Test**: Exercise each non-upgradable installation type and use controlled cases for invalid targets, unavailable installers, installer failures and timeout, and a mismatched verification result.

**Acceptance Scenarios**:

1. **Given** an ephemeral `uvx` invocation, source checkout, or unrecognized installation, **When** the user runs `upgrade` with or without `--dry-run`, **Then** the command provides guidance for that installation type and exits `0` without changing it. Without a pin, these paths skip the latest-release lookup.
2. **Given** Specify is running from the `uv tool` environment that would be replaced on Windows, **When** the user requests an otherwise actionable upgrade, **Then** it prints the command to run after Specify exits and exits `0` without changing the installation.
3. **Given** an invalid explicit tag or a required latest release that cannot be resolved or validated, **When** the user runs `upgrade` or previews it, **Then** it reports the target error and exits `1` without launching the installer.
4. **Given** a supported installation but a missing or rejected installer, **When** the user requests a real upgrade, **Then** it exits `3` without launching that installer. A dry run can report the same installer limitation and still exit `0`.
   Exit `3` also applies if launching the installer fails because its executable is missing or invalid. An unexpected OS launch error, such as exhausting available file descriptors, exits `1` instead.
5. **Given** an installer starts, **When** it returns a nonzero exit status, **Then** the CLI propagates it. If Specify instead reaches its configured installer timeout, it exits `124` with a timeout diagnostic. If the installer exits `0` but the verified version is missing or wrong, Specify exits `2` without claiming success.

### Edge Cases

- Latest-release lookups use a five-second request timeout and accept metadata responses of at most 1 MiB encoded as UTF-8. An oversized or undecodable response fails as invalid response data, not as a handled network outage. HTTP `403` and `429` are reported as rate limiting with guidance to configure a GitHub token. Other HTTP failures report the status code.

- Upgrade detection honors current and legacy default tool locations and relocated installations configured with `UV_TOOL_DIR`, `PIPX_HOME`, or `XDG_DATA_HOME`. Relative `UV_TOOL_DIR` and `PIPX_HOME` values resolve from the current directory; only `PIPX_HOME` expands a leading `~`. Relative `XDG_DATA_HOME` values, including ones starting with `~`, are ignored.
- Upgrade checks the executable location and editable-install evidence before consulting installer registries. An existing executable at an unsupported location is not reclassified by a matching `uv` or `pipx` registry entry.
- When ownership is determined through installer registries, upgrade recognizes an installer only if exactly one registry matches and no registry probe was rejected. If ownership remains unrecognized, it gives guidance and exits `0` without running an upgrade, even if a rejected probe was accompanied by a match in the other registry.

- `--tag` accepts `vMAJOR.MINOR.PATCH` (including an uppercase `V` prefix) and supported dev, alpha, beta, release candidate, and build suffix forms. Bare versions, branches, commit hashes, and `latest` are not valid pins.
- A real upgrade on a supported installation checks installer availability before deciding that the requested version is already installed. Previewing does not run the upgrade installer, but an unpinned preview for a supported installation can still look up the latest release.
- Exit codes `2`, `3`, and `124` can also be returned by the installer itself. The diagnostic distinguishes those failures from Specify's own verification, installer availability, and timeout outcomes.
- If the installer runs and returns `126`, Specify propagates `126` as an installer failure rather than treating the executable as invalid.
- Verification requires a successful `--version` process and reads its standard output, not standard error. It takes the first parseable version token on a line beginning with `specify` or `specify-cli` (case-insensitive) and accepts a version equivalent to the target, such as `1.0.0rc1` for `v1.0.0-rc1`.
- The installer has no default timeout. `SPECIFY_UPGRADE_TIMEOUT_SECS` caps the wait when set to a finite, positive number of seconds, including fractions. Zero, negative, nonnumeric, and nonfinite values produce a warning and leave the timeout unset. After the installer exits `0`, verification runs a fresh `specify --version` with a separate 10-second timeout. It prefers the original executable if it remains a usable Specify entry point, otherwise it searches `PATH`. A missing executable, failed probe, or timed-out probe is treated as a missing verified version. An installer failure or verification mismatch is not a promise that the previous version was restored.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: `specify self` MUST expose `check` and `upgrade` without requiring an initialized project. Neither command MUST update project scaffolding.
- **FR-002**: `check` MUST compare the installed version with the latest stable release when both are known. It MUST report an available update or an up-to-date installation without launching an installer. It MUST distinguish handled lookup failures and invalid tag strings from malformed release responses, as described in User Story 1, without reporting any of them as a successful comparison.
- **FR-003**: `upgrade` MUST accept `--dry-run` and an optional `--tag`. A valid explicit pin MUST bypass the latest-release lookup; an unpinned upgrade MUST resolve the latest stable release only for automatically upgradable installation methods.
- **FR-004**: A dry run MUST NOT launch the upgrade installer. It MUST show the detected method, current and target versions, and proposed installer command or limitation for supported installation methods; other methods MUST receive installation-specific guidance.
- **FR-005**: A real upgrade MUST use the installer corresponding to a supported `uv tool` or `pipx` installation without prompting. It MUST avoid implicit downgrades and reinstalling an equivalent requested version, while allowing an explicit downgrade. An ephemeral invocation, source checkout, unknown installation, or in-use Windows `uv tool` environment MUST get guidance rather than an automatic upgrade.
- **FR-006**: Automatic installation MUST refuse an unavailable or rejected installer and MUST verify the resolved CLI version before reporting success. Release or tag errors, installer availability errors, timeouts, installer exit statuses, and verification mismatches MUST be reported as described in User Story 3.
- **FR-007**: Automatic upgrades MUST honor the relocated-installation detection rules above. They MUST exclude GitHub credential variables from the installer environment, including `GH_` and `GITHUB_` prefixed variables and recognized vendor-prefixed GitHub credentials, matched without regard to case.

### Key Entities *(include if feature involves data)*

- **CLI installation**: The currently invoked Specify tool, its version if known, and how it was installed or launched.
- **Target release**: The current stable release or an explicitly requested release tag.
- **Upgrade outcome**: A preview, verified change, no change with guidance, or failure with a diagnostic and exit status.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Across newer, equal, ahead, unknown, unavailable, and invalid-release cases, one check reports the appropriate outcome and makes zero installation changes.
- **SC-002**: Across supported and unsupported preview cases, no upgrade installer runs; the output identifies the proposed action or why no automatic action is available.
- **SC-003**: An eligible upgrade and an explicit downgrade each invoke exactly one install attempt and report success only after the new version is verified. An already-satisfied target invokes zero install attempts.
- **SC-004**: Every failure case in User Story 3 returns the expected status and diagnostic, including distinguishing a Specify timeout from an installer failure with the same exit code.

## Assumptions

- This is a baseline of existing behavior, not a redesign. It covers the CLI tool installation, not the standalone `specify check` environment scan, `specify version`, or updates to integrations and other project files.
- The default target comes from GitHub Releases when a lookup is required. Acceptance tests can use controlled release responses and installers without changing the user's installation.
