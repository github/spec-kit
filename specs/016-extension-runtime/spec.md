# Feature Specification: Agent Extension Runtime

**Feature Branch**: `feature-016-extension-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how extensions are used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Use extension commands and supporting artifacts (Priority: P1)

A project member invokes a delivered extension operation and receives the intended templates and scripts when the operation requests them.

**Why this priority**: An extension must behave predictably alongside other project customizations.

**Independent Test**: Deliver one extension command and resolve a supporting artifact with competing contributions and an invalid declared asset.

**Acceptance Scenarios**:

1. **Given** an enabled extension with a compatible command, **When** its operation is delivered, **Then** it is available in the agent's supported command or skill representation.
2. **Given** a valid manifest declaring an artifact whose target is missing or unsafe, **When** that contribution is evaluated, **Then** the extension's convention-named file is not substituted.
3. **Given** two eligible extension contributions at the same priority, **When** an otherwise unoverridden replacement is requested, **Then** the alphabetically earlier extension ID wins.

### User Story 2 - Run an extension hook at a Spec Kit phase (Priority: P2)

A project member uses extension hooks to supplement an agreed point in a Spec Kit operation.

**Why this priority**: Mandatory and optional steps must not be confused with one another.

**Independent Test**: Configure eligible automatic and optional hooks, a disabled hook, and a false condition for the same phase; inspect the executor's hook output.

**Acceptance Scenarios**:

1. **Given** multiple eligible hooks, **When** the hook executor resolves the phase, **Then** lower priority values appear first, with ties retaining registration order.
2. **Given** both automatic and optional hooks, **When** the operation processes the resolved hooks, **Then** the automatic hook is identified for execution and the optional hook is presented for choice; disabled hooks and false or invalid conditions are excluded by the executor.

### User Story 3 - React to an agent-native event (Priority: P3)

An extension author supplies a runnable handler for an agent lifecycle event.

**Why this priority**: Agent lifecycle events must work without sending command instructions to the model.

**Independent Test**: Register two valid handlers for a supported event and fire it through a compatible integration.

**Acceptance Scenarios**:

1. **Given** two eligible extension handlers, **When** native event configuration is refreshed and the event fires, **Then** both handlers can run their declared scripts through the integration's event surface.
2. **Given** an unsupported event, **When** native event configuration is refreshed, **Then** no native subscription is created for it. If a supported subscription later fires without a runnable script, no handler runs.

### Edge Cases

- A safe unregistered extension directory can contribute an artifact at default priority 10 without gaining installation ownership. A corrupt registry fails artifact resolution; a disabled registered directory does not re-enter as an unregistered one.
- Legacy naming can apply if the manifest is absent, unreadable, invalid, or does not declare the artifact; an authoritative declaration is different.
- A valid explicit user event mapping for an integration replaces its accumulated handlers; disabling event delivery suppresses the whole set.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver extension commands through compatible integrations and resolve supporting templates and scripts separately using artifact eligibility, precedence, and declared paths.
- **FR-002**: Respect authoritative declarations, safe legacy lookup, extension enablement, priority, and registry integrity without treating discoverable directories as installed entries.
- **FR-003**: Resolve enabled, condition-eligible phase hooks in priority order and distinguish automatic execution instructions from optional prompts. The hook executor owns condition evaluation.
- **FR-004**: Materialize supported native events as script handlers, not model instructions. Accumulate eligible extension handlers over built-in defaults unless a valid user mapping replaces the set or event delivery is disabled.
- **FR-005 — Manifest validation**: Require an `extension.yml` mapping with `schema_version: "1.0"` and mapping sections `extension`, `requires`, and `provides`. Require string `id`, `name`, `version`, and `description`; validate the lowercase alphanumeric-and-hyphen ID and release version. Require a nonempty string `requires.speckit_version` and evaluate its constraint at compatibility checking. Validate declared commands, templates, scripts, hooks, and events against their respective shapes and field rules. Invalid input MUST yield a manifest or compatibility diagnostic, not an unhandled error.

### Key Entities

- **Extension contribution**: A command, template, script, hook, or native event declaration.
- **Phase hook**: An automatic or optional command bound to a Spec Kit phase.
- **Native event handler**: A runnable script dispatched by a compatible coding agent.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Artifact cases produce the expected winner and zero convention fallback within an extension for a broken authoritative declaration.
- **SC-002**: In a mixed hook fixture, every eligible hook appears once in the expected order, and no disabled or condition-rejected hook appears.
- **SC-003**: Two valid native handlers remain available for the same supported event; the event sends zero command bodies to the model.
- **SC-004**: A valid manifest is accepted; fixtures with missing or mistyped sections, unsupported schema, invalid compatibility constraints, or malformed contributions are rejected with diagnostics.

## Assumptions

- Management is covered by the [extension CLI baseline](../002-specify-extension/spec.md) and [event CLI baseline](../004-specify-event/spec.md). The [native event runtime spec](../021-event-runtime/spec.md) covers subscription and dispatch across integrations.
- The [extension design](../../design/extension.md) and [extension authoring reference](../../docs/extensions/api.md) distinguish artifact, hook, and native event lookup.
