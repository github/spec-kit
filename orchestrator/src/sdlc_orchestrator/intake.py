"""From requirements to an approved plan, and what a later change to that plan affects.

``start`` takes requirements in plain language, has Spec Kit turn them into a
specification, a technical plan and a task list (the ``orchestrated-plan``
bridge workflow: specify -> plan -> tasks, no implementation), and then:

* creates one approval checkpoint per document stage: requirements,
  specification, UI/UX, architecture and development plan. Each is a task the
  orchestrator checks against the documents before a person is asked to
  approve it (``review_checkpoint``), so drafts with open questions never
  reach approval;
* loads the task list as implementation tasks, which wait behind the stage
  gates until those approvals are given;
* releases the requirements stage, so review can start.

``analyze_changes`` compares the documents with the versions that were
approved. A change creates an impact record naming the documents, downstream
checkpoints, tasks, quality checks and deployments it may affect, and a
re-approval checkpoint, so a changed requirement is never silently treated as
approved.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .domain import STAGE_BY_KEY, OrchestratorError, TaskState, ValidationResult
from .engine import Orchestrator, _canonical, _new_id
from .ports import AdapterError, RunStatus
from .speckit import SpecKitAdapter, features
from .speckit import checkpoints as docs
from .speckit.bridge import install_bridge
from .store import Store

MAX_REQUIREMENTS = 20_000


# ---------------------------------------------------------------------------
# start

def start(engine: Orchestrator, adapter: SpecKitAdapter, root: Path, project_id: str, *, actor: str,
          requirements: str | None = None, feature: str | None = None,
          integration: str = "auto") -> dict[str, Any]:
    """Plan new requirements (or adopt an already planned ``feature``) and open its checkpoints."""
    engine._require_actor(actor)
    text = (requirements or "").strip()
    if bool(text) == bool(feature):
        raise OrchestratorError("invalid_start", "Give either requirements text or --feature, not both.")
    if len(text) > MAX_REQUIREMENTS:
        raise OrchestratorError("requirements_too_long", f"Requirements are limited to {MAX_REQUIREMENTS} characters.")
    root = features.require_project(root)
    intake_id = _new_id("int")
    with engine._tx() as at:
        engine.db.execute(
            "INSERT INTO intake(id, project_id, requirements, requirements_sha256, feature, status, actor,"
            " created_at) VALUES (?, ?, ?, ?, ?, 'running', ?, ?)",
            (intake_id, project_id, text or f"(adopted feature {feature})",
             hashlib.sha256(text.encode("utf-8")).hexdigest(), feature, actor, at))
        engine._record(at, project_id, actor, "intake.started", f"intake:{intake_id}",
                       {"intake": intake_id, "feature": feature, "chars": len(text)})
    run_id = None
    try:
        if text:
            install_bridge(root, adapter.cli)
            before = set(adapter.list_features(root))
            outcome = adapter.run_stage(root, "plan", {"spec": text, "integration": integration})
            run_id = outcome.run_id
            if outcome.status is not RunStatus.COMPLETED:
                raise OrchestratorError("planning_failed",
                                        f"The planning workflow ended {outcome.status.value}"
                                        + (f": {outcome.error}" if outcome.error else "")
                                        + (f" (resume with `specify workflow resume {run_id}`, then"
                                           " `sdlc start --feature`)" if run_id else ""))
            new = sorted(set(adapter.list_features(root)) - before)
            active = features.active_feature(root)
            if len(new) == 1:
                feature = new[0]
            elif active in new:
                feature = active
            else:
                raise OrchestratorError("planning_produced_no_feature",
                                        "The planning workflow finished but no single new feature appeared"
                                        f" under specs/ (new: {new or 'none'}).")
        else:
            features.feature_dir(root, feature)          # must exist
        result = _open(engine, adapter, root, project_id, feature, intake_id, actor)
    except (OrchestratorError, AdapterError) as exc:
        with engine._tx() as at:
            engine.db.execute("UPDATE intake SET status = 'failed', problem = ?, run_id = ?, feature = ?,"
                              " finished_at = ? WHERE id = ?", (str(exc), run_id, feature, at, intake_id))
            engine._record(at, project_id, actor, "intake.failed", f"intake:{intake_id}",
                           {"intake": intake_id, "problem": str(exc), "run_id": run_id})
        raise
    with engine._tx() as at:
        engine.db.execute("UPDATE intake SET status = 'planned', run_id = ?, feature = ?, finished_at = ?"
                          " WHERE id = ?", (run_id, feature, at, intake_id))
        engine._record(at, project_id, actor, "intake.planned", f"intake:{intake_id}",
                       {"intake": intake_id, "feature": feature, "run_id": run_id,
                        "checkpoints": result["checkpoints"], "tasks": len(result["tasks_loaded"])})
    return {"intake": intake_id, "feature": feature, "run_id": run_id, **result}


def _open(engine: Orchestrator, adapter: SpecKitAdapter, root: Path, project_id: str, feature: str,
          intake_id: str, actor: str) -> dict[str, Any]:
    created = []
    with engine._tx() as at:
        for kind in docs.KINDS:
            if engine._one("SELECT 1 AS x FROM checkpoint WHERE project_id = ? AND feature = ? AND kind = ?",
                           (project_id, feature, kind.kind)):
                continue
            ref = docs.checkpoint_ref(kind, feature)
            task_id = engine._insert_task(
                at, project_id, ref, f"{kind.title} for {feature}", stage=kind.stage, priority=None, skill=None,
                requires_approval=True, max_attempts=1, backoff_seconds=0.0, feature=feature, story=None,
                hint=False, actor=actor)
            engine.db.execute(
                "INSERT INTO checkpoint(task_id, project_id, intake_id, feature, kind, documents_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (task_id, project_id, intake_id, feature, kind.kind,
                 _canonical(docs.documents(root, feature, kind)), at))
            created.append(ref)
        engine._recompute(at, project_id)
    if not engine._released(project_id, "requirements"):
        engine.release_stage(project_id, "requirements", actor)
    loaded: list[str] = []
    issues: list[dict[str, Any]] = []
    try:
        imported = adapter.import_tasks(root, feature)
        summary = engine.import_tasks(project_id, imported, actor=actor)
        loaded = summary.created + summary.updated
        issues = [{"line": i.line, "code": i.code, "message": i.message} for i in imported.issues]
    except AdapterError as exc:
        if exc.code != "tasks_not_generated":
            raise
        issues = [{"line": 0, "code": exc.code, "message": str(exc)}]
    with Store(engine.store.path) as store:
        store.record_scan(feature, adapter.scan_artifacts(root, feature))
    return {"checkpoints": created, "tasks_loaded": loaded, "issues": issues}


# ---------------------------------------------------------------------------
# reviewing a checkpoint (run by the worker instead of an agent)

def checkpoint_of(engine: Orchestrator, task_id: str) -> dict[str, Any] | None:
    return engine._one("SELECT * FROM checkpoint WHERE task_id = ?", (task_id,))


def review_checkpoint(engine: Orchestrator, root: Path, cp: dict[str, Any]) -> list[ValidationResult]:
    """Check the documents; on success remember exactly which versions were put up for approval."""
    kind = docs.KIND_BY_NAME[cp["kind"]]
    results = docs.validate(root, cp["feature"], kind)
    if all(r.passed for r in results):
        covered = docs.documents(root, cp["feature"], kind)
        with engine._tx():
            engine.db.execute("UPDATE checkpoint SET documents_json = ?, baseline_json = ? WHERE task_id = ?",
                              (_canonical(covered), _canonical(docs.baseline(root, cp["feature"], covered)),
                               cp["task_id"]))
    return results


def revision_inputs(root: Path, cp: dict[str, Any], instructions: str, integration: str) -> dict[str, str]:
    kind = docs.KIND_BY_NAME[cp["kind"]]
    base = features.feature_dir(root, cp["feature"]).relative_to(root).as_posix()
    paths = docs.documents(root, cp["feature"], kind) or list(kind.required)
    return {"documents": " ".join(f"{base}/{p}" for p in paths), "instructions": instructions,
            "integration": integration}


def unchanged_by_revision(root: Path, cp: dict[str, Any]) -> bool:
    """True if a revision left every covered document exactly as it was last validated."""
    if not cp["baseline_json"]:
        return False
    before = json.loads(cp["baseline_json"])
    return docs.baseline(root, cp["feature"], list(before)) == before


# ---------------------------------------------------------------------------
# change impact

def _latest_checkpoints(engine: Orchestrator, project_id: str, feature: str) -> dict[str, dict[str, Any]]:
    rows = engine._all(
        "SELECT c.*, t.external_ref AS ref, t.state AS state, t.stage AS stage FROM checkpoint c"
        " JOIN task t ON t.id = c.task_id WHERE c.project_id = ? AND c.feature = ?"
        " ORDER BY c.created_at, c.rowid", (project_id, feature))
    return {r["kind"]: r for r in rows}                  # later rounds replace earlier ones


def analyze_changes(engine: Orchestrator, adapter: SpecKitAdapter, root: Path, project_id: str, *,
                    actor: str, feature: str | None = None) -> list[dict[str, Any]]:
    """Find approved documents that changed since approval; record the impact and ask for re-approval."""
    engine._require_actor(actor)
    root = features.require_project(root)
    names = [feature] if feature else [r["feature"] for r in engine._all(
        "SELECT DISTINCT feature FROM checkpoint WHERE project_id = ? ORDER BY feature", (project_id,))]
    out = []
    for name in names:
        features.feature_dir(root, name)
        with Store(engine.store.path) as store:
            store.record_scan(name, adapter.scan_artifacts(root, name))
        found = _analyze_feature(engine, root, project_id, name, actor)
        if found:
            out.append(found)
    return out


def _analyze_feature(engine: Orchestrator, root: Path, project_id: str, feature: str,
                     actor: str) -> dict[str, Any] | None:
    latest = _latest_checkpoints(engine, project_id, feature)
    changed: dict[str, dict[str, str | None]] = {}
    stale: list[dict[str, Any]] = []                     # approved checkpoints whose documents changed
    awaiting: list[str] = []                             # put up for approval, then changed
    for kind in docs.KINDS:
        cp = latest.get(kind.kind)
        if cp is None or not cp["baseline_json"]:
            continue
        before = json.loads(cp["baseline_json"])
        now = docs.baseline(root, feature, sorted(set(before) | set(docs.documents(root, feature, kind))))
        diff = {p: {"approved": before.get(p), "now": now.get(p)}
                for p in sorted(set(before) | set(now)) if before.get(p) != now.get(p)}
        if not diff:
            continue
        if cp["state"] == TaskState.COMPLETED.value:
            stale.append(cp)
            changed.update(diff)
        elif cp["state"] == TaskState.AWAITING_APPROVAL.value:
            awaiting.append(cp["ref"])
    if not stale:
        return {"feature": feature, "impact": None, "changed_while_awaiting_approval": awaiting} if awaiting else None

    first = min(STAGE_BY_KEY[c["stage"]].ordinal for c in stale)
    downstream = [c for k, c in latest.items()
                  if STAGE_BY_KEY[c["stage"]].ordinal > first and c not in stale]
    affected_docs = sorted(set(changed) | {p for c in downstream for p in json.loads(c["documents_json"])})
    tasks = engine._all(
        "SELECT external_ref AS ref, state, stage FROM task WHERE project_id = ? AND feature = ?"
        " AND id NOT IN (SELECT task_id FROM checkpoint) AND state != 'cancelled' ORDER BY created_at",
        (project_id, feature))
    from .quality import service as quality
    checks = []
    for key, spec in quality.registered_checks(engine).items():
        if STAGE_BY_KEY[spec.stage].ordinal >= first:
            run = quality.latest_run(engine, project_id, key)
            checks.append({"check": key, "stage": spec.stage, "last_status": run["status"] if run else None})
    deployments = engine._all(
        "SELECT d.environment, d.version, d.status FROM deployment d WHERE d.project_id = ? AND d.kind = 'deploy'"
        " AND (d.status IN ('awaiting_approval', 'approved', 'running') OR d.rowid = (SELECT d2.rowid FROM"
        " deployment d2 WHERE d2.project_id = d.project_id AND d2.environment = d.environment"
        " AND d2.status = 'succeeded' ORDER BY d2.finished_at DESC, d2.rowid DESC LIMIT 1))"
        " ORDER BY d.environment", (project_id,))
    affected = {
        "documents": affected_docs,
        "checkpoints": [{"ref": c["ref"], "kind": c["kind"], "state": c["state"]} for c in downstream],
        "tasks": [{**t, "reverify": t["state"] == "completed"} for t in tasks],
        "checks": checks,
        "deployments": deployments,
    }
    impact_id = _new_id("imp")
    reapprovals = []
    with engine._tx() as at:
        for cp in stale:
            kind = docs.KIND_BY_NAME[cp["kind"]]
            round_ = 1 + engine._one("SELECT COUNT(*) AS n FROM checkpoint WHERE project_id = ? AND feature = ?"
                                     " AND kind = ?", (project_id, feature, kind.kind))["n"]
            ref = docs.checkpoint_ref(kind, feature, round_)
            task_id = engine._insert_task(
                at, project_id, ref, f"Re-approve changed {kind.kind} for {feature}", stage=kind.stage,
                priority="P1", skill=None, requires_approval=True, max_attempts=1, backoff_seconds=0.0,
                feature=feature, story=None, hint=False, actor=actor)
            engine.db.execute(
                "INSERT INTO checkpoint(task_id, project_id, intake_id, feature, kind, documents_json,"
                " supersedes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (task_id, project_id, cp["intake_id"], feature, kind.kind, cp["documents_json"], cp["task_id"], at))
            reapprovals.append(ref)
        engine.db.execute(
            "INSERT INTO impact(id, project_id, feature, checkpoint_task_id, reapproval_task_id, changed_json,"
            " affected_json, actor, detected_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (impact_id, project_id, feature, stale[0]["task_id"],
             engine._task(project_id, reapprovals[0])["id"], _canonical(changed), _canonical(affected), actor, at))
        engine._record(at, project_id, actor, "impact.detected", f"impact:{impact_id}",
                       {"impact": impact_id, "feature": feature, "changed": sorted(changed),
                        "approvals_invalidated": [c["ref"] for c in stale], "reapprovals": reapprovals,
                        "affected_tasks": len(tasks), "affected_checks": len(checks),
                        "affected_deployments": len(deployments)})
        engine._recompute(at, project_id)
    return {"feature": feature, "impact": impact_id, "changed": changed,
            "approvals_invalidated": [c["ref"] for c in stale], "reapprovals": reapprovals,
            "affected": affected, "changed_while_awaiting_approval": awaiting}


def impacts(engine: Orchestrator, project_id: str, feature: str | None = None) -> list[dict[str, Any]]:
    rows = engine._all("SELECT * FROM impact WHERE project_id = ? AND (? IS NULL OR feature = ?)"
                       " ORDER BY detected_at DESC, rowid DESC", (project_id, feature, feature))
    out = []
    for r in rows:
        re_task = engine._task_by_id(r["reapproval_task_id"]) if r["reapproval_task_id"] else None
        out.append({"id": r["id"], "feature": r["feature"], "detected_at": r["detected_at"], "actor": r["actor"],
                    "changed": json.loads(r["changed_json"]), "affected": json.loads(r["affected_json"]),
                    "reapproval": {"ref": re_task["external_ref"], "state": re_task["state"]} if re_task else None})
    return out


def intakes(engine: Orchestrator, project_id: str) -> list[dict[str, Any]]:
    return engine._all("SELECT id, feature, status, problem, run_id, actor, created_at, finished_at,"
                       " substr(requirements, 1, 200) AS requirements FROM intake WHERE project_id = ?"
                       " ORDER BY created_at DESC, rowid DESC", (project_id,))
