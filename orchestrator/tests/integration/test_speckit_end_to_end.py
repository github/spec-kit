"""End to end against the real ``specify`` CLI from this checkout.

The coding agent CLI is deliberately kept off PATH, so ``speckit.implement``
fails fast instead of starting a real agent session. That failure is the point:
Spec Kit reports the run as *completed* (``continue_on_error``), and only the
bridge evidence shows the implement step failed. The orchestrator must never
read task status from run status.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdlc_orchestrator import cli

pytestmark = pytest.mark.integration

SPECIFY = shutil.which("specify", path=str(Path(sys.executable).parent)) or shutil.which("specify")
if SPECIFY is None:
    pytest.skip("specify CLI not installed", allow_module_level=True)


@pytest.fixture
def isolated_path(monkeypatch, tmp_path):
    """PATH with only Python's bin dir and the system basics: no agent CLIs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("specify", "sdlc"):
        found = shutil.which(name, path=str(Path(sys.executable).parent))
        if found:
            (bin_dir / Path(found).name).symlink_to(found)
    system = ["/usr/bin", "/bin"] if os.name != "nt" else [os.environ.get("SystemRoot", r"C:\Windows")]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), *system]))
    for agent in ("claude", "copilot", "gemini"):
        assert shutil.which(agent) is None


@pytest.fixture
def speckit_project(tmp_path, isolated_path):
    root = tmp_path / "proj"
    root.mkdir()
    proc = subprocess.run(
        [SPECIFY, "init", "--here", "--integration", "claude", "--script", "sh",
         "--ignore-agent-tools", "--non-interactive", "--force"],
        cwd=root, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return root


def _sdlc(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX symlinks for PATH isolation")
def test_bridge_reports_a_failed_implement_inside_a_completed_run(speckit_project, capsys):
    proj = str(speckit_project)

    code, installed = _sdlc(capsys, "install-bridge", "--project", proj)
    assert code == 0 and installed == {"step": "installed", "workflow": "installed"}
    code, again = _sdlc(capsys, "install-bridge", "--project", proj)
    assert code == 0 and again == {"step": "updated", "workflow": "already_installed"}

    code, run = _sdlc(capsys, "run-task", "T001", "--project", proj)
    assert code == 0
    assert run["status"] == "completed"          # what Spec Kit says about the run

    code, ingested = _sdlc(capsys, "ingest", "--project", proj)
    assert code == 0 and ingested == {"read": 2, "new": 2, "problems": []}
    code, replay = _sdlc(capsys, "ingest", "--project", proj)
    assert replay["new"] == 0                    # idempotent

    inbox = speckit_project / ".specify" / "orchestrator" / "inbox" / f"{run['run_id']}.jsonl"
    finished = [json.loads(line) for line in inbox.read_text(encoding="utf-8").splitlines()][-1]
    assert finished["event"] == "task_finished" and finished["task_id"] == "T001"
    assert finished["evidence"]["implement"]["status"] == "failed"   # what actually happened
    assert finished["evidence"]["implement"]["exit_code"] != 0


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX symlinks for PATH isolation")
def test_engine_drives_a_real_task_and_refuses_to_trust_the_run(speckit_project, capsys):
    proj = str(speckit_project)
    feature = speckit_project / "specs" / "001-demo"
    feature.mkdir(parents=True)
    (feature / "tasks.md").write_text(
        "## Phase 1: Setup\n"
        "- [ ] T001 Create src/app.py\n"
        "- [X] T002 Add tests in tests/test_app.py\n", encoding="utf-8")

    assert _sdlc(capsys, "install-bridge", "--project", proj)[0] == 0
    assert _sdlc(capsys, "init", "--project", proj)[0] == 0
    code, loaded = _sdlc(capsys, "load-tasks", "001-demo", "--project", proj)
    assert code == 0 and loaded["created"] == ["T001", "T002"]

    code, refused = _sdlc(capsys, "release", "implementation", "--actor", "ana", "--project", proj)
    assert code == 2 and refused["error"]["code"] == "stage_gate_failed"
    code, _ = _sdlc(capsys, "release", "implementation", "--actor", "ana",
                    "--exception", "pilot without planning tasks", "--project", proj)
    assert code == 0

    validator = f'{sys.executable} -c "pass"'
    code, worked = _sdlc(capsys, "work", "--validate", validator, "--project", proj)
    assert code == 0
    (ran,) = worked["ran"]
    # Spec Kit's run completed, but the agent step failed: the task is retried, not completed.
    assert ran["ref"] == "T001" and ran["state"] == "ready" and ran["problem"] == "agent step failed"

    code, tasks = _sdlc(capsys, "tasks", "--project", proj)
    by_ref = {t["external_ref"]: t for t in tasks}
    assert by_ref["T001"]["attempt"] == 1
    # T002's ticked box is only a hint; the engine still has it waiting on T001.
    assert by_ref["T002"]["state"] == "pending" and by_ref["T002"]["claimed_done_hint"] == 1

    code, status = _sdlc(capsys, "status", "--project", proj)
    assert status["overall"]["percent"] == 0 and status["current_stage"] == "implementation"
    code, audit = _sdlc(capsys, "audit-verify", "--project", proj)
    assert audit == {"broken_at": None}


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX symlinks for PATH isolation")
def test_registry_discovers_speckit_integration_and_dispatches_through_it(speckit_project, capsys):
    proj = str(speckit_project)
    feature = speckit_project / "specs" / "001-demo"
    feature.mkdir(parents=True)
    (feature / "tasks.md").write_text("## Phase 1: Setup\n- [ ] T001 Create src/app.py\n", encoding="utf-8")
    for argv in (["install-bridge"], ["init"], ["load-tasks", "001-demo"],
                 ["release", "implementation", "--actor", "ana", "--exception", "pilot"]):
        assert _sdlc(capsys, *argv, "--project", proj)[0] == 0

    # Discovery: Spec Kit says `claude` is installed, so it becomes an agent.
    code, synced = _sdlc(capsys, "registry-sync", "--actor", "ana", "--project", proj)
    assert code == 0 and synced["agents_added"] == ["claude"]
    code, worked = _sdlc(capsys, "work", "--validate", f'{sys.executable} -c "pass"', "--project", proj)
    (ran,) = worked["ran"]
    assert worked["mode"] == "registry" and ran["agent"] == "claude"
    assert ran["state"] == "ready" and ran["problem"] == "agent step failed"
    code, logs = _sdlc(capsys, "logs", "T001", "--project", proj)
    assert logs["executions"][0]["log_path"].endswith("/log.jsonl")

    # Declaring the agent's CLI as a required tool makes it unhealthy here (it is
    # not on PATH), so the task is blocked instead of dispatched into a failure.
    manifest = speckit_project / ".specify" / "orchestrator" / "registry.toml"
    manifest.write_text('[agents.claude]\nrequires_tools = ["claude"]\n', encoding="utf-8")
    assert _sdlc(capsys, "registry-sync", "--actor", "ana", "--project", proj)[1]["unhealthy"] == ["claude"]
    code, tasks = _sdlc(capsys, "tasks", "--project", proj)
    assert tasks[0]["state"] == "blocked" and tasks[0]["reason"].startswith("no eligible agent")
    code, worked = _sdlc(capsys, "work", "--project", proj)
    assert worked["ran"] == []


def test_expected_errors_exit_2_with_a_code(tmp_path, capsys):
    code, payload = _sdlc(capsys, "features", "--project", str(tmp_path))
    assert code == 2 and payload["error"]["code"] == "not_a_speckit_project"
