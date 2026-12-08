# Feature Specification: Package Download and Installation Safety

**Feature Branch**: `feature-033-package-install-safety`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline package download limits, archive acceptance, and failed-install recovery."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Reject an unacceptable package before installing it (Priority: P1)

A project operator can install a valid package without allowing the downloaded content to write outside its intended destination or consume unbounded resources.

**Why this priority**: A successful download alone does not establish that a package is valid or safe to publish into the project.

**Independent Test**: Compare a valid package with fixtures for oversized payloads, conflicting archive format declarations, unsafe member paths, and a mismatched declared checksum.

**Acceptance Scenarios**:

1. **Given** a package response read under the shared default, **When** it exceeds 50 MiB, **Then** the download is rejected without installing it, even if the response omits its size.
2. **Given** a supported archive with a valid package layout, **When** it meets the extraction and component checks, **Then** its staged files can proceed to installation.
3. **Given** an archive with unsafe paths, forbidden links, or conflicting member destinations, **When** it is checked, **Then** it is rejected and no content is written outside the staging destination.
4. **Given** a catalog download that uses declared checksum verification, **When** its checksum is malformed or does not match, **Then** it fails before the downloaded package is installed.

### User Story 2 - Know what remains after a failed replacement (Priority: P1)

A maintainer can distinguish a rejected package from an installation failure that already changed project state.

**Why this priority**: Not every component replacement is transactional, so recovery instructions depend on what was modified.

**Independent Test**: Inject failures before package acceptance and after the previous installation is removed or project state is updated. Check the installed package, records, and reported result.

**Acceptance Scenarios**:

1. **Given** an installed custom workflow step, **When** forced replacement fails during staging or validation, **Then** the existing step is untouched.
2. **Given** an installed extension update fails, or a workflow update cannot persist its replacement registry entry, **When** recovery completes successfully, **Then** the earlier installation remains available.
3. **Given** a preset replacement fails after removal, **When** the command reports failure, **Then** it says the old preset was not restored and supplies a retry command.
4. **Given** a bundle operation fails after changing one component, **When** it reports the failure, **Then** it does not advance the bundle record or imply complete rollback.

### Edge Cases

- The shared extractor supports ZIP and gzip-compressed tar. Recognized format declarations that contradict each other or the archive contents are rejected where those declarations are checked. Component-specific package layout requirements still apply.
- An absent checksum is not a mismatch or proof of integrity. Checksum verification applies to catalog archives on paths that consume the declared digest, including extensions, presets, workflows, and bundles; it is not a requirement for every package source.
- A forced custom step replacement can leave the old package absent if failure occurs after removal. A managed integration lifecycle operation restores covered state where possible and reports conflicts rather than overwriting unrelated edits.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Bound package reads on paths using the shared downloader, with a default of 50 MiB. Enforce the bound on actual bytes, not solely the response's declared size.
- **FR-002**: Enforce the shared extraction defaults of 512 entries, 10 MiB per member, and 50 MiB of total expanded content. ZIP also has a 4 MiB directory-metadata limit.
- **FR-003**: Reject unsafe archive member paths, portable path collisions, symlinks, and unsupported tar members such as hard links and device entries. Keep extracted content within the extraction destination and reject unsupported or inconsistent archive formats.
- **FR-004**: On checksum-verifying paths, compare the downloaded bytes with the declared SHA-256 before installation, rejecting malformed values and mismatches.
- **FR-005**: Keep archive extraction and package acceptance separate from publication. Report installation failure and follow the component-specific recovery contract; do not represent partial changes as a successful install or promise universal rollback.

### Key Entities

- **Package archive**: Downloaded content subject to size, format, path, and integrity checks.
- **Staged package**: Extracted content available for component validation before publication.
- **Installed state**: Component files, managed outputs, and records subject to the relevant lifecycle guarantees.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Fixtures exceeding a shared size or entry limit are rejected; a valid fixture within the applicable limits can reach installation.
- **SC-002**: Unsafe archive and mismatched-checksum fixtures publish zero package contents, with zero writes outside staging.
- **SC-003**: Failure fixtures distinguish an unchanged or restored installation from a partial change; a failed bundle operation advances zero bundle records.

## Assumptions

- This documents managed acquisition and installation, not the trustworthiness of component behavior after installation. See [outbound authentication](../014-outbound-authentication/spec.md), [remote catalog resolution](../032-remote-catalog-resolution/spec.md), and the [bundle lifecycle baseline](../007-specify-bundle/spec.md).
