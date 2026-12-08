# Feature Specification: `specify check` command

**Feature Branch**: `feature-010-specify-check`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Create the specification for the `specify check` command hierarchy"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Check local tool availability (Priority: P1)

A contributor runs `specify check` to see which coding-agent and editor commands are available before choosing a setup.

**Why this priority**: A local inventory lets the contributor find missing tools without initializing a project or installing anything.

**Independent Test**: Run the command outside a project with controlled local tool availability and inspect the report.

**Acceptance Scenarios**:

1. **Given** a directory without a Spec Kit project, **When** the contributor runs `specify check`, **Then** it reports availability for known coding agents that use a CLI and for Visual Studio Code and Visual Studio Code Insiders separately.
2. **Given** an entry that does not need a CLI, **When** the contributor reads the report, **Then** it says `no CLI required` rather than `not found`. The `generic` entry is omitted, while the shared-scaffolding-only `none` entry is shown as needing no CLI.
3. **Given** missing tools, **When** the scan finishes, **Then** it reports their absence and exits `0` with the Specify CLI readiness message. If no coding-agent check succeeded, it suggests installing a coding agent; finding either editor alone does not suppress that suggestion.
4. **Given** no network access, **When** the contributor runs the scan, **Then** it does not need a release lookup. It points to `specify self check` for update information without invoking it.

### User Story 2 - Check tools required by installed integrations (Priority: P2)

A project contributor checks the executable requirements of the integrations installed in the selected project.

**Why this priority**: An installed integration can require different tools from the defaults used outside a project.

**Independent Test**: Use an isolated project with a registered installed integration and controlled executable availability. Check it from the project directory and through an explicit project override.

**Acceptance Scenarios**:

1. **Given** a registered installed integration that declares required and optional tools, **When** the contributor runs `specify check`, **Then** duplicate required names are checked once, optional names are not required, and the integration is marked available only when every required tool is found. Otherwise, the report names the missing required tools.
   With explicit required tools, `check` looks for the declared executables without running them or asking the integration to build its runtime command. Availability does not verify any declared tool version constraint.
2. **Given** an installed integration with no required tools declared, **When** it needs a CLI, **Then** the command checks the integration's resolved executable; when it does not need a CLI, the report says `no CLI required`.
3. **Given** `SPECIFY_INIT_DIR` points to an existing Spec Kit project, **When** the contributor runs the scan from another directory, **Then** the command uses the selected project's installed integrations. A relative override is resolved from the current directory.
4. **Given** an invalid project override, rejected project configuration, or integration metadata that fails to load, **When** the contributor starts the scan, **Then** the command reports the error and exits `1` rather than silently switching to another project or printing a readiness message.

### Edge Cases

- With no project override, the current directory is used; the check does not search ancestor directories for project records.
- Built-in checks recognize Claude Code's supported local install locations, the `kiro-cli` or `kiro` executable, and Rovo Dev's `acli` executable. Docker Agent is found if the standalone `docker-agent` executable is present or, if absent, if `docker agent version` exits `0` within five seconds. Docker alone, a failed probe, or a timeout does not count. The probe establishes plugin availability, not version compatibility, credentials, or operational health.
- Missing executables are inventory results, not command failures. If resolving an installed integration's executable raises a handled lookup error, the scan instead exits `1`, names that integration in the diagnostic, and does not print the readiness message.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Specify MUST expose `check` as a standalone command without subcommands or command-specific flags. It MUST support a local scan outside an initialized project without installing tools, changing project files, or looking up the latest release.
- **FR-002**: `check` MUST report known coding-agent command availability, skipping `generic` and labelling entries without a CLI requirement as such. It MUST check Visual Studio Code and Visual Studio Code Insiders separately from coding agents.
- **FR-003**: `check` MUST use the current directory unless a valid `SPECIFY_INIT_DIR` selects another project. It MUST report an invalid override, rejected project configuration, or integration metadata load failure and exit `1` without falling back.
- **FR-004**: For a registered installed integration, `check` MUST check the distinct executable names declared as required, treating an omitted required marker as required. If none are declared and a CLI is needed, it MUST check the resolved executable; otherwise, it MUST report that no CLI is required.
- **FR-005**: A completed scan MUST exit `0` and report CLI readiness even when tools are missing. It MUST suggest installing a coding agent only if none was found, and it MUST point to `specify self check` for release information.

### Key Entities *(include if feature involves data)*

- **Tool check result**: A coding-agent or editor entry reported as available, not found, or not requiring a CLI.
- **Installed integration requirements**: The selected project's executable declarations used to determine which tools an installed integration needs.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: One offline scan outside a project reports both editor editions and distinguishes available tools, missing tools, and entries needing no CLI, with zero installation or project changes.
- **SC-002**: In a project fixture with two distinct required executables and one absent optional executable, the integration reports available when both required tools are present and identifies the exact missing tool when one is absent.
- **SC-003**: A fixture with only an editor available exits `0` and suggests installing a coding agent. An invalid project override exits `1`, includes a diagnostic, and produces no readiness message.
- **SC-004**: The built-in Docker Agent check reports it available with a standalone executable or a successful plugin probe, and not found when neither exists or the plugin probe fails or times out.

## Assumptions

- This is a baseline of existing behavior. `specify check` inventories local executable availability; CLI release checks, installation, and upgrade are out of scope.
- User scenarios assume a controlled local environment so the availability of each executable and project record can be varied independently.
