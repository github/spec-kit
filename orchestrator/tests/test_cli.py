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


def test_token_add_list_revoke(project, capsys):
    p = ("--project", str(project))
    code, added = _run(capsys, "token", "add", "--actor", "rita", "--role", "approver", *p)
    assert code == 0 and added["token"].startswith("sdlc_") and added["role"] == "approver"
    assert (project / ".specify" / "orchestrator" / ".gitignore").exists()   # even before `sdlc init`
    code, listed = _run(capsys, "token", "list", *p)
    assert listed == {"tokens": [{"actor": "rita", "role": "approver"}]}       # never the token itself
    assert added["token"] not in json.dumps(listed)
    code, revoked = _run(capsys, "token", "revoke", "--actor", "rita", *p)
    assert code == 0 and revoked == {"revoked": 1}


def test_token_add_needs_an_actor(project, capsys):
    code, payload = _run(capsys, "token", "add", "--project", str(project))
    assert code == 2 and payload["error"]["code"] == "missing_actor"


def test_serve_refuses_no_auth_off_loopback(project, capsys):
    _run(capsys, "init", "--project", str(project))
    code, payload = _run(capsys, "serve", "--host", "0.0.0.0", "--port", "0", "--no-auth",
                         "--project", str(project))
    assert code == 2 and payload["error"]["code"] == "invalid_serve_options"
