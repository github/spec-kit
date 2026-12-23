"""Public JSON contracts for installed preset and extension info."""

from __future__ import annotations

import json
from urllib.parse import quote

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.extensions import ExtensionManager
from specify_cli.presets import PresetManager


runner = CliRunner()

SOURCE = {"kind": "catalog", "catalog": "speckit-official"}
# provenance of each contribution, as in #4213; SOURCE is where the pack was installed from
PRESET_SOURCE = {"layer": "preset", "presetId": "info-preset"}
EXTENSION_SOURCE = {"layer": "extension", "extensionId": "info-ext"}


def _project(tmp_path):
    project = tmp_path / "project"
    (project / ".specify").mkdir(parents=True)
    return project


def _preset(project, preset_id="info-preset"):
    preset_dir = project / ".specify" / "presets" / preset_id
    preset_dir.mkdir(parents=True)
    (preset_dir / "preset.yml").write_text(
        "schema_version: \"1.0\"\n"
        "preset:\n"
        f"  id: {preset_id}\n"
        "  name: Info Preset\n"
        "  version: \"1.0.0\"\n"
        "  description: preset description\n"
        "  author: Preset Author\n"
        "requires:\n"
        "  speckit_version: \">=0.1.0\"\n"
        "provides:\n"
        "  templates:\n"
        "    - type: command\n"
        "      name: speckit.plan\n"
        "      file: commands/plan.md\n"
        "      description: Wrapped plan\n"
        "      strategy: WRAP\n"
        "    - type: template\n"
        "      name: spec-template\n"
        "      file: templates/spec.md\n"
        "    - type: script\n"
        "      name: setup-plan\n"
        "      file: scripts/setup-plan.sh\n"
        "      strategy: wrap\n",
        encoding="utf-8",
    )
    PresetManager(project).registry.add(
        preset_id, {"version": "1.0.0", "source": SOURCE, "priority": 3}
    )
    return preset_dir / "preset.yml"


def _extension(project, extension_id="info-ext"):
    extension_dir = project / ".specify" / "extensions" / extension_id
    extension_dir.mkdir(parents=True)
    (extension_dir / "extension.yml").write_text(
        "schema_version: \"1.0\"\n"
        "extension:\n"
        f"  id: {extension_id}\n"
        "  name: Info Extension\n"
        "  version: \"1.0.0\"\n"
        "  description: extension description\n"
        "requires:\n"
        "  speckit_version: \">=0.1.0\"\n"
        "provides:\n"
        "  commands:\n"
        f"    - name: speckit.{extension_id}.check\n"
        "      file: commands/check.md\n"
        "      description: Run the check\n"
        "  templates:\n"
        "    - name: report\n"
        "      file: templates/report.md\n"
        "  scripts:\n"
        "    - name: collect\n"
        "      file: scripts/collect.sh\n"
        "      runtimes: [bash, python]\n"
        "    - name: notify\n"
        "      file: scripts/notify.sh\n"
        "hooks:\n"
        "  before_plan:\n"
        f"    command: speckit.{extension_id}.check\n"
        "  after_tasks:\n"
        f"    - command: speckit.{extension_id}.check\n"
        "      description: First declaration\n"
        "      priority: 5\n"
        "      optional: false\n"
        "    - command: speckit.tasks\n"
        "      optional: false\n"
        '  "after:review / docs":\n'
        '    command: "speckit.tasks:review / docs"\n',
        encoding="utf-8",
    )
    ExtensionManager(project).registry.add(
        extension_id, {"version": "1.0.0", "source": SOURCE, "priority": 4}
    )
    return extension_dir / "extension.yml"


def _json_result(result):
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    return json.loads(result.stdout)


def _without_provides(item):
    return {key: value for key, value in item.items() if key != "provides"}


def test_preset_info_json_expands_the_list_item(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _preset(project)
    monkeypatch.chdir(project)

    listed = _json_result(runner.invoke(app, ["preset", "list", "--json"]))[0]
    info = _json_result(runner.invoke(app, ["preset", "info", "info-preset", "--json"]))

    assert set(info) == set(_without_provides(listed)) | {"commands", "templates", "scripts"}
    assert {key: info[key] for key in _without_provides(listed)} == _without_provides(listed)
    assert info["source"] == SOURCE
    assert info["commands"] == [
        {
            "id": "preset:info-preset:command:speckit.plan",
            "name": "speckit.plan",
            "description": "Wrapped plan",
            "source": PRESET_SOURCE,
            "sourcePath": "commands/plan.md",
            "strategy": "wrap",
        }
    ]
    assert info["templates"] == [
        {
            "id": "preset:info-preset:template:spec-template",
            "name": "spec-template",
            "description": "",
            "source": PRESET_SOURCE,
            "sourcePath": "templates/spec.md",
            "strategy": "replace",
        }
    ]
    assert info["scripts"] == [
        {
            "id": "preset:info-preset:script:setup-plan",
            "name": "setup-plan",
            "description": "",
            "source": PRESET_SOURCE,
            "sourcePath": "scripts/setup-plan.sh",
            "strategy": "wrap",
        }
    ]



def test_preset_info_json_gives_an_empty_description_as_a_string(tmp_path, monkeypatch):
    # ``description:`` with no value reads as None; the preset manifest accepts it
    project = _project(tmp_path)
    manifest = _preset(project)
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("      description: Wrapped plan\n", "      description:\n"), encoding="utf-8")
    monkeypatch.chdir(project)

    info = _json_result(runner.invoke(app, ["preset", "info", "info-preset", "--json"]))

    assert info["commands"][0]["description"] == ""


def test_a_direct_call_to_preset_info_keeps_the_human_readable_view(tmp_path, monkeypatch, capsys):
    from specify_cli.presets.command_info import preset_info

    project = _project(tmp_path)
    _preset(project)
    monkeypatch.chdir(project)

    preset_info("info-preset")

    out = capsys.readouterr().out
    assert "Preset: Info Preset" in out
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)

def test_extension_info_json_expands_the_list_item(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _extension(project)
    monkeypatch.chdir(project)

    listed = _json_result(runner.invoke(app, ["extension", "list", "--json"]))[0]
    info = _json_result(runner.invoke(app, ["extension", "info", "info-ext", "--json"]))

    assert set(info) == set(_without_provides(listed)) | {
        "commands", "templates", "scripts", "hooks"
    }
    assert {key: info[key] for key in _without_provides(listed)} == _without_provides(listed)
    assert info["commands"] == [
        {
            "id": "extension:info-ext:command:speckit.info-ext.check",
            "name": "speckit.info-ext.check",
            "description": "Run the check",
            "source": EXTENSION_SOURCE,
            "sourcePath": "commands/check.md",
        }
    ]
    assert info["templates"] == [
        {
            "id": "extension:info-ext:template:report",
            "name": "report",
            "description": "",
            "source": EXTENSION_SOURCE,
            "sourcePath": "templates/report.md",
        }
    ]
    assert info["scripts"] == [
        {
            "id": "extension:info-ext:script:collect",
            "name": "collect",
            "description": "",
            "source": EXTENSION_SOURCE,
            "sourcePath": "scripts/collect.sh",
            "runtimes": ["bash", "python"],
        },
        {
            "id": "extension:info-ext:script:notify",
            "name": "notify",
            "description": "",
            "source": EXTENSION_SOURCE,
            "sourcePath": "scripts/notify.sh",
        },
    ]


def test_extension_info_json_hooks_use_registration_defaults_and_last_declaration(
    tmp_path, monkeypatch
):
    project = _project(tmp_path)
    manifest = _extension(project)
    monkeypatch.chdir(project)
    args = ["extension", "info", "info-ext", "--json"]
    original = _json_result(runner.invoke(app, args))["hooks"][1]
    assert original["description"] == "First declaration"
    assert original["optional"] is False
    assert original["priority"] == 5

    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "    - command: speckit.tasks\n",
            "    - command: speckit.info-ext.check\n"
            '      description: "  Last declaration  "\n'
            "      priority: 20\n"
            "    - command: speckit.tasks\n",
        ),
        encoding="utf-8",
    )
    info = _json_result(runner.invoke(app, args))

    assert info["hooks"] == [
        {
            "id": "extension:info-ext:hook:before_plan:speckit.info-ext.check",
            "trigger": "before_plan",
            "targetCommand": "speckit.info-ext.check",
            "description": "",
            "optional": True,
            "priority": 10,
        },
        {
            "id": "extension:info-ext:hook:after_tasks:speckit.info-ext.check",
            "trigger": "after_tasks",
            "targetCommand": "speckit.info-ext.check",
            "description": "  Last declaration  ",
            "optional": True,
            "priority": 20,
        },
        {
            "id": "extension:info-ext:hook:after_tasks:speckit.tasks",
            "trigger": "after_tasks",
            "targetCommand": "speckit.tasks",
            "description": "",
            "optional": False,
            "priority": 10,
        },
        {
            "id": (
                "extension:info-ext:hook:after%3Areview%20%2F%20docs:"
                "speckit.tasks%3Areview%20%2F%20docs"
            ),
            "trigger": "after:review / docs",
            "targetCommand": "speckit.tasks:review / docs",
            "description": "",
            "optional": True,
            "priority": 10,
        },
    ]
    assert info["hooks"][1]["id"] == original["id"]


def test_info_json_contribution_ids_match_artifact_info_and_round_trip(tmp_path, monkeypatch):
    project = _project(tmp_path)
    preset = _preset(project).parent
    extension = _extension(project).parent
    # The wrapped preset command and script need replace layers in the stack.
    core = project / ".specify" / "templates"
    for path in (
        preset / "commands/plan.md",
        preset / "templates/spec.md",
        preset / "scripts/setup-plan.sh",
        extension / "commands/check.md",
        extension / "templates/report.md",
        extension / "scripts/collect.sh",
        extension / "scripts/notify.sh",
        core / "commands/plan.md",
        core / "scripts/setup-plan.sh",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        content = "#!/bin/sh\nexit 0\n" if path.suffix == ".sh" else "# Test content\n"
        path.write_text(content, encoding="utf-8")
    monkeypatch.chdir(project)

    for layer, pack_id in (("preset", "info-preset"), ("extension", "info-ext")):
        info = _json_result(runner.invoke(app, [layer, "info", pack_id, "--json"]))
        for kind in ("command", "template", "script", "hook"):
            for entry in info.get(f"{kind}s", []):
                if kind == "hook":
                    event = quote(entry["trigger"], safe="")
                    command = quote(entry["targetCommand"], safe="")
                    name = f"{event}:{command}"
                else:
                    name = entry["name"]
                artifact = _json_result(
                    runner.invoke(app, ["artifact", "info", name, "--kind", kind, "--json"])
                )
                (stack_entry,) = [
                    row
                    for row in artifact["stack"]
                    if (row["layer"], row["sourceId"]) == (layer, pack_id)
                ]
                assert entry["id"] == stack_entry["lookupId"]
                lookup = _json_result(
                    runner.invoke(app, ["artifact", "lookup", entry["id"], "--json"])
                )
                assert lookup["id"] == entry["id"]
                assert (lookup["layer"], lookup["sourceId"]) == (layer, pack_id)
                assert (lookup["kind"], lookup["name"]) == (kind, name)
                assert lookup["sourcePath"] == stack_entry["sourcePath"]
                if kind == "hook":
                    assert lookup["contribution"]["eventName"] == entry["trigger"]
                    assert lookup["contribution"]["command"] == entry["targetCommand"]


@pytest.mark.parametrize(
    ("layer", "pack_id", "install", "manager"),
    [
        ("preset", "info-preset", _preset, PresetManager),
        ("extension", "info-ext", _extension, ExtensionManager),
    ],
    ids=["preset", "extension"],
)
def test_info_json_contribution_ids_survive_disabling_and_reinstalling(
    layer, pack_id, install, manager, tmp_path, monkeypatch
):
    project = _project(tmp_path)
    install(project)
    monkeypatch.chdir(project)
    args = [layer, "info", pack_id, "--json"]
    original = _json_result(runner.invoke(app, args))
    registry = manager(project).registry
    registry.update(pack_id, {"enabled": False})
    disabled = _json_result(runner.invoke(app, args))
    registry.add(pack_id, {"version": "1.0.0", "priority": 7})
    reinstalled = _json_result(runner.invoke(app, args))

    assert original["enabled"] is True
    assert disabled["enabled"] is False
    assert reinstalled["enabled"] is True
    assert reinstalled["priority"] == 7
    for group in ("commands", "templates", "scripts", "hooks"):
        if group in original:
            ids = [entry["id"] for entry in original[group]]
            assert [entry["id"] for entry in disabled[group]] == ids
            assert [entry["id"] for entry in reinstalled[group]] == ids


@pytest.mark.parametrize(
    "description_line",
    ["", "    description:\n", "    description: 123\n", "    description: [text]\n"],
    ids=["missing", "null", "number", "list"],
)
def test_extension_info_json_hooks_use_empty_string_for_non_string_descriptions(
    description_line, tmp_path, monkeypatch
):
    project = _project(tmp_path)
    manifest = _extension(project)
    contents = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        contents.replace("  after_tasks:\n", f"{description_line}  after_tasks:\n"),
        encoding="utf-8",
    )
    monkeypatch.chdir(project)

    info = _json_result(runner.invoke(app, ["extension", "info", "info-ext", "--json"]))

    assert info["hooks"][0]["trigger"] == "before_plan"
    assert info["hooks"][0]["description"] == ""


@pytest.mark.parametrize(
    ("event_key", "error"),
    [('""', "value must not be empty"), ("123", "expected a string, got int")],
    ids=["empty", "integer"],
)
def test_extension_info_json_rejects_invalid_hook_event_keys(
    event_key, error, tmp_path, monkeypatch
):
    project = _project(tmp_path)
    manifest = _extension(project)
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(f"  {event_key}:\n    command: speckit.tasks\n")
    monkeypatch.chdir(project)

    result = runner.invoke(app, ["extension", "info", "info-ext", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr) == {"error": f"Invalid eventName: {error}"}


def test_extension_info_json_resolves_a_unique_display_name(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _extension(project)
    monkeypatch.chdir(project)

    info = _json_result(runner.invoke(app, ["extension", "info", "info extension", "--json"]))

    assert info["id"] == "info-ext"


def test_extension_info_json_rejects_an_ambiguous_display_name(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _extension(project, "info-ext")
    _extension(project, "other-ext")
    monkeypatch.chdir(project)

    result = runner.invoke(app, ["extension", "info", "Info Extension", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr) == {
        "error": "Extension name 'Info Extension' is ambiguous; use one of the IDs: info-ext, other-ext"
    }


@pytest.mark.parametrize(("command", "kind"), [("preset", "Preset"), ("extension", "Extension")])
def test_info_json_for_a_pack_that_is_not_installed_is_stderr_only(
    command, kind, tmp_path, monkeypatch
):
    monkeypatch.chdir(_project(tmp_path))

    result = runner.invoke(app, [command, "info", "missing", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr) == {"error": f"{kind} 'missing' is not installed"}


@pytest.mark.parametrize("command", ["preset", "extension"])
def test_info_json_outside_a_project_is_stderr_only(command, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, [command, "info", "anything", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"].startswith("Not a Spec Kit project")


@pytest.mark.parametrize(
    ("command", "parameter"), [("preset", "preset_id"), ("extension", "extension")]
)
def test_info_json_usage_errors_are_stderr_only(command, parameter):
    result = runner.invoke(app, [command, "info", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert json.loads(result.stderr) == {"error": f"Missing parameter: {parameter}"}


def test_preset_info_json_cannot_be_combined_with_versions(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _preset(project)
    monkeypatch.chdir(project)

    result = runner.invoke(app, ["preset", "info", "info-preset", "--json", "--versions"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == '{"error": "--json cannot be combined with --versions"}\n'


def test_extension_info_json_cannot_be_combined_with_versions(tmp_path, monkeypatch):
    project = _project(tmp_path)
    _extension(project)
    monkeypatch.chdir(project)

    result = runner.invoke(app, ["extension", "info", "info-ext", "--json", "--versions"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == '{"error": "--json cannot be combined with --versions"}\n'
