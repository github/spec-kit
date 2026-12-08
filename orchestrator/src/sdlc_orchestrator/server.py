"""HTTP server for the API, the live event stream and the dashboard.

Standard library only. Routes (all JSON unless noted):

    GET  /                          dashboard (HTML, JS and CSS from the package)
    GET  /api/v1/overview | stages | stages/{key} | tasks | tasks/{ref}
         | agents | skills | events (and the quality routes below)
    GET  /api/v1/stream             server-sent events, resumable with Last-Event-ID
    POST /api/v1/tasks/{ref}/{decision|skip|retry|cancel|approval-flag}
    POST /api/v1/stages/{key}/release
    POST /api/v1/project/state      {"action": "pause|resume|cancel|restart"}
    GET  /api/v1/quality | quality/runs[?check=] | quality/runs/{id} | defects[?status=&severity=&check=]
    POST /api/v1/defects/{id}/waive {"reason": "..."}   (approver)
    GET  /api/v1/environments | deployments[?environment=] | deployments/{id} | builds
    POST /api/v1/deployments {"environment", "version", "confirm", "reason"}
         (operator; approver for staging; admin for prod)
    POST /api/v1/deployments/{id}/decision {"decision": "approve|reject", "comment"}   (approver)
    POST /api/v1/deployments/{id}/cancel {"reason"}

Deployments are executed, rolled back, provisioned and health-checked only by
the ``sdlc`` CLI, never by this server, so it never runs environment commands
or holds their secrets.

Authentication is a bearer token per person. Tokens are stored as SHA-256
hashes in ``.specify/orchestrator/api-tokens.json`` with a role:
viewer < operator < approver < admin. The token's actor is recorded as the
author of every change, so approvals are attributable. ``--no-auth`` is only
accepted on a loopback address.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .api import Api, ApiError
from .engine import Orchestrator
from .store import Store, ensure_runtime_dir

TOKENS = Path(".specify") / "orchestrator" / "api-tokens.json"
ROLES = ("viewer", "operator", "approver", "admin")
MAX_BODY = 64 * 1024
REQUEST_TIMEOUT = 30.0      # seconds a client may stay silent mid-request before it is dropped
MAX_CONNECTIONS = 64        # open connections at once; more are refused
MAX_STREAMS = 16            # live event streams at once; more get 503
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


# ---------------------------------------------------------------------------
# tokens

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load_tokens(root: Path) -> list[dict[str, str]]:
    path = Path(root) / TOKENS
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [t for t in data.get("tokens", []) if isinstance(t, dict)]


def _save_tokens(root: Path, tokens: list[dict[str, str]]) -> None:
    path = Path(root) / TOKENS
    ensure_runtime_dir(path.parent)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"tokens": tokens}, indent=2), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(path)


def add_token(root: Path, actor: str, role: str) -> str:
    """Create a token; only its hash is stored, so it is shown once."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if not actor.strip() or len(actor) > 64:
        raise ValueError("actor must be 1-64 characters")
    token = "sdlc_" + secrets.token_urlsafe(32)
    tokens = _load_tokens(root)
    tokens.append({"actor": actor, "role": role, "sha256": _hash(token)})
    _save_tokens(root, tokens)
    return token


def revoke_tokens(root: Path, actor: str) -> int:
    tokens = _load_tokens(root)
    kept = [t for t in tokens if t.get("actor") != actor]
    _save_tokens(root, kept)
    return len(tokens) - len(kept)


def list_tokens(root: Path) -> list[dict[str, str]]:
    return [{"actor": t.get("actor", ""), "role": t.get("role", "")} for t in _load_tokens(root)]


# ---------------------------------------------------------------------------
# authorization

def api_route(path: str) -> list[str] | None:
    """The decoded segments of an ``/api/v1/...`` path, or None if any segment is malformed.

    Authorization and dispatch both use this one decoded list, so an encoded
    segment (``%64ecision``) cannot be matched by one and missed by the other.
    """
    segments = [unquote(p) for p in path[len("/api/v1/"):].split("/")]
    if any(not seg or "/" in seg or "\\" in seg or seg in (".", "..")
           or any(ord(c) < 32 or ord(c) == 127 for c in seg) for seg in segments):
        return None
    return segments


def required_role(method: str, path: str | list[str], body: dict[str, Any]) -> str:
    """The least role a request needs. Anything not listed needs operator; GETs need viewer."""
    if method == "GET":
        return "viewer"
    route = api_route(path) if isinstance(path, str) else path
    if route is None:
        return "admin"
    match route:
        case ["deployments"]:                        # requesting: by how sensitive the environment is
            return {"prod": "admin", "staging": "approver"}.get(body.get("environment"), "operator")
        case ["tasks", _, "decision" | "skip"] | ["deployments", _, "decision"] | ["defects", _, "waive"]:
            return "approver"                        # approvals, and anything that counts as done without work
        case ["tasks", _, "approval-flag"]:
            return "operator" if body.get("required") is True else "approver"   # removing a checkpoint
        case ["stages", stage, "release"]:
            return "admin" if stage in ("staging_uat", "production") else "approver"
        case ["project", "state"]:
            return "admin" if body.get("action") in ("cancel", "restart") else "operator"
    return "operator"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# server

class OrchestratorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], project_root: Path, *, auth: bool = True,
                 poll_interval: float = 0.5, keepalive: float = 15.0,
                 max_connections: int = MAX_CONNECTIONS, max_streams: int = MAX_STREAMS) -> None:
        if not auth and not _is_loopback(address[0]):
            raise ValueError("--no-auth is only allowed on a loopback address")
        self.project_root = Path(project_root).resolve()
        self.auth = auth
        self.poll_interval = poll_interval
        self.keepalive = keepalive
        self.stopping = threading.Event()
        self.connections = threading.BoundedSemaphore(max_connections)
        self.streams = threading.BoundedSemaphore(max_streams)
        with Store.for_project(self.project_root) as store:
            Orchestrator(store).project_for_root(self.project_root)   # fail fast if not registered
        super().__init__(address, Handler)
        port = self.server_address[1]
        self.allowed_hosts = {f"{address[0]}:{port}", f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}

    def process_request(self, request, client_address) -> None:
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)               # over the limit: drop, do not queue a thread
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def shutdown(self) -> None:
        self.stopping.set()
        super().shutdown()


class Handler(BaseHTTPRequestHandler):
    server: OrchestratorServer
    protocol_version = "HTTP/1.1"
    server_version = "sdlc-orchestrator"
    timeout = REQUEST_TIMEOUT

    def log_message(self, fmt: str, *args: Any) -> None:   # quiet by default; errors go to stderr below
        return

    # -- plumbing ----------------------------------------------------------

    def _headers(self, status: int, content_type: str, length: int | None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _error(self, status: int, code: str, message: str) -> None:
        self._json(status, {"error": {"code": code, "message": message}})

    def _actor(self, role: str) -> str | None:
        """The authenticated actor, or None after sending 401/403."""
        if not self.server.auth:
            return "local"
        header = self.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        digest = _hash(token) if token else ""
        match = next((t for t in _load_tokens(self.server.project_root)
                      if token and hmac.compare_digest(t.get("sha256", ""), digest)), None)
        if match is None:
            self._error(401, "unauthorized", "A valid bearer token is required.")
            return None
        if match.get("role") not in ROLES:                # a hand-edited tokens file: no access, not a 500
            self._error(403, "forbidden", "This token has no valid role.")
            return None
        if ROLES.index(match["role"]) < ROLES.index(role):
            self._error(403, "forbidden", f"This needs the {role} role; you have {match.get('role')}.")
            return None
        return match["actor"]

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        if _is_loopback(self.server.server_address[0]) and host not in self.server.allowed_hosts:
            self._error(421, "bad_host", "Unexpected Host header.")
            return False
        return True

    def _with_api(self, fn):
        with Store.for_project(self.server.project_root) as store:
            return fn(Api(Orchestrator(store), self.server.project_root))

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            return
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            if method == "GET" and path in STATIC:
                return self._static(*STATIC[path])
            if not path.startswith("/api/v1/"):
                return self._error(404, "not_found", "No such route.")
            body: dict[str, Any] = {}
            if method == "POST":
                body = self._body()
                if body is None:
                    return
            route = api_route(path)
            if route is None:
                return self._error(400, "bad_path", "Malformed path segment.")
            actor = self._actor(required_role(method, route, body))
            if actor is None:
                return
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if method == "GET" and route == ["stream"]:
                if not self.server.streams.acquire(blocking=False):
                    return self._error(503, "too_many_streams", "Too many live streams; try again later.")
                try:
                    return self._stream(query)
                finally:
                    self.server.streams.release()
            result = self._with_api(lambda api: self._route(api, method, route, query, body, actor))
            self._json(200, result)
        except ApiError as exc:
            self._error(exc.status, exc.code, str(exc))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as exc:  # never leak internals to the client
            print(f"sdlc serve: {method} {url.path}: {exc!r}", file=sys.stderr)
            self._error(500, "internal_error", "Unexpected server error.")

    def _body(self) -> dict[str, Any] | None:
        # Until the body is read, the connection cannot be reused: unread bytes would
        # be parsed as the next request.
        self.close_connection = True
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._error(415, "unsupported_media_type", "Send application/json.")
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._error(413, "body_too_large", f"Bodies are limited to {MAX_BODY} bytes.")
            return None
        raw = self.rfile.read(length)
        self.close_connection = False
        try:
            data = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._error(400, "invalid_json", "Body is not valid JSON.")
            return None
        if not isinstance(data, dict):
            self._error(400, "invalid_body", "Body must be a JSON object.")
            return None
        return data

    def _route(self, api: Api, method: str, route: list[str], query: dict[str, str],
               body: dict[str, Any], actor: str) -> Any:
        if method == "GET":
            match route:
                case ["overview"]:
                    return api.overview()
                case ["stages"]:
                    return api.stages()
                case ["stages", key]:
                    return api.stage(key)
                case ["tasks"]:
                    return api.tasks(query)
                case ["tasks", ref]:
                    return api.task(ref)
                case ["agents"]:
                    return api.agents()
                case ["skills"]:
                    return api.skills()
                case ["quality"]:
                    return api.quality()
                case ["quality", "runs"]:
                    return api.quality_runs(query)
                case ["quality", "runs", run_id]:
                    return api.quality_run(run_id)
                case ["defects"]:
                    return api.defects(query)
                case ["environments"]:
                    return api.environments()
                case ["deployments"]:
                    return api.deployments(query)
                case ["deployments", dep_id]:
                    return api.deployment(dep_id)
                case ["builds"]:
                    return api.builds()
                case ["intakes"]:
                    return api.intakes()
                case ["impacts"]:
                    return api.impacts(query)
                case ["events"]:
                    return api.events(after=_int(query.get("after"), 0), limit=_int(query.get("limit"), 100),
                                      type_=query.get("type") or None, query=query.get("q") or None,
                                      newest_first=query.get("order") == "desc")
        else:
            match route:
                case ["tasks", ref, command]:
                    return api.command(command, actor, ref, body)
                case ["stages", key, "release"]:
                    return api.command("release", actor, key, body)
                case ["defects", defect_id, "waive"]:
                    return api.command("waive", actor, defect_id, body)
                case ["deployments"]:
                    return api.command("deploy-request", actor, None, body)
                case ["deployments", dep_id, "decision"]:
                    return api.command("deploy-decision", actor, dep_id, body)
                case ["deployments", dep_id, "cancel"]:
                    return api.command("deploy-cancel", actor, dep_id, body)
                case ["project", "state"]:
                    return api.command("project", actor, None, body)
        raise ApiError(404, "not_found", "No such route.")

    def _static(self, name: str, content_type: str) -> None:
        data = (resources.files("sdlc_orchestrator") / "web" / name).read_bytes()
        self._headers(200, content_type, len(data))
        self.wfile.write(data)

    def _stream(self, query: dict[str, str]) -> None:
        """Server-sent events from the outbox, in order, resumable without gaps."""
        raw = self.headers.get("Last-Event-ID") or query.get("after")
        start = None if raw is None else _int(raw, 0)   # validate before committing to a 200
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        with Store.for_project(self.server.project_root) as store:
            engine = Orchestrator(store)
            pid = engine.project_for_root(self.server.project_root)
            cursor = engine.last_event_seq(pid) if start is None else start
            last_write = time.monotonic()
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while not self.server.stopping.is_set():
                events = engine.events(pid, after=cursor, limit=200)
                for event in events:
                    data = json.dumps(event, ensure_ascii=False, default=str)
                    self.wfile.write(f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n".encode("utf-8"))
                    cursor = event["seq"]
                if events:
                    self.wfile.flush()
                    last_write = time.monotonic()
                elif time.monotonic() - last_write >= self.server.keepalive:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_write = time.monotonic()
                self.server.stopping.wait(self.server.poll_interval)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        raise ApiError(400, "invalid_query", f"Expected an integer, got {value!r}.") from None


def serve(project_root: Path, host: str = "127.0.0.1", port: int = 8765, *, auth: bool = True) -> None:
    server = OrchestratorServer((host, port), project_root, auth=auth)
    print(f"sdlc dashboard on http://{host}:{server.server_address[1]}/ (Ctrl+C to stop)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping.set()
        server.server_close()
