# Feature Specification: Remote Catalog and Release Resolution

**Feature Branch**: `feature-032-remote-catalog-resolution`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline shared remote catalog and release resolution behavior."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Resolve one authoritative entry (Priority: P1)

A project operator can tell which catalog supplies a component and whether it permits installation.

**Why this priority**: A lower source must not silently override a discovery-only entry or supply a version its owner did not advertise.

**Independent Test**: Configure overlapping entries at different source priorities and compare search, lookup, and installation eligibility.

**Acceptance Scenarios**:

1. **Given** two valid entries for the same ID, **When** an operator searches or looks it up, **Then** only the higher-priority entry can win and the result retains its source and installation policy.
2. **Given** the winning entry is discovery-only or lacks the requested historical release, **When** the operator tries to install that entry or release, **Then** resolution does not borrow permission or a release from the lower source.
3. **Given** an advertised historical version, **When** it is selected, **Then** the result uses that release's metadata and advertised version spelling, not current-only download or compatibility fields.
4. **Given** comparable valid entries from the source types below, **When** an operator looks them up and attempts installation by ID, **Then** each is discoverable, but only install-enabled sources pass the source-policy check.

### User Story 2 - Discover components when a source is unavailable (Priority: P1)

An operator can use supported cache or offline data without mistaking rejected or malformed source data for an approved result.

**Why this priority**: Unavailability and rejection call for different operator actions.

**Independent Test**: Compare fresh and expired cached data, unreachable sources, and rejected URLs against a stack with another readable source.

**Acceptance Scenarios**:

1. **Given** expired workflow or step catalog data, **When** the refresh fails with a transport or read error, **Then** usable stale data can be returned; a URL-policy rejection does not qualify for stale fallback.
2. **Given** a built-in bundle catalog is unavailable online, **When** a packaged snapshot is available, **Then** it can be used. Malformed or unsafe live data is not masked by that snapshot.
3. **Given** a plain HTTP catalog source, including loopback, **When** it is resolved, **Then** the catalog rejects that source before making a request to it.

### Edge Cases

- Extensions, presets, integrations, workflows, and step types select one layer: environment override, active project stack, active user stack, then built-ins. Lower numeric values win within that layer; ties preserve configuration order.
- Bundles merge source IDs across built-in, user, and project scopes, with the most local configuration winning per ID. Ties use source ID. Bundles have no equivalent environment override and can also use local and built-in sources.
- Malformed metadata is not a valid winning entry. Domain-specific rules differ: targeted preset lookup rejects a malformed matching entry even where search skips it; malformed integration release history can invalidate a source before winner selection; bundle lookup fails on a source error rather than skipping it.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Resolve the effective source stack using the component family's scope and priority rules. Require HTTPS for remote catalog sources and apply destination policy to redirects.
- **FR-002**: Retain provenance and installation policy from the winning valid entry. Apply shadowing before search filtering, and do not consult a shadowed entry for installation permission.
- **FR-003**: Select current or exact advertised historical releases from the winner; preserve advertised spelling and isolate historical release metadata from current-only fields.
- **FR-004**: Apply the family's documented cache and source failure rules. The five replacement-layer catalog families use one-hour caches; bundle catalogs have no general remote TTL cache and use packaged built-in snapshots for unavailability, not as a substitute for rejected data.
- **FR-005**: Keep workflow and step URL-policy rejection outside stale fallback. Reject duplicate workflow-step fields or IDs as validation errors rather than silently skipping the invalid source.
- **FR-006**: Apply the source defaults below to the winning entry. Discovery-only sources MUST allow discovery without granting installation by ID from that source.

### Catalog Source Policy

| Source | Default installation policy | What the listing means |
| --- | --- | --- |
| Built-in official | Install-enabled, subject to normal package eligibility checks. | Spec Kit supplies the catalog source. A listing does not mean the component ships in the Spec Kit wheel. |
| Built-in community | Discovery-only. | Maintainers check submission metadata for completeness and format; they do not review, audit, or endorse the component code. Users must vet the exact release before installing or using it through another source. |
| Other hosted catalogs | Project and user sources are discovery-only unless explicitly configured to allow installation. Environment overrides are install-enabled where supported; bundles have no such override. | Installation permission is a policy choice, not a security endorsement. |

See the [community catalog guidance](../../docs/community/overview.md) for vetting and publishing information.

### Key Entities

- **Catalog source**: A discovery input with scope, priority, and installation policy.
- **Winning entry**: The component record that remains after precedence and validation.
- **Release record**: Metadata for the current or one advertised historical version.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Across all six families, overlapping valid entries yield one winner and zero installs based on a shadowed entry's permission or historical version.
- **SC-002**: A historical release fixture carries zero fields that appear only on the current release.
- **SC-003**: HTTP source fixtures make zero requests to rejected destinations; rejected workflow or step refreshes and malformed bundle responses use zero stale or snapshot substitutions respectively.
- **SC-004**: A valid community or unapproved hosted entry is discoverable but produces zero installs by ID from that source. A valid official or explicitly install-enabled hosted entry passes the source-policy check.

## Assumptions

- This baseline describes existing per-family behavior, not a new shared implementation. See [Remote Catalog Contracts](../../design/catalogs.md) for detailed failure rules and [outbound authentication](../014-outbound-authentication/spec.md) for credential handling.
