"""ExtensionManager artifact ownership across integration unregistration."""

import pytest
import yaml

from specify_cli import save_init_options
from specify_cli.extensions import ExtensionManager
from specify_cli.integration_state import write_integration_json


@pytest.fixture
def installed_extension(project_dir, tmp_path):
    """Install a command extension using the requested integration settings."""
    source = tmp_path / "source"
    (source / "commands").mkdir(parents=True)
    (source / "commands/run.md").write_text("---\ndescription: Run\n---\nRun")
    (source / "extension.yml").write_text(yaml.safe_dump({
        "schema_version": "1.0",
        "extension": {
            "id": "test-ext", "name": "Test Ext", "version": "1.0.0",
            "description": "Ownership test extension",
        },
        "requires": {"speckit_version": ">=0"},
        "provides": {"commands": [{
            "name": "speckit.test-ext.run", "file": "commands/run.md",
        }]},
    }))

    def install(*, skills=False, generic_dir="custom"):
        settings = {"generic": {"parsed_options": {
            "commands_dir": generic_dir, "skills": skills,
        }}}
        write_integration_json(
            project_dir, version="1.0.0", integration_key="generic",
            settings=settings,
        )
        (project_dir / generic_dir).mkdir(parents=True, exist_ok=True)
        save_init_options(project_dir, {"ai": "generic", "ai_skills": skills, "script": "sh"})
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "0.1.0")
        return manager

    return install


def test_generic_unregistration_retains_independent_copilot_mirror(
    project_dir, installed_extension
):
    manager = installed_extension(skills=True, generic_dir=".agents/skills")
    save_init_options(project_dir, {"ai": "codex", "ai_skills": True, "script": "sh"})
    manager.register_enabled_extensions_for_agent("codex")
    save_init_options(project_dir, {"ai": "copilot", "ai_skills": True, "script": "sh"})
    manager.register_enabled_extensions_for_agent("copilot")
    mirror = project_dir / ".github/skills/speckit-test-ext-run/SKILL.md"
    assert mirror.is_file()
    assert "speckit-test-ext-run" in manager.registry.get("test-ext")["registered_skills"]

    save_init_options(project_dir, {"ai": "generic", "ai_skills": True, "script": "sh"})
    manager.unregister_agent_artifacts("generic")
    entry = manager.registry.get("test-ext")
    assert "speckit-test-ext-run" in entry["registered_skills"]
    assert mirror.is_file()
    assert manager.remove("test-ext")
    assert not mirror.exists()


def test_codex_unregistration_retains_inactive_generic_hashes(
    project_dir, installed_extension
):
    manager = installed_extension()
    write_integration_json(
        project_dir, version="1.0.0", integration_key="codex",
        installed_integrations=["codex", "generic"],
        settings={"generic": {"parsed_options": {"commands_dir": "custom"}}},
    )
    save_init_options(project_dir, {"ai": "codex", "script": "sh"})
    manager.register_enabled_extensions_for_agent("codex")
    before = manager.registry.get("test-ext")["generic_artifact_hashes"]
    path = project_dir / "custom/speckit.test-ext.run.md"
    assert path.is_file() and before

    manager.unregister_agent_artifacts("codex")
    after = manager.registry.get("test-ext")
    assert after["generic_artifact_hashes"] == before
    assert "generic" in after["registered_commands"], after
    save_init_options(project_dir, {"ai": "generic", "script": "sh"})
    manager.unregister_agent_artifacts("generic")
    assert not path.exists()
