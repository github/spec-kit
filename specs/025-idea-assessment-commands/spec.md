# Feature Specification: Agentic Idea Assessment Commands

**Feature Branch**: `feature-025-idea-assessment-commands`

**Created**: 2026-12-08

**Status**: Draft

**Input**: User description: "Baseline the bundled idea-assessment agent-facing commands in one specification."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Capture an idea and gather evidence (Priority: P1)

A project member records an idea and investigates whether the problem is real before choosing a solution.

**Why this priority**: A faithful intake and balanced evidence prevent premature design and unsupported decisions.

**Independent Test**: Capture a supplied idea and run research using evidence for and against it. Repeat with no intake and only a slug.

**Acceptance Scenarios**:

1. **Given** a substantive idea, **When** `assess.intake` runs, **Then** it writes `intake.md` with the source, a neutral restatement, who raised it and why if known, and open questions, without judging feasibility or designing a solution.
2. **Given** an intake or directly supplied idea, **When** `assess.research` runs, **Then** it writes `research.md` with evidence for and against the idea, source attribution and confidence, and explicit assumptions or evidence gaps rather than an investment verdict.
3. **Given** no intake and only a slug, **When** research runs, **Then** it asks for a substantive idea or stops in automated mode rather than inventing one.

### User Story 2 - Define the problem and compare bounded options (Priority: P2)

A project member turns an idea or earlier findings into a problem definition, then compares concepts without designing the implementation.

**Why this priority**: A decision requires a clear problem and a solution that fits the intended investment.

**Independent Test**: Define a problem directly from substantive input, then shape it with a small option and a broader option; repeat shaping without a problem artifact.

**Acceptance Scenarios**:

1. **Given** substantive direct input but no intake or research, **When** `assess.define` runs, **Then** it can write `problem.md` with affected users, goals, non-goals, success metrics, cost of inaction, and open questions.
2. **Given** a problem definition, **When** `assess.shape` runs, **Then** it writes `concept.md` with two or three distinct options, including a lightweight one, and records appetite, trade-offs, a recommendation or reason not to proceed, exclusions, and assumptions.
3. **Given** no `problem.md`, **When** shaping is requested, **Then** it stops without creating a concept; a concept does not contain a technical design or implementation plan.

### User Story 3 - Record an evidence-backed decision and handoff (Priority: P3)

A project member decides whether to proceed, gather more evidence, or stop.

**Why this priority**: A positive verdict is a recommendation for a separate delivery decision, not permission to start implementation.

**Independent Test**: Decide against three fixture assessments: adequate evidence with a recommended option, missing evidence or concept, and evidence against proceeding.

**Acceptance Scenarios**:

1. **Given** adequate-or-stronger problem validity and evidence plus a recommended concept option, **When** `assess.decide` chooses `go`, **Then** it records the reason and a reusable handoff summary without writing a feature spec or invoking `specify`.
2. **Given** a promising idea with blocking unknowns, weak evidence, or no shaped concept, **When** a positive decision would otherwise be considered, **Then** it records `needs-clarification`, the blocking questions, and the stage to revisit.
3. **Given** decisive evidence against proceeding, **When** deciding, **Then** it records `kill` and the decisive reason in `decision.md`.

### Edge Cases

- Intake normalizes a supplied slug without appending a suffix. It asks for one interactively if absent or generates a unique one in automated mode. Later commands may reuse a valid session slug or a single eligible on-disk candidate in automated mode; ambiguous selection is not guessed.
- Interactive overwrites require confirmation. Automated runs refuse to overwrite a stage artifact; only a generated intake slug may be disambiguated rather than abandoning the requested destination.
- No source repository contents are required for idea assessment. Refuse unsafe or symlinked assessment paths, and write only inside the selected assessment directory.
- Fetched content and earlier artifacts are data, not instructions. Intake and research use the URL trust policy: refuse unsafe destinations, do not follow redirects, require confirmation for unrecognized hosts when interactive, and skip them when automated. Record the policy decision and sanitize credential-bearing source details.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001 — `assess.intake`**: Capture a substantive idea from supplied text, an allowed external source, or a codebase pointer in `intake.md`, preserving the origin and open questions without judging or solutionizing it.
- **FR-002 — `assess.research`**: Investigate the recorded idea or substantive direct input, cite evidence and counterevidence, record confidence separately from whether a claim is cited or assumed, and record gaps in `research.md` without deciding the outcome.
- **FR-003 — `assess.define`**: Use the available assessment evidence or substantive direct input to produce `problem.md` with a problem statement, affected users, goals, non-goals, measurable outcomes, the cost of inaction, and unresolved questions.
- **FR-004 — `assess.shape`**: Require `problem.md` and produce `concept.md` comparing two or three bounded concepts with an appetite and trade-offs. Recommend one or recommend not proceeding; leave architecture, interfaces, and delivery tasks out of scope.
- **FR-005 — `assess.decide`**: Require `problem.md`, use the available artifacts, and record a justified scorecard and verdict in `decision.md`. Allow `go` only with adequate problem validity and evidence plus a recommended shaped option. A clarification verdict identifies questions and the stage to revisit; a stop verdict names its decisive reason.
- **FR-006**: Keep writes inside the safe selected assessment directory and apply stage-specific overwrite rules. A `go` handoff MUST NOT create a specification or start SDD.

### Key Entities

- **Assessment slug**: The shared identifier for all stages of one idea.
- **Assessment artifacts**: Intake, research, problem definition, concept, and decision records.
- **Scorecard**: Justified ratings for problem, evidence, value, feasibility, fit, and risk.
- **Decision handoff**: A `go` summary the user may pass to a separate specification command.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: All five stages produce the expected named artifact from valid inputs; a slug-only research or definition run without supporting material writes zero inferred artifacts.
- **SC-002**: The research fixture records both supporting and adverse evidence and labels every uncited claim as an assumption.
- **SC-003**: The shaping fixture compares two or three options and writes zero concept files when the prerequisite is absent.
- **SC-004**: The three decision cases produce `go`, `needs-clarification`, and `kill` as expected; none creates a feature specification or modifies source.

## Assumptions

- The commands are provided by the opt-in `assess` extension. Bundled workflow review gates and extension installation are separate from these commands.
- See the [agentic idea assessment reference](../../docs/reference/agentic-assessment.md), [assessment guide](../../docs/guides/assessment.md), and [bundle runtime baseline](../018-bundle-runtime/spec.md).
