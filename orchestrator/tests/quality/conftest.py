from __future__ import annotations

import json
from pathlib import Path

import pytest

from sdlc_orchestrator.engine import Orchestrator
from sdlc_orchestrator.quality import parse_manifest
from sdlc_orchestrator.quality import service as q
from sdlc_orchestrator.store import Store

from qtools import TOOL  # noqa: E402


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "tools").mkdir(exist_ok=True)
        (root / "tools" / "tool.py").write_text(TOOL, encoding="utf-8")
        self.store = Store.for_project(root)
        self.engine = Orchestrator(self.store)
        self.pid = self.engine.ensure_project(root, name="Portal")

    def plan(self, **plan) -> None:
        (self.root / "tools" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def checks(self, **checks) -> dict:
        specs = parse_manifest({"checks": checks})
        return q.sync_checks(self.engine, specs, actor="ana")

    def run(self, key: str, **kw) -> dict:
        return q.run_check(self.engine, self.root, self.pid, key, actor=kw.pop("actor", "ci"), **kw)

    def release(self, *stages: str) -> None:
        for s in stages:
            self.engine.release_stage(self.pid, s, "ana", exception_reason="setup")

    def state(self, ref: str) -> str:
        return next(t for t in self.engine.tasks(self.pid) if t["external_ref"] == ref)["state"]

    def events(self, type_: str) -> list[dict]:
        return [e for e in self.engine.events(self.pid, limit=1000) if e["type"] == type_]


@pytest.fixture
def qp(project):
    p = Project(project)
    yield p
    p.store.close()
