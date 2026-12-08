# Feature Specification: Agent Integration Runtime

**Feature Branch**: `feature-015-integration-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how the integration primitive is used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Invoke a delivered command (Priority: P1)

A project member invokes a Spec Kit operation using the selected coding agent's command or skill surface.

**Why this priority**: Users need the operation to appear in the form their agent actually understands.

**Independent Test**: Deliver the same eligible command to a command-backed agent in command and skills modes and invoke it from each surface.

**Acceptance Scenarios**:

1. **Given** a command-backed integration in command mode, **When** an eligible command is delivered, **Then** the agent exposes its native command representation.
2. **Given** a compatible skills mode or native skill integration, **When** the same operation is delivered, **Then** the agent uses its skill representation rather than an additional command copy for that delivery.

### User Story 2 - Dispatch an agent from a workflow (Priority: P2)

A workflow author chooses an agent for a named command or a freestanding prompt.

**Why this priority**: Interactive availability does not mean a workflow can launch the same agent unattended.

**Independent Test**: Run a named command and an inline prompt against a dispatch-capable integration, then repeat with a missing executable and an unsupported setting.

**Acceptance Scenarios**:

1. **Given** a usable explicit step integration and a different workflow default, **When** the step runs, **Then** it uses the explicit integration without changing the project's active integration.
2. **Given** an available dispatch-capable integration, **When** command and prompt steps run, **Then** the command uses the integration's named invocation with the supplied arguments and the prompt sends its resolved text without requiring a command file.
3. **Given** a missing executable, unsupported dispatch surface, or rejected setting, **When** the step attempts dispatch, **Then** it fails without calling a different agent.

### User Story 3 - Use only authorized external adapters (Priority: P3)

A project member can discover an external adapter without giving it permission to run.

**Why this priority**: Installing or copying a project must not silently confer execution consent.

**Independent Test**: Inspect an external catalog entry and compare dispatch from an authorized project with dispatch after copying the project or changing the package.

**Acceptance Scenarios**:

1. **Given** a discoverable adapter without local consent, **When** a user inspects its catalog metadata, **Then** inspection does not load the adapter.
2. **Given** an installed adapter whose package contents or project no longer match the local grant, **When** it is selected for dispatch, **Then** its code does not run under the old grant.

### Edge Cases

- A malformed integration or model value fails rather than being treated as an unset value.
- A missing recorded integration leaves the special `auto` input default unresolved; it is not a fallback to a second agent.
- An expression that resolves a dispatch setting to empty or null suppresses that setting for the step; a literally unset step field inherits its workflow default.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver eligible operations in their integration-specific command or skill representation; treat artifact delivery and noninteractive dispatch as independent capabilities.
- **FR-002**: Use the step's integration and model when supplied and the corresponding workflow defaults when unset. A workflow can use the recorded project integration by wiring its specially defaulted `integration` input (`auto`) into selection; do not assume every omitted setting implicitly selects the active project agent.
- **FR-003**: Dispatch a named command with the integration's invocation and resolved arguments; dispatch a prompt as resolved text without named command lookup. Report launch failure or a nonzero exit as failure.
- **FR-004**: Apply supported per-step dispatch settings and reject unsupported or invalid settings before launching the agent. For command steps, reject invalid integration-specific arguments or options instead of silently ignoring them.
- **FR-005**: Keep workflow agent selection scoped to the invocation and external adapter authorization scoped to the local user, project, adapter identity, and verified package contents. Metadata discovery alone MUST NOT authorize or load an adapter.
- **FR-006 — Invocation notation**: Render setup guidance and extension-hook invocations with the selected integration's native prefix and command-name separator for its effective delivery mode. Do not assume all skills use the same notation: supported forms include `$speckit-<name>`, `/skill:speckit-<name>`, and slash invocations with the integration's dot or hyphen separator.

### Key Entities

- **Integration**: The coding agent's delivery and dispatch capabilities.
- **Delivered operation**: A command or skill available in the agent's native surface.
- **Dispatch request**: One named command or prompt, with its selected agent and settings.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In both compatible delivery modes the operation is invocable through exactly one representation from that delivery.
- **SC-002**: Named-command and inline-prompt cases each use the expected agent; overriding it changes zero project integration settings.
- **SC-003**: Across the unavailable-agent, rejected-setting, and changed-package cases, no unintended agent invocation or unauthorized adapter load occurs.
- **SC-004**: Representative command and skill delivery fixtures show an invocable native form in both setup guidance and hook invocations.

## Assumptions

- This describes the current checkout, not uniform features across all agents. Catalog management, update rollback, and outbound credentials are covered separately.
- The [integration CLI baseline](../003-specify-integration/spec.md), [integration design](../../design/integration.md), and [dispatch reference](../../docs/integrations/api.md) describe the surrounding contracts.
