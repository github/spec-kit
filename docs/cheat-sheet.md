<link rel="stylesheet" href="assets/cheat-sheet.css">

<div class="cheat-sheet">

# Spec Kit cheat sheet

Use the **terminal** for setup and your **agent's chat** for process steps. Examples use GitHub Copilot's default skills mode; [other agents use different syntax](integrations/cli.md#command-invocation).

<p class="cheat-sheet-print-note">Print this page for a one-page landscape reference.</p>

<div class="cheat-sheet-grid">

<div class="cheat-sheet-column">

## Get started · terminal

```bash
uv tool install specify-cli
specify init app --integration copilot
cd app
specify check
```

For an existing repository, first save a reviewable baseline, then run `specify init --here --force --integration copilot`. `--force` may replace conflicting managed files. See [installation](installation.md).

## Key artifacts

- `.specify/memory/constitution.md` — project principles.
- `specs/<feature>/spec.md` — what to build and why.
- `specs/<feature>/plan.md` — technical design.
- `specs/<feature>/tasks.md` — ordered work and progress.
- `specs/<feature>/checklists/` — requirements-quality checks.
- `.specify/feature.json` — active feature; switching Git branches alone does not change it.

## Handy CLI commands

`specify --help` · `specify version`

`specify extension search`

`specify workflow list`

See the [CLI reference](overview/core.md) and [customization guide](how-to/customization.md).

</div>

<div class="cheat-sheet-column">

## Build a feature · agent chat

Set the constitution once per project, then run each skill in order and review its result.

| Skill | Purpose |
| --- | --- |
| `/speckit-constitution` | Establish project principles. |
| `/speckit-specify` | Define the **what** and **why**. |
| `/speckit-clarify`* | Resolve ambiguities. |
| `/speckit-plan` | Design the **how** and choose the stack. |
| `/speckit-checklist`* | Create a requirements-quality checklist. |
| `/speckit-tasks` | Produce dependency-ordered tasks. |
| `/speckit-analyze`* | Check artifacts for inconsistencies; read-only. |
| `/speckit-implement` | Execute the tasks. |
| `/speckit-converge` | Find gaps and append remaining tasks. |

\* Optional quality gates. Review and mark custom checklists yourself.

If convergence adds tasks, repeat **implement → converge** until converged. See the [SDD quickstart](quickstart.md) and [command reference](reference/agentic-sdd.md).

</div>

<div class="cheat-sheet-column">

## [Fix a bug](guides/bugfix.md) · optional

Terminal: `specify extension add bug`

In agent chat, use the same slug for each step:

```text
/speckit-bug-assess "symptom" slug=login
/speckit-bug-fix slug=login
/speckit-bug-test slug=login
```

Assess the cause, fix it, then verify the original symptom.

## [Assess an idea](guides/assessment.md) · optional

Terminal: `specify extension add assess`

In agent chat, use the same slug for each step:

```text
/speckit-assess-intake "idea" slug=offline
/speckit-assess-research slug=offline
/speckit-assess-define slug=offline
/speckit-assess-shape slug=offline
/speckit-assess-decide slug=offline
```

The outcome is `go`, `needs-clarification`, or `kill`—not an implementation.

</div>
</div>
</div>
