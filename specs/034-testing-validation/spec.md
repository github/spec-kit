# Feature Specification: Project Testing and Validation

**Feature Branch**: `feature-034-testing-validation`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize project testing and the evidence needed to accept changes."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Demonstrate the change works (Priority: P1)

A contributor can determine what evidence to provide; a reviewer can distinguish proof from an unverified claim.

**Independent Test**: Review sample submissions for a new behavior, a bug fix, and a documentation-only change.

**Acceptance Scenarios**:

1. **Given** a change to deterministic behavior, **When** it is submitted, **Then** evidence covers both supported and rejected cases through the affected public path.
2. **Given** a bug fix, **When** the regression test is evaluated, **Then** it fails for the reported defect before the fix and passes with the fix.
3. **Given** missing or skipped evidence, **When** it is reported, **Then** the reason and remaining uncertainty are explicit; it is not counted as a pass.

### User Story 2 - Verify supported environments (Priority: P1)

A reviewer can identify which compatibility checks ran and which require separate evidence.

**Independent Test**: Compare an affected PowerShell behavior change with a passing CI result that lacks Windows PowerShell 5.1 evidence.

**Acceptance Scenarios**:

1. **Given** changed PowerShell behavior, **When** it is evaluated, **Then** Windows PowerShell 5.1 compatibility and required parity have evidence from that runtime or reproducible evidence on it; PowerShell 7 alone does not satisfy this.

### Edge Cases

- Passing unrelated checks does not substitute for a regression test. Documentation-only changes need not prove unchanged executable behavior; applicable documentation checks still apply.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver contributor and agent guidance that distinguishes evidence for new behavior, bug fixes, documentation, and cross-platform changes. Use `CONTRIBUTING.md` for procedures and `AGENTS.md` for agent-facing direction.
- **FR-002**: Deliver deterministic public-path tests for supported and rejected behavior and before-and-after regression evidence for fixes. Prefer focused checks first and broaden validation where the affected behavior warrants it.
- **FR-003**: Maintain automated checks on Linux, Windows, and macOS where supported. Make the distinction between CI checks and reviewer-verified evidence clear, including platform skips and Windows PowerShell 5.1 obligations.
- **FR-004**: Require evidence to name the check, environment where relevant, and result; disclose checks not run and why. Do not treat missing required evidence as acceptance.
- **FR-005 — Dependency audit input freshness**: When dependency inputs change or their change status cannot be determined, check the committed, hashed dependency-audit snapshot against a regenerated copy. Fail on drift and give regeneration guidance. Skip the freshness check when the inputs are confirmed unchanged; this does not waive the dependency audit itself.
- **FR-006 — Static analysis**: Run CodeQL for Python source and GitHub Actions workflows on pushes to `main` and PRs targeting `main`. Report the two analysis results independently; they do not replace functional test or regression evidence.

## Success Criteria *(mandatory)*

- **SC-001**: Each sample submission above has an identifiable evidence obligation; zero skipped or unrun checks are represented as passing.
- **SC-002**: A passing general CI run alone does not satisfy a missing regression or required platform-specific evidence check.
- **SC-003**: Changed dependency inputs with a stale snapshot fail the freshness check; confirmed unchanged inputs skip it, and an unavailable comparison does not silently skip it.
- **SC-004**: A qualifying push and PR each schedule analysis of both Python and workflow code.

## Assumptions

- [Contributor testing guidance](../../CONTRIBUTING.md#testing-deterministic-behavior) owns commands and setup; the [test workflow](../../.github/workflows/test.yml) defines its execution matrix. This spec does not fix the matrix to particular version numbers.
