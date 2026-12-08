# Feature Specification: Security Reporting, Response, and Disclosure

**Feature Branch**: `feature-038-security-reporting-disclosure`
**Created**: 2026-12-08
**Status**: Draft
**Input**: User description: "Formalize security reporting and response, with proper disclosure as a key requirement."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Report a suspected vulnerability privately (Priority: P1)

A reporter, contributor, or agent can find the authorized channel without exposing details publicly.

**Independent Test**: Follow repository guidance for a mock private report and a mock report accidentally posted in public.

**Acceptance Scenarios**:

1. **Given** a suspected vulnerability in a GitHub-owned repository, **When** a reporter reads `SECURITY.md`, **Then** they are directed to the designated private reporting channel, not public issues, discussions, or pull requests.
2. **Given** sensitive details appear in a public thread, **When** a contributor or agent responds, **Then** they redirect to the private channel without quoting or amplifying those details and escalate to authorized maintainers.

### User Story 2 - Coordinate remediation and disclose responsibly (Priority: P1)

Authorized maintainers can track a report privately and provide affected users enough information to act once public disclosure is authorized.

**Independent Test**: Use a fictional confirmed finding with pending coordination, then simulate approval of an advisory with an available mitigation.

**Acceptance Scenarios**:

1. **Given** a report under investigation or remediation, **When** details are shared, **Then** recipients are limited to authorized participants with a need to know.
2. **Given** there is no authorization to disclose, **When** a public update or advisory is proposed, **Then** no sensitive details are published or forwarded publicly.
3. **Given** disclosure is authorized, **When** the notice is published, **Then** it explains impact, affected versions or known uncertainty, and the available fix or mitigation, without exposing secrets, private report contents, or unnecessary exploit details.

### Edge Cases

- Incomplete reports may need follow-up; they do not become public by default. An already-public report still requires coordination.
- A proposed release or imminent deadline is not disclosure approval. An authorized decision may permit communicating mitigations before a fix is available.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — Private intake**: Maintain `SECURITY.md` as the public reporting entry point. Deliver guidance for issue intake and agents that redirects suspected vulnerabilities to the authorized private channel without reposting sensitive content.
- **FR-002 — Coordinated response**: Deliver a restricted maintainer procedure that assigns a response owner, records scope and impact, coordinates with the appropriate security team and reporter, and tracks remediation or mitigation through verification.
- **FR-003 — Proper disclosure**: Require explicit authorization from the responsible security authority before any public disclosure. The procedure MUST record who approves the timing and content and review notices and other public artifacts for premature disclosure. Public notices MUST give affected users actionable guidance and distinguish confirmed facts from unknowns.
- **FR-004 — Confidentiality**: Restrict report access and avoid publishing credentials, private identities, or sensitive reproduction details. Specify the escalation route for accidental exposure and make clear that agents do not independently publish an advisory.

## Success Criteria *(mandatory)*

- **SC-001**: In private-intake and accidental-publication fixtures, zero sensitive details are reposted and reporters are directed to the authorized route.
- **SC-002**: An unauthorized disclosure fixture produces zero public notices; an authorized fixture has a recorded approval and an actionable notice with impact, affected versions or explicit uncertainty, and remediation or mitigation status.

## Assumptions

- [SECURITY.md](../../SECURITY.md) documents the current reporting route and links to the applicable safe-harbor policy. This spec defines additional response and disclosure guidance to deliver; it does not claim a response timeline, promise a bounty, or authorize handling a live report.
