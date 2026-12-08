# Feature Specification: Documentation and Publishing

**Feature Branch**: `feature-039-documentation-publishing`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize what documentation the project delivers, where it belongs, and how it is validated and published."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Find accurate guidance for the task at hand (Priority: P1)

A reader can learn a process, look up exact behavior, or prepare for an upgrade without reconciling competing pages.

**Why this priority**: A correct explanation is hard to use if readers cannot find it or encounter conflicting instructions first.

**Independent Test**: Trace a changed command, a changed onboarding path, and an incompatible upgrade through the docs site and relevant READMEs.

**Acceptance Scenarios**:

1. **Given** a change to a documented command, option, default, or output, **When** it is delivered, **Then** the affected reference and examples reflect the shipped behavior. Update an affected walkthrough or how-to when its steps or expected result change.
2. **Given** a change to installation or first use, **When** it is delivered, **Then** the affected installation or getting-started guidance reflects the new path. An upgrade requiring reader action explains who is affected and what to do.
3. **Given** a topic moves, **When** the change is published, **Then** repository links and site navigation point to the canonical destination, not a forwarding stub.

### User Story 2 - Publish documentation from its maintained sources (Priority: P1)

A contributor can preview the site, and a maintainer can publish only an artifact built from valid source content.

**Why this priority**: A successful deployment is not useful if it publishes broken navigation or stale generated listings.

**Independent Test**: Build a site fixture with a changed listing, a deleted listing, and a broken navigation target; repeat after correcting the target.

**Acceptance Scenarios**:

1. **Given** a community catalog entry changes or is removed, **When** the site is regenerated, **Then** its listing and detail page reflect the update or deletion without manual edits to generated output.
2. **Given** a broken internal link, invalid navigation target, missing expected generated page, or failed site build, **When** publication is attempted, **Then** the required check reports the failure and the artifact is not deployed.
3. **Given** valid sources and a supported build, **When** a contributor previews the site, **Then** the navigation and generated directories are available without requiring a production deployment.
4. **Given** a populated community directory, **When** browsing with scripting disabled, **Then** all entries and detail links remain usable. With scripting enabled, the supported search, filters, and sort controls refine the same listing.

### Edge Cases

- A catalog can be empty; its directory must show a useful empty state rather than a broken listing.
- Optional star counts may be unavailable offline or after a lookup failure. The site must not present unavailable counts as zero.
- Root and component READMEs may summarize their topic for orientation. Detailed guidance belongs on the canonical site page, not in a second parallel reference.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Documentation coverage**: Deliver getting-started guidance for installation and first use, how-tos for carrying out tasks, reference pages for exact behavior and configuration, and upgrade guidance for changes that require action. Update affected pages and examples with the relevant behavior change.
- **FR-002 — Canonical ownership**: Give each topic one canonical home. Update inbound repository links and the table of contents when moving a topic; do not leave forwarding stubs. Use relative links between site pages under `docs/`, full published GitHub Pages URLs when linking to site documentation from outside `docs/`, and a bottom **See also** section for related pages rather than duplicating their contents.
- **FR-003 — Generated directories**: Generate community listings and detail pages for extensions, integrations, presets, bundles, workflows, and workflow steps from their respective community catalogs. Remove stale detail pages and correct source metadata or generation rules rather than editing output. Do not retrieve or execute third-party package content to generate documentation.
- **FR-004 — Validation and deployment**: Deliver contributor preview instructions and automated checks for internal links and anchors, navigation targets, generated output, and successful site build. Deploy the checked artifact to GitHub Pages only from the authorized repository after those checks pass. Report failures rather than publishing partial output.
- **FR-005 — Directory controls**: Keep generated listings readable and their detail links navigable without JavaScript. When scripting is available, enhance populated listings with search, sorting, and applicable metadata filters; show role filtering for bundles, category and effect filtering for extensions, and declared-integration filtering for workflows.

### Key Entities

- **Canonical page**: The maintained location for a topic's detailed guidance.
- **Generated directory**: Listings and detail pages derived from a community catalog.
- **Publishable site artifact**: The output of successful generation, validation, and site build.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In a page-move fixture, every affected repository link and navigation entry points to the canonical destination, with zero forwarding stubs.
- **SC-002**: Across all six directory families, an update appears in the regenerated output and a deleted ID leaves zero stale listings or detail pages.
- **SC-003**: Each broken-link, broken-navigation, missing-output, and failed-build fixture results in zero deployments. A valid fixture can be previewed without deploying.
- **SC-004**: With scripting disabled, every generated listing entry and its detail link remains available. With scripting enabled, representative queries and filters return the entries whose catalog metadata matches.

## Assumptions

- [Documentation contributor guidance](https://github.com/github/spec-kit/blob/main/docs/README.md) owns local build commands; the [published site](https://github.github.io/spec-kit/) delivers reader guidance. The [Pages workflow](../../.github/workflows/docs.yml) already generates the directories and requires a successful build before deployment; this spec defines the validation outcomes to deliver, not a claim that every check is already enforced.
- [Testing and Validation](../034-testing-validation/spec.md) governs evidence for changes, [Release and Publishing](../036-release-publishing/spec.md) governs packages, and [Community Catalog Submissions](../037-community-catalog-submissions/spec.md) governs listing approval.
