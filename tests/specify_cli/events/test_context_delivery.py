"""Context handler, capability, and installation contract."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from specify_cli.events import (
    ADDITIONAL_CONTEXT_HANDLER,
    CANONICAL_EVENTS,
    _EVENTS_DISPATCHER_TEMPLATE,
    context_delivery_error,
    install_integration_events,
    resolve_and_run_event_command,
    resolve_events,
)
from specify_cli.integrations import INTEGRATION_REGISTRY, get_integration
from specify_cli.integrations._context import ADDITIONAL_CONTEXT_ENV
from specify_cli.integrations.base import supports_context_delivery
from specify_cli.integrations.copilot import CopilotIntegration
from specify_cli.integrations.manifest import IntegrationManifest


@pytest.fixture
def installed(tmp_path):
    integration = CopilotIntegration()
    root = tmp_path / ".specify"
    root.mkdir()
    (root / "integration.json").write_text(
        json.dumps(
            {"default_integration": "copilot", "installed_integrations": ["copilot"]}
        )
    )
    manifest = IntegrationManifest("copilot", tmp_path, version="test")
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        resolve_events("copilot", integration.config, tmp_path, None),
    )
    return integration


@pytest.mark.parametrize(
    "envelope",
    [
        "plain",
        "additionalContext",
        "additional_context",
        "hookSpecificOutput",
        "hook_specific_output",
        "suppress",
    ],
)
@pytest.mark.parametrize("value", [None, "", "unique-context-α"])
def test_handler_both_paths(tmp_path, monkeypatch, capsys, envelope, value):
    if value is None:
        monkeypatch.delenv(ADDITIONAL_CONTEXT_ENV, raising=False)
    else:
        monkeypatch.setenv(ADDITIONAL_CONTEXT_ENV, value)
    assert (
        resolve_and_run_event_command(
            ADDITIONAL_CONTEXT_HANDLER,
            "session_start",
            "{}",
            tmp_path,
            envelope=envelope,
            native_event="SessionStart",
        )
        == 0
    )
    direct = capsys.readouterr().out
    script = tmp_path / "events.py"
    script.write_text(_EVENTS_DISPATCHER_TEMPLATE)
    # An importable, stale specify_cli must not intercept this handler.
    stale = tmp_path / "specify_cli"
    stale.mkdir(exist_ok=True)
    (stale / "__init__.py").write_text("")
    (stale / "events.py").write_text('raise RuntimeError("stale import")')
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            ADDITIONAL_CONTEXT_HANDLER,
            "session_start",
            "120",
            envelope,
            "SessionStart",
        ],
        input="{}",
        text=True,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == direct
    if value and envelope != "suppress":
        assert direct.count("unique-context") == 1
        if envelope != "plain":
            assert "unique-context-α" in json.dumps(
                json.loads(direct), ensure_ascii=False
            )
        else:
            assert direct == value
    else:
        assert direct == ""


@pytest.mark.parametrize("value", [None, "unique-context-α"])
def test_generated_context_handler_drains_piped_stdin(tmp_path, value):
    script = tmp_path / "events.py"
    script.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    env = dict(os.environ)
    env.pop(ADDITIONAL_CONTEXT_ENV, None)
    if value is not None:
        env[ADDITIONAL_CONTEXT_ENV] = value
    args = [
        sys.executable,
        str(script),
        ADDITIONAL_CONTEXT_HANDLER,
        "session_start",
        "120",
        "additionalContext",
    ]
    # The upper-bound payload exceeds the OS pipe buffer and exercises the
    # same cap as other generated-dispatcher commands.
    result = subprocess.run(
        args, input=b"x" * (1024 * 1024), capture_output=True, env=env, timeout=10
    )
    assert result.returncode == 0, result.stderr
    if value is None:
        assert result.stdout == b""
    else:
        assert json.loads(result.stdout) == {"additionalContext": value}
        assert result.stdout.count(b"unique-context") == 1

    oversized = subprocess.run(
        args, input=b"x" * (1024 * 1024 + 1), capture_output=True, env=env, timeout=10
    )
    assert oversized.returncode == 1
    assert oversized.stdout == b""
    assert b"stdin payload exceeds 1 MiB limit" in oversized.stderr


def test_resolution_and_override(tmp_path):
    assert resolve_events("claude", None, tmp_path, None) == {}
    assert resolve_events("copilot", None, tmp_path, None) == {
        "session_start": [{"command": ADDITIONAL_CONTEXT_HANDLER}]
    }
    assert resolve_events("copilot", None, tmp_path, {"events": "false"}) == {}
    override = tmp_path / ".specify/integration-events.yml"
    override.parent.mkdir()
    override.write_text("integrations:\n  copilot:\n    events: {}\n")
    assert resolve_events("copilot", None, tmp_path, None) == {}
    override.write_text(
        f"integrations:\n  copilot:\n    events:\n      session_start:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
    )
    assert (
        resolve_events("copilot", None, tmp_path, None)["session_start"][0]["command"]
        == ADDITIONAL_CONTEXT_HANDLER
    )


def test_registry_declarations_and_docs():
    for integration in INTEGRATION_REGISTRY.values():
        declared = integration.context_delivery_events
        assert isinstance(declared, (set, frozenset))
        assert declared <= CANONICAL_EVENTS
        assert all(supports_context_delivery(integration, event) for event in declared)
    doc = (
        Path(__file__).resolve().parents[3] / "docs/workflow-steps/types.md"
    ).read_text()
    table = doc.split("## Additional Context for Command Steps")[1].split(
        "## Prompt Steps"
    )[0]
    documented = {
        line.split("`")[1] for line in table.splitlines() if line.startswith("| `")
    }
    assert documented == {
        key
        for key, integration in INTEGRATION_REGISTRY.items()
        if supports_context_delivery(integration, "session_start")
    }


def test_predicate_negative_cases():
    assert supports_context_delivery(CopilotIntegration(), "session_start")
    assert not supports_context_delivery(get_integration("claude"), "session_start")

    class InvalidDeclaration(CopilotIntegration):
        context_delivery_events = ["session_start"]

    class InvalidMapping(CopilotIntegration):
        CANONICAL_TO_NATIVE = {}

    class Suppressed(CopilotIntegration):
        events_context_envelope = {"session_start": "suppress"}

    class Legacy(CopilotIntegration):
        def dispatch_command(self, command_name):
            pass

    for instance in (InvalidDeclaration(), InvalidMapping(), Suppressed(), Legacy()):
        assert not supports_context_delivery(instance, "session_start")


def test_installation_check(tmp_path, installed):
    assert context_delivery_error(installed, tmp_path) is None
    missing_root = context_delivery_error(installed, None)
    assert "project root" in missing_root and "upgrade" not in missing_root
    undeclared = context_delivery_error(get_integration("claude"), tmp_path)
    assert "not declared" in undeclared and "upgrade" not in undeclared
    native = tmp_path / installed.events_config_file
    native.unlink()
    assert "outdated" in context_delivery_error(installed, tmp_path)
    assert "specify integration upgrade copilot" in context_delivery_error(
        installed, tmp_path
    )


def test_disabled_and_override_check(tmp_path, installed):
    state = tmp_path / ".specify/integration.json"
    state.write_text(
        json.dumps(
            {
                "default_integration": "copilot",
                "installed_integrations": ["copilot"],
                "integration_settings": {
                    "copilot": {"parsed_options": {"events": "false"}}
                },
            }
        )
    )
    disabled = context_delivery_error(installed, tmp_path)
    assert "disabled" in disabled and "event configuration" in disabled
    assert "upgrade" not in disabled
    state.write_text(
        json.dumps(
            {"default_integration": "copilot", "installed_integrations": ["copilot"]}
        )
    )
    (tmp_path / ".specify/integration-events.yml").write_text(
        "integrations:\n  copilot:\n    events: {}\n"
    )
    override = context_delivery_error(installed, tmp_path)
    assert "override" in override and "event configuration" in override
    assert "upgrade" not in override


def test_copilot_installs_one_native_handler_with_compatible_commands(
    tmp_path, installed
):
    native = json.loads((tmp_path / installed.events_config_file).read_text())
    hooks = native["hooks"]["sessionStart"]
    assert len(hooks) == 1
    entry = hooks[0]
    for key in ("bash", "powershell"):
        assert entry[key].count(ADDITIONAL_CONTEXT_HANDLER) == 1
        assert "additionalContext" in entry[key]
    # The generated PowerShell command uses the PS 5.1 call operator and
    # single-quoted arguments; it does not depend on PowerShell 7 features.
    assert entry["powershell"].startswith("& 'python' ")
    assert f"'{ADDITIONAL_CONTEXT_HANDLER}'" in entry["powershell"]


def test_distinct_capability_reasons(tmp_path, installed):
    class BadMapping(CopilotIntegration):
        CANONICAL_TO_NATIVE = {}

    class Suppressed(CopilotIntegration):
        events_context_envelope = {"session_start": "suppress"}

    class Legacy(CopilotIntegration):
        def dispatch_command(self, command_name):
            pass

    for integration in (BadMapping(), Suppressed()):
        error = context_delivery_error(integration, tmp_path)
        assert "contradicts" in error and "upgrade" not in error
    legacy_error = context_delivery_error(Legacy(), tmp_path)
    assert "does not accept" in legacy_error and "upgrade" not in legacy_error
    (tmp_path / ".specify/events.py").write_text("# stale dispatcher")
    outdated = context_delivery_error(installed, tmp_path)
    assert "outdated" in outdated and "specify integration upgrade copilot" in outdated
    (tmp_path / ".specify/integration.json").unlink()
    not_installed = context_delivery_error(installed, tmp_path)
    assert "not installed" in not_installed
    assert "specify integration upgrade copilot" in not_installed
