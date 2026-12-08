"""Check that context tests leave no fake integration in derived caches."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("test_name", [
    "test_expression_dispatch_and_prompt_unchanged",
    "test_missing_root_and_unsupported_fail_before_executable",
])
def test_context_test_restores_registry_and_caches(test_name):
    script = (
        "import sys, pytest\n"
        "rc = pytest.main(['-q', '-p', 'no:xdist', '--tb=short', sys.argv[1]])\n"
        "assert rc == 0, f'target test exited with {rc}'\n"
        "from specify_cli import AGENT_CONFIG\n"
        "from specify_cli.agents import CommandRegistrar\n"
        "from specify_cli.integrations import INTEGRATION_REGISTRY\n"
        "assert 'fake-context' not in INTEGRATION_REGISTRY\n"
        "assert 'fake-context' not in AGENT_CONFIG\n"
        "assert 'fake-context' not in CommandRegistrar.AGENT_CONFIGS\n"
        "rc = pytest.main(['-q', '-p', 'no:xdist', '--tb=short', sys.argv[2]])\n"
        "assert rc == 0, f'consistency test exited with {rc}'\n"
    )
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable, "-c", script,
            f"tests/workflows/test_command_additional_context.py::{test_name}",
            "tests/test_agent_config_consistency.py::TestAgentConfigConsistency::"
            "test_issue_template_agent_lists_match_runtime_integrations",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
