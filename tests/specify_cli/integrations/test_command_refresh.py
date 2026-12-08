"""Tests for ``specify integration refresh`` (issue #5732)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from specify_cli.integrations.manifest import IntegrationManifest
from tests.conftest import strip_ansi
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project


def _make_dev_extension(root: Path, ext_id: str = "my-ext") -> Path:
    ext_dir = root / ext_id
    (ext_dir / "commands").mkdir(parents=True)
    (ext_dir / "commands" / "hello.md").write_text(
        "---\ndescription: Sample extension command\n---\nHello from extension\n",
        encoding="utf-8",
    )
    manifest = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "My Extension",
            "version": "1.0.0",
            "description": "Test extension",
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {
            "commands": [
                {
                    "name": f"speckit.{ext_id}.hello",
                    "file": "commands/hello.md",
                    "description": "Sample extension command",
                }
            ]
        },
    }
    (ext_dir / "extension.yml").write_text(yaml.dump(manifest), encoding="utf-8")
    return ext_dir


class TestIntegrationRefresh:
    def test_refresh_registers_extension_for_non_default_codex_without_changing_default(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        # Precondition: active claude has the skill, inactive codex does not.
        assert (project / ".claude" / "skills" / "speckit-my-ext-hello" / "SKILL.md").exists()
        codex_skill = project / ".agents" / "skills" / "speckit-my-ext-hello" / "SKILL.md"
        assert not codex_skill.exists()

        plan_template = project / ".specify" / "templates" / "plan-template.md"
        common_sh = project / ".specify" / "scripts" / "bash" / "common.sh"
        plan_before = plan_template.read_bytes()
        common_before = common_sh.read_bytes()
        integration_before = (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        init_opts_before = (project / ".specify" / "init-options.json").read_text(encoding="utf-8")

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 0, result.output
        assert "Refreshed extensions and presets for codex" in strip_ansi(result.output)

        assert codex_skill.exists()
        assert "Hello from extension" in codex_skill.read_text(encoding="utf-8")

        ext_reg = json.loads(
            (project / ".specify" / "extensions" / ".registry").read_text(encoding="utf-8")
        )
        registered = ext_reg["extensions"]["my-ext"]["registered_commands"]
        assert "claude" in registered
        assert "codex" in registered

        # Default integration, init-options, and shared templates/scripts must be untouched.
        assert (project / ".specify" / "integration.json").read_text(encoding="utf-8") == integration_before
        assert (project / ".specify" / "init-options.json").read_text(encoding="utf-8") == init_opts_before
        assert plan_template.read_bytes() == plan_before
        assert common_sh.read_bytes() == common_before

    def test_refresh_respects_skills_mode_on_non_default_command_backed_integration(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--skills",
            ],
        )
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output

        assert (project / ".github" / "skills" / "speckit-my-ext-hello" / "SKILL.md").exists()
        assert not (project / ".github" / "agents" / "speckit.my-ext.hello.agent.md").exists()
        # Default stays claude.
        init_opts = json.loads((project / ".specify" / "init-options.json").read_text(encoding="utf-8"))
        assert init_opts["ai"] == "claude"

    def test_refresh_registers_command_mode_integration_when_skills_agent_is_default(
        self, tmp_path: Path
    ) -> None:
        project = _init_project(tmp_path, "codex")
        result = _run_in_project(
            project,
            [
                "integration",
                "install",
                "copilot",
                "--force",
                "--script",
                "sh",
                "--integration-options",
                "--commands",
            ],
        )
        assert result.exit_code == 0, result.output

        ext_src = _make_dev_extension(tmp_path)
        result = _run_in_project(project, ["extension", "add", "--dev", str(ext_src)])
        assert result.exit_code == 0, result.output

        copilot_cmd = project / ".github" / "agents" / "speckit.my-ext.hello.agent.md"
        assert not copilot_cmd.exists()

        result = _run_in_project(project, ["integration", "refresh", "copilot"])
        assert result.exit_code == 0, result.output

        assert copilot_cmd.exists()
        assert not (project / ".github" / "skills" / "speckit-my-ext-hello").exists()
        integration_data = json.loads(
            (project / ".specify" / "integration.json").read_text(encoding="utf-8")
        )
        assert integration_data["default_integration"] == "codex"

    def test_refresh_registers_presets_and_resyncs_manifest_preserving_edits(
        self, tmp_path: Path, tasks_preset_src: Path
    ) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "install", "codex", "--script", "sh"])
        assert result.exit_code == 0, result.output
        result = _run_in_project(project, ["preset", "add", "--dev", str(tasks_preset_src)])
        assert result.exit_code == 0, result.output

        edited_rel = ".agents/skills/speckit-plan/SKILL.md"
        before_plan_hash = IntegrationManifest.load("codex", project).files[edited_rel]
        (project / edited_rel).write_bytes(b"User-edited plan skill\n")

        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 0, result.output

        tasks_rel = ".agents/skills/speckit-tasks/SKILL.md"
        content = (project / tasks_rel).read_bytes()
        assert b"Preset tasks body" in content

        manifest = IntegrationManifest.load("codex", project)
        assert manifest.files[tasks_rel] == hashlib.sha256(content).hexdigest()
        assert manifest.files[edited_rel] == before_plan_hash
        assert edited_rel in manifest.check_modified()

    def test_refresh_requires_installed_integration(self, tmp_path: Path) -> None:
        project = _init_project(tmp_path, "claude")
        result = _run_in_project(project, ["integration", "refresh", "codex"])
        assert result.exit_code == 1
        assert "not installed" in strip_ansi(result.output)
