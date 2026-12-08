"""Webhook notifications: ordering, signatures, retries, secrets and URL rules."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from sdlc_orchestrator import notify
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.store import Store


class Receiver:
    """A local webhook endpoint that records requests and replies with scripted statuses."""

    def __init__(self):
        self.requests: list[tuple[object, bytes]] = []
        self.statuses: list[int] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.headers, body))       # case-insensitive, like HTTP
                status = outer.statuses.pop(0) if outer.statuses else 200
                self.send_response(status)
                if status in (301, 302, 307):
                    self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"

    def events(self):
        return [json.loads(body)["type"] for _, body in self.requests]


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def env(project):
    store = Store.for_project(project)
    clock = Clock()
    engine = Orchestrator(store, clock=clock)
    pid = engine.ensure_project(project)
    receiver = Receiver()
    yield engine, pid, project, receiver, clock
    receiver.server.shutdown()
    store.close()


def _config(project, text, secrets=None):
    folder = project / ".specify" / "orchestrator"
    (folder / "notifications.toml").write_text(text)
    if secrets is not None:
        (folder / "secrets").mkdir(exist_ok=True)
        path = folder / "secrets" / "notifications.env"
        path.write_text(secrets)
        path.chmod(0o600)


def _activity(engine, pid, n=1, start=1):
    engine.release_stage(pid, "requirements", "ana") if start == 1 else None
    for i in range(start, start + n):
        engine.add_task(pid, f"R{i}", f"req {i}", stage="requirements")


def test_new_webhook_starts_at_the_end_then_delivers_in_order(env):
    engine, pid, project, rx, _ = env
    _activity(engine, pid, 2)                                    # history before the webhook existed
    _config(project, f'[webhooks.team]\nurl = "{rx.url}"\nevents = ["task.created"]\n')
    assert notify.deliver(engine, project, pid)["team"]["status"] == "started" and rx.requests == []
    _activity(engine, pid, 2, start=3)
    out = notify.deliver(engine, project, pid)
    assert out["team"] == {"sent": 2, "status": "ok", "last_error": None, "behind": 0}
    assert [json.loads(b)["data"]["ref"] for _, b in rx.requests] == ["R3", "R4"]
    headers = rx.requests[0][0]
    assert headers["X-SDLC-Event"] == "task.created" and headers["X-SDLC-Delivery"].startswith("evt")
    assert notify.deliver(engine, project, pid)["team"]["sent"] == 0      # nothing twice


def test_signature_uses_the_secret_file_and_failures_back_off_then_retry_the_same_event(env):
    engine, pid, project, rx, clock = env
    _config(project, '[webhooks.team]\nurl_secret = "TEAM_URL"\nsigning_secret = "TEAM_KEY"\n'
                     'events = ["task.*"]\n', secrets=f"TEAM_URL={rx.url}\nTEAM_KEY=s3cret-key\n")
    notify.deliver(engine, project, pid)
    _activity(engine, pid, 1)
    rx.statuses = [500]
    out = notify.deliver(engine, project, pid)
    assert out["team"]["status"] == "failing" and out["team"]["last_error"] == "HTTP 500"
    first = rx.requests[-1][1]
    assert notify.deliver(engine, project, pid)["team"]["status"] == "waiting"       # backing off
    clock.now += timedelta(minutes=2)
    assert notify.deliver(engine, project, pid)["team"]["status"] == "ok"
    retried_headers, retried = rx.requests[-2]
    assert retried == first                                      # the same event again, not skipped
    expected = hmac.new(b"s3cret-key", retried, hashlib.sha256).hexdigest()
    assert retried_headers["X-SDLC-Signature"] == f"sha256={expected}"
    assert "s3cret" not in json.dumps(notify.status(engine, pid))


def test_redirects_are_failures_not_followed(env):
    engine, pid, project, rx, _ = env
    _config(project, f'[webhooks.team]\nurl = "{rx.url}"\n')
    notify.deliver(engine, project, pid)
    _activity(engine, pid, 1)
    rx.statuses = [302]
    out = notify.deliver(engine, project, pid)
    assert out["team"]["status"] == "failing" and out["team"]["last_error"] == "HTTP 302"
    assert len(rx.requests) == 1


def test_missing_secret_is_reported_not_sent(env):
    engine, pid, project, rx, _ = env
    _config(project, '[webhooks.team]\nurl_secret = "NOPE"\n', secrets="OTHER=x\n")
    notify.deliver(engine, project, pid)
    out = notify.deliver(engine, project, pid)
    assert out["team"]["status"] == "misconfigured" and "NOPE" in out["team"]["last_error"]


@pytest.mark.parametrize("entry,problem", [
    ('url = "http://hooks.example.com/x"', "plain http is only allowed to a loopback host"),
    ('url = "https://user:pw@hooks.example.com/x"', "put credentials in url_secret"),
    ('url = "ftp://x"', "must be an http(s) URL"),
    ('url = "https://a"\nurl_secret = "B"', "exactly one of url or url_secret"),
    ('url = "https://a"\nevents = []', "events must be a non-empty list"),
    ('url = "https://a"\nsigning_secret = "a b"', "must be a secret NAME"),
    ('url = "https://a"\nheaders = {}', "unknown key"),
])
def test_bad_configuration_is_refused_with_reasons(entry, problem):
    import tomllib
    with pytest.raises(notify.NotifyConfigError) as err:
        notify.parse(tomllib.loads(f"[webhooks.team]\n{entry}\n"))
    assert problem in str(err.value)
