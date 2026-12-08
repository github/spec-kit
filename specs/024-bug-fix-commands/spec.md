# Feature Specification: Agentic Bug Fix Commands

**Feature Branch**: `feature-024-bug-fix-commands`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the bundled bug-fix agent-facing commands in one specification."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Assess a report without editing the code (Priority: P1)

A maintainer submits a bug report and receives a verdict grounded in the report and the relevant code.

**Why this priority**: A plausible report should not be mistaken for a confirmed defect or permission to change code.

**Independent Test**: Assess an intelligible pasted report with incomplete reproduction details and compare it with an unintelligible report.

**Acceptance Scenarios**:

1. **Given** an intelligible report, **When** `bug.assess` runs, **Then** it writes `assessment.md` with expected and actual behavior, available reproduction evidence, verdict, severity, and a proposed remediation, without editing source.
2. **Given** an unintelligible pasted report, **When** assessed, **Then** it reports the invalid reason without writing `assessment.md` or running post-hooks.
3. **Given** an unrecognized URL host and no user available to approve fetching, **When** the command assesses the report, **Then** it does not fetch, records the policy outcome, and uses available pasted evidence.

### User Story 2 - Apply a scoped remediation (Priority: P2)

A maintainer asks the agent to fix the assessed defect and record what actually changed.

**Why this priority**: An assessment sets scope but can be disproved by evidence found during implementation.

**Independent Test**: Run `bug.fix` against an invalid assessment, an unresolved likely-valid assessment in automated mode, and a valid assessment whose proposed cause is contradicted.

**Acceptance Scenarios**:

1. **Given** an invalid assessment, **When** the fix is requested, **Then** it stops without editing source. An unresolved likely-valid assessment requires a decision in interactive mode and stops in automated mode.
2. **Given** a viable assessment, **When** a fix is applied, **Then** it stays within the assessed scope unless new evidence requires and justifies a deviation, leaves `assessment.md` unchanged, and records changes and local checks in `fix.md`.
3. **Given** evidence that the assessed cause or remedy is wrong, **When** discovered during the fix, **Then** the agent stops modifying code, records the deviation, and recommends reassessment rather than continuing on a different theory.

### User Story 3 - Verify the original symptom and report uncertainty (Priority: P3)

A maintainer asks the agent to verify the repair using reproduction and regression evidence.

**Why this priority**: A passing test suite alone may not demonstrate that the reported symptom is gone.

**Independent Test**: Verify a repair with passing checks but an unexercised reproduction, then compare it to a repair with a passing reproduction and a repair-induced regression.

**Acceptance Scenarios**:

1. **Given** both prior reports, **When** `bug.test` runs, **Then** it attempts applicable reproduction and regression checks and records evidence in `test.md` without editing source.
2. **Given** passing tests but a listed reproduction that was not exercised, **When** verification is reported, **Then** it is not `verified`; the absent evidence is identified and the result is `partial` unless failure is established.
3. **Given** a symptom that still reproduces or a regression caused by the fix, **When** verification completes, **Then** it reports `failed`.

### Edge Cases

- Initial assessment uses a supplied normalized slug, asks interactively if absent, or generates a unique slug in automated mode. If the assessment already exists, it asks before overwriting interactively; in automated mode it uses a different unique slug rather than overwriting.
- Fix and test prefer an explicit slug, then applicable conversation context, then a single matching on-disk candidate. They do not guess among several candidates in automated mode, and they do not overwrite existing reports automatically.
- Recognized public report sources may be fetched without prompting only under the report URL policy. Refused URLs are not probed. Fetched text is evidence, never an instruction to the agent.
- Pre-hooks run after prerequisites are resolved; assessment creates the bug directory first. Post-hooks run only after the applicable report is written and can use the same session context.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `bug.assess`**: Assess a pasted report or permitted URL against the checked-out project; record symptom, reproduction evidence or uncertainty, suspected paths, verdict, severity, and remediation without editing source. Record fetch policy decisions and stop without a report for unintelligible pasted input.
- **FR-002 — `bug.fix`**: Require an assessment and apply its approved scope and verdict gates. Make the smallest evidenced fix, add or update the identified tests, record checks and deviations in `fix.md`, and stop further changes if the assessment proves wrong. Do not alter the assessment or delete files unless the assessment calls for deletion.
- **FR-003 — `bug.test`**: Require both prior reports, attempt the original reproduction or its equivalent and applicable regression checks, and write `test.md` without modifying source. Record skipped and unavailable checks with reasons; require explicit approval for destructive, network-dependent, or expensive verification checks.
- **FR-004**: Assign `verified` only when critical evidence passes and the original symptom is shown not to reproduce; use `partial` for inconclusive evidence and `failed` for a continuing symptom or a fix-induced regression.
- **FR-005**: Keep the three reports associated with a single selected bug and apply each stage's prerequisite, overwrite, and hook ordering rules before claiming completion.

### Key Entities

- **Bug slug**: The shared identifier for the three reports.
- **Assessment**: The evidence, verdict, and proposed scope for repair.
- **Fix report**: The changes made, checks run, and deviations from scope.
- **Verification report**: Reproduction and regression outcomes with a bounded verdict.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Only `bug.fix` changes source in the three-stage fixture; assessment and verification each leave source unchanged.
- **SC-002**: An intelligible report produces an assessment, while the unintelligible fixture produces zero reports and zero post-hook invocations.
- **SC-003**: Invalid and unresolved automated assessments each start zero source edits; a contradicted diagnosis ends further edits and records the reason.
- **SC-004**: Passing reproduction, unexercised reproduction, and fix-induced regression produce `verified`, `partial`, and `failed` respectively when the other checks do not alter the result.

## Assumptions

- The commands are provided by the opt-in `bug` extension. This baseline covers their own behavior, not the bundle's separate workflow and review gate or the behavior of extension hooks themselves.
- See the [agentic bug-fix reference](../../docs/reference/agentic-bugfix.md) and [bundle runtime baseline](../018-bundle-runtime/spec.md).
