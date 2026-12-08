"""Requirements to approved plan to change impact, through the real ``specify`` CLI.

A scripted agent (fake_agent.py, on PATH as ``claude``) writes the documents.
Everything else is real: the orchestrated-plan and orchestrated-revise bridge
workflows run in Spec Kit's workflow engine, and the orchestrator checks the
documents, holds them for approval and detects later changes.
"""

from __future__ import annotations

import json
import os

import pytest

from sdlc_orchestrator import cli

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.name == "nt", reason="uses POSIX symlinks for PATH isolation")]


def sdlc(capsys, *argv, ok=True):
    code = cli.main([*argv])
    out = json.loads(capsys.readouterr().out)
    assert (code == 0) is ok, out
    return out


def states(capsys, proj):
    return {t["external_ref"]: t["state"] for t in sdlc(capsys, "tasks", "--project", proj)}


def work(capsys, proj, n=10):
    return sdlc(capsys, "work", "--max-tasks", str(n), "--project", proj)["ran"]


def test_requirements_become_an_approved_plan_and_changes_are_traced(speckit_project, fake_agent, capsys):
    proj = str(speckit_project)
    feature_dir = speckit_project / "specs" / "001-a-todo-app"

    started = sdlc(capsys, "start", "A todo app where users sign in", "--actor", "ana", "--project", proj)
    assert started["feature"] == "001-a-todo-app" and started["run_id"]
    assert started["checkpoints"] == ["REQ-001", "SPEC-001", "UX-001", "ARCH-001", "PLAN-001"]
    assert sorted(started["tasks_loaded"]) == ["T001", "T002"]
    prompts = [json.loads(line)["prompt"] for line in (speckit_project / ".agent-calls.jsonl").open()]
    assert [p.split()[0] for p in prompts] == ["/speckit-specify", "/speckit-plan", "/speckit-tasks"]

    s = states(capsys, proj)
    assert s["REQ-001"] == "ready"                                  # requirements released for review
    assert s["SPEC-001"] == s["T001"] == "not_started"              # everything else waits on the gates

    # The draft spec still asks how users sign in: the checkpoint fails instead of asking for approval.
    (ran,) = work(capsys, proj)
    assert ran["ref"] == "REQ-001" and ran["state"] == "failed"
    assert "NEEDS CLARIFICATION" in ran["problem"]

    # Answer the question; the agent revises spec.md through orchestrated-revise, then it is re-checked.
    sdlc(capsys, "retry", "REQ-001", "--instructions", "Users sign in with a magic email link.",
         "--actor", "ana", "--project", proj)
    (ran,) = work(capsys, proj)
    assert ran["state"] == "awaiting_approval", ran
    assert "magic email link" in (feature_dir / "spec.md").read_text()
    assert "NEEDS CLARIFICATION" not in (feature_dir / "spec.md").read_text()

    def approve(ref):
        sdlc(capsys, "decide", ref, "--decision", "approve", "--actor", "rita", "--project", proj)

    def release(stage):
        sdlc(capsys, "release", stage, "--actor", "rita", "--project", proj)

    # Releasing the next stage needs the previous approval.
    assert sdlc(capsys, "release", "specification", "--actor", "rita", "--project", proj,
                ok=False)["error"]["code"] == "stage_gate_failed"
    approve("REQ-001")
    release("specification")
    assert [r["state"] for r in work(capsys, proj)] == ["awaiting_approval"]
    approve("SPEC-001")
    release("ux")
    release("architecture")
    assert sorted(r["ref"] for r in work(capsys, proj)) == ["ARCH-001", "UX-001"]
    approve("UX-001")

    # Request changes on the architecture: the comment goes to the agent as its instructions.
    sdlc(capsys, "decide", "ARCH-001", "--decision", "request_changes", "--comment", "Use PostgreSQL instead.",
         "--actor", "rita", "--project", proj)
    (ran,) = work(capsys, proj)
    assert ran["state"] == "awaiting_approval"
    assert "Use PostgreSQL instead." in (feature_dir / "plan.md").read_text()
    approve("ARCH-001")
    release("planning")
    work(capsys, proj)
    approve("PLAN-001")
    release("implementation")
    assert states(capsys, proj)["T001"] == "ready"                  # the approved plan unlocks the tasks

    # Nothing changed since approval: no impact.
    assert sdlc(capsys, "impact", "--actor", "ana", "--project", proj) == []

    # A requirement changes after approval.
    spec = feature_dir / "spec.md"
    spec.write_text(spec.read_text() + "- **FR-003**: Todos MUST sync across devices.\n")
    (found,) = sdlc(capsys, "impact", "--actor", "ana", "--project", proj)
    assert found["feature"] == "001-a-todo-app"
    assert list(found["changed"]) == ["spec.md"]
    assert found["approvals_invalidated"] == ["REQ-001", "SPEC-001", "UX-001"]
    assert found["reapprovals"] == ["REQ-001.r2", "SPEC-001.r2", "UX-001.r2"]
    affected = found["affected"]
    assert {c["ref"] for c in affected["checkpoints"]} == {"ARCH-001", "PLAN-001"}
    assert {"plan.md", "research.md", "tasks.md", "spec.md"} <= set(affected["documents"])
    assert {t["ref"] for t in affected["tasks"]} == {"T001", "T002"}
    # Re-approval is needed, and it is checked like the first approval.
    (ran, *_) = work(capsys, proj, n=1)
    assert ran["ref"] == "REQ-001.r2" and ran["state"] == "awaiting_approval"
    # Reported once: the pending re-approvals now own the changed documents.
    assert sdlc(capsys, "impact", "--actor", "ana", "--project", proj) == []
    (listed,) = sdlc(capsys, "impact", "list", "--project", proj)
    assert listed["reapproval"] == {"ref": "REQ-001.r2", "state": "awaiting_approval"}
    events = [e["type"] for e in sdlc(capsys, "events", "--project", proj, "--limit", "1000")]
    assert {"intake.started", "intake.planned", "impact.detected"} <= set(events)
