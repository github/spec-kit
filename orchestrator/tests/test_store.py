from __future__ import annotations

import sqlite3

import pytest

from sdlc_orchestrator.ports import ExecutionReport
from sdlc_orchestrator.speckit.features import scan_artifacts
from sdlc_orchestrator.store import Store


def _report(run="r1", step="report-finish", event="task_finished", task="T001"):
    return ExecutionReport(run_id=run, step_id=step, event=event, task_id=task,
                           at="2026-12-07T10:00:00+00:00", resumed=False,
                           evidence={"implement": {"status": "failed", "exit_code": 1}})


def test_scan_records_added_changed_removed_and_unchanged(project):
    with Store.for_project(project) as store:
        first = store.record_scan("001-portal", scan_artifacts(project, "001-portal"))
        assert len(first.added) == 4 and not first.changed and not first.removed

        again = store.record_scan("001-portal", scan_artifacts(project, "001-portal"))
        assert not again.any and again.unchanged == 4

        feature = project / "specs" / "001-portal"
        (feature / "spec.md").write_text("# Spec v2\n", encoding="utf-8")
        (feature / "plan.md").unlink()
        (feature / "tasks.md").write_text("- [ ] T001 x\n", encoding="utf-8")
        delta = store.record_scan("001-portal", scan_artifacts(project, "001-portal"))
        assert [r.path for r in delta.changed] == ["specs/001-portal/spec.md"]
        assert [r.path for r in delta.added] == ["specs/001-portal/tasks.md"]
        assert delta.removed == ["specs/001-portal/plan.md"]

        history = store.artifact_history("specs/001-portal/spec.md")
        assert len(history) == 2 and history[0][0] != history[1][0]
        # Only the latest version of a removed path is marked removed.
        (plan_v1,) = store.artifact_history("specs/001-portal/plan.md")
        assert plan_v1[2] is not None

        (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
        back = store.record_scan("001-portal", scan_artifacts(project, "001-portal"))
        assert [r.path for r in back.added] == ["specs/001-portal/plan.md"]


def test_state_survives_reopening(project):
    with Store.for_project(project) as store:
        store.record_scan("001-portal", scan_artifacts(project, "001-portal"))
    with Store.for_project(project) as store:
        assert not store.record_scan("001-portal", scan_artifacts(project, "001-portal")).any


def test_reports_are_deduplicated(project):
    with Store.for_project(project) as store:
        assert store.ingest_reports([_report(), _report(event="task_started", step="report-start")]) == 2
        # Spec Kit resume is at-least-once: the same record may arrive again.
        assert store.ingest_reports([_report()]) == 0
        assert store.ingest_reports([_report(run="r2")]) == 1
        assert [row[:2] for row in store.reports_for_task("T001")] == [
            ("r1", "task_finished"), ("r1", "task_started"), ("r2", "task_finished")]


def test_refuses_a_newer_schema(project):
    with Store.for_project(project) as store:
        path = store.path
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="newer"):
        Store(path)


def test_phase1_database_upgrades_in_place(tmp_path):
    from sdlc_orchestrator import store as store_module

    path = tmp_path / "state.db"
    db = sqlite3.connect(path, isolation_level=None)
    for statement in filter(str.strip, store_module._MIGRATIONS[0].split(";")):
        db.execute(statement)
    db.execute("PRAGMA user_version = 1")
    db.execute("INSERT INTO execution_report VALUES ('r1','s','task_started','T001','t',0,'{}','t')")
    db.close()

    with Store(path) as upgraded:
        assert upgraded.db.execute("PRAGMA user_version").fetchone()[0] == len(store_module._MIGRATIONS)
        assert upgraded.reports_for_task("T001") == [("r1", "task_started", "{}")]
        assert upgraded.db.execute("SELECT COUNT(*) FROM task").fetchone()[0] == 0
