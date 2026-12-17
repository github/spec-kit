"""Named native event definitions, config-dir paths, and injectSteps envelope."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest

from specify_cli.events import (
    ADDITIONAL_CONTEXT_HANDLER,
    InstalledEventHandler,
    _SPECKIT_MARKER,
    _dispatcher_command,
    _parse_dispatcher_command,
    context_delivery_error,
    install_integration_events,
    refresh_integration_events,
    remove_integration_events,
    resolve_events,
)
from specify_cli.integrations import INTEGRATION_REGISTRY
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.manifest import IntegrationManifest


class FakeNamedIntegration(IntegrationBase):
    key: ClassVar[str] = "fake-named"
    CANONICAL_TO_NATIVE = {"session_start": "SessionStart"}
    events_config_file = ".agents/hooks.json"
    events_format = "json-named"
    events_cwd_is_config_dir = True
    events_context_envelope = {"session_start": "injectSteps"}
    context_delivery_events = frozenset({"session_start"})
    config: ClassVar[dict] = {
        "name": "Fake Named",
        "folder": ".agents/",
        "commands_subdir": "skills",
        "install_url": "https://example.com",
        "requires_cli": False,
    }
    registrar_config: ClassVar[dict] = {
        "dir": ".agents/skills",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": "/SKILL.md",
    }

    def build_exec_args(self, prompt, **kwargs):
        return [self.key, "-p", prompt]

    def setup(self, project_root, manifest, parsed_options=None, **opts):
        return []

    def teardown(self, project_root, manifest, *, force=False):
        remove_integration_events(self, project_root, manifest, force=force)
        return [], []


@pytest.fixture(autouse=True)
def _register_fake_named():
    from specify_cli.integrations.installer import _refresh_configs

    with pytest.MonkeyPatch.context() as registry:
        registry.setitem(INTEGRATION_REGISTRY, "fake-named", FakeNamedIntegration())
        yield
    _refresh_configs()


def test_named_merge_replaces_owned_definition_preserving_user_definitions(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    user = {
        "SessionStart": [{"type": "command", "command": "user", "timeout": 9}],
        "enabled": False,
    }
    path.write_text(json.dumps({"user": user, _SPECKIT_MARKER: {"OldEvent": []}}), encoding="utf-8")
    events = {
        "session_start": [
            {"command": "speckit.first", "timeout": 13},
            {"command": "speckit.second"},
        ]
    }
    install_integration_events(integration, tmp_path, manifest, events)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["user"] == user
    assert set(data) == {"user", _SPECKIT_MARKER}
    handlers = data[_SPECKIT_MARKER]["SessionStart"]
    assert len(handlers) == 2
    for handler, command, timeout in zip(
        handlers, ("speckit.first", "speckit.second"), (18, 65)
    ):
        assert set(handler) == {"type", "command", "timeout"}
        assert handler["type"] == "command" and handler["timeout"] == timeout
        args = shlex.split(handler["command"])
        assert args[1:] == [
            "../.specify/events.py",
            command,
            "session_start",
            str(timeout - 5),
            "injectSteps",
        ]
    install_integration_events(
        integration, tmp_path, manifest, {"session_start": [events["session_start"][1]]}
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data[_SPECKIT_MARKER]["SessionStart"]) == 1
    remove_integration_events(integration, tmp_path, manifest, force=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"user": user}


@pytest.mark.parametrize("operation", ["remove", "disabled"])
@pytest.mark.parametrize("user_file", [False, True])
def test_named_removal_prunes_only_empty_parents(tmp_path, operation, user_file):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    path = tmp_path / ".agents/hooks.json"
    assert path.is_file()
    if user_file:
        (tmp_path / ".agents/other").write_text("user", encoding="utf-8")
    if operation == "remove":
        integration.teardown(tmp_path, manifest, force=True)
    else:
        install_integration_events(
            integration,
            tmp_path,
            manifest,
            resolve_events("fake-named", None, tmp_path, {"events": "false"}),
        )
    assert not path.exists()
    assert (tmp_path / ".agents").exists() is user_file
    assert not (tmp_path / ".specify/events.py").exists()


def test_unsupported_events_are_not_rendered(tmp_path, capsys):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        {
            "session_start": [{"command": "speckit.start"}],
            "post_tool_use": [{"command": "speckit.other"}],
        },
    )
    data = json.loads((tmp_path / ".agents/hooks.json").read_text(encoding="utf-8"))
    assert list(data[_SPECKIT_MARKER]) == ["SessionStart"]
    assert "does not support 'post_tool_use'" in capsys.readouterr().err


def test_named_malformed_and_unowned_files_are_not_clobbered(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    path = tmp_path / ".agents/hooks.json"
    path.parent.mkdir()
    for original in ("{ invalid json", '{"user": {}}'):
        path.write_text(original, encoding="utf-8")
        remove_integration_events(integration, tmp_path, manifest, force=True)
        assert path.read_text(encoding="utf-8") == original
    path.write_text("{ invalid json", encoding="utf-8")
    install_integration_events(
        integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    assert path.read_text(encoding="utf-8") == "{ invalid json"
    integration.teardown(tmp_path, manifest, force=True)
    assert path.read_text(encoding="utf-8") == "{ invalid json"


def test_named_refresh_and_delivery_check(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    manifest.save()
    state = tmp_path / ".specify/integration.json"
    state.write_text(
        json.dumps({"default_integration": "fake-named", "installed_integrations": ["fake-named"]}),
        encoding="utf-8",
    )
    assert context_delivery_error(integration, tmp_path) is None
    path = tmp_path / ".agents/hooks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["user"] = {"SessionStart": [{"command": "keep"}]}
    data[_SPECKIT_MARKER]["Stale"] = []
    path.write_text(json.dumps(data), encoding="utf-8")
    refresh_integration_events(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["user"] == {"SessionStart": [{"command": "keep"}]}
    assert list(data[_SPECKIT_MARKER]) == ["SessionStart"]
    assert (
        ADDITIONAL_CONTEXT_HANDLER
        in data[_SPECKIT_MARKER]["SessionStart"][0]["command"]
    )
    state.write_text(
        json.dumps(
            {
                "default_integration": "fake-named",
                "installed_integrations": ["fake-named"],
                "integration_settings": {
                    "fake-named": {"parsed_options": {"events": "false"}}
                },
            }
        ),
        encoding="utf-8",
    )
    refresh_integration_events(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "user": {"SessionStart": [{"command": "keep"}]}
    }
    assert "disabled" in context_delivery_error(integration, tmp_path)


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX shell execution"
)
def test_named_hook_executes_from_config_dir_with_project_venv(tmp_path):
    root = tmp_path / "project with spaces"
    root.mkdir()
    venv_python = root / ".venv/bin/python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(sys.executable)
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", root)
    install_integration_events(
        integration, root, manifest, resolve_events("fake-named", None, root, None)
    )
    handler = json.loads((root / ".agents/hooks.json").read_text(encoding="utf-8"))[_SPECKIT_MARKER][
        "SessionStart"
    ][0]
    assert shlex.split(handler["command"])[0:2] == [
        "../.venv/bin/python",
        "../.specify/events.py",
    ]
    assert integration.installed_event_handlers(root) == {"session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]}
    (root / ".specify/integration.json").write_text(
        json.dumps({"default_integration": "fake-named", "installed_integrations": ["fake-named"]}), encoding="utf-8"
    )
    assert context_delivery_error(integration, root) is None
    result = subprocess.run(
        ["/bin/sh", "-c", handler["command"]],
        cwd=root / ".agents",
        input="{}",
        encoding="utf-8",
        capture_output=True,
        env={**os.environ, "SPECKIT_ADDITIONAL_CONTEXT": "unique value", "PYTHONIOENCODING": "utf-8"},
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "unique value"}}]
    }
    assert result.stdout.count("unique value") == 1


def test_named_delivery_rejects_deleted_venv(tmp_path):
    venv_rel = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    venv_python = tmp_path / venv_rel
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")

    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    manifest.save()
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": "fake-named", "installed_integrations": ["fake-named"]}),
        encoding="utf-8",
    )
    handler = json.loads((tmp_path / ".agents/hooks.json").read_text(encoding="utf-8"))[_SPECKIT_MARKER][
        "SessionStart"
    ][0]
    assert shlex.split(handler["command"])[0] == f"../{venv_rel}"
    assert integration.installed_event_handlers(tmp_path) == {"session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]}
    assert context_delivery_error(integration, tmp_path) is None

    shutil.rmtree(tmp_path / ".venv")
    assert integration.installed_event_handlers(tmp_path) == {}
    assert "outdated" in context_delivery_error(integration, tmp_path)


def test_named_delivery_accepts_linked_project_root(tmp_path):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip

    root = tmp_path / "project"
    root.mkdir()
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, root)
    install_integration_events(integration, root, manifest, resolve_events(integration.key, None, root, None))
    (root / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    alias = tmp_path / "project-alias"
    _symlink_or_skip(alias, root, directory=True)
    assert context_delivery_error(integration, alias) is None


@pytest.mark.parametrize("link_kind", ["file", "parent"])
def test_named_delivery_rejects_symlinked_config(tmp_path, link_kind):
    from tests.specify_cli.integrations._helpers import _symlink_or_skip

    root = tmp_path / "project"
    root.mkdir()
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, root)
    install_integration_events(integration, root, manifest, resolve_events(integration.key, None, root, None))
    (root / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = root / integration.events_config_file
    assert context_delivery_error(integration, root) is None
    outside = tmp_path / "outside"
    outside.mkdir()
    if link_kind == "file":
        target = outside / path.name
        shutil.move(path, target)
        _symlink_or_skip(path, target)
    else:
        target = outside / path.parent.name
        shutil.move(path.parent, target)
        _symlink_or_skip(path.parent, target, directory=True)
        target = target / path.name
    original = target.read_bytes()

    assert integration.installed_event_handlers(root) is None
    error = context_delivery_error(integration, root)
    assert "native events config '.agents/hooks.json' could not be read" in error
    assert "Fix '.agents/hooks.json' or move it aside" in error
    assert target.read_bytes() == original


def test_named_removal_rejects_symlinked_config(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    path = tmp_path / ".agents/hooks.json"
    outside = tmp_path / "outside.json"
    outside.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are unavailable")
    original = outside.read_bytes()
    with pytest.raises(ValueError, match="(?i)symlink"):
        remove_integration_events(integration, tmp_path, manifest, force=True)
    assert outside.read_bytes() == original


def test_named_cleanup_keeps_other_integration_and_shared_agents_files(tmp_path):
    from specify_cli.integrations.codex import CodexIntegration

    named = FakeNamedIntegration()
    codex = CodexIntegration()
    named_manifest = IntegrationManifest("fake-named", tmp_path)
    codex_manifest = IntegrationManifest("codex", tmp_path)
    install_integration_events(
        named, tmp_path, named_manifest, resolve_events("fake-named", None, tmp_path, None)
    )
    install_integration_events(
        codex,
        tmp_path,
        codex_manifest,
        {"session_start": [{"command": "speckit.other"}]},
    )
    codex_manifest.save()
    state = tmp_path / ".specify/integration.json"
    state.write_text(
        json.dumps(
            {"default_integration": "fake-named", "installed_integrations": ["fake-named", "codex"]}
        ),
        encoding="utf-8",
    )
    other_skill = tmp_path / ".agents/skills/other/SKILL.md"
    other_skill.parent.mkdir(parents=True)
    other_skill.write_text("user skill", encoding="utf-8")
    remove_integration_events(named, tmp_path, named_manifest)
    assert other_skill.read_text(encoding="utf-8") == "user skill"
    assert not (tmp_path / ".agents/hooks.json").exists()
    assert (tmp_path / ".codex/config.toml").is_file()
    assert (tmp_path / ".specify/events.py").is_file()


def test_config_directory_dispatcher_path_is_generic_and_quoted(tmp_path, monkeypatch):
    from specify_cli import events

    class OtherIntegration(FakeNamedIntegration):
        key = "other"
        events_config_file = "nested hooks/deeper/hooks.json"

    monkeypatch.setattr(
        events, "_resolve_interpreter", lambda root: "/python with space/python"
    )
    command = _dispatcher_command(
        OtherIntegration(), tmp_path, "some command", "session_start"
    )
    assert shlex.split(command) == [
        "/python with space/python",
        "../../.specify/events.py",
        "some command",
        "session_start",
        "60",
        "injectSteps",
    ]


@pytest.mark.parametrize(
    "damage",
    ["malformed", "unowned", "wrong_event", "wrong_canonical", "modified", "wrong_envelope", "wrong_type", "stale_dispatcher"],
)
def test_named_delivery_rejects_invalid_installation(tmp_path, damage):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest("fake-named", tmp_path)
    install_integration_events(integration, tmp_path, manifest, resolve_events("fake-named", None, tmp_path, None))
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": "fake-named", "installed_integrations": ["fake-named"]}), encoding="utf-8"
    )
    path = tmp_path / ".agents/hooks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    definition = data[_SPECKIT_MARKER]
    handler = definition["SessionStart"][0]
    if damage == "unowned":
        data["user"] = data.pop(_SPECKIT_MARKER)
    elif damage == "wrong_event":
        definition["SessionEnd"] = definition.pop("SessionStart")
    elif damage == "wrong_canonical":
        handler["command"] = handler["command"].replace("session_start", "session_end")
    elif damage == "modified":
        handler["command"] += " ; echo bad"
    elif damage == "wrong_envelope":
        handler["command"] = handler["command"].replace("injectSteps", "plain")
    elif damage == "wrong_type":
        handler["type"] = "other"
    elif damage == "stale_dispatcher":
        (tmp_path / ".specify/events.py").write_text("# stale", encoding="utf-8")
    path.write_text("{" if damage == "malformed" else json.dumps(data), encoding="utf-8")
    error = context_delivery_error(integration, tmp_path)
    if damage == "malformed":
        assert "could not be read" in error
        assert "Fix '.agents/hooks.json' or move it aside" in error
    else:
        assert "outdated" in error


@pytest.mark.parametrize(
    "content", [b"{", b"[]", b"\xff"], ids=["malformed", "non-object", "invalid-utf8"]
)
def test_named_unreadable_config_requires_repair(tmp_path, content):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    events = resolve_events(integration.key, None, tmp_path, None)
    install_integration_events(integration, tmp_path, manifest, events)
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    assert context_delivery_error(integration, tmp_path) is None
    path.write_bytes(content)

    assert integration.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(integration, tmp_path)
    assert "native events config '.agents/hooks.json' could not be read" in error
    assert "Fix '.agents/hooks.json' or move it aside, then run 'specify integration upgrade fake-named'." in error
    install_integration_events(integration, tmp_path, manifest, events)
    assert path.read_bytes() == content


def test_named_config_read_error_requires_repair(tmp_path, monkeypatch):
    from specify_cli.file_helper import FileHelper

    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None))
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    original_read = FileHelper.read_text

    def read_text(files, path, *, encoding="utf-8"):
        if Path(path).as_posix() == integration.events_config_file:
            raise PermissionError("unreadable")
        return original_read(files, path, encoding=encoding)

    monkeypatch.setattr(FileHelper, "read_text", read_text)
    assert integration.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(integration, tmp_path)
    assert "native events config '.agents/hooks.json' could not be read" in error
    assert "Fix '.agents/hooks.json' or move it aside" in error


def test_named_missing_config_requires_upgrade(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None))
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    (tmp_path / integration.events_config_file).unlink()
    assert integration.installed_event_handlers(tmp_path) == {}
    error = context_delivery_error(integration, tmp_path)
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade fake-named'." in error
    assert "move it aside" not in error


@pytest.mark.parametrize("target", ["host", "posix", "windows"])
def test_named_dispatcher_parser_round_trip(tmp_path, monkeypatch, target):
    class OtherIntegration(FakeNamedIntegration):
        events_config_file = "nested hooks/deeper/hooks.json"

    monkeypatch.setattr("specify_cli.events._resolve_interpreter", lambda root: ".venv dir/bin/python")
    integration = OtherIntegration()
    command = _dispatcher_command(integration, tmp_path, "handler name", "session_start", target_os=target)
    assert _parse_dispatcher_command(command, integration, tmp_path, target_os=target) == (
        "handler name", "session_start", "injectSteps"
    )
    assert _parse_dispatcher_command(command + " ; echo bad", integration, tmp_path, target_os=target) is None
    assert _parse_dispatcher_command(command, FakeNamedIntegration(), tmp_path, target_os=target) is None


def test_load_user_json_with_project_root_handles_missing_and_runtime_error(tmp_path, monkeypatch):
    from specify_cli.events import _load_user_json
    from specify_cli.file_helper import FileHelper

    integration = FakeNamedIntegration()
    assert _load_user_json(integration.events_config_file, project_root=tmp_path) == {}

    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )

    original_read = FileHelper.read_text

    def fail_runtime(files, path, *, encoding="utf-8"):
        if Path(path).as_posix() == integration.events_config_file:
            raise RuntimeError("Too many levels of symbolic links")
        return original_read(files, path, encoding=encoding)

    monkeypatch.setattr(FileHelper, "read_text", fail_runtime)
    assert _load_user_json(integration.events_config_file, project_root=tmp_path) is None
    assert integration.installed_event_handlers(tmp_path) is None
    error = context_delivery_error(integration, tmp_path)
    assert "native events config '.agents/hooks.json' could not be read" in error
    assert "Fix '.agents/hooks.json' or move it aside" in error


@pytest.mark.parametrize(
    "extra_kind",
    [
        "shell_chained_duplicate",
        "non_command_entry",
        "non_string_command",
        "wrong_envelope",
        "wrong_canonical",
        "non_dict_entry",
        "non_list_sibling_event",
    ],
)
def test_named_delivery_fails_closed_on_uninspectable_owned_entries(tmp_path, extra_kind):
    class MultiEventNamedIntegration(FakeNamedIntegration):
        CANONICAL_TO_NATIVE = {
            "session_start": "SessionStart",
            "session_end": "SessionEnd",
        }

    integration = MultiEventNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    valid = dict(data[_SPECKIT_MARKER]["SessionStart"][0])

    if extra_kind == "shell_chained_duplicate":
        data[_SPECKIT_MARKER]["SessionStart"].append(
            {**valid, "command": valid["command"] + " ; true"}
        )
    elif extra_kind == "non_command_entry":
        data[_SPECKIT_MARKER]["SessionStart"].append(
            {**valid, "type": "other"}
        )
    elif extra_kind == "non_string_command":
        data[_SPECKIT_MARKER]["SessionStart"].append(
            {**valid, "command": ["not", "a", "string"]}
        )
    elif extra_kind == "wrong_envelope":
        data[_SPECKIT_MARKER]["SessionStart"].append(
            {**valid, "command": valid["command"].replace("injectSteps", "plain")}
        )
    elif extra_kind == "wrong_canonical":
        data[_SPECKIT_MARKER]["SessionStart"].append(
            {**valid, "command": valid["command"].replace("session_start", "session_end")}
        )
    elif extra_kind == "non_dict_entry":
        data[_SPECKIT_MARKER]["SessionStart"].append("not-a-dict")
    elif extra_kind == "non_list_sibling_event":
        data[_SPECKIT_MARKER]["SessionEnd"] = {"type": "command", "command": valid["command"]}

    path.write_text(json.dumps(data), encoding="utf-8")

    assert integration.installed_event_handlers(tmp_path) == {}
    error = context_delivery_error(integration, tmp_path)
    assert error is not None
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade fake-named'." in error


def test_named_delivery_ignores_user_definitions_and_unmapped_keys(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data["user"] = {
        "SessionStart": [
            {"type": "command", "command": "echo user ; true"},
            {"type": "other", "command": 123},
        ]
    }
    data[_SPECKIT_MARKER]["Stale"] = []
    path.write_text(json.dumps(data), encoding="utf-8")

    assert integration.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(integration, tmp_path) is None


@pytest.mark.parametrize("enabled_value", [False, "false", 0, 1, None])
def test_named_delivery_rejects_disabled_or_invalid_enabled_definition(tmp_path, enabled_value):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data[_SPECKIT_MARKER]["enabled"] = enabled_value
    path.write_text(json.dumps(data), encoding="utf-8")

    assert integration.installed_event_handlers(tmp_path) == {}
    error = context_delivery_error(integration, tmp_path)
    assert error is not None
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade fake-named'." in error


@pytest.mark.parametrize("enabled_value", [False, "false", 0, 1, None])
def test_named_delivery_rejects_disabled_or_invalid_enabled_entry(tmp_path, enabled_value):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data[_SPECKIT_MARKER]["SessionStart"][0]["enabled"] = enabled_value
    path.write_text(json.dumps(data), encoding="utf-8")

    assert integration.installed_event_handlers(tmp_path) == {}
    error = context_delivery_error(integration, tmp_path)
    assert error is not None
    assert "missing or outdated" in error
    assert "Run 'specify integration upgrade fake-named'." in error


def test_named_delivery_accepts_explicit_enabled_true_and_disabled_user_definition(tmp_path):
    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data[_SPECKIT_MARKER]["enabled"] = True
    data[_SPECKIT_MARKER]["SessionStart"][0]["enabled"] = True
    data["user"] = {
        "enabled": False,
        "SessionStart": [{"type": "command", "command": "echo user", "enabled": False}],
    }
    path.write_text(json.dumps(data), encoding="utf-8")

    assert integration.installed_event_handlers(tmp_path) == {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(integration, tmp_path) is None


def test_named_disabled_definition_fails_before_command_dispatch(tmp_path, monkeypatch):
    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep

    integration = FakeNamedIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events(integration.key, None, tmp_path, None)
    )
    (tmp_path / ".specify/integration.json").write_text(
        json.dumps({"default_integration": integration.key, "installed_integrations": [integration.key]}),
        encoding="utf-8",
    )
    path = tmp_path / integration.events_config_file
    data = json.loads(path.read_text(encoding="utf-8"))
    data[_SPECKIT_MARKER]["enabled"] = False
    path.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(
        "specify_cli.workflows.step.command.dispatch_which",
        lambda *args, **kwargs: pytest.fail("disabled json-named hook must fail before executable lookup"),
    )
    monkeypatch.setattr(
        FakeNamedIntegration,
        "dispatch_command",
        lambda *args, **kwargs: pytest.fail("disabled json-named hook must fail before dispatch_command"),
    )

    result = CommandStep().execute(
        {"id": "ask", "command": "speckit.plan", "additional_context": "SECRET"},
        StepContext(default_integration=integration.key, project_root=str(tmp_path)),
    )
    assert result.status == StepStatus.FAILED
    assert "missing or outdated" in result.error
    assert "Run 'specify integration upgrade fake-named'." in result.error
    assert "SECRET" not in result.error
