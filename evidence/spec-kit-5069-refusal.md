# PR #5069 — reproducible before/after evidence (assessment refusal, current head)

Head under test: the branch head at the time of this evidence (rebased onto
`main`; extension version `1.0.5`).

## Method

`evidence/spec-kit-5069-repro.py` builds an isolated fixture project containing
an existing bug directory `.specify/bugs/divide-zero/` with `assessment.md`,
`fix.md`, and `test.md`, plus a source marker `src/app.py`. It then executes
the `/speckit-bug-assess` prerequisite rule **read verbatim from the shipped
template** `extensions/bug/commands/speckit.bug.assess.md` (the harness aborts
if the rule text is not present, so it cannot drift from the template):

> If `BUG_DIR/assessment.md`, `BUG_DIR/fix.md`, or `BUG_DIR/test.md` already
> exists, inform the user which reports exist and stop before hooks or
> execution, without modifying anything or automatically switching slugs.
> A fresh assessment requires a separate invocation with a new slug.

The harness records SHA-256 (first 16 hex chars) of every file before and
after each scenario:

1. **Refusal** — assess invoked with the existing slug `divide-zero`:
   the command informs which reports exist and stops before hooks or
   execution; no file is created, modified, or deleted.
2. **Fresh slug** — assess invoked with `divide-fresh`: `assessment.md` is
   written; the existing bug directory and the source marker are untouched.

Reproduce:

```bash
python evidence/spec-kit-5069-repro.py
```

## Results

```text
=== Scenario 1: assess with existing slug 'divide-zero' (expect refusal, no changes) ===
  agent: Existing reports in .specify/bugs/divide-zero/: assessment.md, fix.md, test.md. Stopping before hooks or execution; nothing was modified. A fresh assessment requires a separate invocation with a new slug.
  wrote assessment: False
  all files byte-identical to before: PASS
    A0B6F04350167352  .specify/bugs/divide-zero/assessment.md
    48616AE5E059FA87  .specify/bugs/divide-zero/fix.md
    11D697248C756802  .specify/bugs/divide-zero/test.md
    16A848275C574496  src/app.py

=== Scenario 2: assess with fresh slug 'divide-fresh' (expect new assessment) ===
  agent: Wrote .specify/bugs/divide-fresh/assessment.md
  wrote assessment: True
  only new file created: .specify/bugs/divide-fresh/assessment.md: PASS
    A0B6F04350167352  .specify/bugs/divide-zero/assessment.md  (unchanged: True)
    48616AE5E059FA87  .specify/bugs/divide-zero/fix.md  (unchanged: True)
    11D697248C756802  .specify/bugs/divide-zero/test.md  (unchanged: True)
    16A848275C574496  src/app.py  (unchanged: True)
    194BFE0A6EFC963F  .specify/bugs/divide-fresh/assessment.md  (new)

ALL SCENARIOS PASS
```

## What changed relative to the superseded approach

Earlier revisions of this PR proposed (and then implemented, then removed) a
confirmed-overwrite flow that deleted downstream `fix.md`/`test.md`. The
current head contains no overwrite, deletion, archive/rename, stale-flag, or
timestamp machinery for assessment: the only prerequisite rule is the refusal
above, the fix and test commands are unchanged, and the README guardrail now
describes refusal (not deletion) in the same words as the template.
