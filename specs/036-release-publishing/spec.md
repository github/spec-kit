# Feature Specification: Release and Publishing

**Feature Branch**: `feature-036-release-publishing`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize version selection, release outputs, publishing, and partial-release recovery."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Publish a verifiable release (Priority: P1)

A maintainer can trace all public outputs to the intended release revision.

**Independent Test**: Walk a normal release and a mismatched tag/package version through the automation in a non-publishing fixture.

**Acceptance Scenarios**:

1. **Given** an approved release version, **When** release preparation runs, **Then** it produces a version commit with changelog changes, tags that commit, and prepares the next development version for review separately.
2. **Given** a valid pushed release tag, **When** GitHub release creation runs, **Then** it publishes release notes without uploading per-agent archives. PyPI publication is separately initiated using the exact tag.
3. **Given** a missing or malformed tag or mismatched package version, **When** PyPI publication is requested, **Then** it does not upload distributions.

### User Story 2 - Recover missing outputs without changing release identity (Priority: P1)

A maintainer can finish an incomplete release without retagging or replacing published files.

**Independent Test**: Exercise runbook decisions for a missing GitHub Release, a missing distribution, and an existing file whose digest differs from the recovery artifact.

**Acceptance Scenarios**:

1. **Given** a valid tag with a missing output, **When** recovery begins, **Then** the maintainer checks each output independently and reuses the intended tag.
2. **Given** one distribution is already published, **When** recovery artifacts do not match its published digest, **Then** recovery stops before uploading.

### Edge Cases

- GitHub Release creation and PyPI publishing are independent. The runbook recommends checking the GitHub Release first but does not claim the workflows enforce that order.
- When the original build is unavailable, rebuilding from the same tag does not by itself prove identical artifacts.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver release preparation automation supporting explicit version selection and automatic patch increments, rejecting duplicate tags, and keeping the next development version separate from the tagged revision.
- **FR-002**: Deliver tag-driven GitHub release automation and separately dispatched PyPI publishing. Verify tag/package version agreement before building; publish a wheel and source distribution using authorized publishing.
- **FR-003**: Deliver a maintainer runbook for identifying and recovering missing outputs. Require independent verification of the tag, GitHub Release, wheel, and source distribution; compare already-published files before recovering partial uploads.
- **FR-004 — Extension release guard**: Require a version increase when an in-repository extension listed in the official catalog changes. Validate every official catalog version, including hosted-only entries, and require it to match the in-repository manifest version where one exists. Use the same version comparison rules as extension updates.

## Success Criteria *(mandatory)*

- **SC-001**: All published outputs for a normal release trace to one tagged version, and malformed or mismatched version fixtures cause zero publication.
- **SC-002**: Partial recovery creates only missing outputs; a digest mismatch causes zero uploads and no tag changes.
- **SC-003**: Extension content changed without a version increase, a malformed catalog version, and a catalog/manifest version mismatch each fail the release guard.

## Assumptions

- The [release runbook](../../.github/workflows/RELEASE-PROCESS.md) owns commands, authorization details, and troubleshooting. This spec does not authorize a live release.
