"""Per-environment secrets (SDLC_<ENV>_*) never reach agents, checks, builds or Spec Kit (audit finding)."""

from __future__ import annotations

import json
import shlex
import sys

from sdlc_orchestrator.engine import Claim
from sdlc_orchestrator.envsafe import safe_environ
from sdlc_orchestrator.speckit.runner import SpecifyCli
from sdlc_orchestrator.worker import CommandValidator, _task_env

PY = shlex.quote(sys.executable)
DUMP = "import json, os; print(json.dumps(sorted(k for k in os.environ if k.startswith('SDLC_'))))"


def _scoped(monkeypatch):
    monkeypatch.setenv("SDLC_PROD_DATABASE_URL", "prod-secret")
    monkeypatch.setenv("sdlc_staging_token", "staging-secret")
    monkeypatch.setenv("SDLC_SPECIFY_BIN", "specify")              # not scoped: kept


def test_safe_environ_drops_every_environment_scope(monkeypatch):
    _scoped(monkeypatch)
    env = safe_environ({"EXTRA": "1"})
    assert "SDLC_PROD_DATABASE_URL" not in env and "sdlc_staging_token" not in env
    assert env["SDLC_SPECIFY_BIN"] == "specify" and env["EXTRA"] == "1"


def test_agent_commands_and_validators_do_not_see_scoped_secrets(monkeypatch, tmp_path):
    _scoped(monkeypatch)
    claim = Claim("tsk_1", "T001", "t", "implementation", None, None, "exe_1", 1, "x")
    assert not any(k.upper().startswith("SDLC_PROD_") for k in _task_env(claim))
    leak = "import os, sys; sys.exit(any(k.upper().startswith('SDLC_PROD_') for k in os.environ))"
    check = CommandValidator.parse(f"{PY} -c {shlex.quote(leak)}")
    assert check.run(tmp_path, claim).passed


def test_specify_cli_gets_the_scrubbed_environment(monkeypatch, tmp_path):
    _scoped(monkeypatch)
    probe = tmp_path / "specify"
    probe.write_text(f"#!{sys.executable}\n{DUMP}\n")
    probe.chmod(0o755)
    code, out, _ = SpecifyCli(executable=str(probe)).call(tmp_path, [])
    assert code == 0 and "SDLC_PROD_DATABASE_URL" not in json.loads(out)
