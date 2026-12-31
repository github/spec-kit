"""
Unit tests for extension skill auto-registration.

Tests cover:
- SKILL.md generation when skills mode was used during init
- No skills created when ai_skills not active
- SKILL.md content correctness
- Existing user-modified skills not overwritten
- Skill cleanup on extension removal
- Registry metadata includes registered_skills
"""

import json
import os
import stat
import pytest
import tempfile
import shutil
import yaml
from pathlib import Path
from typing import Any

from specify_cli.extensions import (
    ExtensionManifest,
    ExtensionManager,
)


# ===== Helpers =====

def _create_init_options(
    project_root: Path, ai: str = "claude", ai_skills: Any = True
):
    """Write a .specify/init-options.json file."""
    opts_dir = project_root / ".specify"
    opts_dir.mkdir(parents=True, exist_ok=True)
    opts_file = opts_dir / "init-options.json"
    opts_file.write_text(json.dumps({
        "ai": ai,
        "ai_skills": ai_skills,
        "script": "sh",
    }), encoding="utf-8")


def _create_skills_dir(project_root: Path, ai: str = "claude") -> Path:
    """Create and return the expected skills directory for the given agent."""
    # Match the logic in _get_skills_dir() from specify_cli
    from specify_cli import AGENT_CONFIG

    agent_config = AGENT_CONFIG.get(ai, {})
    agent_folder = agent_config.get("folder", "")
    if agent_folder:
        skills_dir = project_root / agent_folder.rstrip("/") / "skills"
    else:
        skills_dir = project_root / ".agents" / "skills"

    skills_dir.mkdir(parents=True, exist_ok=True)
    return skills_dir


def _create_extension_dir(temp_dir: Path, ext_id: str = "test-ext") -> Path:
    """Create a complete extension directory with manifest and command files."""
    ext_dir = temp_dir / ext_id
    ext_dir.mkdir()

    manifest_data = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "Test Extension",
            "version": "1.0.0",
            "description": "A test extension for skill registration",
        },
        "requires": {
            "speckit_version": ">=0.1.0",
        },
        "provides": {
            "commands": [
                {
                    "name": f"speckit.{ext_id}.hello",
                    "file": "commands/hello.md",
                    "description": "Test hello command",
                },
                {
                    "name": f"speckit.{ext_id}.world",
                    "file": "commands/world.md",
                    "description": "Test world command",
                },
            ]
        },
    }

    with open(ext_dir / "extension.yml", "w") as f:
        yaml.safe_dump(manifest_data, f)

    commands_dir = ext_dir / "commands"
    commands_dir.mkdir()

    (commands_dir / "hello.md").write_text(
        "---\n"
        "description: \"Test hello command\"\n"
        "---\n"
        "\n"
        "# Hello Command\n"
        "\n"
        "Run this to say hello.\n"
        "$ARGUMENTS\n"
    )

    (commands_dir / "world.md").write_text(
        "---\n"
        "description: \"Test world command\"\n"
        "---\n"
        "\n"
        "# World Command\n"
        "\n"
        "Run this to greet the world.\n"
    )

    return ext_dir


def _create_extension_dir_with_aliases(
    temp_dir: Path, ext_id: str, command_specs: list
) -> Path:
    """Create an extension directory whose commands carry aliases.

    ``command_specs`` is a list of ``(short_name, [alias, ...])`` tuples;
    the primary command name is ``speckit.<ext_id>.<short_name>`` and each
    alias is used verbatim as its own tracked/rendered command name,
    mirroring how ``CommandRegistrar.register_commands()`` tracks and
    returns primary + alias names flattened together (#2948).
    """
    ext_dir = temp_dir / ext_id
    ext_dir.mkdir()

    commands = []
    for short_name, aliases in command_specs:
        commands.append({
            "name": f"speckit.{ext_id}.{short_name}",
            "file": f"commands/{short_name}.md",
            "description": f"Test {short_name} command",
            "aliases": list(aliases),
        })

    manifest_data = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "Test Extension",
            "version": "1.0.0",
            "description": "A test extension for alias skill registration",
        },
        "requires": {
            "speckit_version": ">=0.1.0",
        },
        "provides": {"commands": commands},
    }

    with open(ext_dir / "extension.yml", "w") as f:
        yaml.safe_dump(manifest_data, f)

    commands_dir = ext_dir / "commands"
    commands_dir.mkdir()
    for short_name, _aliases in command_specs:
        (commands_dir / f"{short_name}.md").write_text(
            "---\n"
            f"description: \"Test {short_name} command\"\n"
            "---\n"
            "\n"
            f"# {short_name.title()} Command\n"
            "\n"
            f"Run this to {short_name}.\n"
        )

    return ext_dir


def _create_unicode_extension_dir(temp_dir: Path, ext_id: str = "uni-ext") -> Path:
    """Create an extension whose command description contains non-ASCII characters."""
    ext_dir = temp_dir / ext_id
    ext_dir.mkdir()
    description = "Prüfe Konformität der Implementierung"

    manifest_data = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "Unicode Extension",
            "version": "1.0.0",
            "description": description,
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {
            "commands": [
                {
                    "name": f"speckit.{ext_id}.hello",
                    "file": "commands/hello.md",
                    "description": description,
                },
            ]
        },
    }

    with open(ext_dir / "extension.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(manifest_data, f, allow_unicode=True)

    commands_dir = ext_dir / "commands"
    commands_dir.mkdir()
    (commands_dir / "hello.md").write_text(
        "---\n"
        f'description: "{description}"\n'
        "---\n"
        "\n"
        "# Hello\n"
        "\n"
        "Body.\n",
        encoding="utf-8",
    )
    return ext_dir


def _create_dashed_description_extension_dir(
    temp_dir: Path, ext_id: str = "dash-ext"
) -> Path:
    """Create an extension whose command description contains a ``---`` run.

    A ``---`` inside the description survives into the generated SKILL.md
    frontmatter and exercises the delimiter-line parsing used when reading
    metadata.source back during removal (regression guard for the
    split("---", 2) substring bug, mirroring #3590).
    """
    ext_dir = temp_dir / ext_id
    ext_dir.mkdir()
    description = "Separate sections with --- markers"

    manifest_data = {
        "schema_version": "1.0",
        "extension": {
            "id": ext_id,
            "name": "Dashed Extension",
            "version": "1.0.0",
            "description": description,
        },
        "requires": {"speckit_version": ">=0.1.0"},
        "provides": {
            "commands": [
                {
                    "name": f"speckit.{ext_id}.hello",
                    "file": "commands/hello.md",
                    "description": description,
                },
            ]
        },
    }

    with open(ext_dir / "extension.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(manifest_data, f, allow_unicode=True)

    commands_dir = ext_dir / "commands"
    commands_dir.mkdir()
    (commands_dir / "hello.md").write_text(
        "---\n"
        f'description: "{description}"\n'
        "---\n"
        "\n"
        "# Hello\n"
        "\n"
        "Body.\n",
        encoding="utf-8",
    )
    return ext_dir


def _can_create_symlink(temp_dir: Path) -> bool:
    """Return True when the current platform/user can create file symlinks."""
    target = temp_dir / "symlink-target.txt"
    link = temp_dir / "symlink-link.txt"
    target.write_text("ok", encoding="utf-8")
    try:
        os.symlink(target, link)
    except OSError:
        return False
    return link.is_symlink()


# ===== Fixtures =====

@pytest.fixture
def temp_dir():
    """Create a temporary directory for tests."""
    tmpdir = tempfile.mkdtemp()
    yield Path(tmpdir)
    shutil.rmtree(tmpdir)


@pytest.fixture
def project_dir(temp_dir):
    """Create a mock spec-kit project directory."""
    proj_dir = temp_dir / "project"
    proj_dir.mkdir()

    # Create .specify directory
    specify_dir = proj_dir / ".specify"
    specify_dir.mkdir()

    return proj_dir


@pytest.fixture
def extension_dir(temp_dir):
    """Create a complete extension directory."""
    return _create_extension_dir(temp_dir)


@pytest.fixture
def skills_project(project_dir):
    """Create a project with skills mode enabled and skills directory."""
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills_dir = _create_skills_dir(project_dir, ai="claude")
    return project_dir, skills_dir


@pytest.fixture
def no_skills_project(project_dir):
    """Create a project without skills mode."""
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    return project_dir


# ===== ExtensionManager._get_skills_dir Tests =====

class TestExtensionManagerGetSkillsDir:
    """Test _get_skills_dir() on ExtensionManager."""

    def test_returns_skills_dir_when_active(self, skills_project):
        """Should return skills dir when ai_skills is true and dir exists."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result == skills_dir

    def test_returns_none_when_no_ai_skills(self, no_skills_project):
        """Should return None when ai_skills is false and not create the dir."""
        manager = ExtensionManager(no_skills_project)
        result = manager._get_skills_dir()
        assert result is None
        # Ensure the directory was NOT created on disk
        from specify_cli import _get_skills_dir as resolve_skills_dir
        skills_path = resolve_skills_dir(no_skills_project, "claude")
        assert not skills_path.exists()

    def test_returns_none_when_no_init_options(self, project_dir):
        """Should return None when init-options.json is missing and not create any dir."""
        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result is None
        # No agent skills directory should have been created
        assert not (project_dir / ".claude" / "skills").exists()
        assert not (project_dir / ".agents" / "skills").exists()

    def test_creates_skills_dir_on_demand(self, project_dir):
        """Should create skills dir when ai_skills is enabled but dir is missing."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        # Don't create the skills directory — _get_skills_dir should do it
        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result is not None
        assert result.is_dir()

    def test_read_only_lookup_does_not_create_skills_dir(self, project_dir):
        """Backup discovery can resolve the target without mutating the project."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        manager = ExtensionManager(project_dir)

        result = manager._get_skills_dir(create=False)

        assert result == project_dir / ".claude" / "skills"
        assert not result.exists()

    def test_returns_kimi_skills_dir_when_ai_skills_disabled(self, project_dir):
        """Kimi should still use its native skills dir when ai_skills is false."""
        _create_init_options(project_dir, ai="kimi", ai_skills=False)
        skills_dir = _create_skills_dir(project_dir, ai="kimi")
        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result == skills_dir

    def test_returns_none_when_ai_skills_is_non_boolean_truthy(self, project_dir):
        """Corrupted truthy ai_skills values should not enable skills mode."""
        _create_init_options(project_dir, ai="claude", ai_skills="false")

        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result is None
        assert not (project_dir / ".claude" / "skills").exists()

    def test_returns_none_for_non_dict_init_options(self, project_dir):
        """Corrupted-but-parseable init-options should not crash skill-dir lookup."""
        opts_file = project_dir / ".specify" / "init-options.json"
        opts_file.parent.mkdir(parents=True, exist_ok=True)
        opts_file.write_text("[]", encoding="utf-8")
        _create_skills_dir(project_dir, ai="claude")
        manager = ExtensionManager(project_dir)
        result = manager._get_skills_dir()
        assert result is None


# ===== Extension Skill Registration Tests =====

class TestExtensionSkillRegistration:
    """Test _register_extension_skills() on ExtensionManager."""

    def test_skills_created_when_ai_skills_active(self, skills_project, extension_dir):
        """Skills should be created when ai_skills is enabled."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Check that skill directories were created
        skill_dirs = sorted([d.name for d in skills_dir.iterdir() if d.is_dir()])
        assert "speckit-test-ext-hello" in skill_dirs
        assert "speckit-test-ext-world" in skill_dirs

    def test_skill_md_content_correct(self, skills_project, extension_dir):
        """SKILL.md should have correct agentskills.io structure."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text()

        # Check structure
        assert content.startswith("---\n")
        assert "name: speckit-test-ext-hello" in content
        assert "description:" in content
        assert "Test hello command" in content
        assert "source: extension:test-ext" in content
        assert "author: github-spec-kit" in content
        assert "compatibility:" in content
        assert "Run this to say hello." in content

    @pytest.mark.parametrize("register_commands", [False, True])
    @pytest.mark.parametrize("link_commands", [False, True])
    @pytest.mark.parametrize(
        ("author", "expected_author"),
        [
            ("acme-corp", "acme-corp"),
            ('Acme: "Platform"\nTeam', 'Acme: "Platform"\nTeam'),
            (None, "github-spec-kit"),
            ("", "github-spec-kit"),
            (123, "123"),
            (0, "0"),
            (False, "False"),
        ],
    )
    def test_extension_author_preserved(
        self,
        skills_project,
        extension_dir,
        register_commands,
        link_commands,
        author,
        expected_author,
    ):
        """Both skill generators retain attribution, including dev output and aliases."""
        project_dir, skills_dir = skills_project
        manifest_path = extension_dir / "extension.yml"
        data = yaml.safe_load(manifest_path.read_text())
        if author is not None:
            data["extension"]["author"] = author
        data["extension"]["version"] = "2.3.4"
        data["provides"]["commands"][0]["aliases"] = ["speckit.test-ext.greet"]
        manifest_path.write_text(yaml.safe_dump(data))

        ExtensionManager(project_dir).install_from_directory(
            extension_dir, "0.1.0",
            register_commands=register_commands, link_commands=link_commands,
        )

        names = ["hello", "world"]
        if register_commands:
            names.append("greet")
        for name in names:
            content = (skills_dir / f"speckit-test-ext-{name}" / "SKILL.md").read_text()
            frontmatter = yaml.safe_load(content.split("---", 2)[1])
            assert frontmatter["metadata"]["author"] == expected_author
            assert "test-ext" in frontmatter["metadata"]["source"]
            assert frontmatter["metadata"]["version"] == "2.3.4"

    def test_skill_md_has_parseable_yaml(self, skills_project, extension_dir):
        """Generated SKILL.md should contain valid, parseable YAML frontmatter."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        content = skill_file.read_text()

        assert content.startswith("---\n")
        parts = content.split("---", 2)
        assert len(parts) >= 3
        parsed = yaml.safe_load(parts[1])
        assert isinstance(parsed, dict)
        assert parsed["name"] == "speckit-test-ext-hello"
        assert "description" in parsed
        assert parsed["disable-model-invocation"] is False

    def test_argument_hint_preserved_for_extension_command(
        self, skills_project, temp_dir
    ):
        """argument-hint from an extension command must survive into SKILL.md.

        Regression for #2903: the field was dropped for extension-provided
        commands while being kept for core template commands. The source
        description is intentionally long so it folds across multiple lines
        when serialized, guarding against an in-place string injection that
        would split the folded scalar and produce invalid YAML.
        """
        project_dir, skills_dir = skills_project

        long_description = (
            "Build and maintain a lean, static context/ knowledge folder so "
            "coding agents load only what is relevant and save tokens"
        )
        arg_hint = "<init | update | list | check> [area] [slug] [-- notes]"

        ext_dir = temp_dir / "hint-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "hint-ext",
                "name": "Hint Extension",
                "version": "1.0.0",
                "description": "Extension exercising argument-hint preservation",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.hint-ext.build-context",
                        "file": "commands/build-context.md",
                        "description": long_description,
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)
        commands_dir = ext_dir / "commands"
        commands_dir.mkdir()
        (commands_dir / "build-context.md").write_text(
            "---\n"
            f'description: "{long_description}"\n'
            f'argument-hint: "{arg_hint}"\n'
            "---\n"
            "\n"
            "# Build Context\n"
            "\n"
            "Do the thing.\n"
            "$ARGUMENTS\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        skill_file = skills_dir / "speckit-hint-ext-build-context" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text(encoding="utf-8")

        # Frontmatter must parse cleanly even though the description folds.
        parts = content.split("---", 2)
        assert len(parts) >= 3
        parsed = yaml.safe_load(parts[1])
        assert parsed["argument-hint"] == arg_hint
        assert parsed["description"] == long_description

    def test_argument_hint_not_added_for_non_claude_agent(self, project_dir, temp_dir):
        """argument-hint must stay Claude-only — other skills agents are untouched.

        The hint is carried only for integrations that support it (currently
        Claude, the sole integration defining inject_argument_hint). A non-Claude
        skills agent such as kimi must keep the shared build_skill_frontmatter
        shape (name/description/compatibility/metadata) with no argument-hint.
        """
        _create_init_options(project_dir, ai="kimi", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="kimi")

        arg_hint = "<init | update | list | check> [area]"
        ext_dir = temp_dir / "hint-ext-kimi"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "hint-ext-kimi",
                "name": "Hint Extension Kimi",
                "version": "1.0.0",
                "description": "Extension exercising argument-hint gating",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.hint-ext-kimi.build-context",
                        "file": "commands/build-context.md",
                        "description": "Build context",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)
        commands_dir = ext_dir / "commands"
        commands_dir.mkdir()
        (commands_dir / "build-context.md").write_text(
            "---\n"
            'description: "Build context"\n'
            f'argument-hint: "{arg_hint}"\n'
            "---\n"
            "\n"
            "# Build Context\n"
            "\n"
            "Do the thing.\n"
            "$ARGUMENTS\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        skill_file = skills_dir / "speckit-hint-ext-kimi-build-context" / "SKILL.md"
        assert skill_file.exists()
        parsed = yaml.safe_load(skill_file.read_text(encoding="utf-8").split("---", 2)[1])
        assert "argument-hint" not in parsed

    def test_skill_md_unicode(self, skills_project, temp_dir):
        """SKILL.md generation should preserve non-ASCII characters."""
        project_dir, skills_dir = skills_project
        ext_dir = _create_unicode_extension_dir(temp_dir)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        skill_file = skills_dir / "speckit-uni-ext-hello" / "SKILL.md"
        content = skill_file.read_text(encoding="utf-8")

        assert "Prüfe Konformität" in content

    def test_no_skills_when_ai_skills_disabled(self, no_skills_project, extension_dir):
        """No skills should be created when ai_skills is false."""
        manager = ExtensionManager(no_skills_project)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Verify registry
        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_skills"] == []

    def test_no_skills_when_init_options_missing(self, project_dir, extension_dir):
        """No skills should be created when init-options.json is absent."""
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_skills"] == []

    def test_existing_skill_not_overwritten(self, skills_project, extension_dir):
        """Pre-existing SKILL.md should not be overwritten."""
        project_dir, skills_dir = skills_project

        # Pre-create a custom skill
        custom_dir = skills_dir / "speckit-test-ext-hello"
        custom_dir.mkdir(parents=True)
        custom_content = "# My Custom Hello Skill\nUser-modified content\n"
        (custom_dir / "SKILL.md").write_text(custom_content)

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Custom skill should be untouched
        assert (custom_dir / "SKILL.md").read_text() == custom_content

        # But the other skill should still be created
        metadata = manager.registry.get(manifest.id)
        assert "speckit-test-ext-world" in metadata["registered_skills"]
        # The pre-existing one should NOT be in registered_skills (it was skipped)
        assert "speckit-test-ext-hello" not in metadata["registered_skills"]

    def test_existing_skill_directory_without_marker_is_not_modified(
        self, skills_project, extension_dir
    ):
        """A user directory without SKILL.md must not become extension-owned."""
        project_dir, skills_dir = skills_project
        custom_dir = skills_dir / "speckit-test-ext-hello"
        custom_dir.mkdir(parents=True)
        support_file = custom_dir / "support.txt"
        support_file.write_text("USER CONTENT", encoding="utf-8")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert support_file.read_text(encoding="utf-8") == "USER CONTENT"
        assert not (custom_dir / "SKILL.md").exists()
        metadata = manager.registry.get(manifest.id)
        assert "speckit-test-ext-hello" not in metadata["registered_skills"]
        assert "speckit-test-ext-world" in metadata["registered_skills"]

    def test_dev_skill_symlink_refreshes_existing_cache(
        self, skills_project, extension_dir, temp_dir
    ):
        """Dev-mode skill symlinks should refresh rendered cache content."""
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert skill_file.is_symlink()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")

        (extension_dir / "commands" / "hello.md").write_text(
            "---\n"
            "description: \"Updated test hello command\"\n"
            "---\n"
            "\n"
            "# Hello Command\n"
            "\n"
            "Run this updated hello.\n"
        )

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        assert "speckit-test-ext-hello" in written
        assert "Run this updated hello." in skill_file.read_text(encoding="utf-8")

    def test_codex_dev_skill_registration_replaces_existing_dev_symlink(
        self, project_dir, extension_dir, temp_dir
    ):
        """Codex dev skill registration should migrate prior dev symlinks to files."""
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        _create_init_options(project_dir, ai="codex", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="codex")
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file = (
            extension_dir
            / ".specify-dev"
            / "extension-skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        )
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text("old linked content", encoding="utf-8")
        os.symlink(os.path.relpath(cache_file, skill_file.parent), skill_file)

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        assert "speckit-test-ext-hello" in written
        assert skill_file.exists()
        assert not skill_file.is_symlink()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")
        assert cache_file.read_text(encoding="utf-8") == "old linked content"

    def test_codex_dev_skill_registration_preserves_unrelated_symlink(
        self, project_dir, extension_dir, temp_dir
    ):
        """Codex dev registration should not overwrite user-owned symlinks."""
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        _create_init_options(project_dir, ai="codex", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="codex")
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        unrelated_cache_file = (
            temp_dir
            / "other-extension"
            / ".specify-dev"
            / "extension-skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        )
        unrelated_cache_file.parent.mkdir(parents=True)
        unrelated_cache_file.write_text("user-owned linked content", encoding="utf-8")
        os.symlink(
            os.path.relpath(unrelated_cache_file, skill_file.parent), skill_file
        )

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        assert "speckit-test-ext-hello" not in written
        assert skill_file.is_symlink()
        assert skill_file.resolve(strict=True) == unrelated_cache_file.resolve()
        assert unrelated_cache_file.read_text(encoding="utf-8") == (
            "user-owned linked content"
        )

    def test_dev_skill_registration_falls_back_to_copy_when_symlink_fails(
        self, skills_project, extension_dir, monkeypatch
    ):
        """Dev-mode skill registration works when Windows cannot create symlinks."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        def raise_windows_symlink_error(target, link):
            raise OSError("A required privilege is not held by the client")

        monkeypatch.setattr(
            "specify_cli.extensions.os.symlink", raise_windows_symlink_error
        )

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert "speckit-test-ext-hello" in written
        assert skill_file.exists()
        assert not skill_file.is_symlink()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")
        assert (
            extension_dir
            / ".specify-dev"
            / "extension-skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        ).exists()

    def test_dev_skill_registration_falls_back_to_copy_when_relpath_fails(
        self, skills_project, extension_dir, monkeypatch
    ):
        """Dev-mode skill registration stays functional across Windows drive roots."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        def raise_relpath_error(path, start=None):
            raise ValueError("path is on mount 'D:', start on mount 'C:'")

        monkeypatch.setattr(
            "specify_cli.extensions.os.path.relpath", raise_relpath_error
        )

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert "speckit-test-ext-hello" in written
        assert skill_file.exists()
        assert not skill_file.is_symlink()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")
        assert (
            extension_dir
            / ".specify-dev"
            / "extension-skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        ).exists()

    def test_dev_skill_registration_falls_back_to_copy_when_cache_write_fails(
        self, skills_project, extension_dir, monkeypatch
    ):
        """Dev-mode skill registration stays functional when the dev cache is unwritable."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")
        original_write_text = Path.write_text

        def raise_cache_write_error(path, *args, **kwargs):
            if ".specify-dev" in path.parts:
                raise OSError("cache is not writable")
            return original_write_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", raise_cache_write_error)

        written = manager._register_extension_skills(
            manifest,
            extension_dir,
            link_outputs=True,
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert "speckit-test-ext-hello" in written
        assert skill_file.exists()
        assert not skill_file.is_symlink()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")
        assert not (
            extension_dir
            / ".specify-dev"
            / "extension-skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        ).exists()

    def test_registered_skills_in_registry(self, skills_project, extension_dir):
        """Registry should contain registered_skills list."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert "registered_skills" in metadata
        assert len(metadata["registered_skills"]) == 2
        assert "speckit-test-ext-hello" in metadata["registered_skills"]
        assert "speckit-test-ext-world" in metadata["registered_skills"]

    def test_kimi_uses_hyphenated_skill_names(self, project_dir, temp_dir):
        """Kimi agent should use the same hyphenated skill names as hooks."""
        _create_init_options(project_dir, ai="kimi", ai_skills=True)
        _create_skills_dir(project_dir, ai="kimi")
        ext_dir = _create_extension_dir(temp_dir, ext_id="test-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert "speckit-test-ext-hello" in metadata["registered_skills"]
        assert "speckit-test-ext-world" in metadata["registered_skills"]

    def test_kimi_creates_skills_when_ai_skills_disabled(self, project_dir, temp_dir):
        """Kimi should still auto-register extension skills in native-skills mode."""
        _create_init_options(project_dir, ai="kimi", ai_skills=False)
        skills_dir = _create_skills_dir(project_dir, ai="kimi")
        ext_dir = _create_extension_dir(temp_dir, ext_id="test-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert "speckit-test-ext-hello" in metadata["registered_skills"]
        assert "speckit-test-ext-world" in metadata["registered_skills"]
        assert (skills_dir / "speckit-test-ext-hello" / "SKILL.md").exists()

    def test_skill_registration_resolves_script_placeholders(self, project_dir, temp_dir):
        """Auto-registered extension skills should resolve script placeholders."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")

        ext_dir = temp_dir / "scripted-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "scripted-ext",
                "name": "Scripted Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.scripted-ext.plan",
                        "file": "commands/plan.md",
                        "description": "Scripted plan command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "plan.md").write_text(
            "---\n"
            "description: Scripted plan command\n"
            "scripts:\n"
            "  sh: ../../scripts/bash/setup-plan.sh --json \"{ARGS}\"\n"
            "---\n\n"
            "Run {SCRIPT}\n"
            "Review templates/checklist.md and memory/constitution.md for __AGENT__.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-scripted-ext-plan" / "SKILL.md").read_text()
        assert "{SCRIPT}" not in content
        assert "{ARGS}" not in content
        assert "__AGENT__" not in content
        assert '.specify/scripts/bash/setup-plan.sh --json "$ARGUMENTS"' in content
        assert ".specify/templates/checklist.md" in content
        assert ".specify/memory/constitution.md" in content

    def test_skill_registration_uses_extension_local_script_paths(self, project_dir, temp_dir):
        """Auto-registered skills should not rewrite extension scripts into core scripts."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")

        ext_dir = temp_dir / "scripted-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "scripted-ext",
                "name": "Scripted Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.scripted-ext.check",
                        "file": "commands/check.md",
                        "description": "Scripted check command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "scripts" / "bash").mkdir(parents=True)
        (ext_dir / "scripts" / "bash" / "resolve-skill.sh").write_text(
            "#!/usr/bin/env bash\n"
        )
        (ext_dir / "scripts" / "bash" / "ensure-skills.sh").write_text(
            "#!/usr/bin/env bash\n"
        )
        (ext_dir / "commands" / "check.md").write_text(
            "---\n"
            "description: Scripted check command\n"
            "scripts:\n"
            '  sh: scripts/bash/resolve-skill.sh "{ARGS}"\n'
            "---\n\n"
            "Run {SCRIPT}\n"
            "Then run scripts/bash/ensure-skills.sh.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-scripted-ext-check" / "SKILL.md").read_text()
        assert "{SCRIPT}" not in content
        assert "{ARGS}" not in content
        assert (
            '.specify/extensions/scripted-ext/scripts/bash/resolve-skill.sh "$ARGUMENTS"'
            in content
        )
        assert ".specify/extensions/scripted-ext/scripts/bash/ensure-skills.sh" in content
        assert ".specify/scripts/bash/resolve-skill.sh" not in content
        assert ".specify/scripts/bash/ensure-skills.sh" not in content

    def test_skill_registration_rewrites_extension_subdir_paths(self, project_dir, temp_dir):
        """Auto-registered skills should resolve extension-relative subdir
        references (agents/, knowledge-base/) to their installed location,
        matching the rewrite already applied by register_commands() (#2101)."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")

        ext_dir = temp_dir / "path-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "path-ext",
                "name": "Path Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.path-ext.run",
                        "file": "commands/run.md",
                        "description": "Run command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "agents" / "control").mkdir(parents=True)
        (ext_dir / "agents" / "control" / "commander.md").write_text("# Commander\n")
        (ext_dir / "knowledge-base").mkdir()
        (ext_dir / "knowledge-base" / "agent-scores.yaml").write_text("scores: {}\n")
        (ext_dir / "templates").mkdir()
        (ext_dir / "templates" / "kill-report.md").write_text("# Kill Report\n")

        (ext_dir / "commands" / "run.md").write_text(
            "---\n"
            "description: Run command\n"
            "---\n\n"
            "Read agents/control/commander.md and knowledge-base/agent-scores.yaml.\n"
            "Use templates/kill-report.md as the report template.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-path-ext-run" / "SKILL.md").read_text()
        assert ".specify/extensions/path-ext/agents/control/commander.md" in content
        assert ".specify/extensions/path-ext/knowledge-base/agent-scores.yaml" in content
        # extension's own templates/ dir must resolve under the extension,
        # not the project-level .specify/templates/
        assert ".specify/extensions/path-ext/templates/kill-report.md" in content
        assert "Read agents/control" not in content
        assert "and knowledge-base/" not in content

    @pytest.mark.parametrize(
        ("ai", "expected_invocation"),
        [
            ("claude", "/speckit-plan"),
            ("copilot", "/speckit-plan"),
            ("codex", "$speckit-plan"),
            ("kimi", "/skill:speckit-plan"),
            ("zcode", "$speckit-plan"),
            ("bob", "/speckit-plan"),
        ],
    )
    def test_skill_registration_resolves_command_ref_tokens(
        self, project_dir, temp_dir, ai, expected_invocation
    ):
        """Auto-registered skills should resolve explicit command ref tokens."""
        _create_init_options(project_dir, ai=ai, ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai=ai)

        ext_dir = temp_dir / "command-ref-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "command-ref-ext",
                "name": "Command Ref Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.command-ref-ext.run",
                        "file": "commands/run.md",
                        "description": "Run command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "run.md").write_text(
            "---\n"
            "description: Run command\n"
            "---\n\n"
            "Use __SPECKIT_COMMAND_PLAN__ before proceeding.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-command-ref-ext-run" / "SKILL.md").read_text()
        assert "__SPECKIT_COMMAND_PLAN__" not in content
        assert expected_invocation in content

    def test_skill_registration_resolves_hyphenated_command_ref_tokens(
        self, project_dir, temp_dir
    ):
        """Command names containing a hyphen resolve like any other name."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")

        ext_dir = temp_dir / "hyphen-ref-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "hyphen-ref-ext",
                "name": "Hyphen Ref Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.hyphen-ref-ext.run",
                        "file": "commands/run.md",
                        "description": "Run command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "run.md").write_text(
            "---\n"
            "description: Run command\n"
            "---\n\n"
            "Use __SPECKIT_COMMAND_AGENT-CONTEXT_UPDATE__ before proceeding.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-hyphen-ref-ext-run" / "SKILL.md").read_text()
        assert "__SPECKIT_COMMAND_AGENT-CONTEXT_UPDATE__" not in content
        assert "/speckit-agent-context-update" in content

    def test_skill_registration_does_not_rewrite_literal_speckit_text(
        self, project_dir, temp_dir
    ):
        """Auto-registered skills should leave literal speckit text untouched."""
        _create_init_options(project_dir, ai="codex", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="codex")

        ext_dir = temp_dir / "literal-ref-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "literal-ref-ext",
                "name": "Literal Ref Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.literal-ref-ext.run",
                        "file": "commands/run.md",
                        "description": "Run command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "run.md").write_text(
            "---\n"
            "description: Run command\n"
            "---\n\n"
            "Literal slash form: /speckit.foo.bar\n"
            "Literal skill form: /speckit-plan\n"
            "Literal bare form: speckit.foo.bar\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        content = (skills_dir / "speckit-literal-ref-ext-run" / "SKILL.md").read_text()
        assert "/speckit.foo.bar" in content
        assert "/speckit-plan" in content
        assert "speckit.foo.bar" in content
        assert "/speckit-foo-bar" not in content
        assert "$speckit-plan" not in content

    def test_missing_command_file_skipped(self, skills_project, temp_dir):
        """Commands with missing source files should be skipped gracefully."""
        project_dir, skills_dir = skills_project

        ext_dir = temp_dir / "missing-cmd-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "missing-cmd-ext",
                "name": "Missing Cmd Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.missing-cmd-ext.exists",
                        "file": "commands/exists.md",
                        "description": "Exists",
                    },
                    {
                        "name": "speckit.missing-cmd-ext.ghost",
                        "file": "commands/ghost.md",
                        "description": "Does not exist",
                    },
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "exists.md").write_text(
            "---\ndescription: Exists\n---\n\n# Exists\n\nBody.\n"
        )
        # Intentionally do NOT create ghost.md

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert "speckit-missing-cmd-ext-exists" in metadata["registered_skills"]
        assert "speckit-missing-cmd-ext-ghost" not in metadata["registered_skills"]

    @pytest.mark.parametrize("ai", ["claude", "codex"])
    def test_skills_registered_when_dir_missing(self, project_dir, temp_dir, ai):
        """Extension add should create skills dir on demand and register skills.

        Regression test for https://github.com/github/spec-kit/issues/2682:
        when an extension is installed before the agent skills directory exists,
        skills must still be materialized (the directory is created on demand).
        """
        _create_init_options(project_dir, ai=ai, ai_skills=True)
        # Deliberately do NOT create the skills directory
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        # Skills dir should have been created automatically
        from specify_cli import _get_skills_dir as resolve_skills_dir
        skills_dir = resolve_skills_dir(project_dir, ai)
        assert skills_dir.is_dir()

        # SKILL.md files should exist
        assert (skills_dir / "speckit-early-ext-hello" / "SKILL.md").exists()
        assert (skills_dir / "speckit-early-ext-world" / "SKILL.md").exists()

        # Registry should record them
        metadata = manager.registry.get(manifest.id)
        assert len(metadata["registered_skills"]) == 2
        assert "speckit-early-ext-hello" in metadata["registered_skills"]
        assert "speckit-early-ext-world" in metadata["registered_skills"]

    def test_commands_registered_when_claude_skills_dir_missing(self, project_dir, temp_dir):
        """Extension install should not silently skip Claude when skills dir is missing."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        (project_dir / ".claude").mkdir()
        # Deliberately do NOT create .claude/skills
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        skills_dir = project_dir / ".claude" / "skills"
        assert skills_dir.is_dir()

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_commands"] == {
            "claude": [
                "speckit.early-ext.hello",
                "speckit.early-ext.world",
            ]
        }
        assert metadata["registered_skills"] == []

        skill_file = skills_dir / "speckit-early-ext-hello" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text(encoding="utf-8")
        assert "source: early-ext:commands/hello.md" in content

    def test_hermes_global_skills_dir_used_when_marker_is_recovered(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Hermes recovery must not use the project marker as the output dir."""
        home = temp_dir / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {
            "hermes": [
                "speckit.early-ext.hello",
                "speckit.early-ext.world",
            ]
        }
        assert metadata["registered_skills"] == []

        global_skills_dir = home / ".hermes" / "skills"
        assert (
            global_skills_dir / "speckit-early-ext-hello" / "SKILL.md"
        ).exists()
        assert (
            global_skills_dir / "speckit-early-ext-world" / "SKILL.md"
        ).exists()

        marker = project_dir / ".hermes" / "skills"
        assert marker.is_dir()
        assert list(marker.glob("speckit-*/SKILL.md")) == []

    def test_hermes_get_skills_dir_creates_global_output_dir(
        self, project_dir, temp_dir, monkeypatch
    ):
        """ExtensionManager should create the agent-specific output dir it returns."""
        home = temp_dir / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)

        manager = ExtensionManager(project_dir)
        skills_dir = manager._get_skills_dir()

        assert skills_dir == home / ".hermes" / "skills"
        assert skills_dir.is_dir()
        assert (project_dir / ".hermes" / "skills").is_dir()

    def test_unusable_hermes_global_skills_dir_skips_skill_registration(
        self, project_dir, temp_dir, monkeypatch, capsys
    ):
        """An unusable agent-specific output dir should warn and skip skills."""
        home = temp_dir / "home"
        hermes_dir = home / ".hermes"
        hermes_dir.mkdir(parents=True)
        (hermes_dir / "skills").write_text("not a directory", encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)
        ext_dir = _create_extension_dir(temp_dir, ext_id="blocked-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_skills"] == []
        captured = capsys.readouterr()
        assert "Warning:" in captured.out
        assert "Continuing without skill registration." in captured.out

    def test_detect_dir_marker_file_does_not_register_hermes_commands(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Regular files at detect_dir marker paths should not detect agents."""
        home = temp_dir / "home"
        global_skills_dir = home / ".hermes" / "skills"
        global_skills_dir.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)
        marker_parent = project_dir / ".hermes"
        marker_parent.mkdir()
        marker_file = marker_parent / "skills"
        marker_file.write_text("not a directory", encoding="utf-8")
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        assert marker_file.is_file()
        assert marker_file.read_text(encoding="utf-8") == "not a directory"
        assert not (
            global_skills_dir / "speckit-early-ext-hello" / "SKILL.md"
        ).exists()
        assert not (
            global_skills_dir / "speckit-early-ext-world" / "SKILL.md"
        ).exists()

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {}
        assert metadata["registered_skills"] == []

    def test_non_boolean_ai_skills_does_not_recover_missing_skills_dir(
        self, project_dir, temp_dir
    ):
        """Corrupted truthy ai_skills values should not recover skills dirs."""
        _create_init_options(project_dir, ai="claude", ai_skills="false")
        (project_dir / ".claude").mkdir()
        # Deliberately do NOT create .claude/skills.
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {}
        assert metadata["registered_skills"] == []
        assert not (project_dir / ".claude" / "skills").exists()

    def test_non_boolean_ai_skills_does_not_skip_default_agent_reregistration(
        self, project_dir, temp_dir
    ):
        """Corrupted ai_skills values should not trigger skills-mode skips."""
        _create_init_options(project_dir, ai="copilot", ai_skills="false")
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )
        manager.register_enabled_extensions_for_agent("copilot")

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {
            "copilot": [
                "speckit.early-ext.hello",
                "speckit.early-ext.world",
            ]
        }
        assert metadata["registered_skills"] == []
        assert (project_dir / ".github" / "agents").is_dir()

    def test_one_failing_extension_does_not_abort_the_rest(
        self, project_dir, temp_dir, monkeypatch
    ):
        """A single failing extension must not block registration of the others.

        Regression for #2950: ``register_enabled_extensions_for_agent`` iterates
        enabled extensions; before the per-extension isolation, the first one
        that raised (e.g. an OSError writing a command file) aborted the loop and
        the exception propagated, so every later extension was silently skipped.
        """
        from specify_cli.extensions import CommandRegistrar

        _create_init_options(project_dir, ai="claude", ai_skills=False)
        manager = ExtensionManager(project_dir)
        # Two enabled extensions; the first one iterated ("aaa-fail") will raise.
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="aaa-fail"), "0.1.0",
            register_commands=False,
        )
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="bbb-ok"), "0.1.0",
            register_commands=False,
        )

        original = CommandRegistrar.register_commands_for_agent

        def flaky(self, agent_name, manifest, ext_dir, project_root, link_outputs=False, **kwargs):
            if manifest.id == "aaa-fail":
                raise OSError("simulated command-file write failure")
            return original(
                self, agent_name, manifest, ext_dir, project_root,
                link_outputs=link_outputs,
            )

        monkeypatch.setattr(CommandRegistrar, "register_commands_for_agent", flaky)

        # Must not propagate, despite the first extension failing.
        manager.register_enabled_extensions_for_agent("claude")

        # The healthy extension was still registered for the agent...
        ok_meta = manager.registry.get("bbb-ok")
        assert "claude" in ok_meta["registered_commands"], (
            "a later extension must still register after an earlier one fails (#2950)"
        )
        # ...and the failing one was not.
        fail_meta = manager.registry.get("aaa-fail")
        assert "claude" not in fail_meta.get("registered_commands", {})

    def test_skill_registration_failure_preserves_registered_commands(
        self, project_dir, temp_dir, monkeypatch, capsys
    ):
        """Persist successful command registration even if skills fail.

        If command files are written but skill generation raises, the command
        registry must still be updated so later unregister/cleanup can find the
        command files.
        """
        _create_init_options(project_dir, ai="claude", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="skill-fail"), "0.1.0",
            register_commands=False,
        )

        def fail_skills(self, manifest, ext_dir, link_outputs=False):
            raise OSError("simulated skill directory failure")

        monkeypatch.setattr(
            ExtensionManager, "_register_extension_skills", fail_skills
        )

        manager.register_enabled_extensions_for_agent("claude")

        metadata = manager.registry.get("skill-fail")
        assert metadata is not None
        assert metadata["registered_commands"] == {
            "claude": [
                "speckit.skill-fail.hello",
                "speckit.skill-fail.world",
            ]
        }
        assert metadata["registered_skills"] == []

        captured = capsys.readouterr()
        assert "register extension skills for extension 'skill-fail'" in captured.out
        assert "Continuing with available registration results" in captured.out

    def test_rescaffold_toggle_command_to_skills_removes_stale_extension_command_file(
        self, project_dir, temp_dir
    ):
        """Toggling the *same* active agent from command mode to skills mode
        must remove the stale extension command-mode artifact, not just add
        the skills-mode one.

        Copilot stays the active agent throughout (mirroring ``integration
        upgrade copilot --skills``, not a switch to a different agent).
        ``register_enabled_extensions_for_agent`` skips the commands phase
        once ``skills_mode_active`` is true, but before this fix it never
        removed the ``.agent.md`` file (and ``registered_commands["copilot"]``
        entry) the commands phase previously wrote while command mode was
        active — leaving both artifacts on disk at once and violating the
        command/skill mutual-exclusion the PR description claims (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        cmd_file = agents_dir / "speckit.toggle-ext.hello.agent.md"
        assert cmd_file.exists(), "sanity: command mode should write .agent.md"

        # Toggle ai_skills on for the same active agent (copilot) and
        # rescaffold, mirroring `integration upgrade copilot --skills`.
        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        assert not cmd_file.exists(), (
            "the stale command-mode .agent.md file must be removed once "
            "this agent toggles to skills mode, not left alongside the "
            "new SKILL.md (#2948)"
        )
        metadata = manager.registry.get("toggle-ext")
        registered_commands = metadata.get("registered_commands", {})
        assert not registered_commands.get("copilot"), (
            "registered_commands tracking for copilot must be cleared "
            "once its command file is removed on toggle (#2948)"
        )
        skills_dir = project_dir / ".github" / "skills"
        skill_file = skills_dir / "speckit-toggle-ext-hello" / "SKILL.md"
        assert skill_file.exists(), "sanity: skills mode should write SKILL.md"

    def test_toggle_command_to_skills_preserves_old_extension_command_on_skills_failure(
        self, project_dir, temp_dir, monkeypatch
    ):
        """An extension command->skills toggle must not destroy the old
        command artifact before the new skill registration has actually
        succeeded.

        Mirrors the analogous preset-side fix
        (``test_toggle_command_to_skills_preserves_old_command_on_skills_failure``
        in ``tests/specify_cli/presets/test_manager_commands.py``): before the fix, the stale
        command-mode file/tracking was unregistered unconditionally as soon
        as the commands phase was skipped for ``skills_mode_active``,
        regardless of whether the subsequent, independently-fallible
        ``_register_extension_skills()`` call actually succeeded. If skills
        raises, the exception handler just warns and continues, leaving
        neither the old command file nor a new skill file (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-fail-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        cmd_file = agents_dir / "speckit.toggle-fail-ext.hello.agent.md"
        assert cmd_file.exists(), "sanity: command mode should write .agent.md"
        metadata = manager.registry.get("toggle-fail-ext")
        assert metadata.get("registered_commands", {}).get("copilot"), (
            "sanity: the command-mode write should be tracked for copilot"
        )

        # Toggle ai_skills on for the same active agent (copilot), but with
        # skills registration injected to fail.
        _create_init_options(project_dir, ai="copilot", ai_skills=True)

        def _raise_register_extension_skills(*args, **kwargs):
            raise OSError("simulated extension skills-phase failure")

        monkeypatch.setattr(
            manager, "_register_extension_skills", _raise_register_extension_skills
        )
        manager.register_enabled_extensions_for_agent("copilot")

        assert cmd_file.exists(), (
            "the old command-mode artifact must survive when the "
            "replacement skills registration fails — deleting it before "
            "the new artifact is confirmed leaves neither in place (#2948)"
        )
        metadata = manager.registry.get("toggle-fail-ext")
        assert metadata.get("registered_commands", {}).get("copilot"), (
            "registered_commands must keep tracking copilot's still-live "
            "command file when the skills replacement failed (#2948)"
        )

    def test_toggle_command_to_skills_empty_result_preserves_old_extension_command(
        self, project_dir, temp_dir
    ):
        """An empty (non-raising) skills result must not delete any old
        extension command artifact.

        Deleting both of the extension's own installed command source
        files makes ``_register_extension_skills`` genuinely return ``[]``
        for copilot without raising — a real "missing source" case, not an
        injected exception — which must leave both old command-mode
        artifacts and their tracking untouched (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-empty-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        hello_cmd_file = agents_dir / "speckit.toggle-empty-ext.hello.agent.md"
        world_cmd_file = agents_dir / "speckit.toggle-empty-ext.world.agent.md"
        assert hello_cmd_file.exists() and world_cmd_file.exists(), (
            "sanity: command mode should have written both command files"
        )

        # Remove both installed command sources so _register_extension_skills
        # can find nothing to render for either command.
        ext_commands_dir = manager.extensions_dir / "toggle-empty-ext" / "commands"
        (ext_commands_dir / "hello.md").unlink()
        (ext_commands_dir / "world.md").unlink()

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        assert hello_cmd_file.exists() and world_cmd_file.exists(), (
            "an empty (non-raising) skills registration result must not "
            "cause the old command-mode artifacts to be deleted (#2948)"
        )
        metadata = manager.registry.get("toggle-empty-ext")
        registered_commands = metadata.get("registered_commands", {}).get("copilot", [])
        assert set(registered_commands) == {
            "speckit.toggle-empty-ext.hello", "speckit.toggle-empty-ext.world",
        }, (
            "registered_commands must keep tracking copilot's still-live "
            "command files when nothing was actually replaced (#2948)"
        )
        skills_dir = project_dir / ".github" / "skills"
        assert not (skills_dir / "speckit-toggle-empty-ext-hello").exists(), (
            "sanity: no skill should have been written when both sources "
            "were missing"
        )
        assert not (skills_dir / "speckit-toggle-empty-ext-world").exists()

    def test_toggle_command_to_skills_partial_result_only_removes_replaced_extension_command(
        self, project_dir, temp_dir
    ):
        """Only the extension command whose skill replacement actually
        landed is retired.

        A two-command extension (hello, world) where only ``world``'s
        installed source goes missing right before the toggle, so
        ``_register_extension_skills`` genuinely returns a partial result
        (only ``hello``'s skill). ``hello``'s old command artifact must be
        retired; ``world``'s must survive with its tracking intact, since
        no replacement for it landed (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-partial-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        hello_cmd_file = agents_dir / "speckit.toggle-partial-ext.hello.agent.md"
        world_cmd_file = agents_dir / "speckit.toggle-partial-ext.world.agent.md"
        assert hello_cmd_file.exists() and world_cmd_file.exists(), (
            "sanity: command mode should have written both command files"
        )

        # Remove only world's installed source so its skill replacement is
        # silently skipped (missing source), while hello's succeeds.
        ext_commands_dir = manager.extensions_dir / "toggle-partial-ext" / "commands"
        (ext_commands_dir / "world.md").unlink()

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        assert not hello_cmd_file.exists(), (
            "hello's old command artifact must be retired since its skill "
            "replacement actually landed (#2948)"
        )
        assert world_cmd_file.exists(), (
            "world's old command artifact must survive since its skill "
            "replacement never landed (missing source) (#2948)"
        )
        metadata = manager.registry.get("toggle-partial-ext")
        registered_commands = metadata.get("registered_commands", {}).get("copilot", [])
        assert registered_commands == ["speckit.toggle-partial-ext.world"], (
            "registered_commands must stop tracking hello (retired) but "
            "keep tracking world (still live) (#2948)"
        )
        skills_dir = project_dir / ".github" / "skills"
        assert (skills_dir / "speckit-toggle-partial-ext-hello" / "SKILL.md").exists()
        assert not (skills_dir / "speckit-toggle-partial-ext-world").exists()

    def test_toggle_skills_to_command_empty_result_preserves_old_extension_skill(
        self, project_dir, temp_dir
    ):
        """An empty (non-raising) command result must not delete any old
        extension skill artifact.

        Mirror image of the empty-result command->skills case: deleting
        both of the extension's own installed command source files makes
        ``register_commands_for_agent`` genuinely return an empty/falsy
        result for copilot without raising, which must leave both old
        skill-mode artifacts and their tracking untouched (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-skill-empty-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        skills_dir = project_dir / ".github" / "skills"
        hello_skill_file = skills_dir / "speckit-toggle-skill-empty-ext-hello" / "SKILL.md"
        world_skill_file = skills_dir / "speckit-toggle-skill-empty-ext-world" / "SKILL.md"
        assert hello_skill_file.exists() and world_skill_file.exists(), (
            "sanity: skills mode should have written both SKILL.md mirrors"
        )

        # Remove both installed command sources so register_commands_for_agent
        # can find nothing to render for either command.
        ext_commands_dir = manager.extensions_dir / "toggle-skill-empty-ext" / "commands"
        (ext_commands_dir / "hello.md").unlink()
        (ext_commands_dir / "world.md").unlink()

        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager.register_enabled_extensions_for_agent("copilot")

        assert hello_skill_file.exists() and world_skill_file.exists(), (
            "an empty (non-raising) command registration result must not "
            "cause the old skills-mode artifacts to be deleted (#2948)"
        )
        metadata = manager.registry.get("toggle-skill-empty-ext")
        registered_skills = metadata.get("registered_skills", [])
        assert {
            "speckit-toggle-skill-empty-ext-hello",
            "speckit-toggle-skill-empty-ext-world",
        } <= set(registered_skills), (
            "registered_skills must keep tracking copilot's still-live "
            "skill files when nothing was actually replaced (#2948)"
        )

    def test_toggle_skills_to_command_partial_result_only_removes_replaced_extension_skill(
        self, project_dir, temp_dir
    ):
        """Only the extension skill whose command replacement actually
        landed is retired.

        Mirror image of the partial-result command->skills case: a
        two-command extension where only ``world``'s installed source goes
        missing right before the toggle, so ``register_commands_for_agent``
        genuinely returns a partial result (only ``hello``'s command).
        ``hello``'s old skill artifact must be retired; ``world``'s must
        survive with its tracking intact, since no replacement for it
        landed (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-skill-partial-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        skills_dir = project_dir / ".github" / "skills"
        hello_skill_file = skills_dir / "speckit-toggle-skill-partial-ext-hello" / "SKILL.md"
        world_skill_file = skills_dir / "speckit-toggle-skill-partial-ext-world" / "SKILL.md"
        assert hello_skill_file.exists() and world_skill_file.exists(), (
            "sanity: skills mode should have written both SKILL.md mirrors"
        )

        # Remove only world's installed source so its command replacement
        # is silently skipped (missing source), while hello's succeeds.
        ext_commands_dir = manager.extensions_dir / "toggle-skill-partial-ext" / "commands"
        (ext_commands_dir / "world.md").unlink()

        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager.register_enabled_extensions_for_agent("copilot")

        assert not hello_skill_file.exists(), (
            "hello's old skill artifact must be retired since its command "
            "replacement actually landed (#2948)"
        )
        assert world_skill_file.exists(), (
            "world's old skill artifact must survive since its command "
            "replacement never landed (missing source) (#2948)"
        )
        metadata = manager.registry.get("toggle-skill-partial-ext")
        registered_skills = metadata.get("registered_skills", [])
        assert "speckit-toggle-skill-partial-ext-hello" not in registered_skills, (
            "hello must stop being tracked as a skill once its artifact "
            "has been unregistered (#2948)"
        )
        assert "speckit-toggle-skill-partial-ext-world" in registered_skills, (
            "world must keep being tracked as a skill since its old "
            "artifact is still on disk (#2948)"
        )

    def test_toggle_command_to_skills_retires_alias_group_when_primary_skill_lands(
        self, project_dir, temp_dir
    ):
        """An extension command's aliases must be retired together with
        its primary once the primary's skill replacement lands.

        ``CommandRegistrar.register_commands_for_agent()`` tracks and
        returns primary + alias names flattened together, but
        ``_register_extension_skills()`` only ever renders/returns the
        *primary* command name's skill. Without grouping by primary, the
        alias command artifact and its tracking entry would survive
        forever even after mutual exclusion is otherwise enforced for the
        primary (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir_with_aliases(
                temp_dir, "alias-group-success-ext",
                [("hello", ["speckit.hello-alias"])],
            ),
            "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        primary_cmd_file = agents_dir / "speckit.alias-group-success-ext.hello.agent.md"
        alias_cmd_file = agents_dir / "speckit.hello-alias.agent.md"
        assert primary_cmd_file.exists() and alias_cmd_file.exists(), (
            "sanity: command mode should have written both the primary "
            "and alias command files"
        )
        metadata = manager.registry.get("alias-group-success-ext")
        assert set(metadata["registered_commands"].get("copilot", [])) == {
            "speckit.alias-group-success-ext.hello", "speckit.hello-alias",
        }, "sanity: both primary and alias should be tracked for copilot"

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        assert not primary_cmd_file.exists(), (
            "the primary's old command artifact must be retired once its "
            "skill replacement lands (#2948)"
        )
        assert not alias_cmd_file.exists(), (
            "the alias's old command artifact must be retired together "
            "with its primary once the primary's skill replacement lands "
            "(#2948)"
        )
        metadata = manager.registry.get("alias-group-success-ext")
        registered_commands = metadata.get("registered_commands", {})
        assert not registered_commands.get("copilot"), (
            "neither the primary nor the alias should remain tracked as "
            "commands once both artifacts are retired (#2948)"
        )
        skill_file = (
            project_dir / ".github" / "skills"
            / "speckit-alias-group-success-ext-hello" / "SKILL.md"
        )
        assert skill_file.exists(), "sanity: the primary's skill should have been written"

    def test_toggle_command_to_skills_keeps_alias_group_when_primary_skill_missing(
        self, project_dir, temp_dir
    ):
        """An extension command's aliases must survive together with its
        primary when the primary's skill replacement never lands.

        Mirror image of the group-retirement case: deleting the
        extension's own installed command source makes
        ``_register_extension_skills`` genuinely return nothing for the
        primary, so neither the primary nor its alias have a real
        replacement — both old command artifacts and their tracking must
        survive (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir_with_aliases(
                temp_dir, "alias-group-failure-ext",
                [("hello", ["speckit.hello-alias-2"])],
            ),
            "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        primary_cmd_file = agents_dir / "speckit.alias-group-failure-ext.hello.agent.md"
        alias_cmd_file = agents_dir / "speckit.hello-alias-2.agent.md"
        assert primary_cmd_file.exists() and alias_cmd_file.exists(), (
            "sanity: command mode should have written both the primary "
            "and alias command files"
        )

        # Remove the installed source so _register_extension_skills can
        # find nothing to render for the primary command.
        ext_commands_dir = manager.extensions_dir / "alias-group-failure-ext" / "commands"
        (ext_commands_dir / "hello.md").unlink()

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        assert primary_cmd_file.exists(), (
            "the primary's old command artifact must survive since its "
            "skill replacement never landed (#2948)"
        )
        assert alias_cmd_file.exists(), (
            "the alias's old command artifact must survive together with "
            "its primary since neither has a real replacement (#2948)"
        )
        metadata = manager.registry.get("alias-group-failure-ext")
        assert set(metadata["registered_commands"].get("copilot", [])) == {
            "speckit.alias-group-failure-ext.hello", "speckit.hello-alias-2",
        }, (
            "both the primary and alias must keep being tracked since "
            "nothing was actually replaced (#2948)"
        )
        skill_file = (
            project_dir / ".github" / "skills"
            / "speckit-alias-group-failure-ext-hello" / "SKILL.md"
        )
        assert not skill_file.exists(), (
            "sanity: no skill should have been written when the source "
            "was missing"
        )

    def test_rescaffold_toggle_skills_to_command_removes_stale_extension_skill_file(
        self, project_dir, temp_dir
    ):
        """Toggling the *same* active agent from skills mode to command mode
        must remove the stale extension skills-mode artifact, not just add
        the command-mode one.

        Mirror image of the command->skills toggle: ``_register_extension_skills``
        returns an empty list once skills mode is off for this agent (its
        skills directory no longer resolves), but before this fix an empty
        result was silently treated as "nothing to register" rather than
        "this agent's skill was rendered here previously and is now stale",
        so the ``SKILL.md`` this extension wrote while skills mode was
        active stayed on disk even though a fresh ``.agent.md`` was written
        right alongside it (#2948).
        """
        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="toggle-ext2"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("copilot")

        skills_dir = project_dir / ".github" / "skills"
        skill_file = skills_dir / "speckit-toggle-ext2-hello" / "SKILL.md"
        assert skill_file.exists(), "sanity: skills mode should write SKILL.md"

        # Toggle ai_skills off for the same active agent (copilot) and
        # rescaffold, mirroring `integration upgrade copilot --commands`.
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager.register_enabled_extensions_for_agent("copilot")

        agents_dir = project_dir / ".github" / "agents"
        cmd_file = agents_dir / "speckit.toggle-ext2.hello.agent.md"
        assert cmd_file.exists(), "sanity: command mode should write .agent.md"

        assert not skill_file.exists(), (
            "the stale skills-mode SKILL.md file must be removed once this "
            "agent toggles to command mode, not left alongside the new "
            ".agent.md (#2948)"
        )
        metadata = manager.registry.get("toggle-ext2")
        registered_skills = metadata.get("registered_skills", [])
        assert "speckit-toggle-ext2-hello" not in registered_skills, (
            "registered_skills tracking must be cleared for the removed "
            "skill file, not left dangling once it's orphaned (#2948)"
        )

    def test_toggle_to_command_preserves_tracking_for_mirror_in_other_agent_dir(
        self, project_dir, temp_dir
    ):
        """Skills->command toggle cleanup must not drop global tracking for a
        skill name that still has a mirror under a *different* agent's
        skills directory from an earlier activation.

        ``registered_skills`` is a flat, agent-agnostic list for extensions
        (skills are only ever rendered for the currently active agent, by
        design). Auggie is activated first (skills mode), writing a mirror
        under ``.augment/skills``. Copilot is then activated (also skills
        mode), writing its own mirror under ``.github/skills`` for the same
        skill names — the flat list already contains those names, so
        nothing new is added. Copilot is then toggled to command mode: its
        own ``.github/skills`` mirror becomes stale and must be removed,
        but the still-existing Auggie mirror means the extension still
        globally owns these skill names. Before this fix, the recompute
        after toggle-cleanup only checked *copilot's* directory, so it
        dropped the names from ``registered_skills`` entirely — losing
        track of Auggie's still-existing mirror, which a later `remove()`
        would then never find and clean up (or restore during override
        reconciliation), permanently orphaning it (#2948).
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="multi-agent-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("auggie")

        auggie_skills_dir = project_dir / ".augment" / "skills"
        auggie_hello = auggie_skills_dir / "speckit-multi-agent-ext-hello" / "SKILL.md"
        auggie_world = auggie_skills_dir / "speckit-multi-agent-ext-world" / "SKILL.md"
        assert auggie_hello.exists() and auggie_world.exists(), (
            "sanity: auggie's skills-mode activation should mirror both "
            "extension commands as SKILL.md files"
        )

        # Activate copilot in skills mode too (no intervening removal of
        # auggie's mirrors) — the same extension's skills get mirrored a
        # second time, under a different agent's directory.
        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        copilot_skills_dir = project_dir / ".github" / "skills"
        copilot_hello = copilot_skills_dir / "speckit-multi-agent-ext-hello" / "SKILL.md"
        copilot_world = copilot_skills_dir / "speckit-multi-agent-ext-world" / "SKILL.md"
        assert copilot_hello.exists() and copilot_world.exists(), (
            "sanity: copilot's skills-mode activation should also mirror "
            "both extension commands"
        )

        # Toggle copilot to command mode (mirroring `integration upgrade
        # copilot --commands`) — copilot's mirror is now stale.
        _create_init_options(project_dir, ai="copilot", ai_skills=False)
        manager.register_enabled_extensions_for_agent("copilot")

        assert not copilot_hello.exists() and not copilot_world.exists(), (
            "copilot's own stale skills-mode mirrors must be removed once "
            "it toggles to command mode"
        )
        assert auggie_hello.exists() and auggie_world.exists(), (
            "auggie's mirrors from an earlier activation must be left "
            "untouched by copilot's own toggle cleanup"
        )

        metadata = manager.registry.get("multi-agent-ext")
        registered_skills = metadata.get("registered_skills", [])
        assert set(registered_skills) == {
            "speckit-multi-agent-ext-hello",
            "speckit-multi-agent-ext-world",
        }, (
            "registered_skills must retain both names: auggie's mirrors "
            "still exist on disk, so the extension still globally owns "
            "these skill names even though copilot's own copy is now gone "
            "(#2948)"
        )

        # Full removal must still find and clean up Auggie's remaining
        # mirrors via the preserved tracking.
        assert manager.remove("multi-agent-ext") is True
        assert not auggie_hello.exists() and not auggie_world.exists(), (
            "removal must clean up every remaining extension-owned mirror, "
            "not just the ones under the last-active agent's directory — "
            "this only works if registered_skills tracking wasn't "
            "prematurely dropped during the earlier toggle (#2948)"
        )

    def test_remove_while_second_agent_still_in_skills_mode_cleans_up_first_agent_mirror(
        self, project_dir, temp_dir
    ):
        """Full extension removal must clean up every previously-active
        agent's mirror, not just the currently active one, even with no
        intervening toggle.

        Auggie is activated first (skills mode), writing a mirror.
        Copilot is then activated (also skills mode, still active at
        removal time) and writes its own mirror for the same names.
        ``remove()`` calls ``_unregister_extension_skills(registered_skills,
        extension_id)`` with no explicit ``skills_dir`` — genuinely
        unscoped, "clean up everywhere this extension owns something".
        Before this fix, omitting ``skills_dir`` caused the method to
        resolve the *currently active* agent's directory via
        ``_get_skills_dir()`` and take the scoped fast path instead of the
        all-directory fallback scan, so only Copilot's mirror was removed
        and Auggie's was silently left orphaned (#2948).
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="remove-multi-agent-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("auggie")

        auggie_skills_dir = project_dir / ".augment" / "skills"
        auggie_hello = auggie_skills_dir / "speckit-remove-multi-agent-ext-hello" / "SKILL.md"
        auggie_world = auggie_skills_dir / "speckit-remove-multi-agent-ext-world" / "SKILL.md"
        assert auggie_hello.exists() and auggie_world.exists(), (
            "sanity: auggie's skills-mode activation should mirror both "
            "extension commands as SKILL.md files"
        )

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        copilot_skills_dir = project_dir / ".github" / "skills"
        copilot_hello = copilot_skills_dir / "speckit-remove-multi-agent-ext-hello" / "SKILL.md"
        copilot_world = copilot_skills_dir / "speckit-remove-multi-agent-ext-world" / "SKILL.md"
        assert copilot_hello.exists() and copilot_world.exists(), (
            "sanity: copilot's skills-mode activation should also mirror "
            "both extension commands"
        )

        # Remove the extension while copilot (the second agent) is still
        # the active, skills-mode agent — no toggle, no intervening
        # rescaffold for auggie.
        assert manager.remove("remove-multi-agent-ext") is True

        assert not copilot_hello.exists() and not copilot_world.exists(), (
            "sanity: the currently active agent's mirrors must be removed"
        )
        assert not auggie_hello.exists() and not auggie_world.exists(), (
            "removal must also clean up the first agent's (auggie) "
            "mirrors even though it is no longer the active agent — "
            "omitting skills_dir must trigger the all-directory fallback "
            "scan, not silently narrow to the currently active agent's "
            "directory (#2948)"
        )

    def test_unscoped_cleanup_preserves_unqualified_hermes_home_skill(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Flat registry provenance cannot own another project's home output."""
        home = temp_dir / "home"
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)
        skill_name = "speckit-hermes-cleanup-hello"
        skill_dir = home / ".hermes" / "skills" / skill_name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\n"
            "name: speckit-hermes-cleanup-hello\n"
            "metadata:\n"
            "  source: extension:hermes-cleanup\n"
            "---\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        manager._unregister_extension_skills(
            [skill_name], "hermes-cleanup"
        )

        assert skill_dir.exists()

    def test_unregister_agent_artifacts_stays_scoped_when_agent_dir_absent(
        self, project_dir, temp_dir
    ):
        """``unregister_agent_artifacts`` must remain scoped to the given
        agent even when that agent's own skills directory does not exist —
        it must never fall through to the genuinely-unscoped, all-directory
        removal semantics reserved for ``remove()``.

        Auggie and Copilot are both activated in skills mode, each writing
        its own mirror. ``unregister_agent_artifacts("cursor-agent")`` is
        then called for a supported agent that was *never* activated, so
        its skills directory does not exist on disk. Before this fix, the
        caller converted the resolved-but-absent directory to ``None``
        before calling ``_unregister_extension_skills`` — and after the
        prior fix (1d8f9e3), omitting ``skills_dir`` means "scan and clean
        up every configured agent's directory", not "this specific agent
        has nothing to clean up". That silently deleted Auggie's and
        Copilot's still-live mirrors while "cleaning up" an agent that was
        never even active.
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="scoped-unregister-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("auggie")

        auggie_skills_dir = project_dir / ".augment" / "skills"
        auggie_hello = auggie_skills_dir / "speckit-scoped-unregister-ext-hello" / "SKILL.md"
        auggie_world = auggie_skills_dir / "speckit-scoped-unregister-ext-world" / "SKILL.md"
        assert auggie_hello.exists() and auggie_world.exists(), (
            "sanity: auggie's skills-mode activation should mirror both "
            "extension commands as SKILL.md files"
        )

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        copilot_skills_dir = project_dir / ".github" / "skills"
        copilot_hello = copilot_skills_dir / "speckit-scoped-unregister-ext-hello" / "SKILL.md"
        copilot_world = copilot_skills_dir / "speckit-scoped-unregister-ext-world" / "SKILL.md"
        assert copilot_hello.exists() and copilot_world.exists(), (
            "sanity: copilot's skills-mode activation should also mirror "
            "both extension commands"
        )

        cursor_skills_dir = project_dir / ".cursor" / "skills"
        assert not cursor_skills_dir.exists(), (
            "sanity: cursor-agent was never activated so it has no "
            "skills directory on disk"
        )

        # Unregister artifacts for an agent that was never activated (its
        # skills directory is absent). This must be a no-op with respect
        # to other agents' live mirrors.
        manager.unregister_agent_artifacts("cursor-agent")

        assert auggie_hello.exists() and auggie_world.exists(), (
            "unregistering a never-activated agent's artifacts must not "
            "delete auggie's live mirror — an absent target directory "
            "must not widen cleanup to every configured agent directory"
        )
        assert copilot_hello.exists() and copilot_world.exists(), (
            "unregistering a never-activated agent's artifacts must not "
            "delete copilot's live mirror — an absent target directory "
            "must not widen cleanup to every configured agent directory"
        )

    def test_unregister_agent_artifacts_preserves_tracking_for_other_agent_mirror(
        self, project_dir, temp_dir
    ):
        """Present-directory reconciliation in ``unregister_agent_artifacts``
        must not drop global ``registered_skills`` tracking for a name that
        still has a marker-verified mirror under a *different* agent's
        directory.

        Auggie and Copilot are both activated in skills mode, each writing
        its own mirror for the same extension skill names into the single,
        agent-agnostic flat ``registered_skills`` list.
        ``unregister_agent_artifacts("auggie")`` removes auggie's own
        mirror (its directory exists, so the fast path finds and deletes
        it) — but before this fix, the registry reconciliation afterward
        only checked whether each name still existed under *auggie's* own
        (now-empty) directory, concluding every name was gone and wiping
        ``registered_skills`` to ``[]`` even though Copilot's mirror was
        still live and now untracked. A later full ``remove()`` would then
        read an empty registry and leave Copilot's mirror permanently
        orphaned (#2948).
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir, ext_id="dual-agent-unregister-ext"), "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("auggie")

        auggie_skills_dir = project_dir / ".augment" / "skills"
        auggie_hello = auggie_skills_dir / "speckit-dual-agent-unregister-ext-hello" / "SKILL.md"
        auggie_world = auggie_skills_dir / "speckit-dual-agent-unregister-ext-world" / "SKILL.md"
        assert auggie_hello.exists() and auggie_world.exists(), (
            "sanity: auggie's skills-mode activation should mirror both "
            "extension commands as SKILL.md files"
        )

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        copilot_skills_dir = project_dir / ".github" / "skills"
        copilot_hello = copilot_skills_dir / "speckit-dual-agent-unregister-ext-hello" / "SKILL.md"
        copilot_world = copilot_skills_dir / "speckit-dual-agent-unregister-ext-world" / "SKILL.md"
        assert copilot_hello.exists() and copilot_world.exists(), (
            "sanity: copilot's skills-mode activation should also mirror "
            "both extension commands"
        )

        # Unregister artifacts for auggie only (its directory exists and
        # is cleaned up), while copilot's mirror is untouched and remains
        # live on disk.
        manager.unregister_agent_artifacts("auggie")

        assert not auggie_hello.exists() and not auggie_world.exists(), (
            "sanity: auggie's own mirror must be removed"
        )
        assert copilot_hello.exists() and copilot_world.exists(), (
            "sanity: copilot's mirror must be untouched by an auggie-scoped "
            "unregister call"
        )

        registry_metadata = manager.registry.get("dual-agent-unregister-ext")
        tracked = registry_metadata.get("registered_skills", [])
        assert "speckit-dual-agent-unregister-ext-hello" in tracked, (
            "registered_skills tracking must be preserved for names still "
            "owned by copilot's live mirror, even though they were removed "
            "from auggie's own (now nonexistent) directory — reconciling "
            "against only the just-cleaned agent's directory incorrectly "
            "concludes the name is gone everywhere (#2948)"
        )
        assert "speckit-dual-agent-unregister-ext-world" in tracked, (
            "registered_skills tracking must be preserved for names still "
            "owned by copilot's live mirror, even though they were removed "
            "from auggie's own (now nonexistent) directory — reconciling "
            "against only the just-cleaned agent's directory incorrectly "
            "concludes the name is gone everywhere (#2948)"
        )

        # A subsequent full extension removal must still find and clean up
        # copilot's remaining mirror via the preserved tracking.
        assert manager.remove("dual-agent-unregister-ext") is True
        assert not copilot_hello.exists() and not copilot_world.exists(), (
            "full removal must clean up copilot's remaining mirror — this "
            "only works if registered_skills tracking wasn't prematurely "
            "dropped by the earlier auggie-scoped unregister call (#2948)"
        )

    def test_unregister_agent_artifacts_preserves_dashed_description_mirror_tracking(
        self, project_dir, temp_dir
    ):
        """A ``---`` substring in frontmatter must not hide mirror ownership."""
        extension_id = "dash-mirror-ext"
        skill_name = f"speckit-{extension_id}-hello"

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_dashed_description_extension_dir(
                temp_dir, ext_id=extension_id
            ),
            "0.1.0",
            register_commands=False,
        )
        manager.register_enabled_extensions_for_agent("auggie")

        _create_init_options(project_dir, ai="copilot", ai_skills=True)
        manager.register_enabled_extensions_for_agent("copilot")

        auggie_skill = (
            project_dir / ".augment" / "skills" / skill_name / "SKILL.md"
        )
        copilot_skill = (
            project_dir / ".github" / "skills" / skill_name / "SKILL.md"
        )
        assert auggie_skill.exists() and copilot_skill.exists()
        assert "--- markers" in copilot_skill.read_text(encoding="utf-8")

        manager.unregister_agent_artifacts("auggie")

        assert not auggie_skill.exists()
        assert copilot_skill.exists()
        metadata = manager.registry.get(extension_id)
        assert skill_name in metadata.get("registered_skills", []), (
            "tracking must survive while another marker-owned mirror exists"
        )

        assert manager.remove(extension_id) is True
        assert not copilot_skill.exists()

    def test_extension_owned_skill_names_rejects_symlinked_candidate_directory(
        self, project_dir, temp_dir
    ):
        """Provenance probing must not follow a symlinked candidate skills
        directory that escapes the project root, even when a marker-
        matching SKILL.md exists at the symlink target.

        Both ``_extension_owned_skill_names`` and its sibling
        ``_unregister_extension_skills`` previously called
        ``skills_candidate.resolve()`` and then checked children relative
        to that *already-resolved* candidate — so if the candidate
        directory itself (e.g. ``.gemini/skills``) was a symlink pointing
        outside the project root, both the resolve and the subsequent
        containment check silently passed *through* the symlink instead
        of rejecting it. A marker-matching ``SKILL.md`` at the symlink
        target would therefore be falsely attributed to the extension.
        """
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        external_dir = temp_dir / "external-skills-root"
        external_dir.mkdir()
        (external_dir / "precious_file.txt").write_text(
            "do not touch", encoding="utf-8"
        )
        external_skill_subdir = external_dir / "speckit-sym-escape-ext-hello"
        external_skill_subdir.mkdir()
        (external_skill_subdir / "SKILL.md").write_text(
            "---\n"
            "name: speckit-sym-escape-ext-hello\n"
            "description: external marker-matching skill\n"
            "metadata:\n"
            "  source: extension:sym-escape-ext\n"
            "---\n\n"
            "external body\n",
            encoding="utf-8",
        )

        gemini_dir = project_dir / ".gemini"
        gemini_dir.mkdir()
        os.symlink(str(external_dir), str(gemini_dir / "skills"))

        manager = ExtensionManager(project_dir)
        owned = manager._extension_owned_skill_names(
            ["speckit-sym-escape-ext-hello"], "sym-escape-ext"
        )

        assert owned == [], (
            "a symlinked candidate skills directory escaping the project "
            "root must never be followed for provenance attribution, "
            "even when a marker-matching SKILL.md exists at its target"
        )

    def test_unregister_extension_skills_fallback_does_not_follow_symlinked_dir(
        self, project_dir, temp_dir
    ):
        """Fallback removal scanning must not delete through a symlinked
        candidate skills directory escaping the project root.

        Mirrors the previous test but exercises the actual deletion path:
        before the fix, a symlinked ``.gemini/skills`` pointing outside
        the project root would be resolved and scanned, and the
        marker-matching external ``SKILL.md`` directory would be deleted
        via ``shutil.rmtree`` — collateral damage to unrelated external
        content (here, ``precious_file.txt`` sitting alongside it).
        """
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        external_dir = temp_dir / "external-skills-root2"
        external_dir.mkdir()
        precious_file = external_dir / "precious_file.txt"
        precious_file.write_text("do not touch", encoding="utf-8")
        external_skill_subdir = external_dir / "speckit-sym-escape-ext2-hello"
        external_skill_subdir.mkdir()
        external_skill_md = external_skill_subdir / "SKILL.md"
        external_skill_md.write_text(
            "---\n"
            "name: speckit-sym-escape-ext2-hello\n"
            "description: external marker-matching skill\n"
            "metadata:\n"
            "  source: extension:sym-escape-ext2\n"
            "---\n\n"
            "external body\n",
            encoding="utf-8",
        )

        gemini_dir = project_dir / ".gemini"
        gemini_dir.mkdir()
        os.symlink(str(external_dir), str(gemini_dir / "skills"))

        manager = ExtensionManager(project_dir)
        # Exercise the fallback scan (skills_dir=None) exactly as a full
        # `remove()` would invoke it.
        manager._unregister_extension_skills(
            ["speckit-sym-escape-ext2-hello"], "sym-escape-ext2"
        )

        assert precious_file.exists(), (
            "unrelated external content must survive: the fallback scan "
            "must never delete through a symlinked candidate directory "
            "escaping the project root"
        )
        assert external_skill_md.exists(), (
            "the external marker-matching skill directory itself must "
            "not be removed via a symlinked candidate path"
        )

    def test_unregister_extension_skills_fast_path_rejects_symlinked_explicit_dir(
        self, project_dir, temp_dir
    ):
        """Explicit-skills_dir fast path must reject a symlinked directory
        escaping the project root, mirroring the register-time call site
        where a caller resolves a specific agent's directory without
        side effects and passes it straight through.
        """
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        external_dir = temp_dir / "external-skills-root3"
        external_dir.mkdir()
        precious_file = external_dir / "precious_file.txt"
        precious_file.write_text("do not touch", encoding="utf-8")
        external_skill_subdir = external_dir / "speckit-sym-escape-ext3-hello"
        external_skill_subdir.mkdir()
        (external_skill_subdir / "SKILL.md").write_text(
            "---\n"
            "name: speckit-sym-escape-ext3-hello\n"
            "description: external marker-matching skill\n"
            "metadata:\n"
            "  source: extension:sym-escape-ext3\n"
            "---\n\n"
            "external body\n",
            encoding="utf-8",
        )

        gemini_dir = project_dir / ".gemini"
        gemini_dir.mkdir()
        symlinked_skills_dir = gemini_dir / "skills"
        os.symlink(str(external_dir), str(symlinked_skills_dir))

        manager = ExtensionManager(project_dir)
        manager._unregister_extension_skills(
            ["speckit-sym-escape-ext3-hello"],
            "sym-escape-ext3",
            skills_dir=symlinked_skills_dir,
        )

        assert precious_file.exists(), (
            "unrelated external content must survive: the fast path must "
            "refuse to delete through an explicit but symlinked skills_dir "
            "escaping the project root"
        )
        assert external_skill_subdir.exists(), (
            "the external marker-matching skill directory must not be "
            "removed via an explicit symlinked directory argument"
        )

    def test_extension_owned_skill_names_rejects_symlinked_child_skill_dir(
        self, project_dir, temp_dir
    ):
        """Provenance probing must reject a per-skill child directory that
        is itself a symlink, even when its resolved target stays inside
        the (real, non-symlinked) skills root.

        Both ``_extension_owned_skill_names`` and
        ``_unregister_extension_skills`` previously only validated the
        *parent* ``skills_dir`` for symlink escape, then resolved
        ``skills_dir / skill_name`` and checked containment relative to
        the already-resolved parent. A child symlink whose target
        resolves inside that same root passes that containment check, so
        a corrupted or attacker-controlled registry entry naming a
        symlink alias could cause a legitimate, unrelated skill directory
        to be falsely attributed as extension-owned via the alias.
        """
        skills_dir = project_dir / ".claude" / "skills"
        skills_dir.mkdir(parents=True)

        # A real, legitimately marker-matching skill directory under its
        # own name — this represents genuine extension-owned content.
        real_skill_dir = skills_dir / "speckit-child-sym-real"
        real_skill_dir.mkdir()
        (real_skill_dir / "SKILL.md").write_text(
            "---\n"
            "name: speckit-child-sym-real\n"
            "description: real skill\n"
            "metadata:\n"
            "  source: extension:child-sym-ext\n"
            "---\n\n"
            "real body\n",
            encoding="utf-8",
        )

        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        # A *different* registered name that is merely a symlink alias
        # pointing at the real skill directory above — both still live
        # inside the same, non-symlinked skills root.
        alias_name = "speckit-child-sym-alias"
        os.symlink(str(real_skill_dir), str(skills_dir / alias_name))

        manager = ExtensionManager(project_dir)
        owned = manager._extension_owned_skill_names(
            [alias_name], "child-sym-ext"
        )

        assert owned == [], (
            "a per-skill child directory that is itself a symlink must "
            "never be followed for provenance attribution, even when its "
            "resolved target remains inside the skills root"
        )

    def test_unregister_extension_skills_explicit_dir_rejects_symlinked_child(
        self, project_dir, temp_dir
    ):
        """Fast (explicit ``skills_dir``) removal path must refuse to
        delete through a per-skill child directory that is itself a
        symlink, even when the resolved target stays inside the skills
        root — deleting the resolved target would destroy a legitimate,
        differently-named skill directory via the alias.
        """
        skills_dir = project_dir / ".claude" / "skills"
        skills_dir.mkdir(parents=True)

        precious_skill_dir = skills_dir / "speckit-child-sym-precious"
        precious_skill_dir.mkdir()
        precious_skill_md = precious_skill_dir / "SKILL.md"
        precious_skill_md.write_text(
            "---\n"
            "name: speckit-child-sym-precious\n"
            "description: precious skill\n"
            "metadata:\n"
            "  source: extension:child-sym-ext2\n"
            "---\n\n"
            "precious body\n",
            encoding="utf-8",
        )

        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        alias_name = "speckit-child-sym-alias2"
        os.symlink(str(precious_skill_dir), str(skills_dir / alias_name))

        manager = ExtensionManager(project_dir)
        manager._unregister_extension_skills(
            [alias_name], "child-sym-ext2", skills_dir=skills_dir,
        )

        assert precious_skill_dir.exists(), (
            "the real skill directory reached only through a symlink "
            "alias must survive removal of the alias name (#2948)"
        )
        assert precious_skill_md.exists(), (
            "the real skill directory's SKILL.md must not be deleted via "
            "a differently-named symlink alias"
        )

    def test_unregister_extension_skills_fallback_rejects_symlinked_child(
        self, project_dir, temp_dir
    ):
        """Fallback (unscoped, ``skills_dir=None``) removal scan must also
        refuse to delete through a per-skill child symlink, mirroring the
        explicit-dir fast path.
        """
        skills_dir = project_dir / ".claude" / "skills"
        skills_dir.mkdir(parents=True)

        precious_skill_dir = skills_dir / "speckit-child-sym-precious3"
        precious_skill_dir.mkdir()
        precious_skill_md = precious_skill_dir / "SKILL.md"
        precious_skill_md.write_text(
            "---\n"
            "name: speckit-child-sym-precious3\n"
            "description: precious skill\n"
            "metadata:\n"
            "  source: extension:child-sym-ext3\n"
            "---\n\n"
            "precious body\n",
            encoding="utf-8",
        )

        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        alias_name = "speckit-child-sym-alias3"
        os.symlink(str(precious_skill_dir), str(skills_dir / alias_name))

        manager = ExtensionManager(project_dir)
        manager._unregister_extension_skills([alias_name], "child-sym-ext3")

        assert precious_skill_dir.exists(), (
            "the real skill directory reached only through a symlink "
            "alias must survive the unscoped fallback removal scan (#2948)"
        )
        assert precious_skill_md.exists(), (
            "the real skill directory's SKILL.md must not be deleted via "
            "a differently-named symlink alias during fallback removal"
        )

    def test_existing_agent_command_path_file_is_not_detected(
        self, project_dir, temp_dir
    ):
        """Existing files at command-dir paths should not count as detected agents."""
        _create_init_options(project_dir, ai="claude", ai_skills=False)
        claude_dir = project_dir / ".claude"
        claude_dir.mkdir()
        skills_file = claude_dir / "skills"
        skills_file.write_text("not a directory", encoding="utf-8")
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        assert skills_file.read_text(encoding="utf-8") == "not a directory"
        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {}
        assert metadata["registered_skills"] == []

    def test_missing_shared_skills_dir_registers_only_active_agent(self, project_dir, temp_dir):
        """Recreating shared skills dirs should not activate unrelated agents."""
        _create_init_options(project_dir, ai="agy", ai_skills=True)
        (project_dir / ".agents").mkdir()
        # Deliberately do NOT create .agents/skills, shared by agy and codex.
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        skills_dir = project_dir / ".agents" / "skills"
        assert skills_dir.is_dir()

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_commands"] == {
            "agy": [
                "speckit.early-ext.hello",
                "speckit.early-ext.world",
            ]
        }
        assert metadata["registered_skills"] == []

    def test_missing_shared_skills_dir_uses_normalized_guard_for_later_agents(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Shared-dir suppression should tolerate lexical path differences."""
        _create_init_options(project_dir, ai="agy", ai_skills=True)
        (project_dir / ".agents").mkdir()
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        from specify_cli.agents import CommandRegistrar as AgentRegistrar

        original_resolve_agent_dir = AgentRegistrar._resolve_agent_dir
        original_register_commands = AgentRegistrar.register_commands
        attempted_agents = []

        def resolve_codex_with_parent_segment(self, agent_name, agent_config, root):
            if agent_name == "codex":
                return root / ".agents" / ".." / ".agents" / "skills"
            return original_resolve_agent_dir(agent_name, agent_config, root)

        def record_registration(self, agent_name, *args, **kwargs):
            attempted_agents.append(agent_name)
            return original_register_commands(self, agent_name, *args, **kwargs)

        monkeypatch.setattr(
            AgentRegistrar, "_resolve_agent_dir", resolve_codex_with_parent_segment
        )
        monkeypatch.setattr(AgentRegistrar, "register_commands", record_registration)

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        assert attempted_agents == ["agy"]
        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {
            "agy": [
                "speckit.early-ext.hello",
                "speckit.early-ext.world",
            ]
        }
        assert metadata["registered_skills"] == []

    def test_missing_shared_skills_dir_write_oserror_does_not_register_other_agents(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Failed active registration must not make shared skills dirs detected."""
        _create_init_options(project_dir, ai="agy", ai_skills=True)
        (project_dir / ".agents").mkdir()
        # Deliberately do NOT create .agents/skills, shared by agy and codex.
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        from specify_cli.agents import CommandRegistrar as AgentRegistrar

        original_register_commands = AgentRegistrar.register_commands
        attempted_agents = []

        def fail_recovered_agy_registration(self, agent_name, *args, **kwargs):
            attempted_agents.append(agent_name)
            if agent_name == "agy":
                raise PermissionError("denied")
            return original_register_commands(self, agent_name, *args, **kwargs)

        monkeypatch.setattr(
            AgentRegistrar, "register_commands", fail_recovered_agy_registration
        )

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        skills_dir = project_dir / ".agents" / "skills"
        assert skills_dir.is_dir()
        assert attempted_agents == ["agy"]

        metadata = manager.registry.get(manifest.id)
        assert metadata is not None
        assert metadata["registered_commands"] == {}
        assert "speckit-early-ext-hello" in metadata["registered_skills"]
        assert "speckit-early-ext-world" in metadata["registered_skills"]

    def test_missing_active_skills_dir_does_not_follow_symlinked_parent(
        self, project_dir, temp_dir
    ):
        """Recovered command registration must reuse active skills-dir safety checks."""
        if not hasattr(os, "symlink"):
            pytest.skip("symlinks are unavailable")

        _create_init_options(project_dir, ai="claude", ai_skills=True)
        outside = temp_dir / "outside-claude"
        outside.mkdir()
        try:
            os.symlink(outside, project_dir / ".claude", target_is_directory=True)
        except OSError:
            pytest.skip("Current platform/user cannot create directory symlinks")
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_commands"] == {}
        assert metadata["registered_skills"] == []
        assert not (outside / "skills").exists()

    def test_missing_active_skills_dir_invalid_parent_skips_without_aborting(
        self, project_dir, temp_dir
    ):
        """Invalid active skill parents should not abort extension installation."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        (project_dir / ".claude").write_text("not a directory", encoding="utf-8")
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_commands"] == {}
        assert metadata["registered_skills"] == []

    def test_missing_active_skills_dir_write_oserror_skips_without_aborting(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Filesystem failures in recovered command registration should skip safely."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        (project_dir / ".claude").mkdir()
        ext_dir = _create_extension_dir(temp_dir, ext_id="early-ext")

        from specify_cli.agents import CommandRegistrar as AgentRegistrar

        original_register_commands = AgentRegistrar.register_commands

        def fail_recovered_claude_registration(self, agent_name, *args, **kwargs):
            if agent_name == "claude":
                raise PermissionError("denied")
            return original_register_commands(self, agent_name, *args, **kwargs)

        monkeypatch.setattr(
            AgentRegistrar, "register_commands", fail_recovered_claude_registration
        )

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=True
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_commands"] == {}
        assert "speckit-early-ext-hello" in metadata["registered_skills"]
        assert "speckit-early-ext-world" in metadata["registered_skills"]



# ===== Regression test: upgrade-overwrites-copilot-skills (#3849) =====

class TestRegisterExtensionSkillsForceFlag:
    """Regression tests for the ``force`` flag on ``_register_extension_skills``.

    Issue #3849: ``integration upgrade --force`` called ``setup()`` which
    regenerated all core-template SKILL.md files, then called
    ``register_enabled_extensions_for_agent()``.  The skip-guard in
    ``_register_extension_skills`` treated the freshly-written core files as
    existing user content and skipped every extension skill, leaving only core
    template content on disk.

    The fix introduces ``force=True`` in the upgrade path so the guard does not
    fire for core-template files that setup() just wrote.
    """

    def test_force_false_skips_existing_skill(self, project_dir, temp_dir):
        """Without force=True the skip guard must still protect existing files."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")
        ext_dir = _create_extension_dir(temp_dir)

        # Manually pre-create a SKILL.md as if setup() had already written it
        skill_subdir = skills_dir / "speckit-test-ext-hello"
        skill_subdir.mkdir(parents=True, exist_ok=True)
        skill_file = skill_subdir / "SKILL.md"
        skill_file.write_text("core-template content only", encoding="utf-8")

        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(ext_dir / "extension.yml")

        # Default (force=False): existing file must not be overwritten
        written = manager._register_extension_skills(manifest, ext_dir, force=False)
        assert "speckit-test-ext-hello" not in written
        assert skill_file.read_text(encoding="utf-8") == "core-template content only"

    def test_force_true_overwrites_existing_skill(self, project_dir, temp_dir):
        """With force=True the function must overwrite the existing SKILL.md.

        This is the core regression test for #3849: calling
        ``_register_extension_skills(force=True)`` after ``setup()`` has
        written a fresh core-template SKILL.md must replace it with the
        composed extension content.
        """
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")
        ext_dir = _create_extension_dir(temp_dir)

        # Simulate what setup() writes: a bare core-template SKILL.md
        skill_subdir = skills_dir / "speckit-test-ext-hello"
        skill_subdir.mkdir(parents=True, exist_ok=True)
        skill_file = skill_subdir / "SKILL.md"
        skill_file.write_text("core-template content only", encoding="utf-8")

        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(ext_dir / "extension.yml")

        # Upgrade path (force=True): extension content should replace the core file
        written = manager._register_extension_skills(manifest, ext_dir, force=True)
        assert "speckit-test-ext-hello" in written, (
            "force=True should overwrite the core-template file and return the skill name"
        )
        content = skill_file.read_text(encoding="utf-8")
        assert "Run this to say hello." in content, (
            "Extension command body must appear in the overwritten SKILL.md"
        )
        assert "core-template content only" not in content, (
            "Core-template placeholder must have been replaced by extension content"
        )

    def test_register_enabled_extensions_for_agent_force_flag_threads_through(
        self, project_dir, temp_dir
    ):
        """force=True on register_enabled_extensions_for_agent must reach _register_extension_skills.

        End-to-end check: after an upgrade writes a fresh core-template SKILL.md,
        ``register_enabled_extensions_for_agent(force=True)`` must produce a
        SKILL.md that contains the extension content.
        """
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")
        ext_dir = _create_extension_dir(temp_dir)

        manager = ExtensionManager(project_dir)
        # Install extension so it is in the registry
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        # Simulate a freshly-regenerated core-template SKILL.md (as setup() would write)
        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        skill_file.write_text("core-template content only", encoding="utf-8")

        # Re-register with force=True (upgrade path)
        manager.register_enabled_extensions_for_agent("claude", force=True)

        content = skill_file.read_text(encoding="utf-8")
        assert "Run this to say hello." in content, (
            "After register_enabled_extensions_for_agent(force=True), the SKILL.md "
            "must contain the extension body, not just the core-template stub."
        )

    def test_force_true_with_preexisting_dir_but_no_skill_file(
        self, project_dir, temp_dir
    ):
        """force=True must write into a pre-existing directory with no SKILL.md.

        The second skip guard (``elif skill_dir_preexists``) should also be
        bypassed by force=True so an upgrade can create a missing SKILL.md
        even when the skill sub-directory already exists.
        """
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        skills_dir = _create_skills_dir(project_dir, ai="claude")
        ext_dir = _create_extension_dir(temp_dir)

        # Create the skill directory without the SKILL.md file
        skill_subdir = skills_dir / "speckit-test-ext-hello"
        skill_subdir.mkdir(parents=True, exist_ok=True)
        skill_file = skill_subdir / "SKILL.md"
        assert not skill_file.exists()

        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(ext_dir / "extension.yml")

        written = manager._register_extension_skills(manifest, ext_dir, force=True)
        assert "speckit-test-ext-hello" in written
        assert skill_file.exists()
        assert "Run this to say hello." in skill_file.read_text(encoding="utf-8")


# ===== Extension Skill Unregistration Tests =====

class TestExtensionSkillUnregistration:
    """Test _unregister_extension_skills() on ExtensionManager."""

    def test_remove_preserves_user_files_in_extension_skill_dir(
        self, project_dir, extension_dir
    ):
        """``extension remove`` must not delete the user's own files (#5381).

        Uses the supplemental skills route (``_register_extension_skills``,
        here via auggie): ownership of such a skill directory is established
        through the SKILL.md provenance marker alone, so any other file in
        it — notes, extra references — is the user's. The removal fallback
        used ``shutil.rmtree`` on the whole directory, deleting them; the
        generic branch already removes only its hash-verified SKILL.md and
        then ``rmdir``s. Pin the same per-file discipline for the fallback.
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "1.0.0", register_commands=False
        )
        manager.register_enabled_extensions_for_agent("auggie")

        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        assert (skill_dir / "SKILL.md").is_file(), (
            "sanity: registration should write the extension's SKILL.md"
        )
        user_notes = skill_dir / "my-notes.md"
        user_notes.write_text("personal notes", encoding="utf-8")

        assert manager.remove("test-ext") is True

        assert not (skill_dir / "SKILL.md").exists(), (
            "the extension's own SKILL.md must still be removed"
        )
        assert user_notes.is_file() and user_notes.read_text(
            encoding="utf-8"
        ) == "personal notes", (
            "removal must not delete files the user added to the skill "
            "directory (#5381)"
        )

    def test_remove_still_deletes_emptied_skill_dir(
        self, project_dir, extension_dir
    ):
        """With no user files, removal still cleans up the directory itself."""
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "1.0.0", register_commands=False
        )
        manager.register_enabled_extensions_for_agent("auggie")
        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        assert (skill_dir / "SKILL.md").is_file()

        assert manager.remove("test-ext") is True

        assert not skill_dir.exists(), (
            "an emptied extension skill directory is still removed, as the "
            "generic branch's rmdir does"
        )

    def test_force_reinstall_recreates_skill_beside_user_notes(
        self, project_dir, temp_dir
    ):
        """A replacement install recreates the skill the user's files kept alive.

        After the per-file removal (#5381), a skill directory holding user
        notes survives without its SKILL.md. The force-reinstall (update)
        path must still recreate the skill there: removal verified the
        directory's ownership moments earlier, so registration receives
        those directories as recreatable instead of skipping them as
        unverifiable pre-existing user directories — and the notes survive.
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        ext_dir = _create_extension_dir(temp_dir)
        manager.install_from_directory(ext_dir, "1.0.0", register_commands=False)
        manager.register_enabled_extensions_for_agent("auggie")

        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        assert (skill_dir / "SKILL.md").is_file()
        (skill_dir / "my-notes.md").write_text("personal notes", encoding="utf-8")

        manager.install_from_directory(
            ext_dir, "2.0.0", register_commands=False, force=True
        )

        assert (skill_dir / "SKILL.md").is_file(), (
            "the replacement install must recreate the skill in the "
            "directory the user's files kept alive"
        )
        assert (skill_dir / "my-notes.md").read_text(
            encoding="utf-8"
        ) == "personal notes"

    def test_cli_update_recreates_skill_beside_user_notes(
        self, project_dir, temp_dir
    ):
        """``specify extension update`` recreates the skill beside user files.

        The CLI update path removes the old version (``remove(...,
        keep_config=True)``) and installs the new archive *without* force,
        so nothing is handed from one call to the other and the registry
        entry is gone in between. The retained-directory record written by
        removal is what lets the install recreate SKILL.md in the directory
        the user's notes kept alive.
        """
        import zipfile
        from unittest.mock import patch

        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.extensions import ExtensionCatalog

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        ext_dir = _create_extension_dir(temp_dir)
        manager.install_from_directory(ext_dir, "1.0.0", register_commands=False)
        manager.register_enabled_extensions_for_agent("auggie")

        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        assert (skill_dir / "SKILL.md").is_file()
        (skill_dir / "my-notes.md").write_text("personal notes", encoding="utf-8")

        manifest_path = ext_dir / "extension.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["extension"]["version"] = "2.0.0"
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        archive = temp_dir / "test-ext-update.zip"
        with zipfile.ZipFile(archive, "w") as zip_file:
            for file in ext_dir.rglob("*"):
                if file.is_file():
                    zip_file.write(file, file.relative_to(ext_dir))

        with (
            patch.object(Path, "cwd", return_value=project_dir),
            patch.object(ExtensionCatalog, "get_extension_info", return_value={
                "id": "test-ext",
                "name": "Test Extension",
                "version": "2.0.0",
                "_install_allowed": True,
            }),
            patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        ):
            result = CliRunner().invoke(
                app, ["extension", "update", "test-ext"], input="y\n",
            )

        assert result.exit_code == 0, result.output
        assert (skill_dir / "SKILL.md").is_file(), (
            "extension update must recreate the skill in the directory the "
            "user's files kept alive"
        )
        assert (skill_dir / "my-notes.md").read_text(
            encoding="utf-8"
        ) == "personal notes"
        assert not ExtensionManager(project_dir)._retained_skill_dirs_file("test-ext").exists(), (
            "the record is dropped once the directory carries its marker again"
        )

    @pytest.mark.parametrize("birthtime_available", [True, False])
    def test_switch_round_trip_recreates_skill_and_keeps_user_dir_guard(
        self, project_dir, temp_dir, monkeypatch, birthtime_available,
    ):
        """Deactivating and reactivating an agent keeps the skill and the guard.

        ``unregister_agent_artifacts`` (switching away) and the later
        ``register_enabled_extensions_for_agent`` (switching back) are
        separate operations — in practice separate CLI processes, modelled
        here by a fresh manager. The skill whose directory holds user notes
        is recreated on return; an unrelated pre-existing user directory of
        another command's name is still never written to.
        """
        if not birthtime_available:
            monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        skills_root = project_dir / ".augment" / "skills"
        unrelated = skills_root / "speckit-test-ext-world"
        unrelated.mkdir(parents=True)
        (unrelated / "mine.txt").write_text("user", encoding="utf-8")

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir), "1.0.0", register_commands=False
        )
        manager.register_enabled_extensions_for_agent("auggie")
        skill_dir = skills_root / "speckit-test-ext-hello"
        assert (skill_dir / "SKILL.md").is_file()
        assert not (unrelated / "SKILL.md").exists(), (
            "sanity: the unrelated user directory is skipped on first registration"
        )
        (skill_dir / "my-notes.md").write_text("personal notes", encoding="utf-8")

        manager.unregister_agent_artifacts("auggie")
        assert not (skill_dir / "SKILL.md").exists()
        assert (skill_dir / "my-notes.md").is_file()
        if not birthtime_available:
            assert len(list(skill_dir.glob(".specify-retained-*"))) == 1

        extra_notes = skill_dir / "new-notes.md"
        extra_notes.write_text("added while switched away", encoding="utf-8")

        ExtensionManager(project_dir).register_enabled_extensions_for_agent("auggie")

        assert (skill_dir / "SKILL.md").is_file(), (
            "switching back must recreate the skill beside the user's notes"
        )
        assert (skill_dir / "my-notes.md").read_text(
            encoding="utf-8"
        ) == "personal notes"
        assert extra_notes.read_text(encoding="utf-8") == "added while switched away"
        assert not list(skill_dir.glob(".specify-retained-*"))
        assert not manager._retained_skill_dirs_file("test-ext").exists()
        assert not (unrelated / "SKILL.md").exists(), (
            "an unrelated pre-existing user directory is still never written to"
        )
        assert (unrelated / "mine.txt").read_text(encoding="utf-8") == "user"

    def test_failed_reactivation_preserves_retained_marker_for_retry(
        self, project_dir, temp_dir, monkeypatch,
    ):
        from specify_cli.integrations._lifecycle import _journalled

        monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(_create_extension_dir(temp_dir), "1.0.0")
        directory = project_dir / ".augment/skills/speckit-test-ext-hello"
        skill = directory / "SKILL.md"
        expected = skill.read_bytes()
        notes = directory / "notes.md"
        notes.write_text("Personal notes", encoding="utf-8")
        manager.unregister_agent_artifacts("auggie")
        marker, = directory.glob(".specify-retained-*")
        record = manager._retained_skill_dirs_file("test-ext")
        saved_record = record.read_bytes()
        original_marker = marker.stat()

        with pytest.raises(RuntimeError, match="reactivation failed"):
            with _journalled(project_dir, [], [], {"retained": False}):
                ExtensionManager(project_dir).register_enabled_extensions_for_agent("auggie")
                assert skill.read_bytes() == expected
                raise RuntimeError("reactivation failed")

        assert not skill.exists()
        assert record.read_bytes() == saved_record
        assert os.path.samestat(marker.stat(), original_marker)
        assert ExtensionManager(project_dir)._is_retained_skill_dir("test-ext", directory)
        with _journalled(project_dir, [], [], {"retained": False}):
            ExtensionManager(project_dir).register_enabled_extensions_for_agent("auggie")
            assert marker.is_file()
        assert skill.read_bytes() == expected
        assert notes.read_text(encoding="utf-8") == "Personal notes"
        assert not marker.exists()
        assert not record.exists()

    @pytest.mark.parametrize("birthtime_available", [True, False])
    def test_interleaved_reactivation_failure_keeps_both_ownership_records(
        self, project_dir, temp_dir, monkeypatch, birthtime_available,
    ):
        """Another extension's record write must not block restoring this one's."""
        from specify_cli.integrations._lifecycle import _journalled

        if not birthtime_available:
            monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))
        project_dir = project_dir.resolve()
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        directories = {}
        for ext_id in ("first-ext", "second-ext"):
            manager.install_from_directory(_create_extension_dir(temp_dir, ext_id), "1.0.0")
            directories[ext_id] = project_dir / f".augment/skills/speckit-{ext_id}-hello"
            (directories[ext_id] / "notes.md").write_text(f"{ext_id} notes", encoding="utf-8")
        first = directories["first-ext"]
        manager._unregister_extension_skills(["speckit-first-ext-hello"], "first-ext")
        assert not (first / "SKILL.md").exists()

        with pytest.raises(RuntimeError, match="reactivation failed"):
            with _journalled(project_dir, [], [], {"retained": False}):
                current = ExtensionManager(project_dir)
                current._register_extension_skills(
                    current.get_extension("first-ext"), current.extensions_dir / "first-ext"
                )
                assert (first / "SKILL.md").is_file()
                # Another process, outside this journal, retires its skill.
                from specify_cli.integrations import _file_changes

                token = _file_changes.file_change_observer.set(None)
                try:
                    ExtensionManager(project_dir)._unregister_extension_skills(
                        ["speckit-second-ext-hello"], "second-ext"
                    )
                finally:
                    _file_changes.file_change_observer.reset(token)
                raise RuntimeError("reactivation failed")

        retry = ExtensionManager(project_dir)
        assert not (first / "SKILL.md").exists()
        for ext_id, directory in directories.items():
            assert retry._is_retained_skill_dir(ext_id, directory)
            written = retry._register_extension_skills(
                retry.get_extension(ext_id), retry.extensions_dir / ext_id
            )
            assert directory.name in written
            assert (directory / "SKILL.md").is_file()
            assert (directory / "notes.md").read_text(encoding="utf-8") == f"{ext_id} notes"

    @pytest.mark.parametrize("failure", ["lock", "save"])
    def test_failed_record_update_leaves_no_untracked_skill(
        self, project_dir, temp_dir, monkeypatch, failure,
    ):
        """Fail, retry, uninstall: every generated skill stays tracked."""
        from specify_cli import shared_infra

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        source = _create_extension_dir(temp_dir)
        skills = project_dir / ".augment/skills"
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "1.0.0")
        notes = skills / "speckit-test-ext-hello/notes.md"
        notes.write_text("Personal notes", encoding="utf-8")
        assert manager.remove("test-ext")

        def deny(*args, **kwargs):
            raise OSError("retained record unavailable")

        with monkeypatch.context() as patch:
            if failure == "lock":
                patch.setattr(shared_infra, "_exclusive_project_lock", deny)
            else:
                patch.setattr(manager, "_save_retained_skill_dirs", deny)
            with pytest.raises(OSError, match="retained record unavailable"):
                manager.install_from_directory(source, "1.0.0")
        assert not list(skills.rglob("SKILL.md"))

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "1.0.0", force=True)
        assert set(manager.registry.get("test-ext")["registered_skills"]) == {
            "speckit-test-ext-hello", "speckit-test-ext-world",
        }
        assert manager.remove("test-ext")
        assert not list(skills.rglob("SKILL.md"))
        assert notes.read_text(encoding="utf-8") == "Personal notes"

    def test_fresh_install_does_not_depend_on_the_retained_record_lock(
        self, project_dir, temp_dir, monkeypatch,
    ):
        """Without a record there is nothing to lock, and no lock file is left."""
        from specify_cli import shared_infra

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        source = _create_extension_dir(temp_dir)
        skills = project_dir / ".augment/skills"
        manager = ExtensionManager(project_dir)

        def deny(*args, **kwargs):
            raise OSError("retained record unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(shared_infra, "_exclusive_project_lock", deny)
            manager.install_from_directory(source, "1.0.0")
        assert set(manager.registry.get("test-ext")["registered_skills"]) == {
            "speckit-test-ext-hello", "speckit-test-ext-world",
        }
        assert not (project_dir / ".specify/.retained-skill-dirs.lock").exists()
        assert manager.remove("test-ext")
        assert not list(skills.rglob("SKILL.md"))

    @pytest.mark.parametrize("birthtime_available", [True, False])
    def test_failed_update_rollback_keeps_files_added_during_the_update(
        self, project_dir, temp_dir, monkeypatch, birthtime_available,
    ):
        import zipfile
        from unittest.mock import patch

        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.extensions import ExtensionCatalog

        if not birthtime_available:
            monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        source = _create_extension_dir(temp_dir)
        manifest_path = source / "extension.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        added = manifest["provides"]["commands"].pop()
        manifest["provides"]["commands"][0]["resources"] = ["refs/guide.md", "refs/edited.md"]
        (source / "refs").mkdir()
        for name in ("guide", "edited"):
            (source / f"refs/{name}.md").write_text("version 1", encoding="utf-8")
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        ExtensionManager(project_dir).install_from_directory(source, "1.0.0")
        skills = project_dir / ".augment/skills"
        skill, new_skill = skills / "speckit-test-ext-hello", skills / "speckit-test-ext-world"
        original = (skill / "SKILL.md").read_bytes()
        (skill / "before.md").write_text("before", encoding="utf-8")

        manifest["extension"]["version"] = "2.0.0"
        added["resources"] = ["refs/new.md"]
        manifest["provides"]["commands"].append(added)
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        for name in ("guide", "edited", "new"):
            (source / f"refs/{name}.md").write_text("version 2", encoding="utf-8")
        archive = temp_dir / "update.zip"
        with zipfile.ZipFile(archive, "w") as zip_file:
            for file in source.rglob("*"):
                if file.is_file():
                    zip_file.write(file, file.relative_to(source))

        def fail(self, extension_id):
            assert (new_skill / "refs/new.md").read_text() == "version 2"
            assert (skill / "refs/guide.md").read_text() == "version 2"
            (skill / "during.md").write_text("during", encoding="utf-8")
            (skill / "before.md").write_text("edited during", encoding="utf-8")
            (skill / "refs/edited.md").write_text("my edit", encoding="utf-8")
            (new_skill / "during.md").write_text("during", encoding="utf-8")
            raise RuntimeError("configuration scaffolding failed")

        monkeypatch.chdir(project_dir)
        with (
            patch.object(ExtensionManager, "scaffold_config", fail),
            patch.object(ExtensionCatalog, "get_extension_info", return_value={
                "id": "test-ext", "name": "Test Extension", "version": "2.0.0", "_install_allowed": True,
            }),
            patch.object(ExtensionCatalog, "download_extension", return_value=archive),
        ):
            result = CliRunner().invoke(app, ["extension", "update", "test-ext"], input="y\n")

        assert result.exit_code == 1, result.output
        assert "Rollback successful" in result.output
        assert (skill / "SKILL.md").read_bytes() == original
        assert (skill / "refs/guide.md").read_text() == "version 1"
        assert (skill / "refs/edited.md").read_text() == "my edit"
        assert (skill / "during.md").read_text() == "during"
        assert (skill / "before.md").read_text() == "edited during"
        assert not list(skill.glob(".specify-retained-*"))
        # The new version's skill is gone, but not what the user put beside it.
        assert not (new_skill / "SKILL.md").exists()
        assert not (new_skill / "refs").exists()
        assert (new_skill / "during.md").read_text() == "during"
        manager = ExtensionManager(project_dir)
        assert manager.registry.get("test-ext")["version"] == "1.0.0"
        assert manager._is_retained_skill_dir("test-ext", new_skill)
        assert not manager._is_retained_skill_dir("test-ext", skill)

    @pytest.mark.parametrize(
        ("reuse_inode", "marker"),
        [(False, None), (True, None), (True, "missing"), (True, "copied")],
    )
    def test_reinstall_does_not_write_to_replacement_skill_directory(
        self, project_dir, temp_dir, monkeypatch, reuse_inode, marker,
    ):
        if marker is not None:
            monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        source = _create_extension_dir(temp_dir)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "1.0.0")

        directory = project_dir / ".augment/skills/speckit-test-ext-hello"
        skill = directory / "SKILL.md"
        assert skill.is_file()
        (directory / "notes.md").write_text("original notes", encoding="utf-8")
        assert manager.remove("test-ext")
        assert not skill.exists()

        retained = directory.with_name("retained")
        directory.rename(retained)
        directory.mkdir()
        (directory / "notes.md").write_text("replacement notes", encoding="utf-8")

        if marker == "copied":
            retained_marker, = retained.glob(".specify-retained-*")
            shutil.copyfile(retained_marker, directory / retained_marker.name)

        if reuse_inode:
            record = manager._retained_skill_dirs_file("test-ext")
            data = json.loads(record.read_text(encoding="utf-8"))
            identity = data[directory.relative_to(project_dir).as_posix()]
            replacement = directory.stat()
            # Simulate the filesystem recycling the old device/inode pair.
            # Use an independently known old timestamp to avoid depending on
            # the filesystem's timestamp resolution in this regression.
            identity[:2] = [replacement.st_dev, replacement.st_ino]
            if len(identity) == 3:
                identity[2] = 1
            record.write_text(json.dumps(data), encoding="utf-8")

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "1.0.0")

        assert directory.is_dir()
        assert not skill.exists()
        assert (directory / "notes.md").read_text(encoding="utf-8") == "replacement notes"
        assert (retained / "notes.md").read_text(encoding="utf-8") == "original notes"
        assert "speckit-test-ext-hello" not in manager.registry.get("test-ext")["registered_skills"]

    @pytest.mark.parametrize("failure_stage", ["lock", "write"])
    @pytest.mark.parametrize("tracking", [False, True], ids=["unobserved", "tracking-only"])
    @pytest.mark.parametrize("birthtime_available", [True, False])
    def test_remove_preserves_skill_when_retained_record_fails(
        self, project_dir, temp_dir, monkeypatch, failure_stage, tracking, birthtime_available,
    ):
        from contextlib import nullcontext

        from specify_cli import shared_infra
        from specify_cli.extensions._skill_resources import track_skill_resource_writes

        if not birthtime_available:
            monkeypatch.setattr(ExtensionManager, "_retained_birth_time", staticmethod(lambda _: 0))

        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        source = _create_extension_dir(temp_dir)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(source, "1.0.0")
        directory = project_dir / ".augment/skills/speckit-test-ext-hello"
        skill = directory / "SKILL.md"
        original = skill.read_bytes()
        notes = directory / "notes.md"
        notes.write_text("Personal notes", encoding="utf-8")

        def deny(*args, **kwargs):
            raise OSError("retained record unavailable")

        with monkeypatch.context() as patch:
            if failure_stage == "lock":
                patch.setattr(shared_infra, "_exclusive_project_lock", deny)
            else:
                patch.setattr(manager, "_save_retained_skill_dirs", deny)
            observer = track_skill_resource_writes() if tracking else nullcontext()
            with observer, pytest.raises(OSError, match="retained record unavailable"):
                manager.remove("test-ext")

        assert manager.registry.is_installed("test-ext")
        assert skill.read_bytes() == original
        assert notes.read_text(encoding="utf-8") == "Personal notes"
        assert not list(directory.glob(".specify-retained-*"))
        assert manager.remove("test-ext")
        assert not skill.exists()
        if not birthtime_available:
            assert len(list(directory.glob(".specify-retained-*"))) == 1
        fresh = ExtensionManager(project_dir)
        fresh.install_from_directory(source, "1.0.0")
        assert skill.read_bytes() == original
        assert notes.read_text(encoding="utf-8") == "Personal notes"
        assert not list(directory.glob(".specify-retained-*"))

    def test_retained_record_never_authorizes_an_unrecorded_directory(
        self, project_dir, temp_dir
    ):
        """The record is per extension and per directory, and fails closed.

        A malformed record file authorizes nothing, and a record for one
        extension does not open another extension's same-named directory.
        """
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        skill_dir.mkdir(parents=True)

        record = manager._retained_skill_dirs_file("test-ext")
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("{not json", encoding="utf-8")
        assert manager._is_retained_skill_dir("test-ext", skill_dir) is False

        record.write_text('[".augment/skills/speckit-test-ext-hello"]', encoding="utf-8")
        assert manager._is_retained_skill_dir("test-ext", skill_dir) is False

        info = skill_dir.stat()
        key = skill_dir.relative_to(project_dir).as_posix()
        record.write_text(json.dumps({key: [info.st_dev, info.st_ino]}), encoding="utf-8")
        assert manager._is_retained_skill_dir("test-ext", skill_dir) is False

        manager._remember_retained_skill_dir("other-ext", skill_dir, info)
        assert manager._is_retained_skill_dir("other-ext", skill_dir) is True
        assert manager._is_retained_skill_dir("test-ext", skill_dir) is False

        outside = temp_dir / "outside" / "speckit-test-ext-hello"
        outside.mkdir(parents=True)
        info = outside.stat()
        manager._remember_retained_skill_dir("test-ext", outside, info)
        assert manager._is_retained_skill_dir("test-ext", outside) is False, (
            "a directory outside the project is never recorded"
        )

    @pytest.mark.parametrize("operation", ["remember", "forget"])
    def test_concurrent_retained_record_updates_preserve_both_changes(
        self, project_dir, monkeypatch, operation
    ):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from threading import Event, current_thread

        from specify_cli import shared_infra

        first = ExtensionManager(project_dir)
        second = ExtensionManager(project_dir)
        first_dir = project_dir / "skills/first"
        second_dir = project_dir / "skills/second"
        for directory in (first_dir, second_dir):
            directory.mkdir(parents=True)
        first_id = first_dir.stat()
        second_id = second_dir.stat()
        if operation == "forget":
            first._remember_retained_skill_dir("test-ext", first_dir, first_id)

        first_has_snapshot = Event()
        second_ready = Event()
        second_thread = None
        load = first._load_retained_skill_dirs
        lock = shared_infra._exclusive_project_lock

        def pause_after_load(extension_id):
            snapshot = load(extension_id)
            first_has_snapshot.set()
            assert second_ready.wait(10)
            return snapshot

        @contextmanager
        def observe_lock(*args, **kwargs):
            if current_thread() is second_thread:
                second_ready.set()
            with lock(*args, **kwargs):
                yield

        def remember_second():
            nonlocal second_thread
            second_thread = current_thread()
            try:
                second._remember_retained_skill_dir("test-ext", second_dir, second_id)
            finally:
                # A writer without a lock has already modified the file.
                second_ready.set()

        monkeypatch.setattr(first, "_load_retained_skill_dirs", pause_after_load)
        monkeypatch.setattr(shared_infra, "_exclusive_project_lock", observe_lock)
        with ThreadPoolExecutor(max_workers=2) as pool:
            if operation == "remember":
                initial = pool.submit(first._remember_retained_skill_dir, "test-ext", first_dir, first_id)
            else:
                initial = pool.submit(first._forget_retained_skill_dir, "test-ext", first_dir)
            assert first_has_snapshot.wait(10)
            competing = pool.submit(remember_second)
            initial.result(timeout=10)
            competing.result(timeout=10)

        assert second._is_retained_skill_dir("test-ext", second_dir)
        assert second._is_retained_skill_dir("test-ext", first_dir) == (operation == "remember")

    def test_retained_record_io_preserves_a_symlink_destination(self, project_dir):
        if not _can_create_symlink(project_dir):
            pytest.skip("symlinks not supported")
        manager = ExtensionManager(project_dir)
        record = manager._retained_skill_dirs_file("test-ext")
        record.parent.mkdir(parents=True)
        other = project_dir / "other.json"
        original = '{"unrelated": ["keep"]}'
        other.write_text(original, encoding="utf-8")
        record.symlink_to(other)

        assert manager._load_retained_skill_dirs("test-ext") == {}
        manager._save_retained_skill_dirs("test-ext", {"skills/original": [1, 2]})
        assert record.is_symlink()
        assert other.read_text(encoding="utf-8") == original

    @pytest.mark.skipif(os.name == "nt", reason="POSIX directory permissions required")
    def test_removal_rollback_restores_skill_directory_mode(self, project_dir, temp_dir):
        from specify_cli.integrations._lifecycle import _journalled

        project_dir = project_dir.resolve()
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(_create_extension_dir(temp_dir), "1.0.0")
        directory = project_dir / ".augment/skills/speckit-test-ext-hello"
        skill = directory / "SKILL.md"
        original = skill.read_bytes()
        directory.chmod(0o700)

        with pytest.raises(RuntimeError, match="later integration failure"):
            with _journalled(project_dir, [directory], [], {"retained": False}):
                manager._unregister_extension_skills([directory.name], "test-ext")
                assert not directory.exists()
                raise RuntimeError("later integration failure")

        assert skill.read_bytes() == original
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    @pytest.mark.parametrize("symlink_at_parent", [False, True])
    def test_retained_skill_dir_requires_real_directories(
        self, project_dir, symlink_at_parent
    ):
        if not _can_create_symlink(project_dir):
            pytest.skip("symlinks not supported")

        manager = ExtensionManager(project_dir)
        skill_dir = project_dir / "skills" / "original"
        skill_dir.mkdir(parents=True)

        alias = project_dir / "linked"
        alias.symlink_to(
            skill_dir.parent if symlink_at_parent else skill_dir,
            target_is_directory=True,
        )
        candidate = alias / skill_dir.name if symlink_at_parent else alias

        info = skill_dir.stat()
        key, entry = manager._retained_skill_dir(skill_dir)
        assert key == "skills/original"
        assert os.path.samestat(info, entry)
        assert manager._retained_skill_dir(candidate) is None

    @pytest.mark.parametrize("target_location", ["other-extension", "other-checkout", "other-output"])
    def test_fallback_preserves_user_retargeted_skill_symlink(
        self, project_dir, temp_dir, target_location
    ):
        """A SKILL.md symlink re-pointed outside the extension survives.

        Supplemental route (no generic hashes): a marker-matching link the
        user retargeted at another extension's file is not this extension's
        rendered output, so the fallback leaves both the link and its
        directory alone.
        """
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        skill_dir = project_dir / ".augment" / "skills" / "speckit-test-ext-hello"
        skill_dir.mkdir(parents=True)
        installed = manager.extensions_dir / "test-ext"
        target = {
            "other-extension": manager.extensions_dir / "other/file.md",
            "other-checkout": temp_dir / "dev-src/.specify-dev/extension-skills/speckit-test-ext-hello/SKILL.md",
            "other-output": installed / ".specify-dev/extension-skills/speckit-test-ext-world/SKILL.md",
        }[target_location]
        target.parent.mkdir(parents=True)
        target.write_text(
            "---\nname: speckit-test-ext-hello\nmetadata:\n"
            "  source: extension:test-ext\n---\n",
            encoding="utf-8",
        )
        link = skill_dir / "SKILL.md"
        os.symlink(os.path.relpath(target, skill_dir), link)

        removed = manager._unregister_extension_skills(
            ["speckit-test-ext-hello"], "test-ext"
        )

        assert removed == []
        assert link.is_symlink(), (
            "a user-retargeted skill symlink must survive the fallback "
            "removal, as it does on the generic branch"
        )
        assert link.resolve() == target.resolve()

    def test_remove_retires_its_supplemental_dev_skill_symlink(self, project_dir, temp_dir):
        if not _can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")
        _create_init_options(project_dir, ai="auggie", ai_skills=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            _create_extension_dir(temp_dir), "1.0.0", register_commands=False, link_commands=True,
        )
        name = "speckit-test-ext-hello"
        skill_dir = project_dir / ".augment/skills" / name
        link = skill_dir / "SKILL.md"
        expected = manager.extensions_dir / "test-ext/.specify-dev/extension-skills" / name / "SKILL.md"
        assert link.is_symlink() and link.resolve() == expected.resolve()

        assert manager.remove("test-ext")
        assert not link.is_symlink()
        assert not skill_dir.exists()

    def test_read_only_discovery_includes_fallback_when_target_is_missing(
        self, project_dir
    ):
        """Backup discovery covers removal's fallback without creating a target."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        configured_dir = project_dir / ".claude" / "skills"
        fallback_skill = (
            project_dir
            / ".agents"
            / "skills"
            / "speckit-test-ext-hello"
        )
        fallback_skill.mkdir(parents=True)
        frontmatter = yaml.safe_dump(
            {
                "name": fallback_skill.name,
                "description": "Fallback skill",
                "metadata": {"source": "extension:test-ext"},
            },
            sort_keys=False,
        )
        (fallback_skill / "SKILL.md").write_text(
            f"---\n{frontmatter}---\n\nFallback\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        found = manager._find_extension_skill_dirs(
            [fallback_skill.name],
            "test-ext",
            create_skills_dir=False,
        )

        assert found == [fallback_skill.resolve()]
        assert not configured_dir.exists()

    def test_read_only_discovery_includes_fallback_when_target_is_symlinked(
        self, project_dir
    ):
        """Backup and remove agree when the configured target is unsafe."""
        _create_init_options(project_dir, ai="claude", ai_skills=True)
        configured_dir = project_dir / ".claude" / "skills"
        configured_dir.parent.mkdir(parents=True)
        symlink_target = project_dir / "linked-skills"
        symlink_target.mkdir()
        try:
            os.symlink(
                symlink_target,
                configured_dir,
                target_is_directory=True,
            )
        except OSError:
            pytest.skip("Current platform/user cannot create directory symlinks")

        fallback_skill = (
            project_dir
            / ".agents"
            / "skills"
            / "speckit-test-ext-hello"
        )
        fallback_skill.mkdir(parents=True)
        frontmatter = yaml.safe_dump(
            {
                "name": fallback_skill.name,
                "description": "Fallback skill",
                "metadata": {"source": "extension:test-ext"},
            },
            sort_keys=False,
        )
        (fallback_skill / "SKILL.md").write_text(
            f"---\n{frontmatter}---\n\nFallback\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        found = manager._find_extension_skill_dirs(
            [fallback_skill.name],
            "test-ext",
            create_skills_dir=False,
        )

        assert found == [fallback_skill.resolve()]
        assert configured_dir.is_symlink()

    def test_fallback_scan_rejects_symlinked_root_outside_project(
        self, project_dir, temp_dir
    ):
        """Fallback discovery must not authorize a root by resolving it first."""
        if not hasattr(os, "symlink"):
            pytest.skip("symlinks are unavailable")

        from specify_cli import AGENT_CONFIG, DEFAULT_SKILLS_DIR

        skill_name = "speckit-test-ext-hello"
        frontmatter = yaml.safe_dump(
            {
                "name": skill_name,
                "description": "Extension skill",
                "metadata": {"source": "extension:test-ext"},
            },
            sort_keys=False,
        )
        skill_content = f"---\n{frontmatter}---\n\nExtension skill\n"

        safe_skill = project_dir / DEFAULT_SKILLS_DIR / skill_name
        safe_skill.mkdir(parents=True)
        (safe_skill / "SKILL.md").write_text(skill_content, encoding="utf-8")

        outside_skills = temp_dir / "outside-skills"
        outside_skill = outside_skills / skill_name
        outside_skill.mkdir(parents=True)
        outside_skill_file = outside_skill / "SKILL.md"
        outside_skill_file.write_text(skill_content, encoding="utf-8")

        agent_folder = AGENT_CONFIG["claude"]["folder"].rstrip("/")
        symlinked_fallback = project_dir / agent_folder / "skills"
        symlinked_fallback.parent.mkdir(parents=True)
        try:
            os.symlink(
                outside_skills,
                symlinked_fallback,
                target_is_directory=True,
            )
        except OSError:
            pytest.skip("Current platform/user cannot create directory symlinks")

        manager = ExtensionManager(project_dir)
        found = manager._find_extension_skill_dirs(
            [skill_name],
            "test-ext",
        )

        assert found == [safe_skill.resolve()]

        manager._unregister_extension_skills([skill_name], "test-ext")

        assert not safe_skill.exists()
        assert outside_skill.is_dir()
        assert outside_skill_file.read_text(encoding="utf-8") == skill_content

    def test_configured_global_skills_root_remains_supported(
        self, project_dir, temp_dir, monkeypatch
    ):
        """A trusted configured global root must not be treated as a fallback."""
        home = temp_dir / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        _create_init_options(project_dir, ai="hermes", ai_skills=True)

        skill_name = "speckit-test-ext-hello"
        skill_dir = home / ".hermes" / "skills" / skill_name
        skill_dir.mkdir(parents=True)
        frontmatter = yaml.safe_dump(
            {
                "name": skill_name,
                "description": "Global extension skill",
                "metadata": {"source": "extension:test-ext"},
            },
            sort_keys=False,
        )
        (skill_dir / "SKILL.md").write_text(
            f"---\n{frontmatter}---\n\nGlobal extension skill\n",
            encoding="utf-8",
        )

        manager = ExtensionManager(project_dir)
        found = manager._find_extension_skill_dirs(
            [skill_name],
            "test-ext",
            skills_dir=skill_dir.parent,
            create_skills_dir=False,
        )

        assert found == [skill_dir.resolve()]

        manager._unregister_extension_skills(
            [skill_name], "test-ext", skills_dir=skill_dir.parent
        )
        assert not skill_dir.exists()

    def test_skills_removed_on_extension_remove(self, skills_project, extension_dir):
        """Removing an extension should clean up its skill directories."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Verify skills exist
        assert (skills_dir / "speckit-test-ext-hello" / "SKILL.md").exists()
        assert (skills_dir / "speckit-test-ext-world" / "SKILL.md").exists()

        # Remove extension
        result = manager.remove(manifest.id, keep_config=False)
        assert result is True

        # Skills should be gone
        assert not (skills_dir / "speckit-test-ext-hello").exists()
        assert not (skills_dir / "speckit-test-ext-world").exists()

    def test_skills_removed_when_description_contains_dashes(
        self, skills_project, temp_dir
    ):
        """A ``---`` in the command description must not orphan the skill dir.

        The removal safety check reads metadata.source back from the generated
        SKILL.md. A raw ``split("---", 2)`` stopped at the ``---`` embedded in
        the description, so metadata.source parsed empty, the skill looked
        unrelated, and its directory was left behind. Regression guard for the
        delimiter-line fix (mirrors #3590).
        """
        project_dir, skills_dir = skills_project
        ext_dir = _create_dashed_description_extension_dir(temp_dir)
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        skill_dir = skills_dir / "speckit-dash-ext-hello"
        skill_md = skill_dir / "SKILL.md"
        assert skill_md.exists()
        # The dashed description must have survived into the frontmatter.
        assert "--- markers" in skill_md.read_text(encoding="utf-8")

        result = manager.remove(manifest.id, keep_config=False)
        assert result is True

        # The extension's own skill must be recognised and removed, not orphaned.
        assert not skill_dir.exists()

    def test_skills_removed_with_dashes_via_fallback_scan(
        self, skills_project, temp_dir
    ):
        """Same ``---`` guard, but exercised through the fallback scan branch.

        The fast path resolves the skills dir from init-options; the fallback
        branch scans every candidate agent dir when that resolution returns
        None, and it re-reads metadata.source with an independently duplicated
        parser. Deleting init-options.json after install forces removal down
        the fallback path so a substring-split regression there is caught too.
        """
        project_dir, skills_dir = skills_project
        ext_dir = _create_dashed_description_extension_dir(temp_dir)
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        skill_dir = skills_dir / "speckit-dash-ext-hello"
        assert (skill_dir / "SKILL.md").exists()

        # Drop init-options so _get_skills_dir() returns None and removal takes
        # the fallback directory-scan branch instead of the fast path.
        (project_dir / ".specify" / "init-options.json").unlink()

        result = manager.remove(manifest.id, keep_config=False)
        assert result is True
        assert not skill_dir.exists()

    def test_other_skills_preserved_on_remove(self, skills_project, extension_dir):
        """Non-extension skills should not be affected by extension removal."""
        project_dir, skills_dir = skills_project

        # Pre-create a custom skill
        custom_dir = skills_dir / "my-custom-skill"
        custom_dir.mkdir(parents=True)
        (custom_dir / "SKILL.md").write_text("# My Custom Skill\n")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        manager.remove(manifest.id, keep_config=False)

        # Custom skill should still exist
        assert (custom_dir / "SKILL.md").exists()
        assert (custom_dir / "SKILL.md").read_text() == "# My Custom Skill\n"

    def test_remove_handles_already_deleted_skills(self, skills_project, extension_dir):
        """Gracefully handle case where skill dirs were already deleted."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Manually delete skill dirs before calling remove
        shutil.rmtree(skills_dir / "speckit-test-ext-hello")
        shutil.rmtree(skills_dir / "speckit-test-ext-world")

        # Should not raise
        result = manager.remove(manifest.id, keep_config=False)
        assert result is True

    def test_remove_no_skills_when_not_active(self, no_skills_project, extension_dir):
        """Removal without active skills should not attempt skill cleanup."""
        manager = ExtensionManager(no_skills_project)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Should not raise even though no skills exist
        result = manager.remove(manifest.id, keep_config=False)
        assert result is True


# ===== Command File Without Frontmatter =====

class TestExtensionSkillEdgeCases:
    """Test edge cases in extension skill registration."""

    def test_install_with_non_dict_init_options_does_not_crash(self, project_dir, extension_dir):
        """Corrupted init-options payloads should disable skill registration, not crash install."""
        opts_file = project_dir / ".specify" / "init-options.json"
        opts_file.parent.mkdir(parents=True, exist_ok=True)
        opts_file.write_text("[]", encoding="utf-8")
        _create_skills_dir(project_dir, ai="claude")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        metadata = manager.registry.get(manifest.id)
        assert metadata["registered_skills"] == []

    def test_command_without_frontmatter(self, skills_project, temp_dir):
        """Commands without YAML frontmatter should still produce valid skills."""
        project_dir, skills_dir = skills_project

        ext_dir = temp_dir / "nofm-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "nofm-ext",
                "name": "No Frontmatter Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.nofm-ext.plain",
                        "file": "commands/plain.md",
                        "description": "Plain command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "plain.md").write_text(
            "# Plain Command\n\nBody without frontmatter.\n"
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        skill_file = skills_dir / "speckit-nofm-ext-plain" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text()
        assert "name: speckit-nofm-ext-plain" in content
        # Fallback description when no frontmatter description
        assert "Extension command: speckit.nofm-ext.plain" in content
        assert "Body without frontmatter." in content

    def test_gemini_agent_skills(self, project_dir, temp_dir):
        """Gemini agent should use .gemini/skills/ for skill directory."""
        _create_init_options(project_dir, ai="gemini", ai_skills=True)
        _create_skills_dir(project_dir, ai="gemini")
        ext_dir = _create_extension_dir(temp_dir, ext_id="test-ext")

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        skills_dir = project_dir / ".gemini" / "skills"
        assert (skills_dir / "speckit-test-ext-hello" / "SKILL.md").exists()
        assert (skills_dir / "speckit-test-ext-world" / "SKILL.md").exists()

    def test_multiple_extensions_independent_skills(self, skills_project, temp_dir):
        """Installing and removing different extensions should be independent."""
        project_dir, skills_dir = skills_project

        ext_dir_a = _create_extension_dir(temp_dir, ext_id="ext-a")
        ext_dir_b = _create_extension_dir(temp_dir, ext_id="ext-b")

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            ext_dir_a, "0.1.0", register_commands=False
        )
        manager.install_from_directory(
            ext_dir_b, "0.1.0", register_commands=False
        )

        # Both should have skills
        assert (skills_dir / "speckit-ext-a-hello" / "SKILL.md").exists()
        assert (skills_dir / "speckit-ext-b-hello" / "SKILL.md").exists()

        # Remove ext-a
        manager.remove("ext-a", keep_config=False)

        # ext-a skills gone, ext-b skills preserved
        assert not (skills_dir / "speckit-ext-a-hello").exists()
        assert (skills_dir / "speckit-ext-b-hello" / "SKILL.md").exists()

    def test_malformed_frontmatter_handled(self, skills_project, temp_dir):
        """Commands with invalid YAML frontmatter should still produce valid skills."""
        project_dir, skills_dir = skills_project

        ext_dir = temp_dir / "badfm-ext"
        ext_dir.mkdir()
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "badfm-ext",
                "name": "Bad Frontmatter Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.badfm-ext.broken",
                        "file": "commands/broken.md",
                        "description": "Broken frontmatter",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.safe_dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        # Malformed YAML: invalid key-value syntax
        (ext_dir / "commands" / "broken.md").write_text(
            "---\n"
            "description: [invalid yaml\n"
            "  unclosed: bracket\n"
            "---\n"
            "\n"
            "# Broken Command\n"
            "\n"
            "This body should still be used.\n"
        )

        manager = ExtensionManager(project_dir)
        # Should not raise
        manager.install_from_directory(
            ext_dir, "0.1.0", register_commands=False
        )

        skill_file = skills_dir / "speckit-badfm-ext-broken" / "SKILL.md"
        assert skill_file.exists()
        content = skill_file.read_text()
        # Fallback description since frontmatter was invalid
        assert "Extension command: speckit.badfm-ext.broken" in content
        assert "This body should still be used." in content

    def test_remove_cleans_up_when_init_options_deleted(self, skills_project, extension_dir):
        """Skills should be cleaned up even if init-options.json is deleted after install."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Verify skills exist
        assert (skills_dir / "speckit-test-ext-hello" / "SKILL.md").exists()

        # Delete init-options.json to simulate user change
        init_opts = project_dir / ".specify" / "init-options.json"
        init_opts.unlink()

        # Remove should still clean up via fallback scan
        result = manager.remove(manifest.id, keep_config=False)
        assert result is True
        assert not (skills_dir / "speckit-test-ext-hello").exists()
        assert not (skills_dir / "speckit-test-ext-world").exists()

    def test_remove_cleans_up_when_ai_skills_toggled(self, skills_project, extension_dir):
        """Skills should be cleaned up even if ai_skills is toggled to false after install."""
        project_dir, skills_dir = skills_project
        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Verify skills exist
        assert (skills_dir / "speckit-test-ext-hello" / "SKILL.md").exists()

        # Toggle ai_skills to false
        _create_init_options(project_dir, ai="claude", ai_skills=False)

        # Remove should still clean up via fallback scan
        result = manager.remove(manifest.id, keep_config=False)
        assert result is True
        assert not (skills_dir / "speckit-test-ext-hello").exists()
        assert not (skills_dir / "speckit-test-ext-world").exists()


def test_supplemental_resource_registry_refresh_and_force(project_dir, temp_dir):
    from specify_cli.integrations.manifest import _sha256

    _create_init_options(project_dir, ai="copilot", ai_skills=True)
    skills = _create_skills_dir(project_dir, ai="copilot")
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md", "scripts/x.sh"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("reference")
    (ext / "scripts").mkdir()
    (ext / "scripts/x.sh").write_text("#!/bin/sh\necho ok\n")
    (ext / "commands/hello.md").write_text(
        "---\ndescription: Hello\nscripts:\n  sh: scripts/x.sh --json\n---\n\n"
        "Run {SCRIPT}; read references/r.md and templates/t.md\n"
    )
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    skill = skills / "speckit-test-ext-hello"
    assert "Run scripts/x.sh --json; read references/r.md and templates/t.md" in (skill / "SKILL.md").read_text()
    resource = skill / "references/r.md"
    script = skill / "scripts/x.sh"
    key = resource.relative_to(project_dir).as_posix()
    hashes = manager.registry.get("test-ext")["skill_resource_hashes"]["project"]
    assert hashes[key] == _sha256(resource)
    if os.name != "nt":
        assert script.stat().st_mode & 0o100
    resource.write_text("edited")
    with pytest.warns(UserWarning, match="modified resource"):
        manager.register_enabled_extensions_for_agent("copilot", force=True)
    assert resource.read_text() == "edited"
    assert manager.registry.get("test-ext")["skill_resource_hashes"]["project"][key] == hashes[key]
    manager.register_enabled_extensions_for_agent("copilot", force=True, overwrite_modified=True)
    assert resource.read_text() == "reference"


def test_native_home_skill_resource_destination(project_dir, temp_dir, monkeypatch):
    from specify_cli.integrations.manifest import _sha256

    home = temp_dir / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    _create_init_options(project_dir, ai="hermes", ai_skills=True)
    (project_dir / ".hermes").mkdir()
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("home resource")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = home / ".hermes/skills/speckit-test-ext-hello/references/r.md"
    assert resource.read_text() == "home resource"
    assert manager.registry.get("test-ext")["skill_resource_hashes"]["home"] == {resource.relative_to(home).as_posix(): _sha256(resource)}


def test_extension_force_reinstall_overwrites_modified_native_resource(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = skills / "speckit-test-ext-hello/references/r.md"
    resource.write_text("modified")
    manager.install_from_directory(ext, "0.1.0", force=True)
    assert resource.read_text() == "package"
    assert resource.relative_to(project_dir).as_posix() in manager.registry.get("test-ext")["skill_resource_hashes"]["project"]


def test_skipped_resource_scripts_keep_permissions(project_dir, temp_dir):
    if os.name == "nt":
        pytest.skip("POSIX permissions required")
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/a.sh", "scripts/b.sh"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "scripts").mkdir()
    for name in ("a.sh", "b.sh"):
        (ext / "scripts" / name).write_text("#!/bin/sh\necho packaged\n")
    skill = skills / "speckit-test-ext-hello"
    unowned = skill / "scripts/b.sh"
    unowned.parent.mkdir(parents=True)
    unowned.write_text("#!/bin/sh\necho user\n")
    unowned.chmod(0o600)
    manager = ExtensionManager(project_dir)
    with pytest.warns(UserWarning, match="unowned"):
        manager.install_from_directory(ext, "0.1.0")
    modified = skill / "scripts/a.sh"
    modified.write_text("#!/bin/sh\necho modified\n")
    modified.chmod(0o600)
    with pytest.warns(UserWarning):
        manager.register_enabled_extensions_for_agent("claude", force=True)
    assert modified.stat().st_mode & 0o777 == 0o600
    assert unowned.stat().st_mode & 0o777 == 0o600


def test_native_and_supplemental_refresh_records_last_written_resource_hash(project_dir, temp_dir):
    from specify_cli.integrations.manifest import _sha256

    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("old")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    (manager.extensions_dir / "test-ext/references/r.md").write_text("new")
    manager.register_enabled_extensions_for_agent("claude", force=True)
    resource = skills / "speckit-test-ext-hello/references/r.md"
    key = resource.relative_to(project_dir).as_posix()
    assert resource.read_text() == "new"
    assert manager.registry.get("test-ext")["skill_resource_hashes"]["project"][key] == _sha256(resource)


def test_remove_native_recorded_resources_preserves_unrecorded(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    skill = skills / "speckit-test-ext-hello"
    resource = skill / "references/r.md"
    resource.write_text("edited")
    (skill / "user.txt").write_text("keep")
    assert manager.remove("test-ext")
    assert not resource.exists()
    assert (skill / "user.txt").read_text() == "keep"
    assert not (skill / "SKILL.md").exists()


@pytest.mark.parametrize("replacement", ["leaf", "ancestor"])
def test_remove_resource_symlinks_are_safe(project_dir, temp_dir, replacement):
    if not _can_create_symlink(temp_dir):
        pytest.skip("Current platform/user cannot create symlinks")
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = skills / "speckit-test-ext-hello/references/r.md"
    outside = temp_dir / "outside"
    outside.mkdir()
    (outside / "r.md").write_text("untouched")
    resource.unlink()
    if replacement == "leaf":
        resource.symlink_to(outside / "r.md")
        manager.remove("test-ext")
        assert not resource.is_symlink()
    else:
        resource.parent.rmdir()
        try:
            resource.parent.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("Directory symlinks unavailable")
        with pytest.warns(UserWarning, match="unsafe skill resource"):
            manager.remove("test-ext")
        assert resource.parent.is_symlink()
    assert (outside / "r.md").read_text() == "untouched"


def test_remove_home_resource_outside_configured_skills_dir_is_preserved(project_dir, temp_dir, monkeypatch):
    home = temp_dir / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    _create_init_options(project_dir, ai="hermes", ai_skills=True)
    (project_dir / ".hermes").mkdir()
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("home resource")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = home / ".hermes/skills/speckit-test-ext-hello/references/r.md"
    assert resource.exists()
    from specify_cli.agents import CommandRegistrar
    moved = dict(CommandRegistrar.AGENT_CONFIGS["hermes"], dir="~/.hermes-moved/skills")
    monkeypatch.setitem(CommandRegistrar.AGENT_CONFIGS, "hermes", moved)
    manager.remove("test-ext")
    # Home cleanup is bound to the currently configured skills dir, like SKILL.md.
    assert resource.read_text() == "home resource"


def test_install_invalid_resource_before_any_skill_output(project_dir, temp_dir):
    from specify_cli.extensions import ValidationError

    _create_init_options(project_dir, ai="copilot", ai_skills=True)
    skills = _create_skills_dir(project_dir, ai="copilot")
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["missing.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    with pytest.raises(ValidationError):
        ExtensionManager(project_dir).install_from_directory(ext, "0.1.0")
    assert not list(skills.iterdir())
    assert not (project_dir / ".github/agents/speckit.test-ext.hello.agent.md").exists()


@pytest.mark.parametrize("pattern", ["references/r.md", "references/*.md"])
def test_force_reinstall_with_ignored_resource_keeps_previous_install(project_dir, temp_dir, pattern):
    from specify_cli.extensions import ValidationError

    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = skills / "speckit-test-ext-hello/references/r.md"
    installed = manager.registry.get("test-ext")

    data["provides"]["commands"][0]["resources"] = [pattern]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / ".extensionignore").write_text("references/\n")
    with pytest.raises(ValidationError):
        manager.install_from_directory(ext, "0.1.0", force=True)

    assert manager.registry.get("test-ext") == installed
    assert (project_dir / ".specify/extensions/test-ext/references/r.md").read_text() == "package"
    assert resource.read_text() == "package"


def test_wildcard_resources_ignore_dev_render_cache_and_manifest(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["**"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0", link_commands=True)
    installed = project_dir / ".specify/extensions/test-ext"
    assert any((installed / ".specify-dev").rglob("SKILL.md"))  # the dev render cache exists

    # A later re-render must not bundle the cache the first one created.
    manager.register_enabled_extensions_for_agent("claude")
    skill = skills / "speckit-test-ext-hello"
    recorded = manager.registry.get("test-ext")["skill_resource_hashes"]["project"]
    assert (skill / "references/r.md").read_text() == "package"
    assert not (skill / ".specify-dev").exists()
    assert not (skill / "extension.yml").exists()
    assert not any(".specify-dev" in key or key.endswith("extension.yml") for key in recorded)


def test_native_refresh_failure_removes_resources_it_created(project_dir, temp_dir, monkeypatch):
    from specify_cli.extensions import ExtensionRegistry

    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    skill = skills / "speckit-test-ext-hello"
    resource = skill / "references/r.md"
    # The user deleted the skill; the next refresh re-creates it and the resource.
    shutil.rmtree(skill)
    manager.registry.update("test-ext", {"skill_resource_hashes": {"project": {}, "home": {}}})

    original_update = ExtensionRegistry.update

    def fail_update(self, ext_id, updates):
        raise OSError("simulated registry failure")

    monkeypatch.setattr(ExtensionRegistry, "update", fail_update)
    ExtensionManager(project_dir).register_enabled_extensions_for_agent("claude")
    assert not resource.exists()  # no unrecorded copy is left behind

    monkeypatch.setattr(ExtensionRegistry, "update", original_update)
    manager = ExtensionManager(project_dir)
    manager.register_enabled_extensions_for_agent("claude", force=True)
    recorded = manager.registry.get("test-ext")["skill_resource_hashes"]["project"]
    assert resource.read_text() == "package"
    assert resource.relative_to(project_dir).as_posix() in recorded


def test_native_refresh_failure_keeps_previously_recorded_resources(
    project_dir, temp_dir, monkeypatch, capsys
):
    from specify_cli.extensions import ExtensionRegistry

    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("package")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    resource = skills / "speckit-test-ext-hello/references/r.md"
    assert resource.read_text() == "package"

    # Introduce a new resource in the installed extension so the refresh computes
    # changed skill_resource_hashes and actually invokes ExtensionRegistry.update().
    installed_ext = manager.extensions_dir / "test-ext"
    installed_data = yaml.safe_load((installed_ext / "extension.yml").read_text())
    installed_data["provides"]["commands"][0]["resources"] = [
        "references/r.md",
        "references/new.md",
    ]
    (installed_ext / "extension.yml").write_text(yaml.safe_dump(installed_data))
    (installed_ext / "references/new.md").write_text("new")
    new_resource = skills / "speckit-test-ext-hello/references/new.md"

    update_calls = 0

    def fail_update(self, ext_id, updates):
        nonlocal update_calls
        update_calls += 1
        raise OSError("simulated registry failure")

    monkeypatch.setattr(ExtensionRegistry, "update", fail_update)
    ExtensionManager(project_dir).register_enabled_extensions_for_agent("claude", force=True)

    assert update_calls == 1
    assert "simulated registry failure" in capsys.readouterr().out
    assert not new_resource.exists()  # newly written unrecorded resource is retired
    assert resource.read_text() == "package"  # previously recorded copy is preserved
    recorded = ExtensionManager(project_dir).registry.get("test-ext")["skill_resource_hashes"]["project"]
    assert resource.relative_to(project_dir).as_posix() in recorded
    assert new_resource.relative_to(project_dir).as_posix() not in recorded


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_resource_copy_keeps_restrictive_source_permissions(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/*.md", "scripts/run.sh"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/private.md").write_text("private")
    (ext / "references/private.md").chmod(0o600)
    (ext / "references/plain.md").write_text("plain")
    (ext / "references/plain.md").chmod(0o644)
    (ext / "scripts").mkdir()
    (ext / "scripts/run.sh").write_text("#!/bin/sh\necho hi\n")
    (ext / "scripts/run.sh").chmod(0o700)
    previous_umask = os.umask(0o022)
    try:
        ExtensionManager(project_dir).install_from_directory(ext, "0.1.0")
    finally:
        os.umask(previous_umask)
    skill = skills / "speckit-test-ext-hello"

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    assert mode(skill / "references/private.md") == 0o600
    assert mode(skill / "references/plain.md") == 0o644  # never widened or narrowed
    assert mode(skill / "scripts/run.sh") & 0o077 == 0  # private script stays private
    assert mode(skill / "scripts/run.sh") & 0o100  # and remains executable


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_resource_copy_keeps_execute_bits_of_non_shell_script(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/review", "scripts/data.txt"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "scripts").mkdir()
    (ext / "scripts/review").write_text("#!/usr/bin/env python3\nprint(1)\n")
    (ext / "scripts/review").chmod(0o755)
    (ext / "scripts/data.txt").write_text("data")
    (ext / "scripts/data.txt").chmod(0o644)
    previous_umask = os.umask(0o022)
    try:
        ExtensionManager(project_dir).install_from_directory(ext, "0.1.0")
    finally:
        os.umask(previous_umask)
    skill = skills / "speckit-test-ext-hello"

    assert stat.S_IMODE((skill / "scripts/review").stat().st_mode) == 0o755
    assert stat.S_IMODE((skill / "scripts/data.txt").stat().st_mode) == 0o644  # not made executable


def test_alias_with_separator_keeps_its_nested_skill_and_removes_its_resources(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["scripts/run.sh"]
    data["provides"]["commands"][0]["aliases"] = ["speckit.test-ext/group.alias"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "scripts").mkdir()
    (ext / "scripts/run.sh").write_text("echo hi\n")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")

    alias = skills / "speckit-test-ext/group-alias"
    primary = skills / "speckit-test-ext-hello"
    assert (alias / "SKILL.md").is_file() and (alias / "scripts/run.sh").is_file()
    assert (primary / "scripts/run.sh").is_file()
    recorded = manager.registry.get("test-ext")["skill_resource_hashes"]["project"]
    assert alias.joinpath("scripts/run.sh").relative_to(project_dir).as_posix() in recorded

    manager.remove("test-ext")
    assert not (alias / "scripts/run.sh").exists() and not (alias / "SKILL.md").exists()
    assert not primary.exists()


def test_remove_ignores_registry_records_that_are_not_generated_skill_resources(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    _create_skills_dir(project_dir)
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(_create_extension_dir(temp_dir), "0.1.0")
    victims = {".git/config": "[core]\n", "src/app.py": "print(1)\n"}
    for name, content in victims.items():
        (project_dir / name).parent.mkdir(parents=True, exist_ok=True)
        (project_dir / name).write_text(content)
    # A registry shipped with a cloned repository can name any directory as a skill.
    entry = dict(manager.registry.get("test-ext"))
    entry["registered_skills"] = [*entry.get("registered_skills", []), ".git", "src"]
    entry["skill_resource_hashes"] = {"project": {name: "0" * 64 for name in victims}}
    manager.registry.add("test-ext", entry)

    manager.remove("test-ext")
    for name, content in victims.items():
        assert (project_dir / name).read_text() == content


def test_remove_legacy_registry_without_resource_field(project_dir, temp_dir):
    _create_init_options(project_dir, ai="claude", ai_skills=True)
    skills = _create_skills_dir(project_dir)
    ext = _create_extension_dir(temp_dir)
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    assert "skill_resource_hashes" not in manager.registry.get("test-ext")
    assert manager.remove("test-ext")
    assert not (skills / "speckit-test-ext-hello").exists()


def test_install_preflights_resources_before_non_skill_first_multi_agent(project_dir, temp_dir, monkeypatch):
    from specify_cli.agents import CommandRegistrar
    from specify_cli.extensions import ValidationError

    # Agents are visited in registry order; amp (".md" commands) precedes
    # claude (skills), so a missing preflight would let amp write first.
    order = list(CommandRegistrar(project_dir).AGENT_CONFIGS)
    assert order.index("amp") < order.index("claude")
    (project_dir / ".agents/commands").mkdir(parents=True)
    (project_dir / ".claude/skills").mkdir(parents=True)
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][1]["resources"] = ["missing.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    visited = []
    register = CommandRegistrar.register_commands

    def spy(self, agent_name, *args, **kwargs):
        visited.append(agent_name)
        return register(self, agent_name, *args, **kwargs)

    monkeypatch.setattr(CommandRegistrar, "register_commands", spy)
    with pytest.raises(ValidationError):
        ExtensionManager(project_dir).install_from_directory(ext, "0.1.0")
    # A failed install is rolled back, so the outputs alone cannot show that
    # amp never wrote: assert the registrar was not reached at all.
    assert visited == []
    assert not list((project_dir / ".agents/commands").iterdir())
    assert not list((project_dir / ".claude/skills").iterdir())


def test_remove_supplemental_skill_resources(project_dir, temp_dir):
    _create_init_options(project_dir, ai="copilot", ai_skills=True)
    skills = _create_skills_dir(project_dir, ai="copilot")
    ext = _create_extension_dir(temp_dir)
    data = yaml.safe_load((ext / "extension.yml").read_text())
    data["provides"]["commands"][0]["resources"] = ["references/r.md"]
    (ext / "extension.yml").write_text(yaml.safe_dump(data))
    (ext / "references").mkdir()
    (ext / "references/r.md").write_text("resource")
    manager = ExtensionManager(project_dir)
    manager.install_from_directory(ext, "0.1.0")
    skill = skills / "speckit-test-ext-hello"
    (skill / "references/r.md").write_text("modified")
    assert manager.remove("test-ext")
    assert not skill.exists()


def _run_failing_update(project_dir, temp_dir, monkeypatch, source, during):
    """Update test-ext from *source*, call *during*, then fail before the commit."""
    import zipfile
    from unittest.mock import patch

    from typer.testing import CliRunner

    from specify_cli import app
    from specify_cli.extensions import ExtensionCatalog

    archive = temp_dir / "update.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        for file in source.rglob("*"):
            if file.is_file() and ".specify-dev" not in file.parts:
                zip_file.write(file, file.relative_to(source))

    def fail(self, extension_id):
        during()
        raise RuntimeError("configuration scaffolding failed")

    monkeypatch.chdir(project_dir)
    with (
        patch.object(ExtensionManager, "scaffold_config", fail),
        patch.object(ExtensionCatalog, "get_extension_info", return_value={
            "id": "test-ext", "name": "Test Extension", "version": "2.0.0", "_install_allowed": True,
        }),
        patch.object(ExtensionCatalog, "download_extension", return_value=archive),
    ):
        result = CliRunner().invoke(app, ["extension", "update", "test-ext"], input="y\n")
    assert result.exit_code == 1, result.output
    assert "configuration scaffolding failed" in result.output
    assert "Rollback successful" in result.output, result.output


def test_failed_update_rollback_scopes_resources_to_their_own_skill(project_dir, temp_dir, monkeypatch):
    """Bytes generated for one destination never vouch for a file at another."""
    _create_init_options(project_dir, ai="auggie", ai_skills=True)
    source = _create_extension_dir(temp_dir)
    manifest_path = source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    hello, world = manifest["provides"]["commands"]
    hello["resources"] = ["refs/a.md", "refs/b.md"]
    world["resources"] = ["refs/license.txt"]
    (source / "refs").mkdir()

    def package(version):
        manifest["extension"]["version"] = f"{version}.0.0"
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        for name in ("a.md", "b.md", "license.txt"):
            (source / "refs" / name).write_text(f"{name} version {version}", encoding="utf-8")

    package(1)
    ExtensionManager(project_dir).install_from_directory(source, "1.0.0")
    skills = project_dir / ".augment/skills"
    hello_refs = skills / "speckit-test-ext-hello/refs"
    world_refs = skills / "speckit-test-ext-world/refs"
    package(2)

    def edit():
        assert (hello_refs / "a.md").read_text() == "a.md version 2"
        (hello_refs / "a.md").write_text("b.md version 2", encoding="utf-8")
        (hello_refs / "license.txt").write_text("license.txt version 2", encoding="utf-8")

    _run_failing_update(project_dir, temp_dir, monkeypatch, source, edit)
    assert (hello_refs / "a.md").read_text() == "b.md version 2"
    assert (hello_refs / "license.txt").read_text() == "license.txt version 2"
    assert (hello_refs / "b.md").read_text() == "b.md version 1"
    assert (world_refs / "license.txt").read_text() == "license.txt version 1"


@pytest.mark.parametrize("edit", ["user edit", "refs/a.md version 2", None])
def test_failed_update_rollback_uses_the_most_specific_resource(project_dir, temp_dir, monkeypatch, edit):
    """A resource path that ends with another skill's destination keeps its own hash."""
    _create_init_options(project_dir, ai="auggie", ai_skills=True)
    source = _create_extension_dir(temp_dir)
    manifest_path = source / "extension.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    nested = "speckit-test-ext-world/refs/a.md"
    hello, world = manifest["provides"]["commands"]
    hello["resources"], world["resources"] = [nested], ["refs/a.md"]

    def package(version):
        manifest["extension"]["version"] = f"{version}.0.0"
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        for name in (nested, "refs/a.md"):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(f"{name} version {version}", encoding="utf-8")

    package(1)
    ExtensionManager(project_dir).install_from_directory(source, "1.0.0")
    target = project_dir / ".augment/skills/speckit-test-ext-hello" / nested
    package(2)

    def during():
        assert target.read_text() == f"{nested} version 2"
        if edit is not None:
            target.write_text(edit, encoding="utf-8")

    _run_failing_update(project_dir, temp_dir, monkeypatch, source, during)
    assert target.read_text() == (edit or f"{nested} version 1")


def test_failed_update_rollback_restores_native_dev_links(project_dir, temp_dir, monkeypatch):
    if not _can_create_symlink(temp_dir):
        pytest.skip("symlinks unavailable")
    _create_init_options(project_dir, ai="claude", ai_skills=False)
    skills = _create_skills_dir(project_dir)
    source = _create_extension_dir(temp_dir)
    ExtensionManager(project_dir).install_from_directory(source, "1.0.0", link_commands=True)
    skill = skills / "speckit-test-ext-hello"
    target = os.readlink(skill / "SKILL.md")
    original = (skill / "SKILL.md").read_bytes()
    manifest = yaml.safe_load((source / "extension.yml").read_text(encoding="utf-8"))
    manifest["extension"]["version"] = "2.0.0"
    (source / "extension.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")

    _run_failing_update(
        project_dir, temp_dir, monkeypatch, source,
        lambda: (skill / "during.md").write_text("during", encoding="utf-8"),
    )
    assert os.readlink(skill / "SKILL.md") == target
    assert (skill / "SKILL.md").read_bytes() == original
    assert (skill / "during.md").read_text() == "during"
    assert ExtensionManager(project_dir).registry.get("test-ext")["version"] == "1.0.0"
