# Specification Quality Checklist: `specify integration` command hierarchy

**Purpose**: Validate specification completeness and quality before proceeding to planning

**Created**: 2026-12-08

**Feature**: [Specification](../spec.md)

## Content Quality

- [x] No implementation details (languages, frameworks, APIs)
- [x] Focused on user value and business needs
- [x] Written for non-technical stakeholders
- [x] All mandatory sections completed

## Requirement Completeness

- [x] No [NEEDS CLARIFICATION] markers remain
- [x] Requirements are testable and unambiguous
- [x] Success criteria are measurable
- [x] Success criteria are technology-agnostic (no implementation details)
- [x] All acceptance scenarios are defined
- [x] Edge cases are identified
- [x] Scope is clearly bounded
- [x] Dependencies and assumptions identified

## Feature Readiness

- [x] All functional requirements have clear acceptance criteria
- [x] User scenarios cover primary flows
- [x] Feature meets measurable outcomes defined in Success Criteria
- [x] No implementation details leak into specification

## Notes

- Reviewed scaffold cleanup when the starter test cannot be written.

- Reviewed inconsistent default and installed-state records, including which manifests are checked.

- Reviewed explicit project selection and strict rejection of invalid overrides for project-scoped commands.

- Reviewed the empty-installation warning and shared manifest check separately from missing integration state.

- Reviewed manifest hash refresh and contribution registration for `use` with missing and unreadable manifests.

- Reviewed `search` rejecting malformed or undecodable integration state before catalog lookup.

- Reviewed repeat installation of both default and non-default integrations.

- Reviewed default promotion in recorded order and preservation of the default when uninstalling another integration.

- Reviewed status reports where the recorded, effective, and checked sets differ and multi-install safety is unknown.
- Reviewed switching to the current default with and without a shared infrastructure refresh.
- Reviewed covered rollback, upgrades that can proceed without rollback, and layout changes refused before any writes.
- Reviewed switching with an absent or unreadable target manifest and keeping pre-existing edits marked as modified.
- Reviewed health severity and the JSON distinction between unchecked files and files checked without findings.
- Reviewed `use` with customized shared templates, with `--force`, and when the refresh fails before saving activation settings.

- Command names, flags, catalog policies, and scaffold types are user-visible behavior.
- This checklist assesses the specification, not execution of its acceptance cases.
