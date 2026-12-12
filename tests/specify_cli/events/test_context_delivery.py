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
    EVENT_CONTEXT_ENVELOPES,
    InstalledEventHandler,
    _EVENTS_DISPATCHER_TEMPLATE,
    _EVENT_HANDLER_READERS,
    _dispatcher_command,
    _parse_dispatcher_command,
    context_delivery_error,
    install_integration_events,
    preflight_integration_events,
    resolve_and_run_event_command,
    resolve_events,
)
from specify_cli.file_helper import FileHelperError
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
        "injectSteps",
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
        if envelope == "injectSteps":
            assert json.loads(direct) == {"injectSteps": [{"systemMessage": {"systemMessage": value}}]}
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


@pytest.mark.parametrize("source", ["defaults", "extension", "override", "restricted_override", "both_restricted"])
@pytest.mark.parametrize("boundary", ["dispatch", "setup", "install"])
def test_duplicate_resolved_context_handlers_are_rejected_before_writes(tmp_path, installed, monkeypatch, source, boundary):
    if source == "defaults":
        monkeypatch.setattr(installed, "config", {
            **installed.config, "events": {"session_start": {"command": ADDITIONAL_CONTEXT_HANDLER}}
        })
    else:
        extension = tmp_path / ".specify/extensions/extra/extension.yml"
        extension.parent.mkdir(parents=True)
        extension.write_text(
            f"events:\n  session_start:\n    command: {ADDITIONAL_CONTEXT_HANDLER}\n",
            encoding="utf-8",
        )
    override = tmp_path / ".specify/integration-events.yml"
    if source in ("override", "restricted_override", "both_restricted"):
        matcher = "          matcher: resume\n" if source != "override" else ""
        second_matcher = "          matcher: compact\n" if source == "both_restricted" else ""
        override.write_text(
            "integrations:\n  fake-context:\n    events:\n      session_start:\n"
            f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
            f"{matcher}"
            f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
            f"{second_matcher}",
            encoding="utf-8",
        )
    native = tmp_path / installed.events_config_file
    dispatcher = tmp_path / ".specify/events.py"
    before = (native.read_bytes(), dispatcher.read_bytes())
    events = resolve_events(installed.key, installed.config, tmp_path, None)
    assert len(events["session_start"]) == 2

    if boundary == "dispatch":
        error = context_delivery_error(installed, tmp_path)
        assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
        assert "event configuration" in error and "upgrade" not in error
    else:
        with pytest.raises(ValueError, match="duplicate.*__speckit_additional_context__"):
            if boundary == "setup":
                preflight_integration_events(installed, tmp_path)
            else:
                install_integration_events(installed, tmp_path, IntegrationManifest(installed.key, tmp_path), events)
    assert (native.read_bytes(), dispatcher.read_bytes()) == before

    # An explicit valid override still replaces lower-priority duplicates.
    override.write_text(
        "integrations:\n  fake-context:\n    events:\n      session_start:\n"
        f"        command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    assert context_delivery_error(installed, tmp_path) is None
    assert len(preflight_integration_events(installed, tmp_path)["session_start"]) == 1
    assert preflight_integration_events(installed, tmp_path, {"events": "false"}) == {}


def test_ordinary_duplicate_handlers_remain_ordered_and_installed(tmp_path, installed):
    override = tmp_path / ".specify/integration-events.yml"
    override.write_text(
        "integrations:\n  fake-context:\n    events:\n      session_start:\n"
        "        - command: speckit.other\n"
        "          matcher: resume\n"
        "        - command: speckit.other\n"
        "          matcher: '*'\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    events = preflight_integration_events(installed, tmp_path)
    assert [entry["command"] for entry in events["session_start"]] == [
        "speckit.other", "speckit.other", ADDITIONAL_CONTEXT_HANDLER
    ]
    assert [entry.get("matcher") for entry in events["session_start"]] == ["resume", "*", None]
    install_integration_events(installed, tmp_path, IntegrationManifest(installed.key, tmp_path), events)
    assert installed.installed_event_handlers(tmp_path)["session_start"] == [
        InstalledEventHandler("speckit.other", True), InstalledEventHandler("speckit.other", True),
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
    ]
    assert context_delivery_error(installed, tmp_path) is None


def test_ordinary_duplicate_matchers_are_preserved_in_nested_native_config(tmp_path, monkeypatch):
    class NestedContext(FakeContextIntegration):
        key = "nested-context"
        CANONICAL_TO_NATIVE = {"session_start": "SessionStart"}
        events_format = "json-nested"
        events_config_file = ".nested/settings.json"

    integration = NestedContext()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    override = tmp_path / ".specify/integration-events.yml"
    override.parent.mkdir()
    override.write_text(
        "integrations:\n  nested-context:\n    events:\n      session_start:\n"
        "        - command: speckit.other\n          matcher: resume\n"
        "        - command: speckit.other\n          matcher: '*'\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    events = preflight_integration_events(integration, tmp_path)
    install_integration_events(integration, tmp_path, IntegrationManifest(integration.key, tmp_path), events)
    native = json.loads((tmp_path / integration.events_config_file).read_text(encoding="utf-8"))
    groups = {group["matcher"]: group["hooks"] for group in native["hooks"]["SessionStart"]}
    assert len(groups["resume"]) == 1 and "speckit.other" in groups["resume"][0]["command"]
    assert len(groups["*"]) == 2
    assert "speckit.other" in groups["*"][0]["command"]
    assert ADDITIONAL_CONTEXT_HANDLER in groups["*"][1]["command"]


def test_duplicate_installed_native_context_handlers_are_rejected(tmp_path, installed):
    path = tmp_path / installed.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    entries = native["hooks"]["sessionStart"]
    entries.append(dict(entries[0]))
    path.write_text(json.dumps(native), encoding="utf-8")
    assert installed.installed_event_handlers(tmp_path)["session_start"] == [
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True), InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
    ]
    before = path.read_bytes()
    error = context_delivery_error(installed, tmp_path)
    assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
    assert "native" in error and "specify integration upgrade fake-context" in error
    assert path.read_bytes() == before


def test_duplicate_installed_json_named_context_handlers_are_rejected(tmp_path, monkeypatch):
    class NamedContext(FakeContextIntegration):
        key = "named-context"
        events_format = "json-named"
        events_config_file = ".named/hooks.json"
        installed_event_handlers = IntegrationBase.installed_event_handlers

    integration = NamedContext()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    state = tmp_path / ".specify/integration.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"installed_integrations": [integration.key]}), encoding="utf-8")
    install_integration_events(
        integration, tmp_path, IntegrationManifest(integration.key, tmp_path),
        resolve_events(integration.key, integration.config, tmp_path, None),
    )
    assert context_delivery_error(integration, tmp_path) is None
    path = tmp_path / integration.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    entries = native["__speckit_event__"]["sessionStart"]
    # The shared reader inspects only its reserved definition, not user definitions.
    native["user_hook"] = {"sessionStart": [dict(entries[0])]}
    path.write_text(json.dumps(native), encoding="utf-8")
    assert context_delivery_error(integration, tmp_path) is None
    entries.append(dict(entries[0]))
    path.write_text(json.dumps(native), encoding="utf-8")
    assert integration.installed_event_handlers(tmp_path)["session_start"] == [
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True), InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
    ]
    error = context_delivery_error(integration, tmp_path)
    assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
    assert "native" in error and "specify integration upgrade named-context" in error


def test_event_context_envelopes_inventory():
    assert EVENT_CONTEXT_ENVELOPES == frozenset({
        "plain", "hookSpecificOutput", "additionalContext", "additional_context",
        "hook_specific_output", "injectSteps", "suppress",
    })
    assert isinstance(EVENT_CONTEXT_ENVELOPES, frozenset)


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


def test_dispatcher_symlink_is_not_trusted(tmp_path, installed):
    dispatcher = tmp_path / ".specify/events.py"
    external = tmp_path / "external.py"
    content = _EVENTS_DISPATCHER_TEMPLATE.encode("utf-8")
    external.write_bytes(content)
    dispatcher.unlink()
    try:
        dispatcher.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("File links are unavailable")

    error = context_delivery_error(installed, tmp_path)
    assert error is not None and "outdated" in error
    assert dispatcher.is_symlink()
    assert external.read_bytes() == content


def test_context_delivery_allows_linked_parent(tmp_path, monkeypatch):
    integration = FakeContextIntegration()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    project = tmp_path / "real" / "project"
    state_dir = project / ".specify"
    state_dir.mkdir(parents=True)
    (state_dir / "integration.json").write_text(
        json.dumps(
            {"default_integration": "fake-context", "installed_integrations": ["fake-context"]}
        ),
        encoding="utf-8",
    )
    alias = tmp_path / "parent-alias"
    try:
        alias.symlink_to(project.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Directory links are unavailable")
    linked_project = alias / "project"
    manifest = IntegrationManifest("fake-context", linked_project, version="test")
    install_integration_events(
        integration,
        linked_project,
        manifest,
        resolve_events("fake-context", integration.config, linked_project, None),
    )
    assert context_delivery_error(integration, linked_project) is None


@pytest.mark.parametrize("error", [RuntimeError, FileHelperError])
def test_dispatcher_read_policy_failures_are_reported(tmp_path, installed, monkeypatch, error):
    import specify_cli.events as events

    closed = []

    class FailingFiles:
        def __init__(self, root):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

        def read_bytes(self, path):
            raise error("unavailable")

    monkeypatch.setattr(events, "FileHelper", FailingFiles)
    result = context_delivery_error(installed, tmp_path)
    assert result is not None and "outdated" in result
    assert closed == [True]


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
    state_path = tmp_path / ".specify/integration.json"
    state_path.write_text("{", encoding="utf-8")
    error = context_delivery_error(installed, tmp_path)
    assert "invalid JSON" in error
    assert "Fix or delete .specify/integration.json, then retry." in error

    state_path.write_text("[]", encoding="utf-8")
    not_obj = context_delivery_error(installed, tmp_path)
    assert "JSON object" in not_obj
    assert "Fix or delete .specify/integration.json, then retry." in not_obj

    state_path.unlink()
    state_path.mkdir()
    os_error = context_delivery_error(installed, tmp_path)
    assert "cannot be read" in os_error
    assert "permissions" in os_error.lower()
    assert "delete" not in os_error.lower()


def test_newer_schema_state_recommends_upgrading_speckit(tmp_path, installed):
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"integration_state_schema": 99, "default_integration": "fake-context"}),
        encoding="utf-8",
    )
    error = context_delivery_error(installed, tmp_path)
    assert "unsupported schema 99" in error
    assert "supported schema: 1" in error
    assert "upgrade Spec Kit" in error
    assert "delete" not in error.lower()
    assert "fix or delete" not in error.lower()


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
    monkeypatch.setattr(installed, "events_format", "unknown-format")
    assert IntegrationBase.installed_event_handlers(installed, tmp_path) is None
    monkeypatch.setattr(installed, "installed_event_handlers", lambda root: None)
    error = context_delivery_error(installed, tmp_path)
    assert "cannot report installed handlers" in error
    assert "upgrade" not in error


def test_unreadable_registered_native_config_reports_repair(tmp_path, installed, monkeypatch):
    monkeypatch.setattr(type(installed), "installed_event_handlers", IntegrationBase.installed_event_handlers)
    monkeypatch.setitem(_EVENT_HANDLER_READERS, installed.events_format, lambda *_: None)

    error = context_delivery_error(installed, tmp_path)

    assert "native events config '.fake/hooks.json' could not be read" in error
    assert "Fix '.fake/hooks.json' or move it aside, then run 'specify integration upgrade fake-context'." in error


def test_installed_handlers_must_be_a_list(tmp_path, installed, monkeypatch):
    monkeypatch.setattr(installed, "installed_event_handlers", lambda root: {"session_start": ADDITIONAL_CONTEXT_HANDLER})
    assert "outdated" in context_delivery_error(installed, tmp_path)


@pytest.mark.parametrize("entry", [ADDITIONAL_CONTEXT_HANDLER, InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, "yes")])
def test_invalid_installed_handler_report_fails_closed(tmp_path, installed, monkeypatch, entry):
    monkeypatch.setattr(installed, "installed_event_handlers", lambda root: {"session_start": [entry]})
    error = context_delivery_error(installed, tmp_path)
    assert "invalid installed handler report" in error
    assert "Update the integration adapter" in error


def test_dispatcher_crlf_matches_generated_template(tmp_path, installed):
    (tmp_path / ".specify/events.py").write_bytes(_EVENTS_DISPATCHER_TEMPLATE.replace("\n", "\r\n").encode("utf-8"))
    assert context_delivery_error(installed, tmp_path) is None


def test_default_handler_reader_dispatches_by_format(tmp_path, monkeypatch):
    integration = FakeContextIntegration()
    expected = {"session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]}
    seen = []

    def reader(adapter, root):
        seen.append((adapter, root))
        return expected

    monkeypatch.setitem(_EVENT_HANDLER_READERS, integration.events_format, reader)
    assert IntegrationBase.installed_event_handlers(integration, tmp_path) == expected
    assert seen == [(integration, tmp_path)]


def test_copilot_is_a_context_delivery_declarer(tmp_path):
    copilot = get_integration("copilot")
    assert resolve_events("copilot", copilot.config, tmp_path, None) == {
        "session_start": [{"command": ADDITIONAL_CONTEXT_HANDLER}]
    }
    error = context_delivery_error(copilot, tmp_path)
    assert "not installed" in error
    assert "Supporting integrations: agy, copilot, pi" in error


def test_parse_dispatcher_with_project_venv_interpreter(tmp_path):
    interpreter = tmp_path / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    integration = FakeContextIntegration()
    command = _dispatcher_command(integration, tmp_path, "handler", "session_start")
    assert command.startswith(".venv/bin/python ")
    assert _parse_dispatcher_command(command, integration, tmp_path) == ("handler", "session_start", "additionalContext")


def test_override_restrictive_matcher_is_rejected(tmp_path, installed):
    override = tmp_path / ".specify/integration-events.yml"
    override.write_text(
        "integrations:\n"
        "  fake-context:\n"
        "    events:\n"
        "      session_start:\n"
        f"        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        "        matcher: resume\n",
        encoding="utf-8",
    )
    error = context_delivery_error(installed, tmp_path)
    assert "matcher" in error and "override" in error
    assert "Check event configuration." in error
    assert "upgrade" not in error

    override.write_text(
        "integrations:\n"
        "  fake-context:\n"
        "    events:\n"
        "      session_start:\n"
        "        - command: speckit.other\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        "          matcher: resume\n",
        encoding="utf-8",
    )
    mixed_restricted = context_delivery_error(installed, tmp_path)
    assert "matcher" in mixed_restricted and "override" in mixed_restricted
    assert "Check event configuration." in mixed_restricted
    assert "upgrade" not in mixed_restricted


@pytest.mark.parametrize("matcher_line", ["", '        matcher: ""\n', '        matcher: "*"\n'])
def test_override_unfiltered_matcher_is_accepted(tmp_path, installed, matcher_line):
    (tmp_path / ".specify/integration-events.yml").write_text(
        "integrations:\n"
        "  fake-context:\n"
        "    events:\n"
        "      session_start:\n"
        f"        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        f"{matcher_line}",
        encoding="utf-8",
    )
    assert context_delivery_error(installed, tmp_path) is None


def test_override_list_with_ordinary_filtered_handler_and_duplicate_context(tmp_path, installed):
    override = tmp_path / ".specify/integration-events.yml"
    override.write_text(
        "integrations:\n"
        "  fake-context:\n"
        "    events:\n"
        "      session_start:\n"
        "        - command: speckit.on-resume\n"
        "          matcher: resume\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    assert context_delivery_error(installed, tmp_path) is None

    override.write_text(
        "integrations:\n"
        "  fake-context:\n"
        "    events:\n"
        "      session_start:\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        "          matcher: resume\n"
        f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        '          matcher: "*"\n',
        encoding="utf-8",
    )
    error = context_delivery_error(installed, tmp_path)
    assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
    assert "event configuration" in error


def test_json_nested_native_matcher_filter_contract(tmp_path, monkeypatch):
    class FakeNestedContextIntegration(FakeContextIntegration):
        key = "fake-nested"
        CANONICAL_TO_NATIVE = {"session_start": "SessionStart"}
        events_config_file = ".fake-nested/settings.json"
        events_format = "json-nested"
        events_context_envelope = {"session_start": "hookSpecificOutput"}

        def installed_event_handlers(self, project_root):
            try:
                native = json.loads((project_root / self.events_config_file).read_text(encoding="utf-8"))
                groups = native["hooks"]["SessionStart"]
                if not isinstance(groups, list):
                    return {}
                handlers = []
                for group in groups:
                    if not isinstance(group, dict):
                        continue
                    inner = group.get("hooks")
                    if not isinstance(inner, list):
                        continue
                    for entry in inner:
                        if not isinstance(entry, dict) or entry.get("__speckit_event__") is not True:
                            continue
                        command = entry.get("command")
                        if not isinstance(command, str):
                            continue
                        parsed = _parse_dispatcher_command(command, self, project_root)
                        if parsed and parsed[1:] == ("session_start", "hookSpecificOutput"):
                            handlers.append(InstalledEventHandler(parsed[0], group.get("matcher") in (None, "", "*")))
                return {"session_start": handlers}
            except (OSError, UnicodeError, ValueError, KeyError, TypeError):
                return {}

    nested = FakeNestedContextIntegration()
    monkeypatch.setitem(INTEGRATION_REGISTRY, nested.key, nested)
    root = tmp_path / ".specify"
    root.mkdir()
    (root / "integration.json").write_text(
        json.dumps({"default_integration": nested.key, "installed_integrations": [nested.key]}),
        encoding="utf-8",
    )
    manifest = IntegrationManifest(nested.key, tmp_path, version="test")
    install_integration_events(
        nested,
        tmp_path,
        manifest,
        resolve_events(nested.key, nested.config, tmp_path, None),
    )

    config_path = tmp_path / nested.events_config_file
    native = json.loads(config_path.read_text(encoding="utf-8"))
    assert native["hooks"]["SessionStart"][0]["matcher"] == "*"
    assert nested.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(nested, tmp_path) is None

    group = native["hooks"]["SessionStart"][0]
    native["hooks"]["SessionStart"].append({**group, "matcher": "resume"})
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert nested.installed_event_handlers(tmp_path) == {"session_start": [
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, False),
    ]}
    error = context_delivery_error(nested, tmp_path)
    assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
    assert "native" in error and f"specify integration upgrade {nested.key}" in error

    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep

    monkeypatch.setattr(
        "specify_cli.workflows.step.command.dispatch_which",
        lambda _: pytest.fail("duplicate hooks must fail before executable lookup"),
    )
    result = CommandStep().execute(
        {"id": "ask", "command": "speckit.plan", "additional_context": "secret"},
        StepContext(default_integration=nested.key, project_root=str(tmp_path)),
    )
    assert result.status == StepStatus.FAILED
    assert "duplicate" in result.error and ADDITIONAL_CONTEXT_HANDLER in result.error
    assert "secret" not in result.error
    native["hooks"]["SessionStart"][1]["matcher"] = "*"
    config_path.write_text(json.dumps(native), encoding="utf-8")
    error = context_delivery_error(nested, tmp_path)
    assert "duplicate" in error and ADDITIONAL_CONTEXT_HANDLER in error
    assert "native" in error and "upgrade" in error
    native["hooks"]["SessionStart"][0]["matcher"] = "resume"
    native["hooks"]["SessionStart"][1]["matcher"] = "compact"
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert "duplicate" in context_delivery_error(nested, tmp_path)
    native["hooks"]["SessionStart"].pop()

    native["hooks"]["SessionStart"][0]["matcher"] = "resume"
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert nested.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, False)]
    }
    error = context_delivery_error(nested, tmp_path)
    assert "outdated" in error and f"specify integration upgrade {nested.key}" in error

    native["hooks"]["SessionStart"][0]["matcher"] = ""
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert nested.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(nested, tmp_path) is None

    native["hooks"]["SessionStart"][0].pop("matcher")
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert nested.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(nested, tmp_path) is None

    ordinary = dict(group["hooks"][0])
    ordinary["command"] = ordinary["command"].replace(ADDITIONAL_CONTEXT_HANDLER, "speckit.other")
    native["hooks"]["SessionStart"].extend([
        {"matcher": "resume", "hooks": [ordinary]},
        {"matcher": "*", "hooks": [ordinary]},
    ])
    config_path.write_text(json.dumps(native), encoding="utf-8")
    assert nested.installed_event_handlers(tmp_path) == {"session_start": [
        InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True),
        InstalledEventHandler("speckit.other", False),
        InstalledEventHandler("speckit.other", True),
    ]}
    assert context_delivery_error(nested, tmp_path) is None


@pytest.mark.parametrize("package,envelope", [("stale", "injectSteps"), ("stale", "plain"), ("current", "injectSteps")])
def test_dispatcher_delegates_only_for_supported_envelope(tmp_path, package, envelope):
    root = tmp_path / "project"
    specify = root / ".specify"
    specify.mkdir(parents=True)
    dispatcher = specify / "events.py"
    dispatcher.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    marker = tmp_path / "delegated"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    args = [str(dispatcher), "speckit.plan", "session_start", "60", envelope]
    if package == "stale":
        # Stale package passes confinement, lacks EVENT_CONTEXT_ENVELOPES, and
        # resolves a bundled command absent from .specify/templates/commands/.
        fake = tmp_path / "fake/specify_cli"
        fake.mkdir(parents=True)
        (fake / "__init__.py").write_text("", encoding="utf-8")
        (fake / "events.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "EVENT_SCRIPT_PATH_CONFINEMENT = True\n"
            "def resolve_and_run_event_command(cmd, ev, payload, root, *, timeout=120, envelope='plain', native_event=''):\n"
            f"    Path({str(marker)!r}).write_text(json.dumps({{'envelope': envelope}}), encoding='utf-8')\n"
            "    if envelope == 'plain':\n"
            "        print('unique-context-α', end='')\n"
            "    return 0\n",
            encoding="utf-8",
        )
        env["PYTHONPATH"] = str(fake.parent)
        command = [sys.executable, *args]
    else:
        template = specify / "templates/commands/boot.md"
        template.parent.mkdir(parents=True)
        template.write_text("---\nscripts:\n  py: scripts/boot.py\n---\n", encoding="utf-8")
        script = specify / "scripts/boot.py"
        script.parent.mkdir()
        script.write_text("print('unique-context-α', end='')\n", encoding="utf-8")
        args = [str(dispatcher), "speckit.boot", "session_start", "60", envelope]
        wrapper = (
            "import runpy, sys\nfrom pathlib import Path\nimport specify_cli.events as events\n"
            "original = events.resolve_and_run_event_command\n"
            "def delegate(*a, **kw):\n"
            f"    Path({str(marker)!r}).write_text('yes', encoding='utf-8')\n"
            "    return original(*a, **kw)\n"
            "events.resolve_and_run_event_command = delegate\n"
            "sys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        command = [sys.executable, "-c", wrapper, *args]
    result = subprocess.run(command, input="{}", capture_output=True, encoding="utf-8", env=env, cwd=root)
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    if package == "stale":
        assert json.loads(marker.read_text(encoding="utf-8"))["envelope"] == "plain"
    if envelope == "injectSteps":
        assert json.loads(result.stdout) == {"injectSteps": [{"systemMessage": {"systemMessage": "unique-context-α"}}]}
        assert result.stdout.count("unique-context") == 1
    else:
        assert result.stdout == "unique-context-α"


def test_dispatcher_stale_package_preserves_exit_code_and_empty_stdout(tmp_path):
    root = tmp_path / "project"
    specify = root / ".specify"
    specify.mkdir(parents=True)
    dispatcher = specify / "events.py"
    dispatcher.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    fake = tmp_path / "fake/specify_cli"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text("", encoding="utf-8")
    (fake / "events.py").write_text(
        "import sys\nEVENT_SCRIPT_PATH_CONFINEMENT = True\n"
        "def resolve_and_run_event_command(*a, **kw):\n"
        "    sys.stderr.write('handler failed\\n')\n"
        "    return 3\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(fake.parent), "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, str(dispatcher), "speckit.plan", "session_start", "60", "injectSteps"],
        input="{}",
        capture_output=True,
        encoding="utf-8",
        env=env,
        cwd=root,
    )
    assert result.returncode == 3
    assert result.stdout == ""
    assert "handler failed" in result.stderr


@pytest.mark.parametrize(
    "event_name",
    ["stop", "pre_tool_use", "post_tool_use", "session_end", "user_prompt_submit"],
)
def test_context_handler_ignores_non_session_start_events(tmp_path, monkeypatch, capsys, event_name):
    monkeypatch.setenv(ADDITIONAL_CONTEXT_ENV, "unique-context-α")
    assert (
        resolve_and_run_event_command(
            ADDITIONAL_CONTEXT_HANDLER,
            event_name,
            "{}",
            tmp_path,
            envelope="additionalContext",
            native_event="Stop",
        )
        == 0
    )
    assert capsys.readouterr().out == ""

    script = tmp_path / "events.py"
    script.write_text(_EVENTS_DISPATCHER_TEMPLATE, encoding="utf-8")
    # Ensure stale specify_cli does not intercept and fallback does not run.
    stale = tmp_path / "specify_cli"
    stale.mkdir(exist_ok=True)
    (stale / "__init__.py").write_text("", encoding="utf-8")
    (stale / "events.py").write_text('raise RuntimeError("stale import")', encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            ADDITIONAL_CONTEXT_HANDLER,
            event_name,
            "120",
            "additionalContext",
            "Stop",
        ],
        input="{}",
        encoding="utf-8",
        capture_output=True,
        env={**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONIOENCODING": "utf-8"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("layout", ["stop_only", "session_start_and_stop", "extension_stop", "defaults_stop"])
@pytest.mark.parametrize("boundary", ["dispatch", "setup", "install"])
def test_non_session_start_resolved_context_handler_is_rejected_before_writes(
    tmp_path, monkeypatch, layout, boundary
):
    class StopCapableContext(FakeContextIntegration):
        key = "stop-context"
        CANONICAL_TO_NATIVE = {"session_start": "sessionStart", "stop": "agentStop"}
        events_config_file = ".stop-context/hooks.json"

    integration = StopCapableContext()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    state_dir = tmp_path / ".specify"
    state_dir.mkdir()
    (state_dir / "integration.json").write_text(
        json.dumps(
            {"default_integration": integration.key, "installed_integrations": [integration.key]}
        ),
        encoding="utf-8",
    )
    install_integration_events(
        integration,
        tmp_path,
        IntegrationManifest(integration.key, tmp_path, version="test"),
        resolve_events(integration.key, integration.config, tmp_path, None),
    )

    if layout == "defaults_stop":
        monkeypatch.setattr(
            integration,
            "config",
            {**integration.config, "events": {"stop": {"command": ADDITIONAL_CONTEXT_HANDLER}}},
        )
    elif layout == "extension_stop":
        ext = tmp_path / ".specify/extensions/extra/extension.yml"
        ext.parent.mkdir(parents=True)
        ext.write_text(
            f"events:\n  stop:\n    command: {ADDITIONAL_CONTEXT_HANDLER}\n",
            encoding="utf-8",
        )
    else:
        override = tmp_path / ".specify/integration-events.yml"
        session_block = (
            f"      session_start:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
            if layout == "session_start_and_stop"
            else ""
        )
        override.write_text(
            f"integrations:\n  {integration.key}:\n    events:\n"
            f"{session_block}"
            f"      stop:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n",
            encoding="utf-8",
        )

    native = tmp_path / integration.events_config_file
    dispatcher = tmp_path / ".specify/events.py"
    before = (native.read_bytes(), dispatcher.read_bytes())
    events = resolve_events(integration.key, integration.config, tmp_path, None)
    assert any(h.get("command") == ADDITIONAL_CONTEXT_HANDLER for h in events.get("stop", []))

    if boundary == "dispatch":
        error = context_delivery_error(integration, tmp_path)
        assert error is not None
        assert ADDITIONAL_CONTEXT_HANDLER in error
        assert "session_start" in error and "stop" in error
        assert "event configuration" in error and "upgrade" not in error
    else:
        with pytest.raises(ValueError, match=r"__speckit_additional_context__.*session_start.*stop"):
            if boundary == "setup":
                preflight_integration_events(integration, tmp_path)
            else:
                install_integration_events(
                    integration, tmp_path, IntegrationManifest(integration.key, tmp_path), events
                )
    assert (native.read_bytes(), dispatcher.read_bytes()) == before


def test_non_session_start_context_handler_rejected_even_when_event_unsupported(tmp_path, installed):
    override = tmp_path / ".specify/integration-events.yml"
    override.write_text(
        "integrations:\n  fake-context:\n    events:\n"
        f"      session_start:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        f"      stop:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    events = resolve_events(installed.key, installed.config, tmp_path, None)
    with pytest.raises(ValueError, match=r"__speckit_additional_context__.*session_start.*stop"):
        preflight_integration_events(installed, tmp_path)
    with pytest.raises(ValueError, match=r"__speckit_additional_context__.*session_start.*stop"):
        install_integration_events(installed, tmp_path, IntegrationManifest(installed.key, tmp_path), events)
    error = context_delivery_error(installed, tmp_path)
    assert error is not None and ADDITIONAL_CONTEXT_HANDLER in error and "stop" in error


def test_installed_native_non_session_start_context_handler_is_rejected(tmp_path, monkeypatch):
    class NamedStopContext(FakeContextIntegration):
        key = "named-stop-context"
        CANONICAL_TO_NATIVE = {"session_start": "sessionStart", "stop": "agentStop"}
        events_format = "json-named"
        events_config_file = ".named-stop/hooks.json"
        installed_event_handlers = IntegrationBase.installed_event_handlers

    integration = NamedStopContext()
    monkeypatch.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    state = tmp_path / ".specify/integration.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"installed_integrations": [integration.key]}), encoding="utf-8")
    install_integration_events(
        integration,
        tmp_path,
        IntegrationManifest(integration.key, tmp_path),
        resolve_events(integration.key, integration.config, tmp_path, None),
    )
    assert context_delivery_error(integration, tmp_path) is None

    path = tmp_path / integration.events_config_file
    native = json.loads(path.read_text(encoding="utf-8"))
    stop_cmd = _dispatcher_command(integration, tmp_path, ADDITIONAL_CONTEXT_HANDLER, "stop")
    native["__speckit_event__"]["agentStop"] = [
        {"type": "command", "command": stop_cmd, "timeout": 65}
    ]
    path.write_text(json.dumps(native), encoding="utf-8")

    handlers = integration.installed_event_handlers(tmp_path)
    assert handlers["stop"] == [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    before = path.read_bytes()
    error = context_delivery_error(integration, tmp_path)
    assert error is not None
    assert ADDITIONAL_CONTEXT_HANDLER in error
    assert "stop" in error
    assert f"specify integration upgrade {integration.key}" in error
    assert path.read_bytes() == before


def test_invalid_installed_handler_report_on_other_event_fails_closed(tmp_path, installed, monkeypatch):
    monkeypatch.setattr(
        installed,
        "installed_event_handlers",
        lambda root: {
            "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)],
            "stop": ["not-a-handler"],
        },
    )
    error = context_delivery_error(installed, tmp_path)
    assert error is not None
    assert "invalid installed handler report" in error
    assert "Update the integration adapter" in error


@pytest.mark.parametrize(
    ("raw_options", "expected_detail"),
    [
        ('--events "false', "No closing quotation"),
        ("--bogus", "Unknown integration option '--bogus'"),
        ("--events", "Option '--events' requires a value"),
    ],
)
def test_malformed_saved_options_return_repair_hint_without_exiting(
    tmp_path, installed, capsys, raw_options, expected_detail
):
    state = tmp_path / ".specify/integration.json"
    state.write_text(
        json.dumps(
            {
                "default_integration": "fake-context",
                "installed_integrations": ["fake-context"],
                "integration_settings": {
                    "fake-context": {"raw_options": raw_options},
                },
            }
        ),
        encoding="utf-8",
    )
    error = context_delivery_error(installed, tmp_path)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert error is not None
    assert "saved integration options" in error
    assert expected_detail in error
    assert ".specify/integration.json" in error
    assert "specify integration upgrade fake-context" in error


def test_cli_parse_integration_options_still_prints_and_exits(capsys):
    import typer
    from specify_cli.integrations._helpers import _parse_integration_options

    integration = FakeContextIntegration()
    for bad_input, expected in (
        ('--events "false', "Error: Could not parse integration options: No closing quotation."),
        ("--bogus", "Error: Unknown integration option '--bogus'."),
        ("--events", "Error: Option '--events' requires a value."),
    ):
        with pytest.raises(typer.Exit) as excinfo:
            _parse_integration_options(integration, bad_input)
        assert excinfo.value.exit_code == 1
        assert expected in capsys.readouterr().out
