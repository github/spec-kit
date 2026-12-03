<!--
Sync Impact Report
- Version change: (unversioned template) → 1.0.0
- Modified principles: all placeholders replaced (initial ratification)
  - [PRINCIPLE_1_NAME] → I. Spec-First Development
  - [PRINCIPLE_2_NAME] → II. Test-First (NON-NEGOTIABLE)
  - [PRINCIPLE_3_NAME] → III. Simplicity & Incremental Delivery
  - [PRINCIPLE_4_NAME] → IV. Traceability
  - [PRINCIPLE_5_NAME] → V. Observability & Clear Errors
- Added sections: Scope & Constraints; Development Workflow
- Removed sections: none
- Follow-up TODOs: none. Principles are generic defaults for a Spec Kit trial project;
  amend once a real product direction is chosen.
-->

# My Project Constitution

This project exists to evaluate the Spec Kit spec-driven development workflow. The principles
below are deliberately lightweight defaults that exercise every stage of that workflow.

## Core Principles

### I. Spec-First Development

Every feature MUST begin with a specification (`/speckit-specify`) describing user value and
acceptance criteria before any plan or code exists. Specs MUST describe *what* and *why*, never
*how*. Ambiguities MUST be resolved (e.g., via `/speckit-clarify`) or explicitly marked before
planning proceeds.

Rationale: the purpose of this project is to validate the spec-driven workflow end to end.

### II. Test-First (NON-NEGOTIABLE)

Tests for each acceptance criterion MUST be written and observed failing before the
implementation that satisfies them. The Red-Green-Refactor cycle MUST be followed; a task is not
complete until its tests pass.

Rationale: executable tests are the objective check that implementation matches the spec.

### III. Simplicity & Incremental Delivery

Solutions MUST use the simplest design that satisfies the spec (YAGNI). New dependencies,
abstractions, or projects MUST be justified in the plan's complexity tracking. Each user story
MUST be independently implementable, testable, and demonstrable.

Rationale: small, independent slices keep the trial fast and the feedback loop short.

### IV. Traceability

Every task in `tasks.md` MUST map to a requirement or user story in `spec.md`, and every
requirement MUST be covered by at least one task. Cross-artifact consistency SHOULD be checked
with `/speckit-analyze` before implementation begins.

Rationale: traceability is what makes spec-driven output reviewable and auditable.

### V. Observability & Clear Errors

Runtime behavior MUST be inspectable: errors MUST produce actionable messages, and any
non-trivial operation MUST log enough context to diagnose failures without a debugger.

Rationale: debuggable systems make it possible to judge whether failures stem from the spec,
the plan, or the implementation.

## Scope & Constraints

- This is an experimental project; production hardening (scaling, HA, compliance) is out of
  scope unless a spec explicitly requires it.
- Technology choices are made per feature in `/speckit-plan` and MUST be recorded there.
- Secrets and credentials MUST NOT be committed to the repository.

## Development Workflow

1. `/speckit-specify` → `/speckit-clarify` (as needed) → `/speckit-plan` → `/speckit-tasks`
   → `/speckit-analyze` → `/speckit-implement`.
2. The plan's Constitution Check gate MUST pass (or violations be justified) before task
   generation.
3. Work happens on a feature branch; changes merge only after tests pass and the change has
   been reviewed against this constitution.

## Governance

This constitution supersedes other project practices. Amendments are made via
`/speckit-constitution`, MUST include a Sync Impact Report, and MUST bump the version:
MAJOR for removed or redefined principles, MINOR for added principles or materially expanded
guidance, PATCH for clarifications and wording fixes. All plans and reviews MUST verify
compliance; any deviation MUST be documented with justification in the relevant plan.

**Version**: 1.0.0 | **Ratified**: 2026-12-03 | **Last Amended**: 2026-12-03
