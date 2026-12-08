# Feature Specification: Distribution Contents and Installability

**Feature Branch**: `feature-041-distribution-installability`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Specify distribution contents and what an installed artifact must support without a source checkout."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Install and bootstrap from the release artifact (Priority: P1)

A user can install Specify and initialize a project from bundled assets without a source checkout or access to a remote catalog.

**Independent Test**: Install the built wheel and its prepared runtime dependencies in a clean environment outside the checkout. Prevent network access, then invoke Specify and initialize with a bundled integration.

**Acceptance Scenarios**:

1. **Given** a compatible environment with the wheel and its dependencies available locally, **When** installed without an index, **Then** the `specify` entry point runs and reports the installed release version.
2. **Given** the wheel is installed and the source tree is unavailable, **When** core initialization runs without optional external components, **Then** it can find the bundled templates, commands, selected script family, and default workflow without a network request.
3. **Given** optional components designated as bundled, **When** the appropriate install commands request them, **Then** they are available from the installed package without relying on source-checkout fixtures.

### User Story 2 - Verify both distributions before publication (Priority: P1)

A maintainer can confirm the source distribution can reproduce the required wheel contents and that the published files do not rely on undeclared checkout assets.

**Independent Test**: Build a wheel directly and build another from the unpacked source distribution. Compare their required inventories and try an isolated installation from each.

**Acceptance Scenarios**:

1. **Given** an unpacked source distribution and a prepared build environment, **When** a wheel is built from it, **Then** that wheel has the same required inventory and entry-point behavior as the directly built wheel.
2. **Given** a wheel missing a required asset or containing only a catalog listing for a component promised as bundled, **When** distribution validation runs, **Then** it reports the missing payload as a release-blocking failure.

### Edge Cases

- A packaged bundle catalog snapshot supports discovery; it does not promise that every listed bundle manifest or component archive ships in the wheel.
- Editable installs may resolve assets from the checkout. Passing editable-install tests does not establish that wheel installations can find those assets.
- Offline installation assumes compatible dependency artifacts are already available. It does not make optional remote downloads available.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Wheel contract**: Ship the Specify entry point, runtime code and dependency metadata, core page and command templates, editor settings, and Bash, PowerShell, and Python scripts needed for supported initialization paths.
- **FR-002 — Bundled component inventory**: Ship the five first-party extensions (`git`, `agent-context`, `assess`, `bug`, `github`), three first-party workflows (`speckit`, `bugfix`, `assess`), the `lean` and `constitution-sync` presets, and official and community bundle catalog snapshots. Do not depend on checkout-only examples or test fixtures for these payloads.
- **FR-003 — Source distribution contract**: Include the source and build inputs needed to produce an installable wheel with the same required inventory from an unpacked source distribution; byte-for-byte equality is not required.
- **FR-004 — Artifact verification**: Deliver inventory and clean-install checks against built distributions rather than only the editable checkout. Verify the installed entry point, version, and representative offline initialization; report missing required contents or failed smoke checks before publication.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Both wheel build paths contain every required inventory item, and each resulting wheel exposes one working `specify` entry point from outside the checkout.
- **SC-002**: Representative installed-wheel bootstrap fixtures produce the expected core assets without accessing a source checkout or making network requests.
- **SC-003**: Dropping any required bundled asset from an artifact causes validation failure before publication.

## Assumptions

- The current wheel manifest establishes the baseline inventory. The source-distribution rebuild and clean-install checks are delivery requirements, not a claim that the current publishing workflow enforces them.
- [Specify Init](../001-specify-init/spec.md) owns initialization behavior, and [Release and Publishing](../036-release-publishing/spec.md) owns version orchestration, publication, and recovery. The [air-gapped installation guide](https://github.github.io/spec-kit/install/air-gapped.html) is the delivered procedure for preparing and using local dependency artifacts.
