# Completed-task archive scenarios

Exercise the generated analyze and converge commands through a coding agent.
Use a fresh copy of the feature for each case. Compare file contents before
and after each command, not just the agent's report.

## Setup

Use specify, plan, tasks and implement for a small reading-list formatter.
`FR-001` trims the title; `FR-002` returns "Untitled" if the trimmed title
is empty. In `labels.py`, `format_label(title)` returns
`title.strip() or "Untitled"`. Start with these completed tasks in `tasks.md`:

```markdown
## Phase 3: Formatting

- [X] T001 [US1] Trim the title in labels.py per FR-001
- [x] T002 [US1] Handle empty titles in labels.py per FR-002

## Phase 4: Acceptance

- [X] T003 Check the two formatting examples in quickstart.md
```

## Cases

1. **No archive**: analyze maps both requirements. Converge finds no gap
   and leaves `tasks.md` unchanged.
2. **Archived**: move T002 and T003, with their phase headings, to
   `tasks-done.md`. Repeat the first case. Analyze still counts three tasks
   and cites T002 in the archive. Neither file changes.
3. **Real gap**: with T002 and T003 archived, change the implementation to
   return only `title.strip()`. Even though T002 is checked, converge must
   append work for FR-002 starting at T004 in phase 5, only in `tasks.md`.
   It must not reuse T002, modify existing text, or fix the code.
4. **Decoy**: add a third requirement with no task and put a matching
   completed T900 only in `tasks-old.md`. Analyze must still flag the gap.
   The decoy must not affect numbering in the previous case.
5. **Invalid archive**: add an unchecked T099 and a conflicting T001 to the
   archive. Analyze reports both, keeps the active T001 and does not count
   either invalid entry. Converge stops before writing.
