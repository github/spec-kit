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

## Status: Phases 1–3 of 7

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

## Phase 2: orchestration engine

The engine (`engine.py`, `domain.py`) is the only writer of execution state.
Every operation is one SQLite transaction that writes three things together:
the state change, a hash-chained audit row and an outbox event. State, history
and the event stream therefore cannot disagree.

- **Ten task states, with an explicit transition table.**
  - `not_started`: the stage is not released yet.
  - `pending`: waiting on dependencies.
  - `ready`: can be claimed.
  - `in_progress`: an executor holds the lease.
  - `awaiting_approval`, `completed`, `failed` and `skipped`.
  - `blocked`: a dependency failed, was cancelled or is itself blocked.
  - `cancelled`.

  Any move not in the table is refused. `completed` is terminal.
- **Readiness.** `pending`, `ready` and `blocked` are recomputed from
  dependencies after every change. The reason for a block names the dependency
  that caused it.
- **Completion rule.** A task completes only when its execution exits 0, at
  least one validator ran, and every validator passed. Exit codes alone, run
  status and ticked boxes never complete a task.
- **Retries and escalation.** Retries use exponential backoff
  (`backoff * 2^(attempt-1)`). When the attempts run out, the task becomes
  `failed`, a `task.escalated` event is emitted, and its dependents become
  `blocked`.
- **Leases.** An executor claims a task under a lease and extends it with a
  heartbeat. `expire_leases` returns tasks from crashed workers to the queue;
  a result that arrives after the lease expired is discarded.
- **Stage gates.** The 13 SDLC stages are defined in `domain.STAGES`, each with
  its prerequisites. A stage is released only when its prerequisites are
  released and finished. Bypassing a gate needs an exception reason, which is
  audited as `stage.released_with_exception`.
- **Approvals.** Approval stages (requirements, specification, UI/UX,
  architecture, planning, staging and production) stop every task at
  `awaiting_approval`. Any other task can be flagged, for example a critical
  code change. Decisions are approve, reject or request changes; reject and
  request changes need a comment. Requested changes do not use up retries.
- **Workflow control.** Pause, resume, cancel and restart the whole project.
  Skip a task (reason required), cancel it, or retry it with a fresh retry
  budget.
- **History and events.** `audit-verify` checks the audit hash chain. `events`
  reads the outbox in order; Phase 4's server-sent event stream will publish
  from it.
- **The worker** (`worker.py`, run with `sdlc work`) does one cycle per task:
  1. claim a task;
  2. run Spec Kit's `orchestrated-task` workflow;
  3. read the bridge evidence for that run;
  4. run `--validate` commands, but only after a clean agent exit;
  5. report to the engine.

  Phase 3 generalizes this into agent and skill assignment and a heartbeat
  thread.

```sh
sdlc init
sdlc load-tasks 001-my-feature                    # tasks.md -> engine tasks
sdlc release implementation --actor ana           # refused until planning is done...
sdlc release implementation --actor ana --exception "pilot"   # ...or with an audited exception
sdlc work --validate "pytest -q" --max-tasks 5
sdlc status                                       # progress from engine state only
sdlc decide T018 --decision approve --actor ana
sdlc events --after 120
sdlc audit-verify
```

## Phase 3: agents, skills and execution monitoring

- **Registry** (`registry.py`). Agents come from two sources:
  - **Discovery:** every integration Spec Kit lists in
    `.specify/integration.json` becomes a `speckit` agent.
  - **Manifest:** an optional `.specify/orchestrator/registry.toml` declares
    skills (version, required tools, validators) and agents. An agent is
    `speckit`, `command` or `human`, and declares its skills with version
    constraints such as `implement.python@>=1.2,<2`, plus capacity, allowed
    environments and required tools.

  Health is `healthy` when every declared tool is on PATH, `unhealthy` when one
  is missing, and `unknown` when none are declared. No model is named anywhere.
- **Assignment** (`assignment.py`). An agent is eligible for a task when all of
  these hold:
  - it is registered, enabled and not unhealthy;
  - it is allowed in the task stage's environment (dev, test, staging or prod);
  - it offers the task's skill at a compatible version. A task with no skill
    needs a `speckit` agent.

  Among eligible agents with free capacity, the one with the higher success
  rate for the skill wins, then the one with fewer running executions. Success
  rates come from recorded executions over the last 30 days only. A task no
  agent could ever run becomes `blocked`, with a `task.unassignable` event. A
  busy agent only makes a task wait. `human` agents keep their tasks from being
  blocked but are never dispatched automatically.
- **Dispatcher** (`worker.py`). It runs up to `--parallel` assignments at once.
  Each run renews its lease from a heartbeat thread with its own SQLite
  connection, so long runs keep their lease. A task cancelled mid-run has its
  late result discarded without crashing the worker. `command` agents capture
  output to `.specify/orchestrator/logs/<execution>.log`; `speckit` agents
  point at Spec Kit's run log. Each skill's validators run automatically after
  a clean exit.
- **Monitoring.**
  - `sdlc agents` shows each agent's status (executing, queued,
    waiting_for_human, idle, disabled or unhealthy), its current tasks,
    succeeded, failed and lost counts, success rate per skill, and average
    duration.
  - `sdlc skills` shows versions, compatible agents, and how many tasks are
    executing, waiting or done.
  - `sdlc logs TASK` shows every attempt with its validation results and the
    latest log tail.

Tasks running in parallel share the working tree, so use `--parallel` above 1
only for tasks that touch different files. Per-task git worktrees are planned
for Phase 6.

```sh
sdlc registry-sync --actor ana     # discover + registry.toml, health checks
sdlc agents
sdlc work --parallel 2 --max-tasks 10
sdlc logs T012
sdlc agent disable copilot --actor ana
```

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
