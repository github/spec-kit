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

## Status: Phases 1–7 complete

The validation report for Phase 7 is [VALIDATION.md](VALIDATION.md).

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
only for tasks that touch different files. Per-task git worktrees are not
provided (see "Known limits" in [VALIDATION.md](VALIDATION.md)).

```sh
sdlc registry-sync --actor ana     # discover + registry.toml, health checks
sdlc agents
sdlc work --parallel 2 --max-tasks 10
sdlc logs T012
sdlc agent disable copilot --actor ana
```

## Phase 4: API, live events and dashboard

`sdlc serve` starts one process that serves three things:

- **A JSON API** under `/api/v1` (`api.py` holds the read models and commands,
  `server.py` the HTTP layer). It exposes the overview, the 13 stages, a stage's
  tasks, gate and deliverables, tasks with Kanban columns and filters, a
  task's executions, validations, approvals, log tail and history, agents,
  skills and the event timeline. Its commands are approve, reject or request
  changes, skip, retry, cancel, flag for approval, release a stage, and pause,
  resume, cancel or restart the project. Clients see only these shapes, never
  the engine's tables.
- **A live event stream** at `/api/v1/stream` (server-sent events read from the
  outbox). Each event carries its sequence number as `id`, so a client that
  reconnects with `Last-Event-ID` gets every event it missed, in order. The
  overview returns `event_seq`, so the snapshot and the stream join without a
  gap.
- **The dashboard** at `/`. It has an overview with KPIs and a 13-station
  pipeline you can drill into, a Kanban board with filters, agent and skill
  monitoring, and the activity and audit timeline. Every number comes from
  the API, and pages refresh from the event stream. The dashboard uses no
  build step or third-party code, and the page runs under a strict Content
  Security Policy (no inline script or style).

Access control:

- Each person gets their own bearer token. Only its SHA-256 is stored, in
  `.specify/orchestrator/api-tokens.json`, which is git-ignored.
- Roles nest: `viewer` < `operator` < `approver` < `admin`.
  - Reading needs `viewer`.
  - Approval decisions need `approver`.
  - Releasing a stage needs `approver`, or `admin` for staging/UAT and production.
  - Cancelling or restarting the project needs `admin`.
  - Everything else needs `operator`.
- The token's person, never a client-supplied name, is recorded as the actor
  in the audit log.
- `--no-auth` is refused unless the server listens on a loopback address.
  Requests on loopback must carry a matching `Host` header, which blocks DNS
  rebinding.

```sh
sdlc token add --actor rita --role approver   # prints the token once
sdlc token list
sdlc serve --port 8765                        # http://127.0.0.1:8765/
sdlc token revoke --actor rita
```

The server uses only the Python standard library. It is meant for one team on
one machine or behind a reverse proxy that terminates TLS. It does not serve
HTTPS itself.

## Phase 5: testing orchestration, quality gates and defects

Quality checks are declared in `.specify/orchestrator/quality.toml`. Any
command can be a check, as long as it writes a JUnit or SARIF report or only
sets its exit code, so the orchestrator depends on no particular test tool.
There are twelve kinds:
`unit`, `integration`, `functional`, `e2e`, `api`, `ui`, `regression`,
`security`, `static_analysis`, `dependency_scan`, `performance` and
`accessibility`.

```toml
[checks.unit]
kind = "unit"
stage = "unit_testing"                 # the stage whose gate it guards
command = "pytest -q --junitxml=.specify/orchestrator/reports/unit.xml --cov --cov-report=xml:.specify/orchestrator/reports/coverage.xml"
report = ".specify/orchestrator/reports/unit.xml"
coverage = ".specify/orchestrator/reports/coverage.xml"   # Cobertura XML or LCOV
min_coverage = 80
validate_tasks_in = ["implementation"] # also a validator for every task there
generate = { skill = "test.unit", title = "Write unit tests" }

[checks.sast]
kind = "static_analysis"
stage = "security_performance"
command = "semgrep scan --sarif --output .specify/orchestrator/reports/sast.sarif"
format = "sarif"
report = ".specify/orchestrator/reports/sast.sarif"
```

**What a run records.** Each run records:

- test cases generated, meaning cases this check had never reported before;
- cases executed, passed, failed and skipped;
- coverage;
- findings by severity;
- regressions, meaning cases that passed last time;
- the report's hash and the log.

**Rules that stop a run from counting as evidence when it isn't:**

- **The report must be rewritten during the run.** If it is missing, unchanged
  from before, unparseable, outside the project or has a DOCTYPE, the run is an
  `error`, never a pass.
- **Counts come from the individual test cases**, not from the summary
  attributes a tool writes at the top of its report.
- **A JUnit check with fewer than `min_tests` executed tests fails** (the
  default is 1), so an empty suite cannot pass.

**Defects.**

- Failing tests and scan findings become defects. Each has a severity and a
  priority, and they are de-duplicated by a stable fingerprint.
- Defects at or above `remediate_at` get a `FIX-<id>` remediation task in
  `remediation_stage`.
- Only a later run that no longer reports the defect resolves it, and that run
  skips its fix task if nobody has started it. Completing the fix task does not
  close the defect.
- A defect that comes back is reopened and flagged as a regression.
- An approver can waive an open defect with a reason, which is audited. Waiving
  stops it blocking gates and stands down its unstarted fix task.
- Runs made as task validators record results and can resolve defects, but
  they never open defects, because the task is still being worked on.

**Gates.** A stage's gate now also covers every required check guarding a
released stage upstream of it. A failing unit check therefore blocks
integration testing and every later stage, through to production. A check is
not passing when:

- it has never run, or its last run was an error;
- a threshold failed;
- it has open defects at or above `block_at` (high by default);
- it is out of date, meaning a task in its stage or an earlier one completed
  work after it ran.

The only ways past a failing check are a waiver of the individual defect, or
`release --exception "reason"`. Both are audited.

```sh
sdlc quality sync --actor ana          # load quality.toml
sdlc quality plan --actor ana          # QA-<check> test-writing tasks
sdlc quality run --stage unit_testing --actor ci   # exit 3 if any check did not pass
sdlc quality status                    # checks, latest runs, blocked gates
sdlc defects --status open
sdlc defect waive 12 --reason "accepted for pilot" --actor rita
```

The dashboard has a **Quality** view, listing blocked gates, checks with their
latest runs, and defects. It adds drawers for checks, runs (with failing tests
and the log) and defects (with a waive action). The overview shows open
defects and failing checks. The API adds `GET /quality`, `/quality/runs`,
`/quality/runs/{id}` and `/defects`, plus `POST /defects/{id}/waive`, which
needs the approver role.

## Phase 6: builds, environments and deployments

Builds, environments and CI are declared in
`.specify/orchestrator/environments.toml`. The environments are `dev`, `test`,
`staging` and `prod`, each with its own commands, config and secrets.

```toml
[build]
command = "python -m build"
artifact = "dist/app.tar.gz"       # must be rewritten by the build; its hash is recorded
checks = ["unit", "sast"]          # quality checks the build runs (default: every required one)

[environments.prod]
url = "https://portal.example.com"
deploy = "scripts/deploy.sh"       # gets SDLC_ENV, SDLC_VERSION, SDLC_ARTIFACT, SDLC_COMMIT, config, secrets
rollback = "scripts/deploy.sh --rollback"
health = "curl -fsS https://portal.example.com/health"
migrate = "alembic upgrade head"
migrate_check = "alembic check"    # backward-compatibility validation, before anything changes
migrations = "migrations/versions"
config = { LOG_LEVEL = "info" }
secrets = ["DATABASE_URL"]
infra = ["infra/prod"]             # hashed into every deployment

[ci]
install = "pip install 'sdlc-orchestrator @ git+https://github.com/OWNER/REPO#subdirectory=orchestrator'"
```

**Builds.** `sdlc build --version V` runs the build command and records the
commit, whether the working tree was clean, and the artifact's hash. It then
runs the configured quality checks. A build passes only if all of that is
evidenced.

**A deployment is a request that must clear these checks before anything runs:**

1. the build passed;
2. the stage leading into the environment is released (dev needs
   implementation, test needs integration testing, staging needs staging/UAT,
   prod needs production), so stage and quality gates still apply;
3. the build has already deployed successfully to the environment before it.
   By default the order is dev → test → staging → prod;
4. every declared secret has a value;
5. no other deployment to that environment is open;
6. for a protected environment (prod always), the environment name is typed as
   confirmation, and the build comes from a clean git commit;
7. if the environment needs approval (staging and prod by default), or pending
   database migrations need approval: an approval. In a protected environment
   it must come from someone other than the requester.

**Execution** (`sdlc deploy execute`, or `--watch` to keep running) runs one
deployment per environment at a time. The steps are the compatibility check,
migrations, deploy, then health checks with retries. If deploy or health fails,
the last good version is rolled back automatically, and a failed rollback is
reported as such. `sdlc rollback ENV --reason ...` restores an earlier version
on demand. It lists the migrations it does not revert, since migration tools
own that.

**Secrets** never enter the database, events, logs or `environments.toml`; only
their names do. For prod, a value comes from
`.specify/orchestrator/secrets/prod.env`, which must be mode 600, or from
`SDLC_PROD_<NAME>`. A bare `<NAME>` in the environment is never used.
Commands get only their own environment's secrets, and no
`SDLC_<ENV>_*` variable of any environment. Secret values are replaced with
`***` in logs.

**Versioning:**

- Every change to an environment's config gets a new config version, and the
  audit log names the changed fields.
- Each deployment records the config version and a hash of its `infra` files.
- Applied migrations are recorded per environment. A migration edited after it
  was applied blocks further deployments.

**Health and provisioning.** `sdlc env health` records each environment's
health, and the event log notes every change between healthy and unhealthy.
`sdlc env provision ENV` runs the environment's provisioning command.

**CI.** `sdlc ci generate` writes `.github/workflows/sdlc.yml`, which runs the
build and the quality checks on every push and pull request. It overwrites
only files it generated itself, and it does not deploy: deployments go through
requests and approvals.

**Execution stays out of the web server.** The dashboard's Deploy view shows
each environment's live version, health, promotion rule, config version and
secret presence, plus builds and deployment history. From it you can request,
approve, reject and cancel deployments; requesting a prod deployment needs the
admin role. Only the CLI runs deployments, rollbacks, provisioning and health
checks, so the server never runs environment commands or holds their secrets.

```sh
sdlc env sync --actor ana
sdlc build --version 1.5.1 --actor ci                      # exit 3 if it fails
sdlc deploy request staging --version 1.5.1 --actor marc
sdlc deploy approve dep_... --actor rita
sdlc deploy execute --actor deployer                       # or: --watch 10
sdlc deploy request prod --version 1.5.1 --confirm prod --actor marc
sdlc rollback prod --reason "checkout errors" --confirm prod --actor ops
sdlc env health
sdlc ci generate
```

## Phase 7: requirements intake, change impact, hardening and operations

**From requirements to an approved plan.** `sdlc start "what to build" --actor ana`:

1. Installs or updates the bridge. Installed workflows from an older release
   are replaced, not left stale.
2. Runs the `orchestrated-plan` bridge workflow: specify, then plan, then
   tasks, stopping before implementation.
3. Opens one approval checkpoint per document stage: requirements (`REQ-001`),
   specification (`SPEC-001`), UI/UX (`UX-001`), architecture (`ARCH-001`) and
   development plan (`PLAN-001`).
4. Loads `tasks.md` as implementation tasks and releases the requirements
   stage.

`--file` reads the requirements from a file. `--feature 001-x` adopts a
feature planned directly with Spec Kit, or one whose planning run was
interrupted and then resumed with `specify workflow resume`.

Checkpoints are run by the worker like any task. Instead of an agent, the
documents are the evidence:

| Checkpoint | Documents | Checked |
|---|---|---|
| requirements | `spec.md` | present, no `[NEEDS CLARIFICATION`, numbered `FR-###` requirements |
| specification | `spec.md`, `checklists/*` | no open clarifications, every checklist item ticked |
| UI/UX | `spec.md` | a User Scenarios / User Stories section |
| architecture | `plan.md`, `research.md`, `data-model.md`, `quickstart.md`, `contracts/*` | present, no open clarifications |
| development plan | `tasks.md` | parses into at least one task, no dependency cycle |

A draft with open questions fails, and its problem text names each one. It
never reaches a person for approval.

**Instructions to agents.** A reviewer has two ways to give an agent
instructions for its next attempt:

- *Request changes* with a comment: on the dashboard or with
  `sdlc decide --decision request_changes`.
- *Restart* with instructions: `sdlc retry T012 --instructions "..."`, or
  Restart on the dashboard.

How the instructions reach the agent:

- **Code tasks:** an `instructions` input to `orchestrated-task`, and
  `SDLC_INSTRUCTIONS` for command agents.
- **Checkpoints:** the agent revises the documents in place through the
  `orchestrated-revise` bridge workflow, and they are checked again.

A revision that changes nothing fails.

**Change impact.** `sdlc impact --actor ana` compares documents against the
versions that were approved. When an approved document has changed, it:

- records the impact: changed documents, later approval checkpoints, the
  feature's tasks (completed ones flagged for re-verification), quality checks
  of the affected stages, and live or pending deployments;
- emits `impact.detected`;
- opens a re-approval checkpoint (`REQ-001.r2`), which holds back stages not
  yet released.

Documents edited while their checkpoint is waiting for approval are reported
too. `sdlc impact list` and the dashboard overview show the impact history.

**Notifications.** `notifications.toml` sends outbox events to webhooks:

```toml
[webhooks.approvals]
url_secret = "APPROVALS_URL"          # value in .specify/orchestrator/secrets/notifications.env
signing_secret = "APPROVALS_KEY"      # X-SDLC-Signature: sha256=HMAC(body)
events = ["approval.requested", "deployment.*", "impact.detected"]
```

How delivery works:

- `sdlc notify --watch` delivers at least once, in order per webhook, with
  backoff from 1 minute up to 1 hour.
- `X-SDLC-Delivery` carries the event id, so receivers can de-duplicate.
- A new webhook starts at the current end of the outbox; it is not sent the
  event history.
- Redirects are not followed, and plain http is allowed only to loopback.

**Operations.**

- `sdlc doctor` checks the database (integrity, schema), the audit chain,
  Spec Kit and the bridge versions, every configuration file, secret file
  permissions, `.gitignore`, expired leases, running deployments, stuck
  planning runs, failing webhooks and API tokens. It exits 3 on errors.
- `sdlc backup --to FILE` writes a consistent online copy of the state
  database through SQLite's backup API, checks its integrity and makes it
  private. It never overwrites an existing file.
- The orchestrator's `.gitignore` now keeps the `*.toml` configuration in
  version control; it still ignores state, logs, tokens and secrets.

**Security fixes** from the Phase 7 audit, each with a regression test that
fails without the fix:

- Percent-encoded path segments (`/tasks/T1/%64ecision`) no longer skip the
  role check: authorization and routing use the same decoded route.
- Skipping a task and removing an approval checkpoint need the approver role.
- `SDLC_<ENV>_*` secrets no longer reach agents, validators, quality checks,
  builds or `specify`.
- `deploy execute` refuses to run if the artifact, environment configuration,
  infrastructure files or migrations changed after the request was approved.
  Applied migrations record the approved hash.
- Malformed SARIF is a report error instead of crashing the worker.
- XML with a DOCTYPE is refused even when encoded in UTF-16 or placed after
  4 KB of comments.
- Coverage must be a finite value from 0 to 1, and LCOV may not hit more
  lines than it found.
- Logs are read only from the log folders, never through a symlink.
- Request timeouts, plus caps on connections (64) and live streams (16).
- A tokens file with an unknown role gives no access instead of a 500 error.

**Performance.** Readiness is recomputed with a worklist, a dependency cycle
is checked once per import, and indexes cover task history and lookups. With
10,000 tasks:

- task import: 53 s → 0.85 s;
- claim and finish: 84 ms → 38 ms;
- task detail: 94 ms → 53 ms.

Task history is now complete: it is read from an index instead of scanning at
most 20,000 events. The figures are in [VALIDATION.md](VALIDATION.md).

```sh
sdlc start "A todo app where users sign in with email" --actor ana
sdlc work                                   # checks REQ-001
sdlc retry REQ-001 --instructions "Magic link sign-in" --actor ana
sdlc decide REQ-001 --decision approve --actor rita
sdlc release specification --actor rita
sdlc impact --actor ana                     # after documents change
sdlc notify --watch
sdlc doctor
sdlc backup --to backups/state-2026-12-08.db
```

## Use

```sh
pip install -e orchestrator          # needs the `specify` CLI on PATH
cd path/to/spec-kit-project
sdlc start "what to build" --actor ana   # plan, checkpoints, tasks (Phase 7)
sdlc install-bridge                  # adds the workflows and step via specify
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
CLI from this checkout, install the bridge, and run the bridge workflows end
to end. A scripted stand-in for the coding agent (`tests/integration/fake_agent.py`,
on PATH as `claude`) writes the documents, so `sdlc start`, checkpoint
revisions and change impact run through Spec Kit's real workflow engine.
