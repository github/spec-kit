# SDLC orchestrator: validation and deployment report

Phase 7 deliverable. It covers how the orchestrator was validated against the
brief's acceptance criteria and constraints, what the security audit found and
how each finding was fixed, performance before and after optimization, how to
deploy and run it, and the known limits.

**Verdict.** Ready for production use by a team on one host, with Spec Kit
1.4.x, behind a TLS-terminating reverse proxy. Each acceptance criterion below
is backed by automated tests, which run in the suite on every change.
"Known limits" lists what it does not do.

## 1. How it was validated

| Method | What it covers | Result |
|---|---|---|
| Unit and component tests | engine, adapter, registry, quality, delivery, intake, notifications, operations, API, server | 385 pass |
| Integration tests against the real `specify` CLI (1.4.9.dev0 from this checkout) | bridge install and upgrade, task runs, registry dispatch, `sdlc start` through checkpoints, revision and change impact | 5 pass |
| Before/after regression evidence | every Phase 7 security fix and bug fix | the new tests fail on the old code and pass on the new |
| Mutation checks | whether the tests actually guard each rule: one rule removed at a time | Phase 5: 9 of 9 caught. Phase 6: 13 of 13. Phase 7: 9 of 10; the survivor was redundant code, now removed |
| Browser checks | dashboard rendering under its strict CSP, live updates, console errors | headless Chrome screenshots and CDP runs, no console errors |
| Benchmark | 2,000 and 10,000 tasks with dependencies | section 5 |
| Independent security audit | the whole orchestrator: authorization, secrets, parsers, server, deployments | section 4: 10 findings, 9 fixed, 1 documented |

The integration tests use a scripted stand-in for the coding agent
(`tests/integration/fake_agent.py`, on PATH as `claude`). It receives exactly
what Spec Kit would send to a real agent and writes the documents. Everything
else is real: Spec Kit's workflow engine, the bridge workflows, the
orchestrator.

Run them with `.venv/bin/python -m pytest orchestrator/tests` (390 tests,
about 30 s).

## 2. Acceptance criteria

| # | Criterion | How it is met | Evidence (tests) |
|---|---|---|---|
| 1 | Users can provide requirements and start an SDLC workflow | `sdlc start "requirements"` runs the `orchestrated-plan` workflow and opens the five document checkpoints and the tasks; `--feature` adopts a feature already planned | `test_requirements_become_an_approved_plan_and_changes_are_traced`, `test_start_plans_and_opens_checkpoints_behind_the_gates`, `test_a_failed_planning_run_is_recorded_not_half_opened` |
| 2 | Spec Kit generates and maintains the specifications and artifacts | Spec Kit writes every document: specify, plan and tasks. Revisions after review go through Spec Kit too (`orchestrated-revise`). Each scan records document versions by SHA-256 | `test_requirements_become_an_approved_plan…`, `test_scan_records_added_changed_removed_and_unchanged`, `test_bridge_reports_a_failed_implement_inside_a_completed_run` |
| 3 | Artifacts are converted into executable tasks | `tasks.md` is parsed into tasks with a dependency graph; a re-import keeps task state | `test_imports_every_real_task_and_skips_samples`, `test_dependencies_follow_template_rules`, `test_reimport_keeps_state_updates_titles_and_cancels_removed` |
| 4 | Tasks are assigned to suitable agents and skills | The registry matches skill versions, environments, health and capacity, and prefers agents with a proven record | `test_choose_prefers_proven_agents_and_respects_capacity`, `test_incompatible_skill_version_blocks_until_fixed`, `test_registry_discovers_speckit_integration_and_dispatches_through_it` |
| 5 | Dependencies and execution order are enforced | Tasks become Ready only when their dependencies are done; stage gates hold back downstream stages | `test_success_completes_and_unblocks_dependents`, `test_import_then_gate_then_release`, `test_gate_failure_blocks_every_downstream_stage_not_just_the_next` |
| 6 | Execution status is persisted and updated automatically | SQLite with transactions. Status comes from evidence (exit codes, bridge reports, validators), never from documents or ticked checkboxes | `test_failed_agent_step_inside_completed_run_is_a_failure`, `test_clean_exit_without_validators_is_not_completion`, `test_state_survives_restart` |
| 7 | The dashboard shows accurate stage-wise and project-wide progress | Every figure is computed from engine state on each request and kept current through server-sent events | `test_overview_counts_come_from_engine_state`, `test_stages_list_all_thirteen_and_mark_the_current_one`, `test_stream_delivers_new_events_live` |
| 8 | Drill-down from project to tasks and execution logs | stage → tasks, gate, deliverables; task → executions, validations, history, log tail | `test_stage_detail_has_tasks_gate_and_deliverables`, `test_task_detail_shows_executions_validations_dependents_and_history` |
| 9 | Failed and blocked tasks are clearly identified | "Needs intervention" panel, Kanban Blocked column, reasons on each task, escalation events | `test_retry_backoff_then_escalation_then_blocking`, `test_tasks_are_grouped_into_kanban_columns_and_filterable` |
| 10 | Test results and quality gates are reflected in the workflow | Test runs count cases from the reports. Failures open defects with remediation tasks. Gates block downstream stages, and releasing past one needs an audited exception | `test_gate_blocks_until_the_check_has_passed`, `test_failing_test_opens_one_defect_with_a_remediation_task`, `test_exception_release_past_a_failed_quality_gate_is_audited` |
| 11 | Development, testing, staging and production are managed independently | Per-environment configuration, secrets, promotion order, health and versioned configuration; one environment's secrets never reach another | `test_command_env_never_leaks_other_environments`, `test_promotion_order_is_enforced`, `test_config_changes_are_versioned_and_audited` |
| 12 | Deployments are traceable and need appropriate authorization | Roles per environment. Production needs a typed confirmation, a clean commit and a second person, and execution refuses anything changed since approval | `test_prod_needs_confirmation_a_clean_commit_secrets_and_a_second_person`, `test_prod_over_http_needs_admin_and_a_different_approver`, `test_what_was_approved_is_what_runs` |
| 13 | Execution resumes after interruptions without losing state | Leases with heartbeats. Expired executions are recovered and their late results discarded. Interrupted deployments are recovered. Spec Kit runs resume through `specify workflow resume` | `test_expired_lease_is_recovered_and_late_result_discarded`, `test_interrupted_deployments_are_recovered_as_failed`, `test_state_survives_restart` |
| 14 | Important activities are recorded in an auditable history | Hash-chained audit log, an event for every change, actors from tokens, `sdlc doctor` verifies the chain | `test_audit_chain_detects_tampering`, `test_commands_change_state_and_record_the_actor`, `test_doctor_finds_tampering_loose_secrets_and_bad_config` |
| 15 | Agents, skills and workflow components can be added or replaced without major changes | `SpecProvider` port; agents and skills declared in `registry.toml`; bridge workflows versioned and upgraded in place; quality checks and environments declared in configuration | `test_adapter_satisfies_the_port`, `test_manifest_overrides_discovered_agents_and_adds_new_ones`, `test_bridge_reports_a_failed_implement…` (bridge upgrade) |

**Human-in-the-loop (brief section 7).** Every checkpoint the brief lists, and
how it is enforced:

| Checkpoint | How it is enforced | Evidence |
|---|---|---|
| Requirements, UI/UX, architecture, development plan | Document checkpoints `REQ`, `UX`, `ARCH` and `PLAN`. They are validated before anyone is asked to approve, and stage gates hold back everything after them | `test_each_checkpoint_refuses_documents_that_are_not_ready` |
| Critical code changes | `sdlc flag-approval` on a task; removing the flag needs the approver role | `test_approval_checkpoint`, `test_required_role` |
| Security findings and exceptions | Blocking findings fail the gate; waivers need the approver role and a reason | `test_waiver_clears_the_gate_for_that_defect`, `test_waiving_over_http_needs_the_approver_role` |
| Database migrations | `approve_migrations` per environment; the approved hashes are enforced at execution | `test_migrations_are_planned_checked_approved_and_recorded`, `test_applied_migrations_record_the_approved_hash` |
| Production deployment | Always needs approval, from a second person | `test_prod_needs_confirmation…` |
| Approve, reject, request changes, give instructions | The request-changes comment, or restart instructions, reach the agent: an `instructions` workflow input or `SDLC_INSTRUCTIONS` | `test_command_agent_receives_reviewer_instructions`, `test_instructions_only_follow_a_request_for_changes` |
| Impact analysis when approved requirements change | Lists affected specifications, later checkpoints, tasks, quality checks and deployments, and opens a re-approval | `test_impact_names_affected_checks_and_deployments`, the end-to-end intake test |

## 3. Constraints (brief section 12)

| Constraint | How it holds |
|---|---|
| Do not rebuild Spec Kit functionality | Spec Kit is used only through the `specify` CLI and its files. The branch changes no file outside `orchestrator/` |
| Specification generation is not task execution | Planning creates checkpoints and tasks, but none complete until they are executed and validated |
| Progress is not counted from artifacts | Progress comes from task states in the engine; checkboxes in `tasks.md` are a hint only |
| No static progress indicators | Every figure is computed per request; there is no stored percentage |
| Nothing completes without validated output | A clean exit with no validators is refused (`test_clean_exit_without_validators_is_not_completion`); checkpoints need passing document checks |
| No silently bypassed gates | Every bypass is an exception release, with a reason and an audit entry |
| No hard-coded models or agents | Agents come from Spec Kit's installed integrations or from `registry.toml`; the integration is a workflow input |
| Dashboard decoupled from the engine | It reads a versioned JSON API and an SSE stream only |
| No breaking changes | Six schema migrations upgrade an existing database in place (`test_phase1_database_upgrades_in_place`); bridge upgrades replace installed workflows only when their version differs; CLI output gains fields (none removed or renamed), and validation failure messages now include each failed check's details |

## 4. Security audit

An independent reviewer audited the whole orchestrator, with a working proof
of concept for the most serious finding. Every fix has a regression test that
fails on the old code.

| # | Finding | Severity | Resolution |
|---|---|---|---|
| 1 | Percent-encoding a path segment (`/tasks/T1/%64ecision`) skipped the role check, so an operator could approve tasks, cancel the project or release production | Critical | Fixed. The route is decoded once, and both the role check and dispatch use it. Malformed segments get 400 |
| 2 | Operators could skip approval checkpoints or remove the approval flag | High | Fixed. Both need the approver role; adding a flag still needs only operator |
| 3 | `SDLC_<ENV>_*` secrets were visible to agents, validators, quality checks, builds and `specify` | High | Fixed. Every subprocess gets a scrubbed environment (`envsafe.py`) |
| 4 | An artifact, migration, infrastructure or configuration change after approval would still run | Medium | Fixed. `deploy execute` re-checks all four against the approved request and refuses before any step runs |
| 5 | Malformed SARIF crashed the worker and left the task stuck until its lease expired | Medium | Fixed. It is now a report error, so the check fails cleanly |
| 6 | Silent clients and unlimited streams could exhaust server threads | Medium | Fixed. 30 s request timeout, at most 64 connections and 16 streams |
| 7 | A symlinked run log could expose the secrets folder on the dashboard | Low–Medium | Fixed. Logs are read only from the log folders, never through a symlink |
| 8 | A DOCTYPE could slip past the XML filter in UTF-16 or after 4 KB of comments | Low | Fixed. Expat itself rejects any DOCTYPE or entity declaration |
| 9 | Coverage accepted `inf`, `nan` and values above 100 % | Low | Fixed. Coverage must be finite and between 0 and 1; LCOV hits may not exceed lines found |
| 10 | The audit chain is unkeyed, so someone with write access to the database could rebuild it | Low | Documented under Known limits. `sdlc doctor` detects edits that do not rebuild the chain |

The audit also confirmed these were sound:

- token hashing and constant-time comparison;
- actors taken from tokens, never from the request body;
- CSRF and DNS-rebinding defences (bearer header, JSON content type, Host
  allow-list on loopback);
- escaping in the dashboard, with a strict CSP;
- parameterised SQL, and no `shell=True`;
- path containment;
- body size limits;
- linear-time regular expressions;
- secret values kept out of the database, events and responses.

The same review found one more gap: the orchestrator folder's `.gitignore`
ignored the team's configuration files too. It now keeps `*.toml` tracked and
still ignores state, tokens, logs and secrets (`test_git_keeps_the_configuration_and_ignores_runtime_state`).

## 5. Performance

Measured on Apple silicon with Python 3.12 and SQLite in WAL mode. Each
benchmark imports a task list where every task depends on the one before it
(in runs of 10), releases the stage, runs claim-and-finish cycles and reads the
dashboard models.

| Operation | 2,000 tasks: before → after | 10,000 tasks: before → after |
|---|---|---|
| Import the task list | 1,828 → 160 ms | 53,287 → 854 ms |
| Claim and finish one task | 15.4 → 6.5 ms | 84.5 → 37.6 ms |
| Task detail (dashboard drawer) | 22.3 → 8.5 ms | 94.5 → 52.7 ms |
| Overview | 17 → 18 ms | 96 → 103 ms |
| Events page | 1.0 ms | 1.0 ms |

The changes behind these numbers:

- **Cycle check:** the dependency-cycle check runs once per import instead of
  once per task; per task, the import was quadratic.
- **Readiness:** recomputing readiness is a single worklist pass over one
  snapshot. It used to re-read every task on each pass and query the agent
  registry once per task.
- **Task history:** it comes from an index on event subject. It used to scan
  up to 20,000 events, which also missed the history of older tasks in large
  projects.
- **Indexes:** new indexes on executions, validations, approvals and the
  outbox.

A typical feature has tens to a few hundred tasks, so every operation takes
milliseconds.

## 6. Deploying and running

```sh
pip install ./orchestrator                     # Python 3.11+, no dependencies outside the stdlib
cd your-spec-kit-project                       # `specify` on PATH
sdlc init --name "Customer portal" --actor ana
sdlc install-bridge
sdlc token add --actor ana --role admin        # shown once; stored only as a hash
sdlc doctor                                    # exits 3 on errors
```

**Configuration.** These files go in `.specify/orchestrator/` and are
committed to version control:

| File | Purpose |
|---|---|
| `registry.toml` | agents and skills |
| `quality.toml` | quality checks |
| `environments.toml` | build, environments, CI |
| `notifications.toml` | webhooks |

Secret values live in `.specify/orchestrator/secrets/<env>.env` and
`notifications.env`. Each must be mode 600 and is never committed.

**Processes.**

| Process | Command | Notes |
|---|---|---|
| Dashboard and API | `sdlc serve --host 127.0.0.1 --port 8765` | Put a TLS reverse proxy in front for remote access. It never runs deployments or holds environment secrets. |
| Workers | `sdlc work --max-tasks N [--parallel N]` | Run under a supervisor. Leases make crashes safe: `sdlc recover` frees expired work. |
| Deployments | `sdlc deploy execute --watch 10 --actor deployer` | Run where the environment secrets are. |
| Notifications | `sdlc notify --watch` | |
| Health | `sdlc env health`, `sdlc doctor` | Run on a schedule. |

**Backups.**

- Take them with `sdlc backup --to backups/state-$(date +%F).db`: an online,
  consistent copy, checked for integrity and made private.
- To restore, stop the processes and copy the backup to
  `.specify/orchestrator/state.db`.

**Upgrades.**

- Install the new package, then run `sdlc install-bridge` and `sdlc doctor`.
- Schema migrations apply automatically on first open.
- A database from a newer release is refused rather than misread.

## 7. Known limits

- **One host.** State is one SQLite file. Concurrency is handled by
  transactions, leases and optimistic versions; several hosts would need a
  shared database behind the same `Store` interface.
- **No per-task git worktrees.** Parallel tasks share the working tree, so
  `--parallel` above 1 is safe only for `[P]` tasks, which Spec Kit writes to
  touch different files.

  Worktrees were left out for three reasons:

  - Spec Kit's `implement` command and the agent CLIs work in the project
    tree.
  - Merging per-task branches back is a policy decision for the team:
    rebase, merge, or pull request.
  - A wrong automatic merge is worse than a serial run.

  The default is serial (`--parallel 1`).
- **CLI actors are trusted.** Over HTTP the actor comes from the token. On the
  command line `--actor` is whatever the user types, so separation of duties
  for production holds only for people who do not also have shell access to
  the orchestrator host. Restrict that access accordingly.
- **The audit chain proves order, not origin.** It is an unkeyed SHA-256
  chain, so someone with write access to the database could rebuild it.
  Anchoring the latest hash elsewhere is recommended for regulated use: copy
  `sdlc audit-verify` output to an append-only log.
- **Agents run as the orchestrator's user.** They cannot see secrets through
  the environment, but file permissions alone cannot stop them reading the
  secrets folder. For production deployments, run `sdlc deploy execute` on a
  host or account that the coding agents do not use.
- **Bridge reports are written by the agent's own run.** Evidence in the
  inbox comes from steps in the same Spec Kit run. Validators and quality
  checks run afterwards, independently of it, and they decide completion.
- **Live updates use server-sent events, not WebSockets.** That is enough for
  a dashboard that only receives, and it passes through proxies without
  extra configuration.
