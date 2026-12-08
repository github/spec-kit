from __future__ import annotations

import http.client
import json
import threading

import pytest

from sdlc_orchestrator.api import Api, ApiError
from sdlc_orchestrator.server import OrchestratorServer, add_token, required_role

from dtools import env_block



@pytest.fixture
def ready(dp):
    dp.release("implementation", "integration_testing", "staging_uat", "production")
    dp.configure(dev=env_block(), staging=env_block(requires=""), prod=env_block(requires=""))
    dp.build("1.0.0")
    return dp


@pytest.mark.parametrize("body,role", [
    ({"environment": "dev"}, "operator"),
    ({"environment": "staging"}, "approver"),
    ({"environment": "prod"}, "admin"),
    ({}, "operator"),
])
def test_requesting_a_deployment_needs_a_role_matching_the_environment(body, role):
    assert required_role("POST", "/api/v1/deployments", body) == role
    assert required_role("POST", "/api/v1/deployments/dep_1/decision", body) == "approver"
    assert required_role("POST", "/api/v1/deployments/dep_1/cancel", body) == "operator"


def test_api_request_approve_and_read(ready):
    api = Api(ready.engine, ready.root)
    req = api.command("deploy-request", "lead", None, {"environment": "staging", "version": "1.0.0"})
    assert req["status"] == "awaiting_approval"
    assert api.command("deploy-decision", "qa", req["deployment"], {"decision": "approve"}) == {
        "deployment": req["deployment"], "status": "approved"}
    ready.execute()
    detail = api.deployment(req["deployment"])
    assert detail["status"] == "succeeded" and detail["build"]["version"] == "1.0.0"
    assert "$ deploy:" in detail["log_tail"]
    assert [e["type"] for e in detail["history"]][:2] == ["deployment.requested", "deployment.approved"]
    envs = {e["environment"]: e for e in api.environments()}
    assert envs["staging"]["current"]["version"] == "1.0.0"
    assert api.deployments({"environment": "staging"})[0]["id"] == req["deployment"]
    assert api.builds()[0]["version"] == "1.0.0"


@pytest.mark.parametrize("name,ref,body,status,code", [
    ("deploy-request", None, {"environment": "dev"}, 400, "invalid_body"),
    ("deploy-request", None, {"environment": "prod", "version": "1.0.0"}, 409, "confirmation_required"),
    ("deploy-request", None, {"environment": "qa", "version": "1.0.0"}, 404, "environment_not_found"),
    ("deploy-request", None, {"environment": "dev", "version": "9"}, 404, "build_not_found"),
    ("deploy-decision", "dep_nope", {"decision": "approve"}, 404, "deployment_not_found"),
    ("deploy-decision", "dep_nope", {"decision": "maybe"}, 400, "invalid_body"),
    ("deploy-cancel", "dep_nope", {}, 400, "invalid_body"),
])
def test_api_deployment_errors(ready, name, ref, body, status, code):
    with pytest.raises(ApiError) as err:
        Api(ready.engine, ready.root).command(name, "lead", ref, body)
    assert (err.value.status, err.value.code) == (status, code)


def test_prod_over_http_needs_admin_and_a_different_approver(ready):
    ready.git_commit()
    ready.build("2.0.0")
    tokens = {r: add_token(ready.root, f"{r}-person", r) for r in ("approver", "admin")}
    tokens["admin2"] = add_token(ready.root, "other-admin", "admin")
    server = OrchestratorServer(("127.0.0.1", 0), ready.root, poll_interval=0.05)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def post(token, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("POST", path, body=json.dumps(body),
                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    try:
        body = {"environment": "prod", "version": "2.0.0", "confirm": "prod"}
        assert post(tokens["approver"], "/api/v1/deployments", body)[0] == 403
        status, req = post(tokens["admin"], "/api/v1/deployments", body)
        assert status == 200 and req["status"] == "awaiting_approval"
        path = f"/api/v1/deployments/{req['deployment']}/decision"
        status, err = post(tokens["admin"], path, {"decision": "approve"})
        assert status == 409 and err["error"]["code"] == "separation_of_duties"
        assert post(tokens["admin2"], path, {"decision": "approve"}) == (
            200, {"deployment": req["deployment"], "status": "approved"})
    finally:
        server.shutdown()
        server.server_close()
