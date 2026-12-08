# Feature Specification: Agent Bundle Runtime

**Feature Branch**: `feature-018-bundle-runtime`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Specify how bundles are used at runtime by the agent."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Use the bundled components through their normal surfaces (Priority: P1)

A project member installs a coordinated setup and uses its resulting commands and workflows as ordinary Spec Kit components.

**Why this priority**: A bundle is a setup and ownership unit, not another program the agent runs.

**Independent Test**: Install the first-party `assess` bundle, observe that no workflow starts, and explicitly run its installed `assess` workflow.

**Acceptance Scenarios**:

1. **Given** an initialized project and a compatible bundle, **When** installation succeeds, **Then** the declared components are available through their normal surfaces and the project's active integration is unchanged.
2. **Given** the installed assessment workflow, **When** the user runs it and approves its review gate, **Then** it completes according to its own definition; a `go` verdict does not automatically invoke `specify`.
3. **Given** the installed `bugfix` workflow, **When** the run reaches its assessment review gate without a decision, **Then** the workflow's ordinary gate behavior governs whether work proceeds.

### User Story 2 - Keep independently supplied or shared functionality (Priority: P2)

A project member removes a bundle without unnecessarily losing components they use elsewhere.

**Why this priority**: Bundle ownership must not imply ownership of every installed dependency.

**Independent Test**: Install compatible independent, shared, and exclusively contributed components in a project, remove one bundle, and inspect availability.

**Acceptance Scenarios**:

1. **Given** a compatible independently installed component required by a bundle, **When** the bundle is installed and removed, **Then** the component is neither adopted nor removed.
2. **Given** a component another bundle still requires, **When** its contributing bundle is removed, **Then** the component is retained and ownership transfers where needed.
3. **Given** an exclusive contribution that no surviving bundle needs, **When** its owning bundle is removed successfully, **Then** it is no longer provided by that installation.

### Edge Cases

- A bundle reference expands into the owning bundle's component plan. It is not an independent installed bundle or an executable workflow call.
- Agreeing repeated declarations supply one component; unresolved conflicting declarations fail setup, rather than producing competing runtime choices.
- Bundle provenance does not make a disabled workflow runnable, register a missing step, or override component-specific integration and artifact rules.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Make the bundle's extensions, presets, step types, and workflow definitions available through their respective component surfaces. A bundle MUST NOT add an independent agent invocation, executor, or workflow run.
- **FR-002**: Leave an existing project's active integration unchanged and require a separate invocation to execute an installed workflow.
- **FR-003**: Apply standard component runtime behavior after installation, including normal command delivery, artifact resolution, step loading, workflow gates, and explicit handoffs.
- **FR-004**: Use bundle records to distinguish required from contributed components; preserve independently supplied and still-required shared components on removal.

### Key Entities

- **Bundle**: A named setup with a list of coordinated component requirements.
- **Component**: An extension, preset, step package, or workflow, each with its own runtime role.
- **Ownership record**: The distinction between required and contributed components.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Installing either first-party example creates zero workflow runs and changes zero active integration selections.
- **SC-002**: Explicitly running an installed workflow observes the same run and gate behavior as an equivalently installed definition without its bundle record.
- **SC-003**: A successful removal retains both the independent and shared fixtures and removes the exclusively contributed fixture.

## Assumptions

- This documents runtime handoff and availability, not installation mechanics. See the [bundle CLI baseline](../007-specify-bundle/spec.md), [bundle reference](../../docs/bundles/api.md), and the first-party [assess](../../bundles/assess/README.md) and [bugfix](../../bundles/bugfix/README.md) guides.
- The [Bug Fix bundle](../../bundles/bugfix/bundle.yml) pins the `bug` extension at `1.0.2` and the `bugfix` workflow at `1.0.1`. The [Idea Assessment bundle](../../bundles/assess/bundle.yml) pins the `assess` extension at `1.0.3` and the `assess` workflow at `1.0.0`. These catalog-discovered recipes pair existing components; neither adds a separate runtime. See the [bug fix commands](../024-bug-fix-commands/spec.md), [idea assessment commands](../025-idea-assessment-commands/spec.md), and [shipped workflows](../027-shipped-workflows/spec.md).
