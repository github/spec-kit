"""Check that context tests leave no fake integration in derived caches."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("target_node_id", "agent_key"),
    [
        (
            "tests/workflows/test_command_additional_context.py::"
            "test_expression_dispatch_and_prompt_unchanged",
            "fake-context",
        ),
        (
            "tests/workflows/test_command_additional_context.py::"
            "test_missing_root_and_unsupported_fail_before_executable",
            "fake-context",
        ),
        (
            "tests/specify_cli/events/test_custom_events_format.py::"
            "test_refresh_integration_events_does_not_overwrite_dispatcher_when_custom_preflight_fails",
            "synthetic-custom",
        ),
        (
            "tests/specify_cli/integrations/test_command_switch.py::"
            "test_switch_already_installed_custom_events_skips_event_overwrite_preflight[installed-no-force]",
            "custom-switch-agent",
        ),
        (
            "tests/specify_cli/events/test_context_delivery.py::"
            "test_json_nested_native_matcher_filter_contract",
            "fake-nested",
        ),
    ],
)
def test_context_test_restores_registry_and_caches(target_node_id, agent_key):
    script = (
        "import sys, pytest\n"
        "rc = pytest.main(['-q', '-p', 'no:xdist', '--tb=short', sys.argv[1]])\n"
        "assert rc == 0, f'target test exited with {rc}'\n"
        "agent_key = sys.argv[2]\n"
        "from specify_cli import AGENT_CONFIG\n"
        "from specify_cli.agents import CommandRegistrar\n"
        "from specify_cli.integrations import INTEGRATION_REGISTRY\n"
        "assert agent_key not in INTEGRATION_REGISTRY\n"
        "assert agent_key not in AGENT_CONFIG\n"
        "assert agent_key not in CommandRegistrar.AGENT_CONFIGS\n"
        "rc = pytest.main(['-q', '-p', 'no:xdist', '--tb=short', sys.argv[3]])\n"
        "assert rc == 0, f'consistency test exited with {rc}'\n"
    )
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable, "-c", script,
            target_node_id,
            agent_key,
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
