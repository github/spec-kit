from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from sdlc_orchestrator.delivery import parse
from sdlc_orchestrator.delivery import service as d
from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.store import Store

from dtools import TOOL, cmd


class Delivery:
    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "tools").mkdir(exist_ok=True)
        (root / "tools" / "tool.py").write_text(TOOL, encoding="utf-8")
        self.store = Store.for_project(root)
        self.engine = Orchestrator(self.store)
        self.pid = self.engine.ensure_project(root, name="Portal")
        self.sleeps: list[float] = []

    def configure(self, build=None, **envs):
        data = {"environments": envs}
        data["build"] = build if build is not None else {"command": cmd("build"), "artifact": "dist/app.tar",
                                                         "checks": []}
        self.cfg = parse(data)
        return d.sync(self.engine, self.pid, self.cfg, actor="ana")

    def behave(self, **behaviour):
        (self.root / "tools" / "behaviour.json").write_text(json.dumps(behaviour), encoding="utf-8")

    def calls(self, step=None):
        path = self.root / "tools" / "calls.jsonl"
        rows = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if step is None or r["step"] == step]

    def release(self, *stages):
        for s in stages:
            self.engine.release_stage(self.pid, s, "ana", exception_reason="setup")

    def build(self, version, actor="ci"):
        return d.build(self.engine, self.root, self.pid, self.cfg.build, version, actor=actor)

    def request(self, env, version, actor="dev-lead", **kw):
        return d.request(self.engine, self.root, self.pid, env, version, actor=actor, **kw)

    def execute(self, dep_id=None, actor="deployer"):
        return d.execute(self.engine, self.root, self.pid, actor=actor, deployment_id=dep_id,
                         sleep=self.sleeps.append)

    def ship(self, env, version, **kw):
        """Request (approving if needed, as someone else) and execute."""
        req = self.request(env, version, **kw)
        if req["status"] == "awaiting_approval":
            d.decide(self.engine, self.pid, req["deployment"], "approver", approve=True)
        return self.execute(req["deployment"])

    def events(self, type_):
        return [e for e in self.engine.events(self.pid, limit=1000) if e["type"] == type_]

    def git_commit(self):
        run = lambda *a: subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                                        cwd=self.root, check=True, capture_output=True)
        if not (self.root / ".git").exists():
            run("init", "-q")
        (self.root / ".gitignore").write_text("dist/\ntools/calls.jsonl\ntools/behaviour.json\n.specify/orchestrator/\n")
        run("add", "-A")
        run("commit", "-q", "-m", "release")


@pytest.fixture
def dp(project):
    p = Delivery(project)
    yield p
    p.store.close()
