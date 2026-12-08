from __future__ import annotations

import http.client
import json
import threading

import pytest

from sdlc_orchestrator import cli
from sdlc_orchestrator.api import Api, ApiError
from sdlc_orchestrator.server import OrchestratorServer, add_token, required_role

from qtools import UNIT


@pytest.fixture
def failing(qp):
    """Unit check guarding unit_testing, with one failing test recorded as a defect."""
    qp.release("implementation", "unit_testing")
    qp.checks(unit=UNIT)
    qp.plan(cases=[["app", "test_login", "failed"], ["app", "test_ok", "passed"]], exit=1)
    qp.run("unit")
    return qp


def test_api_quality_read_models(failing):
    api = Api(failing.engine, failing.root)
    rep = api.quality()
    assert rep["checks"][0]["key"] == "unit" and rep["defects"] == {"open": 1}
    assert any("open defect" in u for u in rep["gates"]["integration_testing"])
    [run] = api.quality_runs({"check": "unit"})
    detail = api.quality_run(run["id"])
    assert [c["case_key"] for c in detail["failing_cases"]] == ["app::test_login"]
    assert detail["log_tail"] is not None
    [d] = api.defects({"status": "open"})
    assert d["task_ref"] == f"FIX-{d['id']}"
    assert api.task(d["task_ref"])["defects"][0]["id"] == d["id"]
    assert api.stage("unit_testing")["quality"][0]["passing"] is False
    o = api.overview()["kpis"]
    assert (o["open_defects"], o["failing_checks"]) == (1, 1)


@pytest.mark.parametrize("call,status", [
    (lambda api: api.quality_run("trn_nope"), 404),
    (lambda api: api.defects({"colour": "red"}), 400),
    (lambda api: api.defects({"severity": "severe"}), 400),
    (lambda api: api.quality_runs({"limit": "lots"}), 400),
    (lambda api: api.command("waive", "rita", "abc", {"reason": "x"}), 404),
    (lambda api: api.command("waive", "rita", "1", {}), 400),
    (lambda api: api.command("waive", "rita", "999", {"reason": "x"}), 404),
])
def test_api_quality_errors(failing, call, status):
    with pytest.raises(ApiError) as err:
        call(Api(failing.engine, failing.root))
    assert err.value.status == status


def test_waiving_over_http_needs_the_approver_role(failing):
    assert required_role("POST", "/api/v1/defects/1/waive", {}) == "approver"
    tokens = {r: add_token(failing.root, f"{r}-person", r) for r in ("operator", "approver")}
    server = OrchestratorServer(("127.0.0.1", 0), failing.root, poll_interval=0.05)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    [d] = Api(failing.engine, failing.root).defects({})

    def post(token):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("POST", f"/api/v1/defects/{d['id']}/waive", body=json.dumps({"reason": "known flake"}),
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    try:
        assert post(tokens["operator"])[0] == 403
        assert post(tokens["approver"]) == (200, {"defect": d["id"], "status": "waived"})
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", "/api/v1/defects?status=waived", headers={"Authorization": f"Bearer {tokens['operator']}"})
        [waived] = json.loads(conn.getresponse().read())
        assert waived["waived_by"] == "approver-person"
    finally:
        server.shutdown()
        server.server_close()


def _cli(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_cli_quality_flow(qp, capsys):
    p = ("--project", str(qp.root))
    qp.store.close()                                              # the CLI opens its own connection
    manifest = qp.root / ".specify" / "orchestrator" / "quality.toml"
    manifest.write_text(f"[checks.unit]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in UNIT.items()),
                        encoding="utf-8")
    assert _cli(capsys, "quality", "sync", "--actor", "ana", *p)[1]["added"] == ["unit"]
    qp.plan(cases=[["app", "test_login", "failed"]], exit=1)
    code, out = _cli(capsys, "quality", "run", "--actor", "ci", *p)
    assert code == 3 and out["all_passed"] is False and out["runs"][0]["failed"] == 1
    code, out = _cli(capsys, "defects", "--status", "open", *p)
    [d] = out["defects"]
    code, out = _cli(capsys, "defect", "waive", str(d["id"]), "--reason", "accepted", "--actor", "rita", *p)
    assert code == 0 and out["status"] == "waived"
    qp.plan(cases=[["app", "test_login", "passed"]])
    code, out = _cli(capsys, "quality", "run", "unit", "--actor", "ci", *p)
    assert code == 0 and out["all_passed"] is True
    code, out = _cli(capsys, "quality", "status", *p)
    assert out["checks"][0]["passing"] is True and out["defects"] == {"resolved": 1}


def test_cli_reports_bad_manifest_and_unknown_check(qp, capsys):
    p = ("--project", str(qp.root))
    qp.store.close()
    manifest = qp.root / ".specify" / "orchestrator" / "quality.toml"
    manifest.write_text('[checks.unit]\nkind = "vibes"\n', encoding="utf-8")
    code, out = _cli(capsys, "quality", "sync", *p)
    assert code == 2 and out["error"]["code"] == "invalid_quality_config"
    assert any("kind must be one of" in x for x in out["error"]["details"]["problems"])
    code, out = _cli(capsys, "quality", "run", "nope", *p)
    assert code == 2 and out["error"]["code"] == "check_not_found"
