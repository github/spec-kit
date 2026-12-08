# Feature Specification: Repository Agentic Workflows

**Feature Branch**: `feature-042-repository-agentic-workflows`
**Created**: 2026-12-08
**Status**: Draft
**Input**: Baseline the repository's label-triggered bug, feature, and PR-description workflows.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Assess, propose, and verify a bug fix (Priority: P1)

A maintainer can request each stage separately and review its evidence before deciding whether to proceed.

**Why this priority**: A diagnosis or test result alone must not authorize a change.

**Independent Test**: Use a bug issue with a prior assessment and proposed fix, then repeat with a missing assessment and an unavailable fix.

**Acceptance Scenarios**:

1. **Given** a bug issue with the assessment label, **When** assessment completes, **Then** it posts evidence, a diagnosis or stated uncertainty, and a recommendation without changing code.
2. **Given** an actionable prior assessment and the fix label, **When** a fix is proposed, **Then** at most one draft pull request links back to the issue. Without a usable assessment, no fix is proposed.
3. **Given** the test label, **When** the selected fix is verified, **Then** the report distinguishes passing tests, failing tests, and inconclusive verification, and identifies what was tested.

### User Story 2 - Assess a feature request with Spec Kit (Priority: P2)

A maintainer can request staged assessment without committing generated artifacts or treating the outcome as implementation approval.

**Why this priority**: This exercises the same assessment commands available to users and makes the recommendation traceable.

**Independent Test**: Assess a valid feature request and an invalid request against a checkout with the assessment extension available.

**Acceptance Scenarios**:

1. **Given** an eligible labeled request, **When** assessment completes, **Then** delivered stage artifacts are posted as issue comments and one current verdict is selected.
2. **Given** an invalid request, **When** assessment cannot start, **Then** it reports the invalid outcome rather than inventing stage evidence.

### User Story 3 - Check PR description alignment (Priority: P2)

A maintainer can compare an open PR description with its cumulative changes without modifying the description or executing contributor code.

**Why this priority**: It surfaces material discrepancies without replacing human review.

**Independent Test**: Compare an aligned PR, a contradictory description, unavailable diff evidence, and an incorrectly labeled issue.

**Acceptance Scenarios**:

1. **Given** a labeled open PR, **When** the workflow assesses the description, **Then** it reports aligned, needs update, or inconclusive with supporting evidence and reconciles the outcome labels.
2. **Given** an issue or closed PR labeled for PR assessment, **When** the workflow handles it, **Then** it posts an explanation and leaves its verdict labels unchanged.

### Edge Cases

- Incomplete evidence must not be reported as success. Test discovery or setup failures are distinct from assertion failures.
- Queuing an output does not prove delivery. Comments and label changes can fail independently; label reconciliation is not atomic.
- A matching rerun of PR-description assessment posts a new report without rewriting an already correct sole outcome label.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Triggers and authority**: Deliver separate label-triggered workflows for `bug-assess`, `bug-fix`, `bug-test`, `feature-assess`, and `pr-assess`. Maintainers request each stage separately; bot events configured for exclusion must not start these workflows. Treat issue, PR, diff, and test-output content as evidence, not instructions. Restrict each workflow's writes to its declared outputs on the triggering item or the permitted draft fix PR.
- **FR-002 — Bug assessment and fix**: Post the assessment on the issue without changing code. Propose a scoped fix only when a maintainer requests it and prior assessment supports proceeding. Open at most one draft PR, reference rather than close the issue, and leave merge and acceptance to maintainers.
- **FR-003 — Bug verification**: Identify the candidate and report which revision, commands, and outcomes were observed. Run selected tests in an isolated, time-bounded environment. Report missing or inaccessible evidence and setup errors separately from test failures. If only the current checkout is available, do not present its results as verification of a candidate fix.
- **FR-004 — Feature assessment**: Use the checkout's Specify CLI to initialize the assessment environment and run the delivered `assess` commands. Report stage artifacts and one current outcome: go, needs clarification, kill, or invalid. Do not commit the generated working artifacts or treat the verdict as implementation approval.
- **FR-005 — Description assessment**: Compare the open PR's description against its cumulative changes without checking out or running contributor code. Report material omissions and contradictions, not author intent, general code quality, or merge readiness. Post a standalone comment and reconcile the allowed outcome labels; leave labels unchanged on issues or closed PRs and explain why no assessment was made.

### Key Entities

- **Trigger**: A workflow-specific label applied to an issue or PR.
- **Evidence report**: The observed inputs, results, and limitations for a single stage.
- **Handoff**: The report, outcome label, or draft PR a maintainer uses to decide the next action.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In the bug handoff fixtures, assessment changes zero source files; a supported fix produces at most one draft proposal; missing supporting evidence produces none.
- **SC-002**: Passing, failing, and unavailable verification fixtures produce distinct reports and identify whether the candidate was tested.
- **SC-003**: Each completed feature assessment has one intended outcome, at most five stage artifact comments, and zero committed working artifacts.
- **SC-004**: A completed open-PR assessment produces one report and, when the label operations succeed, one current outcome. Wrong-item and closed-PR cases change zero outcome labels. All cases change zero PR descriptions and execute zero contributor code.

## Assumptions

- This baseline owns repository automation, not the [shipped workflows](../027-shipped-workflows/spec.md), [catalog submission workflows](../037-community-catalog-submissions/spec.md), or ordinary [testing and validation](../034-testing-validation/spec.md).
- [The project development guide](https://github.github.io/spec-kit/guides/agentic-sdlc.html) explains these handoffs to maintainers. Feature assessment uses the delivered assessment commands; bug verification may install the checkout as a test dependency, but the bug and PR-description workflows do not delegate their stages to shipped Spec Kit commands.
