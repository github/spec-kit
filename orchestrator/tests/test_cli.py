from __future__ import annotations

import json

from sdlc_orchestrator import cli
from sdlc_orchestrator.ports import SpecProvider
from sdlc_orchestrator.speckit import SpecKitAdapter


def _run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_adapter_satisfies_the_port():
    assert isinstance(SpecKitAdapter(), SpecProvider)


def test_import_tasks_and_scan(project, capsys):
    (project / "specs" / "001-portal" / "tasks.md").write_text(
        "## Phase 1: Setup\n- [ ] T001 Init in src/app.py\n- [x] T002 Docs\n", encoding="utf-8")

    code, imported = _run(capsys, "import-tasks", "001-portal", "--project", str(project))
    assert code == 0
    assert [(t["external_id"], t["depends_on"], t["claimed_done"]) for t in imported["tasks"]] == [
        ("T001", [], False), ("T002", ["T001"], True)]
    assert imported["source"]["kind"] == "tasks"

    code, scan = _run(capsys, "scan-artifacts", "001-portal", "--project", str(project))
    assert code == 0 and len(scan["added"]) == 5 and scan["unchanged"] == 0
    code, rescan = _run(capsys, "scan-artifacts", "001-portal", "--project", str(project))
    assert rescan["added"] == [] and rescan["unchanged"] == 5


def test_import_before_tasks_stage_is_an_expected_error(project, capsys):
    code, payload = _run(capsys, "import-tasks", "001-portal", "--project", str(project))
    assert code == 2 and payload["error"]["code"] == "tasks_not_generated"


def test_unknown_stage(project):
    import pytest

    from sdlc_orchestrator.ports import AdapterError
    with pytest.raises(AdapterError) as err:
        SpecKitAdapter().run_stage(project, "deploy", {})
    assert err.value.code == "unknown_stage"
