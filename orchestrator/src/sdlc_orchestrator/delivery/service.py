"""Builds, environments and deployments.

A deployment is a recorded request that has to clear these checks before it
runs:

1. the build passed: its command exited 0, it rewrote its artifact, and every
   quality check it ran passed;
2. the stage leading into the environment is released, so the stage and
   quality gates still apply;
3. the build already deployed successfully to the environment this one
   ``requires`` (promotion order);
4. every secret the environment declares has a value;
5. no other deployment to the environment is open;
6. for a protected environment (``prod`` always): the environment name is typed
   as confirmation, and the build comes from a clean git commit;
7. if the environment needs approval, or the deployment applies database
   migrations to an environment with ``approve_migrations``: an approval, which
   for a protected environment must come from someone other than the requester.

Execution (``execute``) runs only approved deployments, one at a time per
environment. The steps are the backward-compatibility check, migrations,
deploy, then health checks. If deploy or health fails, the previous good
version is rolled back automatically where a rollback command exists. The web
server never runs these commands; ``sdlc deploy execute`` does.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..domain import OrchestratorError
from ..envsafe import safe_environ
from ..engine import Orchestrator, _canonical, _new_id, _ts
from ..quality import service as quality
from ..quality.reports import fingerprint_of
from ..registry import ENVIRONMENTS
from .config import STAGE_FOR_ENVIRONMENT, BuildSpec, DeliveryConfig, EnvSpec
from .secrets import command_env, resolve, run_step

LOG_DIR = Path(".specify") / "orchestrator" / "logs"
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
OPEN = ("awaiting_approval", "approved", "running")
_MAX_INFRA_FILES = 5000


# ---------------------------------------------------------------------------
# environments

def sync(engine: Orchestrator, project_id: str, cfg: DeliveryConfig, actor: str = "system") -> dict[str, Any]:
    """Register environment config. Each change gets a new config version, audited by changed fields."""
    out: dict[str, Any] = {"added": [], "changed": [], "removed": [], "versions": {}}
    with engine._tx() as at:
        engine._project(project_id)
        for name, spec in cfg.environments.items():
            text = spec.to_json()
            digest = hashlib.sha256(text.encode()).hexdigest()
            old = engine._one("SELECT * FROM environment WHERE project_id = ? AND name = ?", (project_id, name))
            if old and old["config_hash"] == digest and old["registered"]:
                out["versions"][name] = old["config_version"]
                continue
            version = (old["config_version"] + 1) if old else 1
            changed = sorted(k for k, v in json.loads(text).items()
                             if not old or json.loads(old["config_json"]).get(k) != v)
            engine.db.execute(
                "INSERT INTO environment VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT(project_id, name) DO UPDATE SET"
                " config_json = excluded.config_json, config_hash = excluded.config_hash,"
                " config_version = excluded.config_version, registered = 1, updated_at = excluded.updated_at",
                (project_id, name, text, digest, version, at))
            out["changed" if old else "added"].append(name)
            out["versions"][name] = version
            engine._record(at, project_id, actor, "env.config_changed" if old else "env.registered", f"env:{name}",
                           {"environment": name, "config_version": version, "changed": changed,
                            "secrets": list(spec.secrets), "protected": spec.protected})
        for row in engine._all("SELECT name FROM environment WHERE project_id = ? AND registered = 1", (project_id,)):
            if row["name"] not in cfg.environments:
                engine.db.execute("UPDATE environment SET registered = 0, updated_at = ? WHERE project_id = ?"
                                  " AND name = ?", (at, project_id, row["name"]))
                out["removed"].append(row["name"])
                engine._record(at, project_id, actor, "env.removed", f"env:{row['name']}",
                               {"environment": row["name"]})
    return out


def _environment(engine: Orchestrator, project_id: str, name: str) -> tuple[EnvSpec, int]:
    row = engine._one("SELECT config_json, config_version FROM environment WHERE project_id = ? AND name = ?"
                      " AND registered = 1", (project_id, name))
    if row is None:
        raise OrchestratorError("environment_not_found",
                                f"No registered environment {name!r}. Run `sdlc env sync`.")
    return EnvSpec.from_json(row["config_json"]), row["config_version"]


def environments(engine: Orchestrator, project_id: str) -> dict[str, tuple[EnvSpec, int]]:
    rows = engine._all("SELECT name, config_json, config_version FROM environment WHERE project_id = ?"
                       " AND registered = 1", (project_id,))
    found = {r["name"]: (EnvSpec.from_json(r["config_json"]), r["config_version"]) for r in rows}
    return {n: found[n] for n in ENVIRONMENTS if n in found}


def _base_env(spec: EnvSpec, secrets: Mapping[str, str], **extra: str | None) -> dict[str, str]:
    sdlc = {f"SDLC_{k.upper()}": str(v) for k, v in extra.items() if v is not None}
    return command_env(spec.config, secrets, {"SDLC_ENV": spec.name, **sdlc})


# ---------------------------------------------------------------------------
# builds

def _git(root: Path) -> tuple[str | None, bool | None]:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=30)
        if sha.returncode != 0:
            return None, None
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root,
                                capture_output=True, text=True, timeout=30)
        return sha.stdout.strip(), bool(status.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return None, None


def build(engine: Orchestrator, project_root: Path, project_id: str, spec: BuildSpec | None, version: str, *,
          actor: str) -> dict[str, Any]:
    """Build a version and run its quality checks. Passes only if all of it is evidenced."""
    engine._require_actor(actor)
    if spec is None:
        raise OrchestratorError("build_not_configured", "Add a [build] table to environments.toml.")
    if not _VERSION_RE.match(version):
        raise OrchestratorError("invalid_version", f"Invalid version {version!r}.")
    if engine._one("SELECT 1 AS x FROM build WHERE project_id = ? AND version = ? AND status = 'passed'",
                   (project_id, version)):
        raise OrchestratorError("build_exists", f"Version {version} already has a passing build.")
    root = Path(project_root)
    build_id = _new_id("bld")
    log = root / LOG_DIR / f"build-{build_id}.log"
    commit, dirty = _git(root)
    before = fingerprint_of(root, spec.artifact)
    started = _ts(engine.clock())
    step = run_step("build", spec.command, cwd=root, timeout=spec.timeout, log_path=log,
                    env=safe_environ({"SDLC_VERSION": version, "SDLC_BUILD_ID": build_id}))
    problem, artifact_sha = step.problem, None
    if problem is None and spec.artifact:
        after = fingerprint_of(root, spec.artifact)
        path = (root / spec.artifact).resolve()
        if after is None or not path.is_relative_to(root.resolve()):
            problem = f"artifact {spec.artifact} was not produced"
        elif after == before:
            problem = f"artifact {spec.artifact} was not rewritten by this build"
        else:
            artifact_sha = after[2]
    runs: list[dict[str, Any]] = []
    if problem is None:
        registered = quality.registered_checks(engine)
        keys = list(spec.checks) if spec.checks is not None else [k for k, c in registered.items() if c.required]
        unknown = [k for k in keys if k not in registered]
        if unknown:
            problem = f"unknown quality check(s): {', '.join(unknown)}; run `sdlc quality sync`"
        else:
            runs = [quality.run_check(engine, root, project_id, k, actor=actor, trigger="build") for k in keys]
            failed = [r["check"] for r in runs if r["status"] != "passed"]
            if failed:
                problem = f"quality check(s) did not pass: {', '.join(failed)}"
    status = "passed" if problem is None else "failed"
    summary = [{"check": r["check"], "run_id": r["run_id"], "status": r["status"]} for r in runs]
    with engine._tx() as at:
        engine.db.execute(
            "INSERT INTO build VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (build_id, project_id, version, commit, None if dirty is None else int(dirty), status, problem,
             spec.artifact, artifact_sha, _canonical(summary), str(log.relative_to(root)), actor, started, at))
        engine._record(at, project_id, actor, "build.recorded", f"build:{build_id}",
                       {"build_id": build_id, "version": version, "status": status, "problem": problem,
                        "commit": commit, "dirty": dirty, "checks": summary})
    return {"build_id": build_id, "version": version, "status": status, "problem": problem, "commit": commit,
            "dirty": dirty, "artifact_sha256": artifact_sha, "checks": summary, "all_passed": status == "passed"}


def _build(engine: Orchestrator, project_id: str, version: str) -> dict[str, Any]:
    row = engine._one("SELECT * FROM build WHERE project_id = ? AND version = ?"
                      " ORDER BY CASE status WHEN 'passed' THEN 0 ELSE 1 END, started_at DESC LIMIT 1",
                      (project_id, version))
    if row is None:
        raise OrchestratorError("build_not_found", f"No build of version {version}. Run `sdlc build`.")
    return row


# ---------------------------------------------------------------------------
# deployment requests and approvals

def _migrations(root: Path, spec: EnvSpec) -> list[tuple[str, str]]:
    if not spec.migrations:
        return []
    folder = (root / spec.migrations).resolve()
    if not folder.is_relative_to(root.resolve()) or not folder.is_dir():
        return []
    return [(p.name, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(folder.iterdir()) if p.is_file() and not p.name.startswith(".")]


def _infra_hash(root: Path, spec: EnvSpec) -> str | None:
    if not spec.infra:
        return None
    h, count = hashlib.sha256(), 0
    base = root.resolve()
    for rel in spec.infra:
        target = (root / rel).resolve()
        if not target.is_relative_to(base) or not target.exists():
            h.update(f"missing:{rel}\n".encode())
            continue
        files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
        for f in files:
            count += 1
            if count > _MAX_INFRA_FILES:
                raise OrchestratorError("infra_too_large", f"More than {_MAX_INFRA_FILES} infra files to hash.")
            if f.is_symlink() and not f.resolve().is_relative_to(base):
                continue
            h.update(f"{f.relative_to(base).as_posix()}\n".encode())
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def current(engine: Orchestrator, project_id: str, env: str) -> dict[str, Any] | None:
    """The deployment that last put a version into service in ``env``."""
    return engine._one(
        "SELECT * FROM deployment WHERE project_id = ? AND environment = ? AND status = 'succeeded'"
        " ORDER BY finished_at DESC, rowid DESC LIMIT 1", (project_id, env))


def request(engine: Orchestrator, project_root: Path, project_id: str, env: str, version: str, *, actor: str,
            confirm: str | None = None, reason: str | None = None) -> dict[str, Any]:
    engine._require_actor(actor)
    root = Path(project_root)
    spec, config_version = _environment(engine, project_id, env)
    b = _build(engine, project_id, version)
    if b["status"] != "passed":
        raise OrchestratorError("build_failed", f"Build {version} did not pass: {b['problem']}")
    if spec.protected:
        if confirm != env:
            raise OrchestratorError("confirmation_required",
                                    f"{env} is protected: confirm by typing the environment name.")
        if not b["commit_sha"] or b["dirty"]:
            raise OrchestratorError("build_not_versioned",
                                    f"{env} only accepts builds from a clean git commit; build {version} is not.")
    stage = STAGE_FOR_ENVIRONMENT[env]
    if not engine._released(project_id, stage):
        raise OrchestratorError("stage_not_released", f"Deploying to {env} needs the {stage} stage released.")
    if spec.requires and not engine._one(
            "SELECT 1 AS x FROM deployment WHERE project_id = ? AND environment = ? AND build_id = ?"
            " AND kind = 'deploy' AND status = 'succeeded'", (project_id, spec.requires, b["id"])):
        raise OrchestratorError("promotion_required",
                                f"Build {version} has not deployed successfully to {spec.requires} yet.")
    _, missing = resolve(root, env, spec.secrets)
    if missing:
        raise OrchestratorError("secrets_missing", f"{env} is missing secret(s): {', '.join(missing)}.")
    applied = {r["name"]: r["sha256"] for r in engine._all(
        "SELECT name, sha256 FROM migration_applied WHERE project_id = ? AND environment = ?", (project_id, env))}
    files = _migrations(root, spec)
    modified = [n for n, sha in files if n in applied and applied[n] != sha]
    if modified:
        raise OrchestratorError("migration_modified",
                                f"Migration(s) changed after being applied to {env}: {', '.join(modified)}.")
    pending = [n for n, _ in files if n not in applied]
    live = current(engine, project_id, env)
    plan = {"pending_migrations": pending, "migration_sha256": {n: sha for n, sha in files if n not in applied},
            "previous_version": live["version"] if live else None,
            "requires": spec.requires, "stage": stage, "secrets": list(spec.secrets),
            "commit": b["commit_sha"], "artifact_sha256": b["artifact_sha256"]}
    needs_approval = spec.approval or bool(pending and spec.approve_migrations)
    with engine._tx() as at:
        if engine._one(f"SELECT 1 AS x FROM deployment WHERE project_id = ? AND environment = ?"
                       f" AND status IN ({','.join('?' * len(OPEN))})", (project_id, env, *OPEN)):
            raise OrchestratorError("deployment_pending", f"{env} already has an open deployment.")
        dep_id = _new_id("dep")
        status = "awaiting_approval" if needs_approval else "approved"
        engine.db.execute(
            "INSERT INTO deployment(id, project_id, environment, kind, build_id, version, status, reason,"
            " requested_by, requested_at, config_version, infra_hash, plan_json)"
            " VALUES (?, ?, ?, 'deploy', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (dep_id, project_id, env, b["id"], version, status, reason, actor, at, config_version,
             _infra_hash(root, spec), _canonical(plan)))
        engine._record(at, project_id, actor, "deployment.requested", f"deployment:{dep_id}",
                       {"deployment": dep_id, "environment": env, "version": version, "status": status,
                        "pending_migrations": pending, "reason": reason})
    return {"deployment": dep_id, "environment": env, "version": version, "status": status, "plan": plan}


def decide(engine: Orchestrator, project_id: str, deployment_id: str, actor: str, *, approve: bool,
           comment: str = "") -> dict[str, Any]:
    engine._require_actor(actor)
    if not approve and not comment.strip():
        raise OrchestratorError("comment_required", "Rejecting a deployment needs a comment.")
    with engine._tx() as at:
        dep = _deployment(engine, project_id, deployment_id)
        if dep["status"] != "awaiting_approval":
            raise OrchestratorError("not_awaiting_approval", f"Deployment {deployment_id} is {dep['status']}.")
        spec, _ = _environment(engine, project_id, dep["environment"])
        if spec.protected and actor == dep["requested_by"]:
            raise OrchestratorError("separation_of_duties",
                                    f"{dep['environment']} deployments need approval by someone other than the requester.")
        status = "approved" if approve else "rejected"
        engine.db.execute("UPDATE deployment SET status = ?, decided_by = ?, decided_at = ?, decision_comment = ?,"
                          " version_no = version_no + 1 WHERE id = ? AND version_no = ?",
                          (status, actor, at, comment or None, deployment_id, dep["version_no"]))
        engine._record(at, project_id, actor, f"deployment.{status}", f"deployment:{deployment_id}",
                       {"deployment": deployment_id, "environment": dep["environment"], "version": dep["version"],
                        "comment": comment or None})
    return {"deployment": deployment_id, "status": status}


def cancel(engine: Orchestrator, project_id: str, deployment_id: str, actor: str, reason: str) -> dict[str, Any]:
    engine._require_actor(actor)
    with engine._tx() as at:
        dep = _deployment(engine, project_id, deployment_id)
        if dep["status"] not in ("awaiting_approval", "approved"):
            raise OrchestratorError("not_cancellable", f"Deployment {deployment_id} is {dep['status']}.")
        engine.db.execute("UPDATE deployment SET status = 'cancelled', problem = ?, finished_at = ?,"
                          " version_no = version_no + 1 WHERE id = ?", (reason or "cancelled", at, deployment_id))
        engine._record(at, project_id, actor, "deployment.cancelled", f"deployment:{deployment_id}",
                       {"deployment": deployment_id, "environment": dep["environment"], "reason": reason})
    return {"deployment": deployment_id, "status": "cancelled"}


def _deployment(engine: Orchestrator, project_id: str, deployment_id: str) -> dict[str, Any]:
    dep = engine._one("SELECT * FROM deployment WHERE id = ? AND project_id = ?", (deployment_id, project_id))
    if dep is None:
        raise OrchestratorError("deployment_not_found", f"No deployment {deployment_id}.")
    return dep


# ---------------------------------------------------------------------------
# execution

def execute(engine: Orchestrator, project_root: Path, project_id: str, *, actor: str,
            deployment_id: str | None = None, sleep=time.sleep) -> dict[str, Any] | None:
    """Run one approved deployment (the given one, or the oldest). None if there is nothing to run."""
    engine._require_actor(actor)
    root = Path(project_root)
    with engine._tx() as at:
        if deployment_id:
            dep = _deployment(engine, project_id, deployment_id)
            if dep["status"] != "approved":
                raise OrchestratorError("not_approved", f"Deployment {deployment_id} is {dep['status']}.")
        else:
            dep = engine._one("SELECT * FROM deployment WHERE project_id = ? AND status = 'approved'"
                              " ORDER BY requested_at, rowid LIMIT 1", (project_id,))
            if dep is None:
                return None
        if engine._one("SELECT 1 AS x FROM deployment WHERE project_id = ? AND environment = ? AND status = 'running'",
                       (project_id, dep["environment"])):
            raise OrchestratorError("deployment_running", f"{dep['environment']} already has a running deployment.")
        log_rel = str(LOG_DIR / f"deploy-{dep['id']}.log")
        engine.db.execute("UPDATE deployment SET status = 'running', started_at = ?, log_path = ?,"
                          " version_no = version_no + 1 WHERE id = ?", (at, log_rel, dep["id"]))
        engine._record(at, project_id, actor, "deployment.started", f"deployment:{dep['id']}",
                       {"deployment": dep["id"], "environment": dep["environment"], "version": dep["version"],
                        "kind": dep["kind"]})
    spec, config_version = _environment(engine, project_id, dep["environment"])
    plan = json.loads(dep["plan_json"])
    log = root / log_rel
    secrets, missing = resolve(root, spec.name, spec.secrets)
    b = engine._one("SELECT * FROM build WHERE id = ?", (dep["build_id"],))
    env = _base_env(spec, secrets, version=dep["version"], build_id=b["id"], artifact=b["artifact_path"],
                    commit=b["commit_sha"], deployment_id=dep["id"], previous_version=plan.get("previous_version"))
    hidden = list(secrets.values())

    def step(name: str, argv) -> Any:
        return run_step(name, argv, cwd=root, env=env, timeout=spec.timeout, log_path=log, secret_values=hidden)

    problem: str | None = None
    applied: list[str] = []
    drift = _drift(engine, root, project_id, dep, spec, config_version, plan, b) if dep["kind"] == "deploy" else None
    if missing:
        problem = f"secret(s) missing at execution: {', '.join(missing)}"
    elif drift:
        problem = f"refused before any step ran: {drift}"
    elif dep["kind"] == "rollback":
        problem = step("rollback", spec.rollback).problem or _health(step, spec, sleep)
    else:
        if spec.migrate_check:
            problem = step("migrate_check", spec.migrate_check).problem
            if problem:
                problem = f"backward-compatibility check failed: {problem}"
        if problem is None and spec.migrate and (plan["pending_migrations"] or not spec.migrations):
            problem = step("migrate", spec.migrate).problem
            if problem:
                problem = f"migration failed; the database may be partly migrated: {problem}"
            else:
                applied = plan["pending_migrations"]
        if problem is None:
            problem = step("deploy", spec.deploy).problem or _health(step, spec, sleep)
            if problem:                       # the environment changed: put the last good version back
                return _finish_with_rollback(engine, root, project_id, dep, spec, env, log, hidden, problem,
                                             actor, sleep)
    return _finish(engine, root, project_id, dep, spec, actor, problem, applied)


def _drift(engine: Orchestrator, root: Path, project_id: str, dep: Mapping[str, Any], spec: EnvSpec,
           config_version: int, plan: Mapping[str, Any], b: Mapping[str, Any]) -> str | None:
    """What changed since the deployment was requested (and approved), or None.

    Approval covers a specific artifact, environment configuration, infra and
    set of migrations; anything else would run content nobody approved.
    """
    if config_version != dep["config_version"]:
        return (f"environment configuration changed since the request (v{dep['config_version']} -> "
                f"v{config_version}); request the deployment again")
    if b["artifact_path"] and b["artifact_sha256"]:
        now = fingerprint_of(root, b["artifact_path"])
        if now is None or now[2] != b["artifact_sha256"]:
            return f"artifact {b['artifact_path']} is not the one built for {dep['version']}; rebuild or redeploy"
    if dep["infra_hash"] != _infra_hash(root, spec):
        return "infrastructure files changed since the request; request the deployment again"
    applied = {r["name"] for r in engine._all(
        "SELECT name FROM migration_applied WHERE project_id = ? AND environment = ?", (project_id, spec.name))}
    pending_now = {n: sha for n, sha in _migrations(root, spec) if n not in applied}
    approved = plan.get("migration_sha256")
    if approved is None:                                  # requested before hashes were recorded
        approved = {n: pending_now.get(n) for n in plan["pending_migrations"]}
    if pending_now != approved:
        changed = sorted(set(pending_now) ^ set(approved) |
                         {n for n in set(pending_now) & set(approved) if pending_now[n] != approved[n]})
        return f"migrations changed since the request: {', '.join(changed)}; request the deployment again"
    return None


def _health(step, spec: EnvSpec, sleep) -> str | None:
    if not spec.health:
        return None
    last = None
    for attempt in range(spec.health_retries):
        if attempt:
            sleep(spec.health_interval)
        last = step(f"health ({attempt + 1}/{spec.health_retries})", spec.health)
        if last.ok:
            return None
    return f"health check failed after {spec.health_retries} attempt(s): {last.problem}"


def _finish(engine: Orchestrator, root: Path, project_id: str, dep: Mapping[str, Any], spec: EnvSpec, actor: str,
            problem: str | None, applied: Sequence[str], rolled_back_to: str | None = None,
            status: str | None = None) -> dict[str, Any]:
    status = status or ("succeeded" if problem is None else "failed")
    with engine._tx() as at:
        engine.db.execute("UPDATE deployment SET status = ?, finished_at = ?, problem = ?, rolled_back_to = ?,"
                          " version_no = version_no + 1 WHERE id = ?",
                          (status, at, problem, rolled_back_to, dep["id"]))
        shas = {**dict(_migrations(root, spec)), **json.loads(dep["plan_json"]).get("migration_sha256", {})}
        for name in applied:
            engine.db.execute("INSERT OR REPLACE INTO migration_applied VALUES (?, ?, ?, ?, ?, ?)",
                              (project_id, spec.name, name, shas.get(name, ""), dep["id"], at))
        engine._record(at, project_id, actor, f"deployment.{status}", f"deployment:{dep['id']}",
                       {"deployment": dep["id"], "environment": spec.name, "version": dep["version"],
                        "kind": dep["kind"], "problem": problem, "migrations_applied": list(applied),
                        "rolled_back_to": rolled_back_to})
        if spec.health and status in ("succeeded", "rolled_back"):
            _record_health(engine, at, project_id, spec.name, True, f"healthy after {dep['kind']}", dep["id"])
        elif spec.health and status == "failed":
            _record_health(engine, at, project_id, spec.name, False, problem, dep["id"])
    return {"deployment": dep["id"], "environment": spec.name, "version": dep["version"], "kind": dep["kind"],
            "status": status, "problem": problem, "migrations_applied": list(applied),
            "rolled_back_to": rolled_back_to, "log_path": dep.get("log_path") or str(LOG_DIR / f"deploy-{dep['id']}.log")}


def _finish_with_rollback(engine: Orchestrator, root: Path, project_id: str, dep: Mapping[str, Any], spec: EnvSpec,
                          env: dict[str, str], log: Path, hidden: list[str], problem: str, actor: str,
                          sleep) -> dict[str, Any]:
    target = current(engine, project_id, spec.name)
    if not spec.rollback or target is None:
        why = "no rollback command" if not spec.rollback else "no earlier good version"
        return _finish(engine, root, project_id, dep, spec, actor, f"{problem}; not rolled back ({why})", [])
    tb = engine._one("SELECT * FROM build WHERE id = ?", (target["build_id"],))
    renv = {**env, "SDLC_VERSION": target["version"], "SDLC_BUILD_ID": tb["id"], "SDLC_ARTIFACT": tb["artifact_path"] or "",
            "SDLC_COMMIT": tb["commit_sha"] or "", "SDLC_ROLLBACK_FROM": dep["version"]}

    def step(name: str, argv) -> Any:
        return run_step(name, argv, cwd=root, env=renv, timeout=spec.timeout, log_path=log, secret_values=hidden)

    failure = step("rollback", spec.rollback).problem or _health(step, spec, sleep)
    if failure:
        return _finish(engine, root, project_id, dep, spec, actor,
                       f"{problem}; automatic rollback to {target['version']} also failed: {failure}", [])
    return _finish(engine, root, project_id, dep, spec, actor,
                   f"{problem}; rolled back to {target['version']}", [], rolled_back_to=target["version"],
                   status="rolled_back")


def rollback(engine: Orchestrator, project_root: Path, project_id: str, env: str, *, actor: str, reason: str,
             confirm: str | None = None, to_version: str | None = None, sleep=time.sleep) -> dict[str, Any]:
    """Recovery: put an earlier good version back now. Needs a reason; protected envs need confirmation."""
    engine._require_actor(actor)
    if not reason or not reason.strip():
        raise OrchestratorError("reason_required", "A rollback needs a reason.")
    spec, config_version = _environment(engine, project_id, env)
    if not spec.rollback:
        raise OrchestratorError("no_rollback_command", f"{env} has no rollback command.")
    if spec.protected and confirm != env:
        raise OrchestratorError("confirmation_required", f"{env} is protected: confirm by typing the environment name.")
    live = current(engine, project_id, env)
    if to_version is None:
        prior = engine._one(
            "SELECT * FROM deployment WHERE project_id = ? AND environment = ? AND status = 'succeeded'"
            " AND version != ? ORDER BY finished_at DESC, rowid DESC LIMIT 1",
            (project_id, env, live["version"] if live else ""))
    else:
        prior = engine._one("SELECT * FROM deployment WHERE project_id = ? AND environment = ? AND version = ?"
                            " AND status = 'succeeded' ORDER BY finished_at DESC LIMIT 1", (project_id, env, to_version))
    if prior is None:
        raise OrchestratorError("no_rollback_target", f"No earlier good version of {env} to roll back to.")
    later = engine._all("SELECT name FROM migration_applied WHERE project_id = ? AND environment = ? AND applied_at > ?",
                        (project_id, env, prior["finished_at"]))
    plan = {"previous_version": live["version"] if live else None, "pending_migrations": [],
            "migrations_not_reverted": [r["name"] for r in later], "stage": STAGE_FOR_ENVIRONMENT[env],
            "requires": None, "secrets": list(spec.secrets)}
    with engine._tx() as at:
        if engine._one(f"SELECT 1 AS x FROM deployment WHERE project_id = ? AND environment = ?"
                       f" AND status IN ({','.join('?' * len(OPEN))})", (project_id, env, *OPEN)):
            raise OrchestratorError("deployment_pending", f"{env} has an open deployment; cancel it first.")
        dep_id = _new_id("dep")
        engine.db.execute(
            "INSERT INTO deployment(id, project_id, environment, kind, build_id, version, status, reason,"
            " requested_by, requested_at, decided_by, decided_at, config_version, plan_json)"
            " VALUES (?, ?, ?, 'rollback', ?, ?, 'approved', ?, ?, ?, ?, ?, ?, ?)",
            (dep_id, project_id, env, prior["build_id"], prior["version"], reason.strip(), actor, at, actor, at,
             config_version, _canonical(plan)))
        engine._record(at, project_id, actor, "deployment.rollback_requested", f"deployment:{dep_id}",
                       {"deployment": dep_id, "environment": env, "version": prior["version"],
                        "reason": reason.strip(), "migrations_not_reverted": plan["migrations_not_reverted"]})
    result = execute(engine, project_root, project_id, actor=actor, deployment_id=dep_id, sleep=sleep)
    return {**result, "migrations_not_reverted": plan["migrations_not_reverted"]}


def recover(engine: Orchestrator, project_id: str, actor: str) -> list[str]:
    """Mark deployments left running by a crashed executor as failed: the environment's state is unknown."""
    engine._require_actor(actor)
    with engine._tx() as at:
        rows = engine._all("SELECT id, environment FROM deployment WHERE project_id = ? AND status = 'running'",
                           (project_id,))
        for r in rows:
            engine.db.execute("UPDATE deployment SET status = 'failed', finished_at = ?, problem = ?,"
                              " version_no = version_no + 1 WHERE id = ?",
                              (at, "interrupted: the executor stopped mid-deployment; check the environment's health",
                               r["id"]))
            engine._record(at, project_id, actor, "deployment.failed", f"deployment:{r['id']}",
                           {"deployment": r["id"], "environment": r["environment"], "problem": "interrupted"})
    return [r["id"] for r in rows]


# ---------------------------------------------------------------------------
# provisioning and health

def provision(engine: Orchestrator, project_root: Path, project_id: str, env: str, *, actor: str) -> dict[str, Any]:
    engine._require_actor(actor)
    root = Path(project_root)
    spec, config_version = _environment(engine, project_id, env)
    if not spec.provision:
        raise OrchestratorError("no_provision_command", f"{env} has no provision command.")
    secrets, missing = resolve(root, env, spec.secrets)
    if missing:
        raise OrchestratorError("secrets_missing", f"{env} is missing secret(s): {', '.join(missing)}.")
    log = root / LOG_DIR / f"provision-{env}-{_new_id('p')}.log"
    result = run_step("provision", spec.provision, cwd=root, env=_base_env(spec, secrets), timeout=spec.timeout,
                      log_path=log, secret_values=list(secrets.values()))
    with engine._tx() as at:
        engine._record(at, project_id, actor, "env.provisioned" if result.ok else "env.provision_failed",
                       f"env:{env}", {"environment": env, "config_version": config_version,
                                      "infra_hash": _infra_hash(root, spec), "problem": result.problem,
                                      "log_path": str(log.relative_to(root))})
    return {"environment": env, "ok": result.ok, "problem": result.problem, "log_path": str(log.relative_to(root))}


def _record_health(engine: Orchestrator, at: str, project_id: str, env: str, healthy: bool, detail: str | None,
                   deployment_id: str | None = None) -> None:
    last = engine._one("SELECT healthy FROM environment_health WHERE project_id = ? AND environment = ?"
                       " ORDER BY checked_at DESC, id DESC LIMIT 1", (project_id, env))
    engine.db.execute("INSERT INTO environment_health(project_id, environment, checked_at, healthy, detail,"
                      " deployment_id) VALUES (?, ?, ?, ?, ?, ?)",
                      (project_id, env, at, int(healthy), detail, deployment_id))
    if last is None or bool(last["healthy"]) != healthy:
        engine._record(at, project_id, "system", "env.health_changed", f"env:{env}",
                       {"environment": env, "healthy": healthy, "detail": detail})


def check_health(engine: Orchestrator, project_root: Path, project_id: str,
                 names: Sequence[str] = ()) -> list[dict[str, Any]]:
    root = Path(project_root)
    out = []
    for name, (spec, _) in environments(engine, project_id).items():
        if (names and name not in names) or not spec.health:
            continue
        secrets, _ = resolve(root, name, spec.secrets)
        log = root / LOG_DIR / f"health-{name}.log"
        if log.exists() and log.stat().st_size > 1_000_000:
            log.unlink()
        r = run_step("health", spec.health, cwd=root, env=_base_env(spec, secrets), timeout=min(spec.timeout, 120),
                     log_path=log, secret_values=list(secrets.values()))
        with engine._tx() as at:
            _record_health(engine, at, project_id, name, r.ok, r.problem or "healthy")
        out.append({"environment": name, "healthy": r.ok, "detail": r.problem or "healthy"})
    return out


# ---------------------------------------------------------------------------
# read models

def deployments(engine: Orchestrator, project_id: str, *, environment: str | None = None,
                deployment_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    where, args = ["project_id = ?"], [project_id]
    if deployment_id:
        where.append("id = ?")
        args.append(deployment_id)
    if environment:
        where.append("environment = ?")
        args.append(environment)
    rows = engine._all("SELECT * FROM deployment WHERE " + " AND ".join(where) +
                       " ORDER BY requested_at DESC, rowid DESC LIMIT ?", (*args, max(1, min(limit, 1000))))
    for r in rows:
        r["plan"] = json.loads(r.pop("plan_json"))
    return rows


def builds(engine: Orchestrator, project_id: str, limit: int = 50, *,
           build_id: str | None = None) -> list[dict[str, Any]]:
    rows = engine._all("SELECT * FROM build WHERE project_id = ? AND (? IS NULL OR id = ?)"
                       " ORDER BY started_at DESC, rowid DESC LIMIT ?",
                       (project_id, build_id, build_id, max(1, min(limit, 1000))))
    for r in rows:
        r["checks"] = json.loads(r.pop("quality_json"))
        r["dirty"] = None if r["dirty"] is None else bool(r["dirty"])
    return rows


def report(engine: Orchestrator, project_root: Path, project_id: str) -> list[dict[str, Any]]:
    out = []
    for name, (spec, config_version) in environments(engine, project_id).items():
        live = current(engine, project_id, name)
        last = deployments(engine, project_id, environment=name, limit=1)
        health = engine._one("SELECT healthy, detail, checked_at FROM environment_health WHERE project_id = ?"
                             " AND environment = ? ORDER BY checked_at DESC, id DESC LIMIT 1", (project_id, name))
        try:
            _, missing = resolve(Path(project_root), name, spec.secrets)
            secrets_problem = None
        except OrchestratorError as exc:
            missing, secrets_problem = list(spec.secrets), str(exc)
        stage = STAGE_FOR_ENVIRONMENT[name]
        out.append({
            "environment": name, "url": spec.url, "protected": spec.protected, "approval": spec.approval,
            "requires": spec.requires, "config_version": config_version, "stage": stage,
            "stage_released": engine._released(project_id, stage),
            "current": {k: live[k] for k in ("id", "version", "finished_at", "kind")} if live else None,
            "last_deployment": last[0] if last else None,
            "open": [d for d in deployments(engine, project_id, environment=name, limit=20) if d["status"] in OPEN],
            "health": {**health, "healthy": bool(health["healthy"])} if health else None,
            "secrets": [{"name": s, "present": s not in missing} for s in spec.secrets],
            "secrets_problem": secrets_problem,
            "config": spec.config,
            "commands": {k: getattr(spec, k) is not None for k in
                         ("rollback", "provision", "health", "migrate", "migrate_check")},
        })
    return out
