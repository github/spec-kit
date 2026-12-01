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
    _EVENT_HANDLER_READERS,
    _dispatcher_command,
    _parse_dispatcher_command,
    context_delivery_error,
    install_integration_events,
    resolve_and_run_event_command,
    resolve_events,
)
from specify_cli.integrations import INTEGRATION_REGISTRY, get_integration
from specify_cli.integrations._context import ADDITIONAL_CONTEXT_ENV
from specify_cli.integrations.base import IntegrationBase, supports_context_delivery
from tests.fixtures.context_delivery import FakeContextIntegration
from specify_cli.integrations.manifest import IntegrationManifest


@pytest.fixture
def installed(tmp_path, monkeypatch):
    integration = FakeContextIntegration()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    root = tmp_path / ".specify"
    root.mkdir()
    (root / "integration.json").write_text(
        json.dumps(
            {"default_integration": "fake-context", "installed_integrations": ["fake-context"]}
        ), encoding="utf-8"
    )
    manifest = IntegrationManifest("fake-context", tmp_path, version="test")
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        resolve_events("fake-context", integration.config, tmp_path, None),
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
    script.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    # An importable, stale specify_cli must not intercept this handler.
    stale = tmp_path / "specify_cli"
    stale.mkdir(exist_ok=True)
    (stale / "__init__.py").write_text("", encoding="utf-8")
    (stale / "events.py").write_text('raise RuntimeError("stale import")', encoding="utf-8")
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
        encoding="utf-8",
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONIOENCODING": "utf-8"},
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
    env["PYTHONIOENCODING"] = "utf-8"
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


def test_resolution_and_override(tmp_path, monkeypatch):
    monkeypatch.setitem(INTEGRATION_REGISTRY, "fake-context", FakeContextIntegration())
    assert resolve_events("claude", None, tmp_path, None) == {}
    assert resolve_events("fake-context", None, tmp_path, None) == {
        "session_start": [{"command": ADDITIONAL_CONTEXT_HANDLER}]
    }
    assert resolve_events("fake-context", None, tmp_path, {"events": "false"}) == {}
    override = tmp_path / ".specify/integration-events.yml"
    override.parent.mkdir()
    override.write_text("integrations:\n  fake-context:\n    events: {}\n", encoding="utf-8")
    assert resolve_events("fake-context", None, tmp_path, None) == {}
    override.write_text(
        f"integrations:\n  fake-context:\n    events:\n      session_start:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n", encoding="utf-8"
    )
    assert (
        resolve_events("fake-context", None, tmp_path, None)["session_start"][0]["command"]
        == ADDITIONAL_CONTEXT_HANDLER
    )


def test_registry_declarations_and_docs():
    for integration in INTEGRATION_REGISTRY.values():
        declared = integration.context_delivery_events
        assert isinstance(declared, (set, frozenset))
        assert declared <= CANONICAL_EVENTS
        assert all(supports_context_delivery(integration, event) for event in declared)
        if declared:
            assert (type(integration).installed_event_handlers is not IntegrationBase.installed_event_handlers
                    or getattr(integration, "events_format", None) in _EVENT_HANDLER_READERS)
    doc = (
        Path(__file__).resolve().parents[3] / "docs/workflow-steps/types.md"
    ).read_text(encoding="utf-8")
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
    assert supports_context_delivery(FakeContextIntegration(), "session_start")
    assert not supports_context_delivery(get_integration("claude"), "session_start")

    class InvalidDeclaration(FakeContextIntegration):
        context_delivery_events = ["session_start"]

    class InvalidMapping(FakeContextIntegration):
        CANONICAL_TO_NATIVE = {}

    class Suppressed(FakeContextIntegration):
        events_context_envelope = {"session_start": "suppress"}

    class Legacy(FakeContextIntegration):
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
    assert "specify integration upgrade fake-context" in context_delivery_error(
        installed, tmp_path
    )


def test_disabled_and_override_check(tmp_path, installed):
    state = tmp_path / ".specify/integration.json"
    state.write_text(
        json.dumps(
            {
                "default_integration": "fake-context",
                "installed_integrations": ["fake-context"],
                "integration_settings": {
                    "fake-context": {"parsed_options": {"events": "false"}}
                },
            }
        ), encoding="utf-8"
    )
    disabled = context_delivery_error(installed, tmp_path)
    assert "disabled" in disabled and "event configuration" in disabled
    assert "upgrade" not in disabled
    state.write_text(
        json.dumps(
            {"default_integration": "fake-context", "installed_integrations": ["fake-context"]}
        ), encoding="utf-8"
    )
    (tmp_path / ".specify/integration-events.yml").write_text(
        "integrations:\n  fake-context:\n    events: {}\n", encoding="utf-8"
    )
    override = context_delivery_error(installed, tmp_path)
    assert "override" in override and "event configuration" in override
    assert "upgrade" not in override


def test_fake_installs_one_native_handler_with_compatible_commands(
    tmp_path, installed
):
    native = json.loads((tmp_path / installed.events_config_file).read_text(encoding="utf-8"))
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
    class BadMapping(FakeContextIntegration):
        CANONICAL_TO_NATIVE = {}

    class Suppressed(FakeContextIntegration):
        events_context_envelope = {"session_start": "suppress"}

    class UnknownEnvelope(FakeContextIntegration):
        events_context_envelope = {"session_start": "additionalcontext"}

    class Legacy(FakeContextIntegration):
        def dispatch_command(self, command_name):
            pass

    for integration in (BadMapping(), Suppressed(), UnknownEnvelope()):
        assert not supports_context_delivery(integration, "session_start")
        error = context_delivery_error(integration, tmp_path)
        assert "contradicts" in error and "upgrade" not in error
    legacy_error = context_delivery_error(Legacy(), tmp_path)
    assert "does not accept" in legacy_error and "upgrade" not in legacy_error
    (tmp_path / ".specify/events.py").write_text("# stale dispatcher", encoding="utf-8")
    outdated = context_delivery_error(installed, tmp_path)
    assert "outdated" in outdated and "specify integration upgrade fake-context" in outdated
    (tmp_path / ".specify/integration.json").unlink()
    not_installed = context_delivery_error(installed, tmp_path)
    assert "not installed" in not_installed
    assert "specify integration install fake-context" in not_installed


def test_unreadable_state_has_repair_hint(tmp_path, installed):
    (tmp_path / ".specify/integration.json").write_text("{", encoding="utf-8")
    error = context_delivery_error(installed, tmp_path)
    assert "Fix or delete .specify/integration.json, then retry." in error


def test_modified_dispatcher_cannot_pass_by_containing_handler(tmp_path, installed):
    (tmp_path / ".specify/events.py").write_text(ADDITIONAL_CONTEXT_HANDLER, encoding="utf-8")
    assert "outdated" in context_delivery_error(installed, tmp_path)


@pytest.mark.parametrize("target", ["posix", "windows", "host"])
@pytest.mark.parametrize("handler", [ADDITIONAL_CONTEXT_HANDLER, "name with 'quotes' and spaces"])
def test_parse_dispatcher_command_round_trip(tmp_path, monkeypatch, target, handler):
    monkeypatch.setattr("specify_cli.events._resolve_interpreter", lambda root: ".venv dir/bin/python")
    integration = FakeContextIntegration()
    command = _dispatcher_command(integration, tmp_path, handler, "session_start", target_os=target)
    assert _parse_dispatcher_command(command, integration, tmp_path, target_os=target) == (
        handler,
        "session_start",
        "additionalContext",
    )
    assert _parse_dispatcher_command(command + " ; echo bad", integration, tmp_path, target_os=target) is None


def test_parse_dispatcher_plain_and_claude(tmp_path):
    integration = get_integration("claude")
    command = _dispatcher_command(integration, tmp_path, "handler name", "session_start")
    assert _parse_dispatcher_command(command, integration, tmp_path) == ("handler name", "session_start", None)
    assert _parse_dispatcher_command("not a dispatcher", integration, tmp_path) is None
    assert _parse_dispatcher_command("& 'broken", integration, tmp_path, target_os="windows") is None


def test_parse_dispatcher_rejects_wrong_interpreter_and_native_event(tmp_path):
    integration = FakeContextIntegration()
    posix_cmd = _dispatcher_command(integration, tmp_path, ADDITIONAL_CONTEXT_HANDLER, "session_start", target_os="posix")
    assert _parse_dispatcher_command(
        posix_cmd.replace("python3", "echo", 1), integration, tmp_path, target_os="posix"
    ) is None
    ps_cmd = _dispatcher_command(integration, tmp_path, ADDITIONAL_CONTEXT_HANDLER, "session_start", target_os="windows")
    assert _parse_dispatcher_command(
        ps_cmd.replace("'python'", "'echo'", 1), integration, tmp_path, target_os="windows"
    ) is None

    gemini = get_integration("gemini")
    gemini_cmd = _dispatcher_command(gemini, tmp_path, ADDITIONAL_CONTEXT_HANDLER, "session_start")
    assert _parse_dispatcher_command(gemini_cmd, gemini, tmp_path) == (
        ADDITIONAL_CONTEXT_HANDLER,
        "session_start",
        "hookSpecificOutput",
    )
    assert _parse_dispatcher_command(
        gemini_cmd.replace("SessionStart", "SessionEnd"), gemini, tmp_path
    ) is None
    assert _parse_dispatcher_command(
        gemini_cmd.removesuffix(" SessionStart"), gemini, tmp_path
    ) is None
    assert _parse_dispatcher_command(
        posix_cmd + " extra", integration, tmp_path, target_os="posix"
    ) is None
    assert _parse_dispatcher_command(
        posix_cmd.replace("python3", "python3", 1),
        gemini,
        tmp_path,
        target_os="posix",
    ) is None


@pytest.mark.parametrize("timeout", ["²", "9" * 5000])
def test_parse_dispatcher_rejects_invalid_timeout_without_raising(tmp_path, timeout):
    integration = FakeContextIntegration()
    command = _dispatcher_command(integration, tmp_path, "handler", "session_start", target_os="posix")
    command = command.replace(" 60 ", f" {timeout} ")
    assert _parse_dispatcher_command(command, integration, tmp_path, target_os="posix") is None


@pytest.mark.parametrize("envelope", [None, "plain", "hookSpecificOutput", "additionalContext", "additional_context", "hook_specific_output"])
def test_supports_context_delivery_accepts_supported_envelopes(envelope):
    class SupportedEnvelope(FakeContextIntegration):
        events_context_envelope = {} if envelope is None else {"session_start": envelope}

    assert supports_context_delivery(SupportedEnvelope(), "session_start")


@pytest.mark.parametrize("damage", ["wrong_event", "wrong_command", "wrong_envelope", "wrong_interpreter", "malformed", "unowned"])
def test_invalid_installed_native_handler_is_rejected(tmp_path, installed, damage):
    path = tmp_path / installed.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    entry = native["hooks"]["sessionStart"][0]
    if damage == "wrong_event":
        native["hooks"]["sessionEnd"] = native["hooks"].pop("sessionStart")
    elif damage == "wrong_command":
        for field in ("bash", "powershell"):
            entry[field] = entry[field].replace(ADDITIONAL_CONTEXT_HANDLER, "other-handler")
        native["elsewhere"] = ADDITIONAL_CONTEXT_HANDLER
    elif damage == "wrong_envelope":
        for field in ("bash", "powershell"):
            entry[field] = entry[field].replace("additionalContext", "plain")
    elif damage == "wrong_interpreter":
        entry["bash"] = entry["bash"].replace("python3", "echo", 1)
        entry["powershell"] = entry["powershell"].replace("'python'", "'echo'", 1)
    elif damage == "unowned":
        entry.pop("__speckit_event__")
    path.write_text("{" if damage == "malformed" else json.dumps(native), encoding="utf-8")
    error = context_delivery_error(installed, tmp_path)
    assert "outdated" in error and "specify integration upgrade fake-context" in error


def test_unreadable_handler_report_and_unknown_format(tmp_path, installed, monkeypatch):
    assert IntegrationBase.installed_event_handlers(installed, tmp_path) is None
    monkeypatch.setattr(installed, "installed_event_handlers", lambda root: None)
    error = context_delivery_error(installed, tmp_path)
    assert "cannot report installed handlers" in error
    assert "upgrade" not in error


def test_installed_handlers_must_be_a_list(tmp_path, installed, monkeypatch):
    monkeypatch.setattr(installed, "installed_event_handlers", lambda root: {"session_start": ADDITIONAL_CONTEXT_HANDLER})
    assert "outdated" in context_delivery_error(installed, tmp_path)


def test_dispatcher_crlf_matches_generated_template(tmp_path, installed):
    (tmp_path / ".specify/events.py").write_bytes(_EVENTS_DISPATCHER_TEMPLATE.replace("\n", "\r\n").encode("utf-8"))
    assert context_delivery_error(installed, tmp_path) is None


def test_default_handler_reader_dispatches_by_format(tmp_path, monkeypatch):
    integration = FakeContextIntegration()
    expected = {"session_start": [ADDITIONAL_CONTEXT_HANDLER]}
    seen = []

    def reader(adapter, root):
        seen.append((adapter, root))
        return expected

    monkeypatch.setitem(_EVENT_HANDLER_READERS, integration.events_format, reader)
    assert IntegrationBase.installed_event_handlers(integration, tmp_path) == expected
    assert seen == [(integration, tmp_path)]


def test_copilot_is_not_a_context_delivery_declarer(tmp_path):
    copilot = get_integration("copilot")
    assert resolve_events("copilot", copilot.config, tmp_path, None) == {}
    error = context_delivery_error(copilot, tmp_path)
    assert "not declared" in error
    assert "Supporting integrations: none" in error


def test_parse_dispatcher_with_project_venv_interpreter(tmp_path):
    interpreter = tmp_path / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    integration = FakeContextIntegration()
    command = _dispatcher_command(integration, tmp_path, "handler", "session_start")
    assert command.startswith(".venv/bin/python ")
    assert _parse_dispatcher_command(command, integration, tmp_path) == ("handler", "session_start", "additionalContext")
