"""``sdlc`` command line: Phase 1 operations, JSON on stdout.

    sdlc features        [--project DIR]
    sdlc import-tasks    FEATURE [--project DIR]
    sdlc scan-artifacts  FEATURE [--project DIR]
    sdlc install-bridge  [--project DIR]
    sdlc run-task        TASK_ID [--integration KEY] [--project DIR]
    sdlc ingest          [--project DIR]

Phase 2 (engine): init, load-tasks, release, status, tasks, work, decide,
skip, cancel, retry, flag-approval, project, recover, events, audit-verify.
Phase 3 (agents): registry-sync, agents, skills, agent, logs.
Phase 4 (dashboard): serve, token.
Phase 5 (quality): quality sync|run|status|plan, defects, defect waive.
Phase 6 (delivery): env, build, builds, deploy, rollback, ci.
Phase 7 (intake): start, impact; doctor, backup, notify.
Run ``sdlc <command> --help`` for each.

Exit status: 0 on success, 2 on an expected error (JSON ``error`` object on
stdout), 3 when ``quality run``, ``build``, ``deploy execute`` or ``rollback``
finished without passing, 1 on an
unexpected failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

from .domain import STAGES, Decision, OrchestratorError, ProjectState, TaskState
from .notify import NotifyConfigError
from .engine import Orchestrator
from .delivery import DeliveryConfigError
from .quality import QualityConfigError
from .registry import RegistryError
from .ports import AdapterError
from .speckit import SpecKitAdapter
from .speckit.bridge import install_bridge, read_inbox
from .store import Store


def _emit(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _cmd_features(args, adapter: SpecKitAdapter) -> Any:
    from .speckit.features import active_feature
    return {"features": adapter.list_features(args.project),
            "active": active_feature(args.project)}


def _cmd_import(args, adapter: SpecKitAdapter) -> Any:
    result = adapter.import_tasks(args.project, args.feature)
    return {
        "source": asdict(result.source),
        "tasks": [asdict(t) for t in result.tasks],
        "issues": [asdict(i) for i in result.issues],
    }


def _cmd_scan(args, adapter: SpecKitAdapter) -> Any:
    refs = adapter.scan_artifacts(args.project, args.feature)
    with Store.for_project(args.project) as store:
        changes = store.record_scan(args.feature, refs)
    return {
        "artifacts": [asdict(r) for r in refs],
        "added": [r.path for r in changes.added],
        "changed": [r.path for r in changes.changed],
        "removed": changes.removed,
        "unchanged": changes.unchanged,
    }


def _cmd_install(args, adapter: SpecKitAdapter) -> Any:
    return asdict(install_bridge(args.project, adapter.cli))


def _cmd_run_task(args, adapter: SpecKitAdapter) -> Any:
    outcome = adapter.run_stage(args.project, "task",
                                {"task_id": args.task_id, "integration": args.integration})
    data = asdict(outcome)
    data["status"] = outcome.status.value
    return data


def _cmd_ingest(args, adapter: SpecKitAdapter) -> Any:
    inbox = read_inbox(args.project)
    with Store.for_project(args.project) as store:
        new = store.ingest_reports(inbox.reports)
    return {"read": len(inbox.reports), "new": new, "problems": inbox.problems}


# -- Phase 2: orchestration engine -------------------------------------------

def _engine(args, adapter: SpecKitAdapter, fn):
    from .speckit.features import require_project
    root = require_project(args.project)
    with Store.for_project(root) as store:
        engine = Orchestrator(store)
        return fn(engine, root)


def _pid(engine: Orchestrator, root: Path) -> str:
    return engine.project_for_root(root)


def _cmd_init(args, adapter):
    return _engine(args, adapter, lambda e, root: {
        "project_id": e.ensure_project(root, name=args.name, actor=args.actor)})


def _cmd_load(args, adapter):
    imported = adapter.import_tasks(args.project, args.feature)

    def go(e: Orchestrator, root: Path):
        summary = e.import_tasks(_pid(e, root), imported, stage=args.stage, skill=args.skill,
                                 actor=args.actor)
        return {**asdict(summary), "issues": [asdict(i) for i in imported.issues]}
    return _engine(args, adapter, go)


def _cmd_release(args, adapter):
    return _engine(args, adapter, lambda e, root: {
        "stage": args.stage, "exception_for": e.release_stage(
            _pid(e, root), args.stage, args.actor, exception_reason=args.exception)})


def _cmd_status(args, adapter):
    return _engine(args, adapter, lambda e, root: e.progress(_pid(e, root)))


def _cmd_tasks(args, adapter):
    keep = ("external_ref", "title", "stage", "state", "priority", "skill", "depends_on",
            "attempt", "max_attempts", "not_before", "reason", "requires_approval", "claimed_done_hint")
    return _engine(args, adapter, lambda e, root: [
        {k: t[k] for k in keep} for t in e.tasks(_pid(e, root))
        if args.state is None or t["state"] == args.state])


def _cmd_work(args, adapter):
    from .worker import CommandValidator, Dispatcher, SpecKitWorker
    validators = [CommandValidator.parse(v) for v in args.validate]

    def go(e: Orchestrator, root: Path):
        pid = _pid(e, root)
        if e._one("SELECT 1 AS x FROM agent WHERE registered = 1") is not None:
            dispatcher = Dispatcher(e.store.path, root, pid, adapter_factory=SpecKitAdapter,
                                    extra_validators=validators, parallel=args.parallel,
                                    lease_seconds=args.lease)
            return {"mode": "registry", "ran": [asdict(r) for r in dispatcher.run(args.max_tasks)]}
        worker = SpecKitWorker(e, adapter, project_root=root, project_id=pid, executor=args.executor,
                               validators=validators, integration=args.integration,
                               lease_seconds=args.lease)
        results = []
        while len(results) < args.max_tasks:
            result = worker.run_once()
            if result is None:
                break
            results.append(asdict(result))
        return {"mode": "single", "ran": results}
    return _engine(args, adapter, go)


# -- Phase 7: requirements intake and change impact -----------------------------

def _cmd_start(args, adapter):
    from . import intake
    text = args.requirements
    if args.file:
        if text:
            raise OrchestratorError("invalid_start", "Give requirements as text or --file, not both.")
        text = Path(args.file).read_text(encoding="utf-8")
    return _engine(args, adapter, lambda e, root: intake.start(
        e, adapter, root, e.ensure_project(root, actor=args.actor), actor=args.actor, requirements=text,
        feature=args.feature, integration=args.integration))


def _cmd_impact(args, adapter):
    from . import intake
    if args.action == "list":
        return _engine(args, adapter, lambda e, root: intake.impacts(e, _pid(e, root), args.feature))
    if not args.actor:
        raise OrchestratorError("actor_required", "impact check needs --actor.")
    return _engine(args, adapter, lambda e, root: intake.analyze_changes(
        e, adapter, root, _pid(e, root), actor=args.actor, feature=args.feature))


def _cmd_notify(args, adapter):
    from . import notify
    if args.action == "status":
        return _engine(args, adapter, lambda e, root: notify.status(e, _pid(e, root)))
    if args.watch:
        return _engine(args, adapter, lambda e, root: notify.watch(e, root, _pid(e, root), interval=args.interval)
                       or {"stopped": True})
    return _engine(args, adapter, lambda e, root: notify.deliver(e, root, _pid(e, root)))


def _cmd_doctor(args, adapter):
    from . import ops
    def go(e: Orchestrator, root: Path):
        try:
            pid = _pid(e, root)
        except OrchestratorError as exc:          # still check everything else on a fresh install
            if exc.code != "project_not_found":
                raise
            pid = None
        return ops.doctor(e, root, pid)
    return _engine(args, adapter, go)


def _cmd_backup(args, adapter):
    from . import ops
    return _engine(args, adapter, lambda e, root: ops.backup(e.store, Path(args.to)))


def _cmd_registry_sync(args, adapter):
    from . import registry
    from .assignment import sync_registry
    loaded = registry.load(args.project)
    return _engine(args, adapter, lambda e, root: sync_registry(e, loaded, args.actor))


def _cmd_agents(args, adapter):
    from .assignment import agent_report
    return _engine(args, adapter, lambda e, root: agent_report(e, _pid(e, root)))


def _cmd_skills(args, adapter):
    from .assignment import skill_report
    return _engine(args, adapter, lambda e, root: skill_report(e, _pid(e, root)))


def _cmd_agent(args, adapter):
    from .assignment import set_agent_enabled
    enabled = args.action == "enable"
    return _engine(args, adapter, lambda e, root: set_agent_enabled(e, args.agent, enabled, args.actor)
                   or {"agent": args.agent, "enabled": enabled})


def _cmd_logs(args, adapter):
    def go(e: Orchestrator, root: Path):
        task = e._task(_pid(e, root), args.task)
        rows = e._all("SELECT id, attempt, executor, status, run_id, log_path, error, started_at, finished_at"
                      " FROM execution WHERE task_id = ? ORDER BY started_at", (task["id"],))
        validations = {}
        for row in rows:
            validations[row["id"]] = e._all("SELECT name, passed, details FROM validation"
                                            " WHERE execution_id = ? ORDER BY id", (row["id"],))
        from .api import read_log_tail
        latest_log = read_log_tail(root, rows[-1]["log_path"], args.tail_bytes) if rows else None
        return {"task": task["external_ref"], "state": task["state"], "reason": task["reason"],
                "executions": [{**r, "validations": validations[r["id"]]} for r in rows],
                "latest_log_tail": latest_log}
    return _engine(args, adapter, go)


def _cmd_decide(args, adapter):
    return _engine(args, adapter, lambda e, root: {"state": e.decide(
        _pid(e, root), args.task, Decision(args.decision), args.actor, args.comment).value})


def _cmd_skip(args, adapter):
    return _engine(args, adapter, lambda e, root: e.skip(_pid(e, root), args.task, args.actor, args.reason)
                   or {"skipped": args.task})


def _cmd_retry(args, adapter):
    return _engine(args, adapter, lambda e, root: e.retry(_pid(e, root), args.task, args.actor,
                                                          instructions=args.instructions)
                   or {"restarted": args.task})


def _cmd_cancel(args, adapter):
    return _engine(args, adapter, lambda e, root: e.cancel(_pid(e, root), args.task, args.actor, args.reason)
                   or {"cancelled": args.task})


def _cmd_flag(args, adapter):
    return _engine(args, adapter, lambda e, root: e.set_requires_approval(
        _pid(e, root), args.task, not args.off, args.actor) or {"task": args.task, "requires_approval": not args.off})


def _cmd_project(args, adapter):
    target = {"pause": ProjectState.PAUSED, "resume": ProjectState.RUNNING,
              "cancel": ProjectState.CANCELLED, "restart": ProjectState.RUNNING}[args.action]
    return _engine(args, adapter, lambda e, root: e.set_project_state(_pid(e, root), target, args.actor)
                   or {"state": target.value})


def _cmd_recover(args, adapter):
    return _engine(args, adapter, lambda e, root: {"recovered": e.expire_leases()})


def _cmd_events(args, adapter):
    return _engine(args, adapter, lambda e, root: e.events(_pid(e, root), after=args.after, limit=args.limit))


def _cmd_audit(args, adapter):
    return _engine(args, adapter, lambda e, root: {"broken_at": e.verify_audit()})


# -- Phase 5: quality gates and defects ---------------------------------------

def _cmd_quality(args, adapter):
    from .quality import load
    from .quality import service as q

    def go(e: Orchestrator, root: Path):
        if args.action == "sync":
            return q.sync_checks(e, load(root), actor=args.actor)
        pid = _pid(e, root)
        if args.action == "run":
            results = q.run_checks(e, root, pid, actor=args.actor, keys=args.check, stage=args.stage)
            return {"runs": results, "all_passed": all(r["status"] == "passed" for r in results)}
        if args.action == "plan":
            return q.plan(e, pid, actor=args.actor)
        return q.report(e, pid)
    return _engine(args, adapter, go)


def _cmd_defects(args, adapter):
    from .quality import service as q
    return _engine(args, adapter, lambda e, root: {"defects": q.defects(
        e, _pid(e, root), status=args.status, severity=args.severity, check=args.check)})


def _cmd_defect(args, adapter):
    from .quality import service as q
    return _engine(args, adapter, lambda e, root: q.waive(e, _pid(e, root), args.id, args.actor, args.reason))


# -- Phase 6: builds, environments, deployments, CI ---------------------------

def _cmd_env(args, adapter):
    from .delivery import load
    from .delivery import service as d

    def go(e: Orchestrator, root: Path):
        pid = _pid(e, root)
        if args.action == "sync":
            return d.sync(e, pid, load(root), actor=args.actor)
        if args.action == "provision":
            if not args.names:
                raise OrchestratorError("environment_required", "Name the environment to provision.")
            return [d.provision(e, root, pid, n, actor=args.actor) for n in args.names]
        if args.action == "health":
            return {"health": d.check_health(e, root, pid, args.names)}
        return {"environments": d.report(e, root, pid)}
    return _engine(args, adapter, go)


def _cmd_build(args, adapter):
    from .delivery import load
    from .delivery import service as d
    return _engine(args, adapter, lambda e, root: d.build(e, root, _pid(e, root), load(root).build,
                                                          args.version, actor=args.actor))


def _cmd_builds(args, adapter):
    from .delivery import service as d
    return _engine(args, adapter, lambda e, root: {"builds": d.builds(e, _pid(e, root), args.limit)})


def _cmd_deploy(args, adapter):
    import time
    from .delivery import service as d

    def need(what: str) -> str:
        if not args.target:
            raise OrchestratorError("argument_required", f"Give the {what}.")
        return args.target

    def done(result):
        return None if result is None else {**result, "all_passed": result["status"] == "succeeded"}

    def go(e: Orchestrator, root: Path):
        pid = _pid(e, root)
        if args.action != "list" and not args.actor:
            raise OrchestratorError("missing_actor", "--actor is required; deployments are attributable.")
        match args.action:
            case "request":
                if not args.version:
                    raise OrchestratorError("argument_required", "Give --version.")
                return d.request(e, root, pid, need("environment"), args.version, actor=args.actor,
                                 confirm=args.confirm, reason=args.reason)
            case "approve" | "reject":
                return d.decide(e, pid, need("deployment id"), args.actor, approve=args.action == "approve",
                                comment=args.comment or "")
            case "cancel":
                return d.cancel(e, pid, need("deployment id"), args.actor, args.reason or "")
            case "recover":
                return {"failed": d.recover(e, pid, args.actor)}
            case "list":
                return {"deployments": d.deployments(e, pid, environment=args.target)}
            case "execute":
                if args.watch is None:
                    return done(d.execute(e, root, pid, actor=args.actor, deployment_id=args.target)) \
                        or {"executed": None}
                results = []
                try:
                    while True:                   # run approved deployments as they are approved
                        result = d.execute(e, root, pid, actor=args.actor)
                        if result is None:
                            time.sleep(args.watch)
                        else:
                            results.append(result)
                            print(json.dumps(result), file=sys.stderr)
                except KeyboardInterrupt:
                    return {"executed": results}
    return _engine(args, adapter, go)


def _cmd_rollback(args, adapter):
    from .delivery import service as d
    return _engine(args, adapter, lambda e, root: {
        **(r := d.rollback(e, root, _pid(e, root), args.environment, actor=args.actor, reason=args.reason,
                           confirm=args.confirm, to_version=args.to)),
        "all_passed": r["status"] == "succeeded"})


def _cmd_ci(args, adapter):
    from .delivery import ci, load
    from .quality import service as q

    def go(e: Orchestrator, root: Path):
        paths = [p for c in q.registered_checks(e).values() for p in (c.report, c.coverage) if p]
        return ci.write(root, ci.render(load(root), paths), force=args.force)
    return _engine(args, adapter, go)


# -- Phase 4: API and dashboard ------------------------------------------------

def _cmd_serve(args, adapter):
    from .server import serve
    from .speckit.features import require_project
    root = require_project(args.project)
    try:
        serve(root, host=args.host, port=args.port, auth=not args.no_auth)
    except ValueError as exc:
        raise OrchestratorError("invalid_serve_options", str(exc)) from None
    return {"stopped": True}


def _cmd_token(args, adapter):
    from .server import add_token, list_tokens, revoke_tokens
    from .speckit.features import require_project
    root = require_project(args.project)
    if args.action == "list":
        return {"tokens": list_tokens(root)}
    if not args.actor:
        raise OrchestratorError("missing_actor", "--actor is required to add or revoke a token")
    if args.action == "revoke":
        return {"revoked": revoke_tokens(root, args.actor)}
    try:
        token = add_token(root, args.actor, args.role)
    except ValueError as exc:
        raise OrchestratorError("invalid_token_request", str(exc)) from None
    return {"actor": args.actor, "role": args.role, "token": token,
            "note": "Shown once; only its hash is stored."}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sdlc", description="SDLC orchestrator for Spec Kit projects.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_text: str, *, actor: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--project", type=Path, default=Path.cwd(),
                       help="Spec Kit project directory (default: current directory)")
        if actor:
            p.add_argument("--actor", required=True, help="Who is doing this, for the audit log")
        p.set_defaults(func=func)
        return p

    stages = [s.key for s in STAGES]
    init = add("init", _cmd_init, "Register this project with the orchestrator.")
    init.add_argument("--name")
    init.add_argument("--actor", default="system")
    load = add("load-tasks", _cmd_load, "Create or update engine tasks from a feature's tasks.md.")
    load.add_argument("feature")
    load.add_argument("--stage", choices=stages, default="implementation")
    load.add_argument("--skill")
    load.add_argument("--actor", default="system")
    rel = add("release", _cmd_release, "Release a stage once its gate passes.", actor=True)
    rel.add_argument("stage", choices=stages)
    rel.add_argument("--exception", help="Release despite a failed gate; the reason is audited")
    add("status", _cmd_status, "Project and stage progress, from engine state only.")
    tl = add("tasks", _cmd_tasks, "List engine tasks.")
    tl.add_argument("--state", choices=[s.value for s in TaskState])
    work = add("work", _cmd_work, "Claim and run ready tasks through Spec Kit.")
    work.add_argument("--executor", default="speckit-worker")
    work.add_argument("--validate", action="append", default=[], metavar="CMD",
                      help="Validator command run after a clean agent exit (repeatable)")
    work.add_argument("--integration", default="auto")
    work.add_argument("--max-tasks", type=int, default=1)
    work.add_argument("--parallel", type=int, default=1,
                      help="Concurrent executions (registry mode); they share the working tree")
    work.add_argument("--lease", type=float, default=600, help="Lease seconds, renewed by heartbeat")
    dec = add("decide", _cmd_decide, "Decide a task waiting for approval.", actor=True)
    dec.add_argument("task")
    dec.add_argument("--decision", required=True, choices=[d.value for d in Decision])
    dec.add_argument("--comment", default="")
    for name, func, text in (("skip", _cmd_skip, "Skip a task (reason required)."),
                             ("cancel", _cmd_cancel, "Cancel a task.")):
        p = add(name, func, text, actor=True)
        p.add_argument("task")
        p.add_argument("--reason", required=True)
    rt = add("retry", _cmd_retry, "Restart a failed, skipped or cancelled task.", actor=True)
    rt.add_argument("task")
    rt.add_argument("--instructions", help="Additional instructions passed to the agent on the next attempt")
    flag = add("flag-approval", _cmd_flag, "Require approval for a task (for example a critical change).", actor=True)
    flag.add_argument("task")
    flag.add_argument("--off", action="store_true")
    proj = add("project", _cmd_project, "Pause, resume, cancel or restart the whole workflow.", actor=True)
    proj.add_argument("action", choices=["pause", "resume", "cancel", "restart"])
    add("recover", _cmd_recover, "Return tasks with expired leases to the queue.")
    ev = add("events", _cmd_events, "Read the event outbox.")
    ev.add_argument("--after", type=int, default=0)
    ev.add_argument("--limit", type=int, default=100)
    add("audit-verify", _cmd_audit, "Check the audit log's hash chain.")
    add("registry-sync", _cmd_registry_sync,
        "Load agents (Spec Kit integrations + registry.toml) and skills, check health.", actor=True)
    add("agents", _cmd_agents, "What every agent is doing, with success rates from recorded runs.")
    add("skills", _cmd_skills, "Registered skills, versions, compatible agents and task counts.")
    ag = add("agent", _cmd_agent, "Enable or disable an agent.", actor=True)
    ag.add_argument("action", choices=["enable", "disable"])
    ag.add_argument("agent")
    lg = add("logs", _cmd_logs, "Executions, validation results and the latest log tail for a task.")
    lg.add_argument("task")
    lg.add_argument("--tail-bytes", type=int, default=8000)

    ql = add("quality", _cmd_quality, "Sync, run and report quality checks (quality.toml) and gates.")
    ql.add_argument("action", choices=["sync", "run", "status", "plan"])
    ql.add_argument("check", nargs="*", help="Checks to run (default: all, or those guarding --stage)")
    ql.add_argument("--stage", choices=stages, help="Run only the checks guarding this stage")
    ql.add_argument("--actor", default="system")
    df = add("defects", _cmd_defects, "List defects from test failures and scan findings.")
    df.add_argument("--status", choices=["open", "waived", "resolved"])
    df.add_argument("--severity", choices=["info", "low", "medium", "high", "critical"])
    df.add_argument("--check")
    dw = add("defect", _cmd_defect, "Waive an open defect (accept its risk); the reason is audited.", actor=True)
    dw.add_argument("action", choices=["waive"])
    dw.add_argument("id", type=int)
    dw.add_argument("--reason", required=True)

    envs = ["dev", "test", "staging", "prod"]
    en = add("env", _cmd_env, "Sync, list, provision or health-check environments (environments.toml).")
    en.add_argument("action", choices=["sync", "list", "provision", "health"])
    en.add_argument("names", nargs="*", metavar="ENV")
    en.add_argument("--actor", default="system")
    bd = add("build", _cmd_build, "Build a version and run its quality checks (exit 3 if it fails).", actor=True)
    bd.add_argument("--version", required=True)
    add("builds", _cmd_builds, "List builds.").add_argument("--limit", type=int, default=50)
    dp = add("deploy", _cmd_deploy, "Request, approve, execute and list deployments.", actor=False)
    dp.add_argument("action", choices=["request", "approve", "reject", "execute", "cancel", "list", "recover"])
    dp.add_argument("target", nargs="?", help="Environment (request, list) or deployment id")
    dp.add_argument("--actor", help="Who is doing this, for the audit log (required except for list)")
    dp.add_argument("--version")
    dp.add_argument("--confirm", help="Type the environment name again (required for protected environments)")
    dp.add_argument("--reason")
    dp.add_argument("--comment")
    dp.add_argument("--watch", type=float, metavar="SECONDS",
                    help="With execute: keep running approved deployments, polling at this interval")
    rb = add("rollback", _cmd_rollback, "Put an earlier good version back into an environment now.", actor=True)
    rb.add_argument("environment", choices=envs)
    rb.add_argument("--reason", required=True)
    rb.add_argument("--to", help="Version to restore (default: the previous good one)")
    rb.add_argument("--confirm")
    cg = add("ci", _cmd_ci, "Generate the CI pipeline (.github/workflows/sdlc.yml).")
    cg.add_argument("action", choices=["generate"])
    cg.add_argument("--force", action="store_true", help="Replace a workflow that sdlc did not generate")

    st = add("start", _cmd_start, "Plan requirements into a feature with approval checkpoints and tasks.",
             actor=True)
    st.add_argument("requirements", nargs="?", help="What to build, in plain language")
    st.add_argument("--file", help="Read the requirements from this file")
    st.add_argument("--feature", help="Adopt a feature already planned under specs/ instead")
    st.add_argument("--integration", default="auto")
    im = add("impact", _cmd_impact, "Check approved documents for changes and record what they affect.")
    im.add_argument("action", nargs="?", default="check", choices=["check", "list"])
    im.add_argument("--feature")
    im.add_argument("--actor", help="Who is checking (required for check)")

    nt = add("notify", _cmd_notify, "Send outbox events to the webhooks in notifications.toml.")
    nt.add_argument("action", nargs="?", default="send", choices=["send", "status"])
    nt.add_argument("--watch", action="store_true", help="Keep sending until interrupted")
    nt.add_argument("--interval", type=float, default=5.0)
    add("doctor", _cmd_doctor, "Check this installation: database, audit chain, bridge, config, secrets.")
    add("backup", _cmd_backup, "Write a consistent, verified copy of the state database.") \
        .add_argument("--to", required=True, help="New file to write (never overwritten)")

    srv = add("serve", _cmd_serve, "Serve the API, live event stream and dashboard.")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8765)
    srv.add_argument("--no-auth", action="store_true",
                     help="Skip tokens (loopback only); every change is recorded as actor 'local'")
    tok = add("token", _cmd_token, "Add, list or revoke API tokens (stored as hashes).")
    tok.add_argument("action", choices=["add", "list", "revoke"])
    tok.add_argument("--actor", help="Person the token belongs to; recorded on every change")
    tok.add_argument("--role", default="viewer", choices=["viewer", "operator", "approver", "admin"])

    add("features", _cmd_features, "List features under specs/.")
    add("import-tasks", _cmd_import, "Parse a feature's tasks.md into tasks and dependencies.") \
        .add_argument("feature")
    add("scan-artifacts", _cmd_scan, "Hash a feature's documents and record new versions.") \
        .add_argument("feature")
    add("install-bridge", _cmd_install, "Install the orchestrator workflow and step into the project.")
    run = add("run-task", _cmd_run_task, "Run one task through the orchestrated-task workflow.")
    run.add_argument("task_id")
    run.add_argument("--integration", default="auto")
    add("ingest", _cmd_ingest, "Read execution reports from the project inbox.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args, SpecKitAdapter())
        _emit(result)
        if isinstance(result, dict) and result.get("all_passed") is False:
            return 3                                   # a quality run that did not pass, for CI
    except AdapterError as exc:
        _emit({"error": {"code": exc.code, "message": str(exc),
                         "retryable": exc.retryable, "details": exc.details}})
        return 2
    except DeliveryConfigError as exc:
        _emit({"error": {"code": "invalid_environments_config", "message": str(exc), "retryable": False,
                         "details": {"problems": exc.problems}}})
        return 2
    except QualityConfigError as exc:
        _emit({"error": {"code": "invalid_quality_config", "message": str(exc), "retryable": False,
                         "details": {"problems": exc.problems}}})
        return 2
    except NotifyConfigError as exc:
        _emit({"error": {"code": "invalid_notifications_config", "message": str(exc), "retryable": False,
                         "details": {"problems": exc.problems}}})
        return 2
    except FileExistsError as exc:
        _emit({"error": {"code": "file_exists", "message": str(exc), "retryable": False, "details": {}}})
        return 2
    except RegistryError as exc:
        _emit({"error": {"code": "invalid_registry", "message": str(exc), "retryable": False,
                         "details": {"problems": exc.problems}}})
        return 2
    except OrchestratorError as exc:
        _emit({"error": {"code": exc.code, "message": str(exc), "retryable": False, "details": {}}})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
