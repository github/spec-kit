"""Shared fixtures for workflow command tests."""

from __future__ import annotations

import shutil
import sys
import tempfile
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def temp_dir():
    """Create a temporary directory for tests."""
    tmpdir = tempfile.mkdtemp()
    yield Path(tmpdir)
    shutil.rmtree(tmpdir, ignore_errors=(sys.platform == "win32"))


@pytest.fixture
def project_dir(temp_dir):
    """Create a mock Spec Kit project with workflow storage."""
    workflows_dir = temp_dir / ".specify" / "workflows"
    workflows_dir.mkdir(parents=True, exist_ok=True)
    return temp_dir


@pytest.fixture
def sample_workflow_yaml():
    """Return a valid minimal workflow YAML string."""
    return """
schema_version: "1.0"
workflow:
  id: "test-workflow"
  name: "Test Workflow"
  version: "1.0.0"
  description: "A test workflow"

inputs:
  spec:
    type: string
    required: true
  scope:
    type: string
    default: "full"

steps:
  - id: step-one
    command: speckit.specify
    input:
      args: "{{ inputs.spec }}"

  - id: step-two
    command: speckit.plan
    input:
      args: "{{ steps.step-one.output.command }}"
"""


@pytest.fixture
def reset_custom_functions():
    """Start and end with only built-in filters registered.

    The custom-filter table and synthetic function modules are process-global.
    """
    from specify_cli.workflows.function.loader import _unload_custom_functions

    _unload_custom_functions()
    try:
        yield
    finally:
        _unload_custom_functions()


@pytest.fixture
def step_package(project_dir, tmp_path, monkeypatch, reset_custom_functions):
    """Real step packages, isolated registries and fixture-owned user storage."""
    from specify_cli import workflows

    home = tmp_path / "home"
    home.mkdir()
    for name, path in {
        "HOME": home, "USERPROFILE": home,
        "XDG_CONFIG_HOME": home / ".config", "XDG_CACHE_HOME": home / ".cache",
        "XDG_DATA_HOME": home / ".local" / "share",
    }.items():
        monkeypatch.setenv(name, str(path))
    monkeypatch.chdir(project_dir)
    workflows._unload_custom_steps()

    def install(phase, body, *, fallback=False):
        directory = project_dir / ".specify" / "workflows" / "steps" / "broken"
        directory.mkdir(parents=True)
        (directory / "step.yml").write_text("step:\n  type_key: broken\n", encoding="utf-8")
        (directory / "helpers.py").write_text(
            "import errno\n\ndef fail():\n"
            + textwrap.indent(body, "    ") + "\n",
            encoding="utf-8",
        )
        source = (
            "print('STEP-IMPORT-DIAGNOSTIC')\n"
            "from .helpers import fail\n"
            "from specify_cli.workflows.base import StepBase, StepResult\n"
        )
        if phase == "import":
            source += "fail()\n"
        else:
            source += (
                "class RejectingMeta(type(StepBase)):\n"
                "    def __getattribute__(cls, name):\n"
                "        if name == 'type_key':\n"
                "            fail()\n"
                "        return super().__getattribute__(name)\n"
                "class AReject(StepBase, metaclass=RejectingMeta):\n"
                "    type_key = 'broken'\n"
                "    def execute(self, config, context):\n"
                "        return StepResult()\n"
            )
            if fallback:
                source += (
                    "class ZValid(StepBase):\n"
                    "    type_key = 'broken'\n"
                    "    def execute(self, config, context):\n"
                    "        return StepResult()\n"
                )
        (directory / "__init__.py").write_text(source, encoding="utf-8")

    try:
        yield install
    finally:
        workflows._unload_custom_steps()


@pytest.fixture(params=[
    ("import", "TypeError", "EMFILE", "cause", True),
    ("import", "RuntimeError", "ENFILE", "context", False),
    ("import", "RuntimeError", "EMFILE", "suppressed", True),
    ("discovery", "TypeError", "ENFILE", "cause", False),
    ("discovery", "RuntimeError", "EMFILE", "context", True),
    ("discovery", "TypeError", "EMFILE", "suppressed", False),
], ids=["import-cause-json", "import-context-text", "import-suppressed-json",
        "discovery-cause-text", "discovery-context-json", "discovery-suppressed-text"])
def wrapped_descriptor_case(request, step_package):
    phase, wrapper, error, link, json_mode = request.param
    message = f"plugin [bold]literal[/bold] {phase} {wrapper} {error} {link}"
    suffix = {"cause": " from exhausted", "context": "", "suppressed": " from None"}[link]

    def install():
        step_package(
            phase,
            f"try:\n    raise OSError(errno.{error}, 'descriptor limit')\n"
            f"except OSError as exhausted:\n    raise {wrapper}({message!r}){suffix}",
        )

    return SimpleNamespace(install=install, message=message, json_mode=json_mode)


@pytest.fixture
def exhaustion_workflow(project_dir, step_package):
    """A healthy shell sentinel, optionally preceded by a pausing gate."""
    import yaml
    from typer.testing import CliRunner
    from specify_cli import app

    marker = project_dir / "executed"
    script = project_dir / "sentinel.py"
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")

    def write(*, gated=False):
        steps = [{"id": "after", "type": "shell", "run": f'"{sys.executable}" "{script}"'}]
        if gated:
            steps.insert(0, {"id": "ask", "type": "gate", "message": "Review",
                             "options": ["approve", "reject"], "verdict_input": "verdict"})
        path = project_dir / "wf.yml"
        path.write_text(yaml.safe_dump({
            "schema_version": "1.0",
            "workflow": {"id": "exhaustion-wf", "name": "Exhaustion", "version": "1.0.0"},
            "inputs": {"verdict": {"type": "string", "default": ""}},
            "steps": steps,
        }), encoding="utf-8")
        return path

    def invoke(*args):
        return CliRunner().invoke(app, ["workflow", *args])

    def snapshot():
        root = project_dir / ".specify" / "workflows" / "runs"
        return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
                for p in root.rglob("*")}

    def assert_failure(result, case, run_id=None):
        import json

        assert result.exit_code == 1
        assert not marker.exists()
        assert isinstance(result.exception, SystemExit)
        assert "\x1b" not in result.output
        if case.json_mode:
            assert json.loads(result.stdout) == {
                "run_id": run_id, "workflow_id": None, "status": "failed",
                "current_step_id": None, "current_step_index": None, "error": case.message,
            }
            assert "STEP-IMPORT-DIAGNOSTIC" in result.stderr
        else:
            assert case.message in result.stdout

    return SimpleNamespace(write=write, invoke=invoke, marker=marker,
                           snapshot=snapshot, assert_failure=assert_failure)
