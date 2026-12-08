# Feature Specification: Contributing, Triage, and Review

**Feature Branch**: `feature-035-contributing-triage-review`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize contribution intake, triage, review, and AI disclosures."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Submit a focused contribution (Priority: P1)

A contributor can determine which intake path to use and what is needed before a change can be reviewed.

**Independent Test**: Walk a defect, a major feature, and an unrelated batch of changes through the contribution guidance.

**Acceptance Scenarios**:

1. **Given** a major change affecting CLI or repository behavior, **When** its contributor prepares a PR, **Then** guidance requires prior maintainer discussion and agreement.
2. **Given** a PR mixing unrelated changes, **When** it is reviewed, **Then** the contributor is directed to split it into focused, independently reviewable changes.
3. **Given** valid in-scope work without required proof, **When** it is triaged, **Then** it can be deferred pending evidence rather than rejected solely for that omission.

### User Story 2 - Review transparently and assign next actions (Priority: P1)

Maintainers and authors can see the verdict, what action remains, and where agents participated.

**Independent Test**: Trace an AI-assisted PR, an agent-authored follow-up commit and review reply, and an out-of-scope issue.

**Acceptance Scenarios**:

1. **Given** a triaged item, **When** the maintainer records a decision, **Then** it has one verdict and any action labels are separate.
2. **Given** an out-of-scope closure, **When** it is communicated, **Then** the contributor sees why and, where applicable, the appropriate alternative.
3. **Given** agent-authored Git or review activity, **When** it is submitted, **Then** each applicable contribution discloses the agent's role; disclosure in the PR body does not cover later activity.

### Edge Cases

- Minor typo and repository-owned automation exceptions apply only as documented; the typo exception does not waive per-activity requirements for agents acting on behalf of contributors.
- Agents check the filing account's open PR count and obtain explicit permission before opening another when three are already open, subject to the documented repository automation exception.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: Deliver issue intake forms and contributor guidance that route bugs, features, and specialized submissions appropriately. Require focused scope and prior agreement for major changes.
- **FR-002**: Deliver triage and review guidance that distinguishes verdicts from author actions and explains deferral, reprioritization, and reasoned closure. Apply the same evidence standard regardless of AI assistance; use the [testing specification](../034-testing-validation/spec.md) to define evidence.
- **FR-003**: Deliver contributor and agent instructions for AI disclosures in issues and PRs as applicable, covering tool, model, settings or mode, and extent. Include separate authorship disclosure for agent-authored commits and AI-generated review comments or replies.
- **FR-004**: Maintain applicable templates, review guidance, and triage automation without treating automation output as maintainer approval.
- **FR-005 — Contributor setup**: Document local setup as the recommended path for a checkout that can run the CLI and tests, with documentation preview prerequisites when relevant. Mark the repository's Dev Container setup as deprecated, including its use through Codespaces. While the legacy bootstrap remains, make provisioning failures visible rather than reporting that setup succeeded.
- **FR-006 — Inactivity handling**: Warn on eligible issues and PRs after 30 days of inactivity and close them after another 30 days of inactivity. Exempt items labeled `pinned` or `security`. Warnings explain what updated context is useful; closure notices explain how to request reconsideration or file a new, linked item if the scope has changed.
- **FR-007 — Dependency update review**: Use Dependabot to propose weekly pip and GitHub Actions updates for maintainer review. Exclude the agentic workflow actions whose versions are managed by the workflow compiler; update those through the compiler rather than independent dependency proposals.

## Success Criteria *(mandatory)*

- **SC-001**: Each sample triaged item has exactly one verdict; an action label never substitutes for one.
- **SC-002**: Each applicable agent-authored event in a sample contribution has its own disclosure, and a contributor can identify the next action from the delivered guidance.
- **SC-003**: A new contributor can find the recommended local setup without following the deprecated container path. A failed legacy provisioning step does not report setup completion.
- **SC-004**: Inactivity fixtures receive a warning before closure; exempt items receive neither. Closure notices give the author a path to reconsideration.
- **SC-005**: Both dependency ecosystems are checked weekly; compiler-managed actions are excluded from automatic dependency proposals.

## Assumptions

- [CONTRIBUTING.md](../../CONTRIBUTING.md) and [AGENTS.md](../../AGENTS.md) are operating guidance. Private vulnerability reports and community catalog submissions have separate intake requirements.
