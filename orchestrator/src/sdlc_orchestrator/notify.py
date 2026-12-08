"""Webhook notifications from the event outbox.

``.specify/orchestrator/notifications.toml``::

    [webhooks.approvals]
    url = "https://chat.example.com/hooks/sdlc"   # or url_secret = "APPROVALS_URL"
    events = ["approval.requested", "deployment.*", "impact.detected"]   # default: all
    signing_secret = "APPROVALS_SIGNING_KEY"      # optional; name in secrets/notifications.env

Secret values (a webhook URL that embeds a token, a signing key) are read by
name from ``.specify/orchestrator/secrets/notifications.env``, which must not
be readable by others, never from the configuration file or the process
environment, so agents cannot see them.

Delivery is at least once and in order per webhook: each event is POSTed as
JSON with ``X-SDLC-Event``, ``X-SDLC-Delivery`` (the event id, for
de-duplication) and, when a signing secret is set, ``X-SDLC-Signature:
sha256=<HMAC of the body>``. A webhook's cursor only moves past an event after
a 2xx reply; on failure it waits (1 min doubling to 1 h) and retries the same
event. A new webhook starts at the current end of the outbox, not at history.
Redirects are not followed, and plain http is allowed only to loopback hosts.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import ipaddress
import json
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .engine import Orchestrator, _ts

MANIFEST = Path(".specify") / "orchestrator" / "notifications.toml"
SECRETS = Path(".specify") / "orchestrator" / "secrets" / "notifications.env"
BATCH = 100
TIMEOUT = 10.0


class NotifyConfigError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Webhook:
    name: str
    url: str | None
    url_secret: str | None
    events: tuple[str, ...]
    signing_secret: str | None

    def wants(self, event_type: str) -> bool:
        return any(fnmatch.fnmatchcase(event_type, p) for p in self.events)


def _check_url(url: str, where: str, problems: list[str]) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if parts.scheme not in ("https", "http") or not host:
        problems.append(f"{where}: must be an http(s) URL")
    elif parts.scheme == "http" and not loopback:
        problems.append(f"{where}: plain http is only allowed to a loopback host; use https")
    if parts.username or parts.password:
        problems.append(f"{where}: put credentials in url_secret, not in the URL")


def parse(data: dict[str, Any]) -> dict[str, Webhook]:
    problems: list[str] = []
    hooks = data.get("webhooks", {})
    if not isinstance(hooks, dict):
        raise NotifyConfigError(["[webhooks] must be a table"])
    out = {}
    for name, raw in hooks.items():
        where = f"webhooks.{name}"
        if not isinstance(raw, dict):
            problems.append(f"{where} must be a table")
            continue
        unknown = set(raw) - {"url", "url_secret", "events", "signing_secret"}
        if unknown:
            problems.append(f"{where}: unknown key(s) {sorted(unknown)}")
        url, url_secret = raw.get("url"), raw.get("url_secret")
        if bool(url) == bool(url_secret):
            problems.append(f"{where}: give exactly one of url or url_secret")
        if url is not None:
            if not isinstance(url, str):
                problems.append(f"{where}.url must be a string")
            else:
                _check_url(url, f"{where}.url", problems)
        events = raw.get("events", ["*"])
        if not isinstance(events, list) or not events or not all(isinstance(e, str) and e for e in events):
            problems.append(f"{where}.events must be a non-empty list of event types or patterns")
            events = ["*"]
        for key in ("url_secret", "signing_secret"):
            value = raw.get(key)
            if value is not None and (not isinstance(value, str) or not value.replace("_", "").isalnum()):
                problems.append(f"{where}.{key} must be a secret NAME (letters, digits, _)")
        out[name] = Webhook(name, url, url_secret, tuple(events), raw.get("signing_secret"))
    if problems:
        raise NotifyConfigError(problems)
    return out


def load(project_root: Path) -> dict[str, Webhook]:
    path = Path(project_root) / MANIFEST
    if not path.is_file():
        return {}
    try:
        return parse(tomllib.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise NotifyConfigError([f"{MANIFEST}: {exc}"]) from exc


def _secrets(project_root: Path) -> dict[str, str]:
    from .delivery.secrets import _read_file
    path = Path(project_root) / SECRETS
    return _read_file(path) if path.is_file() else {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None                                   # a redirect is a failed delivery, not a new target


_OPENER = urllib.request.build_opener(_NoRedirect)


def post(url: str, body: bytes, headers: dict[str, str]) -> tuple[bool, str | None]:
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "sdlc-orchestrator", **headers})
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as resp:
            ok = 200 <= resp.status < 300
            return ok, None if ok else f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"{type(exc).__name__}: {str(reason)[:200]}"


def deliver(engine: Orchestrator, project_root: Path, project_id: str, *,
            send: Callable[[str, bytes, dict[str, str]], tuple[bool, str | None]] = post) -> dict[str, Any]:
    """One pass over every webhook. Returns what was sent and what is waiting."""
    hooks = load(project_root)
    secrets = _secrets(project_root) if any(h.url_secret or h.signing_secret for h in hooks.values()) else {}
    now = engine.clock()
    at = _ts(now)
    report: dict[str, Any] = {}
    for name, hook in hooks.items():
        cursor = engine._one("SELECT * FROM webhook_cursor WHERE project_id = ? AND name = ?", (project_id, name))
        if cursor is None:                                   # start at the end: no flood of history
            with engine._tx():
                engine.db.execute("INSERT INTO webhook_cursor(project_id, name, last_seq, updated_at)"
                                  " VALUES (?, ?, ?, ?)", (project_id, name, engine.last_event_seq(project_id), at))
            report[name] = {"sent": 0, "status": "started"}
            continue
        if cursor["next_attempt_at"] and cursor["next_attempt_at"] > at:
            report[name] = {"sent": 0, "status": "waiting", "until": cursor["next_attempt_at"],
                            "last_error": cursor["last_error"]}
            continue
        url = hook.url or secrets.get(hook.url_secret or "")
        key = secrets.get(hook.signing_secret) if hook.signing_secret else None
        missing = [n for n, v in ((hook.url_secret, url), (hook.signing_secret, key)) if n and not v]
        if missing:
            report[name] = {"sent": 0, "status": "misconfigured",
                            "last_error": f"secret(s) not in {SECRETS.as_posix()}: {', '.join(missing)}"}
            continue
        last, sent, error = cursor["last_seq"], 0, None
        for event in engine.events(project_id, after=last, limit=BATCH):
            if hook.wants(event["type"]):
                body = json.dumps(event, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                headers = {"X-SDLC-Event": event["type"], "X-SDLC-Delivery": event["id"]}
                if key:
                    headers["X-SDLC-Signature"] = "sha256=" + hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
                ok, error = send(url, body, headers)
                if not ok:
                    break
                sent += 1
            last = event["seq"]
        with engine._tx():
            if error:
                failures = cursor["failures"] + 1
                wait = min(3600, 60 * 2 ** min(failures - 1, 6))
                engine.db.execute(
                    "UPDATE webhook_cursor SET last_seq = ?, failures = ?, next_attempt_at = ?, last_error = ?,"
                    " updated_at = ? WHERE project_id = ? AND name = ?",
                    (last, failures, _ts(now + timedelta(seconds=wait)), error, at, project_id, name))
            else:
                engine.db.execute(
                    "UPDATE webhook_cursor SET last_seq = ?, failures = 0, next_attempt_at = NULL, last_error = NULL,"
                    " updated_at = ? WHERE project_id = ? AND name = ?", (last, at, project_id, name))
        report[name] = {"sent": sent, "status": "failing" if error else "ok", "last_error": error,
                        "behind": engine.last_event_seq(project_id) - last}
    return report


def watch(engine: Orchestrator, project_root: Path, project_id: str, *, interval: float = 5.0,
          rounds: int | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
    done = 0
    while rounds is None or done < rounds:
        deliver(engine, project_root, project_id)
        done += 1
        if rounds is None or done < rounds:
            sleep(interval)


def status(engine: Orchestrator, project_id: str) -> list[dict[str, Any]]:
    end = engine.last_event_seq(project_id)
    return [{**r, "behind": end - r["last_seq"]} for r in engine._all(
        "SELECT name, last_seq, failures, next_attempt_at, last_error, updated_at FROM webhook_cursor"
        " WHERE project_id = ? ORDER BY name", (project_id,))]

