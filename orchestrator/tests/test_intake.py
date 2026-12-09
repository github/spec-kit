"""Requirements intake, document checkpoints and change impact, without Spec Kit's CLI.

The planning and revision workflows are replaced by a stub adapter that writes
the documents; the real workflows are covered in tests/integration.
"""

from __future__ import annotations

import pytest

from sdlc_orchestrator import intake
from sdlc_orchestrator.domain import Decision, OrchestratorError
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.ports import RunOutcome, RunStatus
from sdlc_orchestrator.speckit import SpecKitAdapter
from sdlc_orchestrator.speckit import checkpoints as docs
from sdlc_orchestrator.store import Store
from sdlc_orchestrator.worker import SpecKitWorker

SPEC = ("# Spec\n\n## User Scenarios & Testing\n\nA user signs in.\n\n## Requirements\n\n"
        "- **FR-001**: System MUST let users sign in.\n")
TASKS = "# Tasks\n\n## Phase 1: Setup\n\n- [ ] T001 Create src/\n- [ ] T002 Store in src/db.py (depends on T001)\n"


class StubAdapter(SpecKitAdapter):
    """Runs 'workflows' as Python: plan writes a feature, revise appends the instructions."""

    def __init__(self, *, plan_status=RunStatus.COMPLETED, revise_changes=True):
        super().__init__()
        self.calls: list[tuple[str, dict]] = []
        self.plan_status, self.revise_changes = plan_status, revise_changes

    def run_stage(self, project_root, stage, inputs):
        self.calls.append((stage, dict(inputs)))
        if stage == "plan" and self.plan_status is RunStatus.COMPLETED:
            f = project_root / "specs" / "002-todo"
            (f / "checklists").mkdir(parents=True)
            (f / "spec.md").write_text(SPEC)
            (f / "checklists" / "requirements.md").write_text("- [x] complete\n")
            (f / "plan.md").write_text("# Plan\n")
            (f / "tasks.md").write_text(TASKS)
        if stage == "revise" and self.revise_changes:
            for rel in inputs["documents"].split():
                path = project_root / rel
                path.write_text(path.read_text() + f"\nRevised: {inputs['instructions']}\n")
        return RunOutcome(f"run-{len(self.calls)}", stage, self.plan_status if stage == "plan"
                          else RunStatus.COMPLETED)


@pytest.fixture
def env(project, monkeypatch):
    monkeypatch.setattr(intake, "install_bridge", lambda root, cli=None: None)
    store = Store.for_project(project)
    engine = Orchestrator(store)
    pid = engine.ensure_project(project)
    yield engine, pid, project
    store.close()


def _work(engine, pid, project, adapter):
    worker = SpecKitWorker(engine, adapter, project_root=project, project_id=pid, executor="speckit",
                           validators=[])
    return worker.run_once()


def _code(fn):
    with pytest.raises(OrchestratorError) as err:
        fn()
    return err.value.code


# -- the document rules -----------------------------------------------------------

def _feature(project, **files):
    base = project / "specs" / "001-portal"
    for rel, text in files.items():
        (base / rel.replace("__", "/")).write_text(text)
    return base


@pytest.mark.parametrize("kind,files,failing", [
    ("requirements", {"spec.md": "# Spec\nno numbered requirements\n"}, "functional requirements listed"),
    ("requirements", {"spec.md": SPEC + "- **FR-002**: [NEEDS CLARIFICATION: who?]\n"}, "no open clarifications"),
    ("specification", {"spec.md": SPEC, "checklists__nfr.md": "- [x] No [NEEDS CLARIFICATION] markers remain\n- [ ] x\n"},
     "quality checklist complete"),                                           # the mention is not a marker
    ("specification", {"spec.md": SPEC}, "quality checklist complete"),          # nfr.md has "- [ ] fast"
    ("ux", {"spec.md": "# Spec\n- **FR-001**: x\n"}, "user scenarios described"),
    ("planning", {}, "documents present"),                                       # no tasks.md
    ("planning", {"tasks.md": "- [ ] T001 a (depends on T002)\n- [ ] T002 b (depends on T001)\n"},
     "task list parses"),
])
def test_each_checkpoint_refuses_documents_that_are_not_ready(project, kind, files, failing):
    _feature(project, **files)
    results = docs.validate(project, "001-portal", docs.KIND_BY_NAME[kind])
    assert [r.name for r in results if not r.passed] == [failing]


@pytest.mark.parametrize("text,open_questions", [
    # Found by a real Claude Code run: Spec Kit's own checklist text mentions the marker.
    ("- [x] No [NEEDS CLARIFICATION] markers remain\n- No [NEEDS CLARIFICATION] markers were needed.\n", 0),
    ("- **FR-002**: Users sign in via [NEEDS CLARIFICATION: which method?]\n", 1),
    ("- **FR-002**: [needs clarification : retention?]\n", 1),
    ("**Testing**: NEEDS CLARIFICATION\n**Storage**: SQLite\n", 1),
    ("**Language/Version**: [e.g., Python 3.11, Swift 5.9 or NEEDS CLARIFICATION]\n", 1),
    ("Phase 0 resolves all NEEDS CLARIFICATION items in the Technical Context.\n", 0),
])
def test_only_real_open_questions_count_as_clarification_markers(text, open_questions):
    assert len(docs._MARKER.findall(text)) == open_questions


def test_architecture_with_an_unanswered_plan_field_is_not_ready(project):
    _feature(project, **{"plan.md": "# Plan\n\n**Testing**: NEEDS CLARIFICATION\n"})
    results = docs.validate(project, "001-portal", docs.KIND_BY_NAME["architecture"])
    assert [r.name for r in results if not r.passed] == ["no open clarifications"]


def test_ready_documents_pass_and_cover_optional_files(project):
    _feature(project, **{"spec.md": SPEC, "checklists__nfr.md": "- [x] fast\n", "tasks.md": TASKS})
    for kind in docs.KINDS:
        assert all(r.passed for r in docs.validate(project, "001-portal", kind)), kind.kind
    assert docs.documents(project, "001-portal", docs.KIND_BY_NAME["architecture"]) == [
        "plan.md", "contracts/api.yaml"]


def test_checkpoint_refs():
    req = docs.KIND_BY_NAME["requirements"]
    assert docs.checkpoint_ref(req, "001-portal") == "REQ-001"
    assert docs.checkpoint_ref(req, "portal", 3) == "REQ-portal.r3"


# -- start ------------------------------------------------------------------------

def test_start_plans_and_opens_checkpoints_behind_the_gates(env):
    engine, pid, project = env
    adapter = StubAdapter()
    out = intake.start(engine, adapter, project, pid, actor="ana", requirements="A todo app",
                       integration="copilot")
    assert adapter.calls == [("plan", {"spec": "A todo app", "integration": "copilot"})]
    assert out["feature"] == "002-todo" and out["checkpoints"][0] == "REQ-002"
    state = {t["external_ref"]: t["state"] for t in engine.tasks(pid)}
    assert state["REQ-002"] == "ready" and state["SPEC-002"] == "not_started" and state["T001"] == "not_started"
    (row,) = intake.intakes(engine, pid)
    assert row["status"] == "planned" and row["feature"] == "002-todo" and row["run_id"] == "run-1"


@pytest.mark.parametrize("kwargs", [{}, {"requirements": "x", "feature": "001-portal"},
                                    {"requirements": "   "}, {"requirements": "x" * 20_001}])
def test_start_needs_exactly_one_of_requirements_or_feature(env, kwargs):
    engine, pid, project = env
    assert _code(lambda: intake.start(engine, StubAdapter(), project, pid, actor="ana", **kwargs)) in (
        "invalid_start", "requirements_too_long")


def test_a_failed_planning_run_is_recorded_not_half_opened(env):
    engine, pid, project = env
    adapter = StubAdapter(plan_status=RunStatus.FAILED)
    assert _code(lambda: intake.start(engine, adapter, project, pid, actor="ana",
                                      requirements="A todo app")) == "planning_failed"
    (row,) = intake.intakes(engine, pid)
    assert row["status"] == "failed" and "failed" in row["problem"]
    assert engine.tasks(pid) == []


def test_adopting_a_planned_feature_is_idempotent(env):
    engine, pid, project = env
    first = intake.start(engine, StubAdapter(), project, pid, actor="ana", feature="001-portal")
    again = intake.start(engine, StubAdapter(), project, pid, actor="ana", feature="001-portal")
    assert len(first["checkpoints"]) == 5 and again["checkpoints"] == []
    assert first["issues"][0]["code"] == "tasks_not_generated"         # planned without tasks.md yet


def test_reloading_the_task_list_keeps_the_checkpoints(env):
    engine, pid, project = env
    intake.start(engine, StubAdapter(), project, pid, actor="ana", requirements="A todo app")
    (project / "specs" / "002-todo" / "tasks.md").write_text("- [ ] T001 Create src/\n")
    summary = engine.import_tasks(pid, StubAdapter().import_tasks(project, "002-todo"), actor="ana")
    assert summary.cancelled == ["T002"]                               # not REQ-002 and friends


# -- review and revision ----------------------------------------------------------------

def test_revision_that_changes_nothing_fails(env):
    engine, pid, project = env
    intake.start(engine, StubAdapter(), project, pid, actor="ana", requirements="A todo app")
    assert _work(engine, pid, project, StubAdapter()).state == "awaiting_approval"
    engine.decide(pid, "REQ-002", Decision.REQUEST_CHANGES, "rita", "Mention SSO.")
    idle = StubAdapter(revise_changes=False)
    result = _work(engine, pid, project, idle)
    assert idle.calls[0][0] == "revise" and idle.calls[0][1]["instructions"] == "Mention SSO."
    assert idle.calls[0][1]["documents"] == "specs/002-todo/spec.md"
    assert result.state == "failed" and result.problem == "the revision did not change the documents"


# -- impact ----------------------------------------------------------------------------

def test_changes_awaiting_approval_are_reported_without_new_checkpoints(env):
    engine, pid, project = env
    intake.start(engine, StubAdapter(), project, pid, actor="ana", requirements="A todo app")
    _work(engine, pid, project, StubAdapter())                         # REQ-002 awaits approval
    spec = project / "specs" / "002-todo" / "spec.md"
    spec.write_text(spec.read_text() + "edited during review\n")
    (found,) = intake.analyze_changes(engine, StubAdapter(), project, pid, actor="ana")
    assert found == {"feature": "002-todo", "impact": None, "changed_while_awaiting_approval": ["REQ-002"]}
    assert intake.impacts(engine, pid) == []


def test_impact_names_affected_checks_and_deployments(env):
    engine, pid, project = env
    intake.start(engine, StubAdapter(), project, pid, actor="ana", requirements="A todo app")
    _work(engine, pid, project, StubAdapter())
    engine.decide(pid, "REQ-002", Decision.APPROVE, "rita")
    from sdlc_orchestrator.quality import parse_manifest
    from sdlc_orchestrator.quality.service import sync_checks
    sync_checks(engine, parse_manifest({"checks": {"unit": {"kind": "unit", "stage": "unit_testing", "command": "true", "format": "exit_code"}}}), "ana")
    spec = project / "specs" / "002-todo" / "spec.md"
    spec.write_text(spec.read_text() + "- **FR-002**: Export to CSV.\n")
    (found,) = intake.analyze_changes(engine, StubAdapter(), project, pid, actor="ana", feature="002-todo")
    assert found["approvals_invalidated"] == ["REQ-002"]
    assert found["changed"]["spec.md"]["approved"] != found["changed"]["spec.md"]["now"]
    assert found["affected"]["checks"] == [{"check": "unit", "stage": "unit_testing", "last_status": None}]
    assert found["affected"]["deployments"] == []
