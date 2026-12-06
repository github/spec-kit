"""Check that context tests leave no fake integration in derived caches."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("test_name", [
    "test_expression_dispatch_and_prompt_unchanged",
    "test_missing_root_and_unsupported_fail_before_executable",
])
def test_context_test_restores_registry_and_caches(tmp_path, test_name):
    probe = tmp_path / "test_cache_probe.py"
    probe.write_text(
        "from specify_cli import AGENT_CONFIG\n"
        "from specify_cli.agents import CommandRegistrar\n"
        "from specify_cli.integrations import INTEGRATION_REGISTRY\n"
        "\n"
        "def test_fake_context_is_removed():\n"
        "    assert 'fake-context' not in INTEGRATION_REGISTRY\n"
        "    assert 'fake-context' not in AGENT_CONFIG\n"
        "    assert 'fake-context' not in CommandRegistrar.AGENT_CONFIGS\n",
        encoding="utf-8",
    )
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q", "-p", "no:xdist", "--tb=short",
            f"tests/workflows/test_command_additional_context.py::{test_name}",
            str(probe),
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
