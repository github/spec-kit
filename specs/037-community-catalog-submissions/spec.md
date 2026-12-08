# Feature Specification: Community Catalog Submissions

**Feature Branch**: `feature-037-community-catalog-submissions`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize community catalog intake, review, updates, and listing maintenance."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Submit or update a listing (Priority: P1)

A publisher can submit a tagged release or repair an existing listing without editing the generated catalog directly.

**Independent Test**: Trace a new submission, version update, and metadata repair through intake and draft review.

**Acceptance Scenarios**:

1. **Given** an extension, preset, bundle, or workflow-step submission issue, **When** it is opened, **Then** intake does not run validation until an authorized maintainer applies the applicable submission label.
2. **Given** complete valid metadata, **When** validation finishes, **Then** it proposes a draft catalog change for maintainer review, not direct publication.
3. **Given** a hand-edited catalog PR or unpinned release URL, **When** it is reviewed or validated, **Then** it does not bypass submission requirements.

### User Story 2 - Understand review and removal boundaries (Priority: P1)

A maintainer can manage a listing without certifying the underlying code; users know they must vet components before installation.

**Independent Test**: Review published guidance and exercise a listing correction and a delisting request with non-production fixtures.

**Acceptance Scenarios**:

1. **Given** an accepted listing, **When** users read the catalog guidance, **Then** they can distinguish metadata and provenance checks from a security audit or endorsement.
2. **Given** a request to delist an entry, **When** a maintainer handles it, **Then** the delivered guidance identifies the authorized route and downstream catalog changes without promising removal of installed copies.

### Edge Cases

- Where a family uses individual files for catalog installation, file URLs and digests are distinct from evidence for installing the pinned release archive.
- Family-specific submission and validation rules apply; do not imply every catalog has the same form or automated intake.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver canonical submission forms and publishing guides for supported intake paths, including new entries, version updates, and metadata repairs. Require release metadata, pinned source locations, and applicable provenance or integrity information.
- **FR-002**: Deliver maintainer-triggered validation that reports invalid submissions and proposes valid catalog changes for maintainer approval. Do not install, execute, review, or audit submitted code as part of catalog acceptance.
- **FR-003**: Deliver guidance for maintainers to handle delisting requests and update the catalog and its generated listings. Do not imply a self-service delisting workflow already exists.
- **FR-004**: Tell users that community listings are for discovery and that they must vet the exact component before installation or use. Do not describe validation as endorsement or code support.
- **FR-005 — Preset and workflow-step validators**: Reject inconsistent submission, release, or manifest metadata and reject a generated catalog change that does not match the validated submission and catalog snapshot. Distinguish a submission defect, an environmental blocker, and generated output that needs repair; none qualifies as successful validation.
- **FR-006 — Maintainer notification**: Notify maintainers when an issue opens with an extension, preset, bundle, or workflow-step submission label, or when one of those labels is added later. Do not post again if the notification already exists. Notification does not validate, approve, or publish a submission.

## Success Criteria *(mandatory)*

- **SC-001**: An invalid submission makes zero catalog changes; a valid submission produces a draft, with zero publication before maintainer approval.
- **SC-002**: Publishing guidance explains the metadata-only review boundary and provides a maintainer route for each supported listing change, including delisting.
- **SC-003**: Preset and workflow-step fixtures with bad submission metadata, an environmental blocker, or an incorrect generated entry produce distinct failure outcomes and zero successful catalog proposals.
- **SC-004**: Labeled-at-opening and labeled-later fixtures each receive one notification; repeated qualifying events on an already-notified issue add none, and unrelated labels trigger none.

## Assumptions

- [Contributor intake guidance](../../CONTRIBUTING.md#community-catalog-submissions) and [community documentation](../../docs/community/overview.md) support publishers and maintainers. [Catalog resolution](../032-remote-catalog-resolution/spec.md) governs client behavior. Delisting guidance is a requested deliverable, not a claim that a formal procedure is already documented.
