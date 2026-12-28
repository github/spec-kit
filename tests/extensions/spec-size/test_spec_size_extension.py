"""Installation coverage for the bundled Spec Size hook and its resources."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import _locate_bundled_extension, app
from specify_cli.extensions import CompatibilityError, ExtensionManager
from tests.specify_cli.extensions._helpers import write_listing_project_options


PROJECT_ROOT = Path(__file__).resolve().parents[3]
EXT_DIR = PROJECT_ROOT / "extensions" / "spec-size"
COMMAND_NAME = "speckit.spec-size.assess"


def test_bundled_delivery():
    catalog = json.loads(
        (PROJECT_ROOT / "extensions/catalog.json").read_text(encoding="utf-8")
    )
    assert catalog["extensions"]["spec-size"]["bundled"] is True
    assert _locate_bundled_extension("spec-size") == EXT_DIR
    pyproject = tomllib.loads(
        (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force_include["extensions/spec-size"] == "specify_cli/core_pack/extensions/spec-size"


@pytest.mark.parametrize(
    ("ai", "skills", "output_path", "invocation"),
    [
        ("copilot", False, ".github/agents/speckit.spec-size.assess.agent.md", "/speckit.specify"),
        ("copilot", True, ".github/skills/speckit-spec-size-assess/SKILL.md", "/speckit-specify"),
        ("gemini", False, ".gemini/commands/speckit.spec-size.assess.toml", "/speckit.specify"),
        ("codex", True, ".agents/skills/speckit-spec-size-assess/SKILL.md", "$speckit-specify"),
    ],
)
def test_install_and_remove(
    tmp_path: Path, monkeypatch, ai: str, skills: bool, output_path: str, invocation: str
):
    (tmp_path / ".specify").mkdir()
    (tmp_path / Path(*Path(output_path).parts[:2])).mkdir(parents=True)
    write_listing_project_options(tmp_path, {"ai": ai, "ai_skills": skills})
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(app, ["extension", "add", "spec-size"])

    assert result.exit_code == 0, result.output
    installed = tmp_path / ".specify/extensions/spec-size"
    for source in EXT_DIR.rglob("*"):
        if source.is_file():
            assert (installed / source.relative_to(EXT_DIR)).read_bytes() == source.read_bytes()
    assert (tmp_path / output_path).is_file()
    command = (tmp_path / output_path).read_text(encoding="utf-8")
    assert ".specify/extensions/spec-size/policy/sizing-rules.md" in command
    assert ".specify/extensions/spec-size/checks/assess.md" in command
    assert f"`{invocation}`" in command
    assert "__SPECKIT_COMMAND_" not in command
    config_path = tmp_path / ".specify/extensions.yml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    hook, = config["hooks"]["before_specify"]
    assert hook["extension"] == "spec-size"
    assert hook["command"] == COMMAND_NAME
    assert hook["enabled"] is True
    assert hook["optional"] is False
    assert hook["priority"] == 1
    assert not (tmp_path / "specs").exists()
    assert not (tmp_path / ".specify/spec-sizing-split-plans").exists()

    result = runner.invoke(app, ["extension", "remove", "spec-size", "--force"])

    assert result.exit_code == 0, result.output
    assert not ExtensionManager(tmp_path).registry.is_installed("spec-size")
    assert not installed.exists()
    assert not (tmp_path / output_path).exists()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert not config.get("hooks", {}).get("before_specify")


def test_incompatible_install_has_no_hook_or_package(tmp_path: Path):
    (tmp_path / ".specify").mkdir()
    manager = ExtensionManager(tmp_path)

    with pytest.raises(CompatibilityError):
        manager.install_from_directory(EXT_DIR, "1.0.0", register_commands=False)

    assert not manager.registry.is_installed("spec-size")
    assert not (tmp_path / ".specify/extensions/spec-size").exists()
    assert not (tmp_path / ".specify/extensions.yml").exists()
