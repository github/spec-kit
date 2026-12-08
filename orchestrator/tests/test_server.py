"""The HTTP server, against a real socket: auth, routing, errors, SSE, static assets."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time

import pytest

from sdlc_orchestrator.domain import Decision, ValidationResult
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.server import (
    CSP, OrchestratorServer, add_token, list_tokens, required_role, revoke_tokens,
)
from sdlc_orchestrator.store import Store


@pytest.fixture
def seeded(project):
    with Store.for_project(project) as store:
        engine = Orchestrator(store)
        pid = engine.ensure_project(project, name="Portal")
        engine.add_task(pid, "T001", "Build login", stage="implementation", requires_approval=True)
        engine.add_task(pid, "T002", "Build logout", stage="implementation", depends_on=["T001"])
        engine.release_stage(pid, "implementation", "ana", exception_reason="pilot")
        claim = engine.claim(pid, "agent-a")
        engine.finish(claim.execution_id, "agent-a", exit_code=0,
                      validations=[ValidationResult("unit tests", True)])
    return project


@pytest.fixture
def tokens(seeded):
    return {role: add_token(seeded, f"{role}-person", role) for role in ("viewer", "operator", "approver", "admin")}


def _start(root, **kw):
    server = OrchestratorServer(("127.0.0.1", 0), root, poll_interval=0.05, keepalive=0.2, **kw)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server


@pytest.fixture
def server(seeded, tokens):
    srv = _start(seeded)
    yield srv
    srv.shutdown()
    srv.server_close()


def call(server, method, path, *, token=None, body=None, headers=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if data is not None:
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=h)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    ctype = resp.getheader("Content-Type", "")
    return resp.status, (json.loads(payload) if ctype.startswith("application/json") else payload), resp


# -- tokens and roles ---------------------------------------------------------

def test_tokens_are_stored_only_as_hashes_and_can_be_revoked(seeded):
    token = add_token(seeded, "rita", "approver")
    stored = (seeded / ".specify" / "orchestrator" / "api-tokens.json").read_text()
    assert token.startswith("sdlc_") and token not in stored
    assert "\n*\n" in (seeded / ".specify" / "orchestrator" / ".gitignore").read_text()
    assert {"actor": "rita", "role": "approver"} in list_tokens(seeded)
    assert revoke_tokens(seeded, "rita") == 1 and list_tokens(seeded) == []
    with pytest.raises(ValueError):
        add_token(seeded, "rita", "superuser")


@pytest.mark.parametrize("method,path,body,role", [
    ("GET", "/api/v1/overview", {}, "viewer"),
    ("POST", "/api/v1/tasks/T001/decision", {}, "approver"),
    ("POST", "/api/v1/tasks/T001/retry", {}, "operator"),
    ("POST", "/api/v1/stages/cicd/release", {}, "approver"),
    ("POST", "/api/v1/stages/production/release", {}, "admin"),
    ("POST", "/api/v1/project/state", {"action": "pause"}, "operator"),
    ("POST", "/api/v1/project/state", {"action": "cancel"}, "admin"),
    # Percent-encoded segments are decoded before the role is chosen (audit finding).
    ("POST", "/api/v1/tasks/T001/%64ecision", {}, "approver"),
    ("POST", "/api/v1/project/stat%65", {"action": "cancel"}, "admin"),
    ("POST", "/api/v1/stages/production/%72elease", {}, "admin"),
    ("POST", "/api/v1/stages/%70roduction/release", {}, "admin"),
    ("POST", "/api/v1/deployment%73", {"environment": "prod"}, "admin"),
    ("POST", "/api/v1/defects/1/%77aive", {}, "approver"),
    # Skipping or removing a checkpoint is an approver's call; adding one is not.
    ("POST", "/api/v1/tasks/T001/skip", {}, "approver"),
    ("POST", "/api/v1/tasks/T001/approval-flag", {"required": False}, "approver"),
    ("POST", "/api/v1/tasks/T001/approval-flag", {"required": "false"}, "approver"),
    ("POST", "/api/v1/tasks/T001/approval-flag", {"required": True}, "operator"),
    ("POST", "/api/v1/tasks/%2F/decision", {}, "admin"),
])
def test_required_role(method, path, body, role):
    assert required_role(method, path, body) == role


def test_requests_without_a_valid_token_are_refused(server):
    assert call(server, "GET", "/api/v1/overview")[0] == 401
    assert call(server, "GET", "/api/v1/overview", token="sdlc_wrong")[0] == 401
    assert call(server, "GET", "/api/v1/overview", headers={"Authorization": "Basic abc"})[0] == 401


def test_roles_limit_what_a_token_can_change(server, tokens):
    status, body, _ = call(server, "POST", "/api/v1/tasks/T001/decision", token=tokens["operator"],
                           body={"decision": "approve"})
    assert status == 403 and body["error"]["code"] == "forbidden"
    status, body, _ = call(server, "POST", "/api/v1/tasks/T001/decision", token=tokens["approver"],
                           body={"decision": "approve"})
    assert status == 200 and body == {"state": "completed"}
    status, body, _ = call(server, "GET", "/api/v1/events?type=approval.decided", token=tokens["viewer"])
    assert body["events"][-1]["actor"] == "approver-person"          # the token's person, not the client's claim


@pytest.mark.parametrize("path,body", [
    ("/api/v1/tasks/T001/%64ecision", {"decision": "approve"}),
    ("/api/v1/tasks/T001/%64%65cision", {"decision": "approve"}),
    ("/api/v1/project/stat%65", {"action": "cancel"}),
    ("/api/v1/stages/production/%72elease", {"exception_reason": "x"}),
])
def test_percent_encoded_routes_get_the_same_role_check(server, tokens, path, body):
    status, reply, _ = call(server, "POST", path, token=tokens["operator"], body=body)
    assert status == 403 and reply["error"]["code"] == "forbidden"


@pytest.mark.parametrize("path", ["/api/v1/tasks/a%2Fb/decision", "/api/v1/tasks//decision",
                                  "/api/v1/tasks/%00/retry", "/api/v1/tasks/../retry"])
def test_malformed_segments_are_refused(server, tokens, path):
    status, reply, _ = call(server, "POST", path, token=tokens["admin"], body={})
    assert status == 400 and reply["error"]["code"] == "bad_path"


def test_a_token_with_an_unknown_role_gets_no_access(server, seeded, tokens):
    path = seeded / ".specify" / "orchestrator" / "api-tokens.json"
    data = json.loads(path.read_text())
    for t in data if isinstance(data, list) else data["tokens"]:
        if t["actor"] == "viewer-person":
            t["role"] = "superuser"
    path.write_text(json.dumps(data))
    status, body, _ = call(server, "GET", "/api/v1/overview", token=tokens["viewer"])
    assert status == 403 and body["error"]["code"] == "forbidden"


def test_revoked_token_stops_working_immediately(server, seeded, tokens):
    assert call(server, "GET", "/api/v1/overview", token=tokens["viewer"])[0] == 200
    revoke_tokens(seeded, "viewer-person")
    assert call(server, "GET", "/api/v1/overview", token=tokens["viewer"])[0] == 401


# -- routes and errors --------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/v1/overview", "/api/v1/stages", "/api/v1/stages/implementation",
                                  "/api/v1/tasks", "/api/v1/tasks/T001", "/api/v1/agents", "/api/v1/skills",
                                  "/api/v1/events?order=desc&limit=5"])
def test_read_routes(server, tokens, path):
    status, body, resp = call(server, "GET", path, token=tokens["viewer"])
    assert status == 200 and body is not None
    assert resp.getheader("Cache-Control") == "no-store"


@pytest.mark.parametrize("method,path,kw,status,code", [
    ("GET", "/api/v1/nowhere", {}, 404, "not_found"),
    ("GET", "/api/v1/tasks/T999", {}, 404, None),
    ("GET", "/api/v1/stages/nope", {}, 404, "unknown_stage"),
    ("GET", "/api/v1/tasks?colour=red", {}, 400, "unknown_filter"),
    ("GET", "/api/v1/events?limit=lots", {}, 400, "invalid_query"),
    ("POST", "/api/v1/tasks/T002/skip", {"raw": b"reason=x", "headers": {"Content-Type": "text/plain"}},
     415, "unsupported_media_type"),
    ("POST", "/api/v1/tasks/T002/skip", {"raw": b"{not json"}, 400, "invalid_json"),
    ("POST", "/api/v1/tasks/T002/skip", {"raw": b"[1]"}, 400, "invalid_body"),
    ("POST", "/api/v1/tasks/T002/skip", {"raw": b"{}" + b" " * (64 * 1024)}, 413, "body_too_large"),
    ("POST", "/api/v1/tasks/T002/skip", {"body": {}}, 400, "invalid_body"),
    ("POST", "/api/v1/tasks/T001/decision", {"body": {"decision": "reject"}}, 409, "comment_required"),
])
def test_bad_requests_get_clear_errors(server, tokens, method, path, kw, status, code):
    got, body, _ = call(server, method, path, token=tokens["admin"], **kw)
    assert got == status
    if code:
        assert body["error"]["code"] == code


def test_unexpected_host_header_is_refused(server, tokens):
    status, body, _ = call(server, "GET", "/api/v1/overview", token=tokens["viewer"],
                           headers={"Host": "evil.example:80"})
    assert status == 421 and body["error"]["code"] == "bad_host"


def test_no_auth_is_only_allowed_on_loopback(seeded):
    with pytest.raises(ValueError):
        OrchestratorServer(("0.0.0.0", 0), seeded, auth=False)
    srv = _start(seeded, auth=False)
    try:
        status, body, _ = call(srv, "POST", "/api/v1/tasks/T002/approval-flag", body={"required": True})
        assert status == 200
        _, body, _ = call(srv, "GET", "/api/v1/events?order=desc&limit=1")
        assert body["events"][0]["actor"] == "local"
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_refuses_to_start_for_an_unregistered_project(project):
    with pytest.raises(Exception):
        OrchestratorServer(("127.0.0.1", 0), project)


def test_internal_errors_do_not_leak_details(server, tokens, monkeypatch, capsys):
    from sdlc_orchestrator import api as api_module
    monkeypatch.setattr(api_module.Api, "agents", lambda self: (_ for _ in ()).throw(RuntimeError("db path /x")))
    status, body, _ = call(server, "GET", "/api/v1/agents", token=tokens["viewer"])
    assert status == 500 and body == {"error": {"code": "internal_error", "message": "Unexpected server error."}}
    assert "db path /x" in capsys.readouterr().err


# -- dashboard assets -----------------------------------------------------------

@pytest.mark.parametrize("path,ctype", [("/", "text/html"), ("/app.js", "text/javascript"),
                                        ("/app.css", "text/css")])
def test_dashboard_assets_are_served_with_a_strict_policy(server, path, ctype):
    status, body, resp = call(server, "GET", path)          # assets need no token; data does
    assert status == 200 and resp.getheader("Content-Type").startswith(ctype) and body
    assert resp.getheader("Content-Security-Policy") == CSP and "unsafe-inline" not in CSP
    assert resp.getheader("X-Content-Type-Options") == "nosniff"


def test_dashboard_html_has_no_inline_script_or_style(server):
    _, html, _ = call(server, "GET", "/")
    text = html.decode()
    assert '<script src="/app.js"' in text and "<script>" not in text and " style=" not in text
    assert "onclick" not in text


def test_dashboard_script_builds_no_inline_styles(server):
    """style-src 'self' blocks style attributes, so generated markup must not use them."""
    _, js, _ = call(server, "GET", "/app.js")
    assert b"style=" not in js and b"innerHTML" in js


# -- live stream ----------------------------------------------------------------

def _read_stream(server, token, last_id, until, timeout=5.0):
    """Open /stream and collect event ids until ``until(ids)`` is true."""
    sock = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=timeout)
    port = server.server_address[1]
    req = (f"GET /api/v1/stream HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\n"
           + (f"Last-Event-ID: {last_id}\r\n" if last_id is not None else "") + "\r\n")
    sock.sendall(req.encode())
    buf, ids, types, deadline = b"", [], [], time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and not until(ids):
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
            for block in buf.split(b"\n\n")[:-1]:
                for line in block.split(b"\n"):
                    if line.startswith(b"id: ") and int(line[4:]) not in ids:
                        ids.append(int(line[4:]))
                    if line.startswith(b"event: "):
                        types.append(line[7:].decode())
    finally:
        sock.close()
    return buf, ids, types


def test_stream_resumes_from_last_event_id_without_gaps(server, seeded, tokens):
    with Store.for_project(seeded) as store:
        engine = Orchestrator(store)
        last = engine.last_event_seq(engine.project_for_root(seeded))
    head, ids, _ = _read_stream(server, tokens["viewer"], 3, lambda ids: ids and ids[-1] >= last)
    assert b"text/event-stream" in head and b"retry: 2000" in head
    assert ids == list(range(4, last + 1))                     # every event after 3, in order


def test_stream_delivers_new_events_live(server, seeded, tokens):
    with Store.for_project(seeded) as store:
        engine = Orchestrator(store)
        pid = engine.project_for_root(seeded)
        last = engine.last_event_seq(pid)

    def change():
        time.sleep(0.2)
        with Store.for_project(seeded) as store:
            Orchestrator(store).decide(pid, "T001", Decision.APPROVE, "rita")

    threading.Thread(target=change, daemon=True).start()
    _, ids, types = _read_stream(server, tokens["viewer"], None, lambda ids: len(ids) >= 1)
    assert ids and ids[0] > last                                # no replay without Last-Event-ID
    assert "approval.decided" in types or "task.state_changed" in types


def test_stream_sends_keepalives_when_idle(server, tokens):
    port = server.server_address[1]
    sock = socket.create_connection(("127.0.0.1", port), timeout=3)
    sock.sendall(f"GET /api/v1/stream HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                 f"Authorization: Bearer {tokens['viewer']}\r\n\r\n".encode())
    buf, deadline = b"", time.monotonic() + 3
    while b": keepalive" not in buf and time.monotonic() < deadline:
        buf += sock.recv(4096)
    sock.close()
    assert b": keepalive" in buf


def test_stream_needs_a_token_and_a_numeric_last_event_id(server, tokens):
    assert call(server, "GET", "/api/v1/stream")[0] == 401
    status, body, _ = call(server, "GET", "/api/v1/stream", token=tokens["viewer"],
                           headers={"Last-Event-ID": "abc"})
    assert status == 400 and body["error"]["code"] == "invalid_query"


def _closed_by_server(sock, within: float) -> bool:
    sock.settimeout(within)
    try:
        return sock.recv(1) == b""
    except (socket.timeout, ConnectionResetError):
        return False
    finally:
        sock.close()


def test_a_silent_client_is_dropped_after_the_request_timeout(seeded, monkeypatch):
    from sdlc_orchestrator import server as server_module
    monkeypatch.setattr(server_module.Handler, "timeout", 0.3)
    srv = _start(seeded)
    try:
        sock = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=3)
        sock.sendall(b"GET /api/v1/overview HTTP/1.1\r\n")        # ... and never finishes
        assert _closed_by_server(sock, 3)
    finally:
        srv.shutdown()
        srv.server_close()


def test_connections_and_streams_are_capped(seeded, tokens):
    srv = _start(seeded, max_connections=2, max_streams=1)
    port = srv.server_address[1]
    try:
        stream = socket.create_connection(("127.0.0.1", port), timeout=3)
        stream.sendall(f"GET /api/v1/stream HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                       f"Authorization: Bearer {tokens['viewer']}\r\n\r\n".encode())
        assert b"200" in stream.recv(64)
        status, body, _ = call(srv, "GET", "/api/v1/stream", token=tokens["viewer"])
        assert status == 503 and body["error"]["code"] == "too_many_streams"
        idle = socket.create_connection(("127.0.0.1", port), timeout=3)      # 2 of 2 in use
        time.sleep(0.2)
        refused = socket.create_connection(("127.0.0.1", port), timeout=3)   # over the cap
        assert _closed_by_server(refused, 2)
        idle.close()
        stream.close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:                                  # slots come back
            try:
                if call(srv, "GET", "/api/v1/overview", token=tokens["viewer"])[0] == 200:
                    break
            except (ConnectionError, http.client.HTTPException):
                time.sleep(0.1)
        else:
            pytest.fail("connection slots were not released")
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_refused_body_is_never_parsed_as_the_next_request(server, tokens):
    """415 and 413 replies close the connection instead of reading leftover bytes as a request."""
    port = server.server_address[1]
    smuggled = b"GET /api/v1/overview HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n" % port
    sock = socket.create_connection(("127.0.0.1", port), timeout=3)
    sock.sendall(b"POST /api/v1/tasks/T002/skip HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                 b"Authorization: Bearer %s\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n\r\n%s"
                 % (port, tokens["admin"].encode(), len(smuggled), smuggled))
    buf = b""
    while chunk := sock.recv(65536):
        buf += chunk
    sock.close()
    assert buf.count(b"HTTP/1.1 ") == 1 and b" 415 " in buf
