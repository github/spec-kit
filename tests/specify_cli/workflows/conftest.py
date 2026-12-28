"""Shared fixtures for workflow command tests."""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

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
def package_workflow(project_dir):
    """Fan-out generates IDs like release:package:0, which contain a Rich emoji code."""
    path = project_dir / "release.yml"
    path.write_text(
        """\
schema_version: "1.0"
workflow: {id: release, name: Release, version: "1.0.0"}
inputs:
  verdict: {type: string, default: ""}
steps:
  - id: review
    type: gate
    message: "Release?"
    options: [approve, reject]
    verdict_input: verdict
  - id: release
    type: fan-out
    items: [linux, mac]
    step: {id: package, type: shell, run: "echo done"}
""",
        encoding="utf-8",
    )
    return path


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
    yield
    _unload_custom_functions()
