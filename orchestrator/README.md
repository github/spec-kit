# SDLC orchestrator

An orchestration and monitoring layer for projects that use Spec Kit. Spec Kit
writes the specifications, plans and task lists. The orchestrator turns those
into tasks with dependencies, runs each task in its own agent session, records
what actually happened, and keeps the authoritative execution state.

This directory is a separate Python project inside the Spec Kit fork. It is not
part of `specify-cli`, and it treats Spec Kit as an external tool:

| It uses | It never uses |
|---|---|
| The `specify` CLI's JSON output (`workflow run`, `resume`, `status`) | `specify_cli` Python internals (they are not a public API) |
| Files Spec Kit writes: `specs/<feature>/`, `.specify/feature.json` | Edits to Spec Kit's core, templates or bundled workflows |
| Supported extension points: `specify workflow add` and `specify workflow step add` | Ticked `[X]` checkboxes in `tasks.md` as a source of task status |

Because of this boundary, upstream Spec Kit changes merge into the fork without
touching this directory. Supporting another specification framework means
writing another `SpecProvider` adapter.

## Status: Phase 1 of 7

Phase 1 covers the Spec Kit adapter and artifact management:

- **`SpecProvider` port** (`ports.py`), with `SpecKitAdapter` as its first implementation.
- **Task import** (`speckit/tasks_import.py`). Parses `tasks.md` into tasks and
  a dependency graph, following the template's own rules:
  - Setup and Foundational phases block everything after them.
  - User-story phases run in parallel with each other.
  - Polish waits for all stories.
  - A run of `[P]` tasks shares one predecessor.
  - `(depends on T012)` adds an explicit edge.
  - Bad lines, duplicate IDs, unknown references and cycles are reported as
    issues, not exceptions.
- **Artifact versions** (`store.py`). Each scan hashes a feature's documents
  with SHA-256 and records versions that are added, changed or removed in
  `.specify/orchestrator/state.db` (SQLite).
- **Workflow runner** (`speckit/runner.py`). Calls `specify workflow ... --json`
  with a timeout and closed stdin, and maps failures to `AdapterError` codes.
- **Bridge**, installed into the target project:
  - the `orchestrated-task` workflow runs `speckit.implement` limited to one task;
  - the `orchestrator-report` step appends evidence (step status and exit
    code) to `.specify/orchestrator/inbox/<run_id>.jsonl`;
  - `sdlc ingest` stores the evidence, de-duplicating on
    `(run_id, step_id, event)` because Spec Kit's resume is at-least-once.

Phase 2 adds the task state machine, scheduler and event outbox on top of this.
The full plan is in the Phase 0 assessment.

## Use

```sh
pip install -e orchestrator          # needs the `specify` CLI on PATH
cd path/to/spec-kit-project
sdlc install-bridge                  # adds the workflow and step via specify
sdlc features
sdlc scan-artifacts 001-my-feature   # records document versions
sdlc import-tasks 001-my-feature     # tasks, dependencies, parse issues
sdlc run-task T012                   # one task, one agent session
sdlc ingest                          # store what the bridge reported
```

Every command prints JSON. The exit status is 2 for an expected error, with
`{"error": {"code": ...}}` on stdout, and 1 for anything unexpected. Set
`SDLC_SPECIFY_BIN` to use a specific `specify` executable.

## Test

From the repository root:

```sh
.venv/bin/pip install -e ".[test]" -e "orchestrator[test]"
.venv/bin/python -m pytest orchestrator/tests
```

The integration tests initialize a real Spec Kit project with the `specify`
CLI from this checkout, install the bridge, and run the `orchestrated-task`
workflow end to end.
