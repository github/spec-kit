"""
Unit tests for the extension system.

Tests cover:
- Extension manifest validation
- Extension registry operations
- Extension manager installation/removal
- Command registration
- Catalog stack (multi-catalog support)
"""

import hashlib
import io
import pytest
import json
import os
import platform
import tempfile
import shutil
import tomllib
import yaml
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import MagicMock

from tests.http_helpers import route_opener_open_through_urlopen  # noqa: F401
from specify_cli import extensions as _ext_module
from specify_cli.extensions import (
    CatalogEntry,
    CORE_COMMAND_NAMES,
    DEFAULT_HOOK_PRIORITY,
    VALID_EFFECTS,
    ExtensionManifest,
    ExtensionRegistry,
    ExtensionManager,
    CommandRegistrar,
    ConfigManager,
    HookExecutor,
    ExtensionCatalog,
    ExtensionError,
    ValidationError,
    CompatibilityError,
    normalize_priority,
)
from specify_cli._utils import version_satisfies

# Minimal valid ZIP (empty end-of-central-directory record). Passes
# zipfile.is_zipfile() so --from download tests exercise the content guard.
_MINIMAL_ZIP_BYTES = b"PK\x05\x06" + b"\x00" * 18


def _open_test_download_zip(project_root, download_dir, zip_filename):
    """Cross-platform stand-in for the POSIX-only secure cache primitive.

    Mirrors production behavior by making the leaf disappear from disk while
    the descriptor stays open. On POSIX the file is unlinked immediately; on
    Windows an in-use file cannot be unlinked, so it is opened with
    ``O_TEMPORARY`` and removed automatically when the descriptor closes.
    """
    target = download_dir / zip_filename
    o_temporary = getattr(os, "O_TEMPORARY", 0)
    if o_temporary:
        return os.open(
            target,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | o_temporary,
            0o600,
        )
    fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.unlink(target)
    except OSError:
        os.close(fd)
        raise
    return fd


def _validate_safe_cache_dir_test_stand_in(project_root):
    """Cross-platform stand-in for the secure cache validator."""
    download_dir = project_root / ".specify" / "extensions" / ".cache" / "downloads"
    download_dir.mkdir(parents=True, exist_ok=True)
    return download_dir


def can_create_symlink(tmp_path: Path) -> bool:
    """Return True when the current platform/user can create file symlinks."""
    target = tmp_path / "symlink-target.txt"
    link = tmp_path / "symlink-link.txt"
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
def valid_manifest_data():
    """Valid extension manifest data."""
    return {
        "schema_version": "1.0",
        "extension": {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "description": "A test extension",
            "author": "Test Author",
            "repository": "https://github.com/test/test-ext",
            "license": "MIT",
        },
        "requires": {
            "speckit_version": ">=0.1.0",
            "commands": ["speckit.tasks"],
        },
        "provides": {
            "commands": [
                {
                    "name": "speckit.test-ext.hello",
                    "file": "commands/hello.md",
                    "description": "Test command",
                }
            ]
        },
        "hooks": {
            "after_tasks": {
                "command": "speckit.test-ext.hello",
                "optional": True,
                "prompt": "Run test?",
            }
        },
        "tags": ["testing", "example"],
    }


@pytest.fixture
def extension_dir(temp_dir, valid_manifest_data):
    """Create a complete extension directory structure."""
    ext_dir = temp_dir / "test-ext"
    ext_dir.mkdir()

    # Write manifest
    import yaml
    manifest_path = ext_dir / "extension.yml"
    with open(manifest_path, 'w') as f:
        yaml.dump(valid_manifest_data, f)

    # Create commands directory
    commands_dir = ext_dir / "commands"
    commands_dir.mkdir()

    # Write command file
    cmd_file = commands_dir / "hello.md"
    cmd_file.write_text("""---
description: "Test hello command"
---

# Test Hello Command

$ARGUMENTS
""")

    return ext_dir


@pytest.fixture
def project_dir(temp_dir):
    """Create a mock spec-kit project directory."""
    proj_dir = temp_dir / "project"
    proj_dir.mkdir()

    # Create .specify directory
    specify_dir = proj_dir / ".specify"
    specify_dir.mkdir()

    return proj_dir


# ===== normalize_priority Tests =====

class TestNormalizePriority:
    """Test normalize_priority helper function."""

    def test_valid_integer(self):
        """Test with valid integer priority."""
        assert normalize_priority(5) == 5
        assert normalize_priority(1) == 1
        assert normalize_priority(100) == 100

    def test_valid_string_number(self):
        """Test with string that can be converted to int."""
        assert normalize_priority("5") == 5
        assert normalize_priority("10") == 10

    def test_zero_returns_default(self):
        """Test that zero priority returns default."""
        assert normalize_priority(0) == 10
        assert normalize_priority(0, default=5) == 5

    def test_negative_returns_default(self):
        """Test that negative priority returns default."""
        assert normalize_priority(-1) == 10
        assert normalize_priority(-100, default=5) == 5

    def test_none_returns_default(self):
        """Test that None returns default."""
        assert normalize_priority(None) == 10
        assert normalize_priority(None, default=5) == 5

    def test_invalid_string_returns_default(self):
        """Test that non-numeric string returns default."""
        assert normalize_priority("invalid") == 10
        assert normalize_priority("abc", default=5) == 5

    def test_float_truncates(self):
        """Test that float is truncated to int."""
        assert normalize_priority(5.9) == 5
        assert normalize_priority(3.1) == 3

    def test_empty_string_returns_default(self):
        """Test that empty string returns default."""
        assert normalize_priority("") == 10

    def test_custom_default(self):
        """Test custom default value."""
        assert normalize_priority(None, default=20) == 20
        assert normalize_priority("invalid", default=1) == 1

    def test_boolean_returns_default(self):
        """Booleans fall back to the default rather than acting as int 0/1."""
        assert normalize_priority(True) == 10
        assert normalize_priority(False) == 10
        assert normalize_priority(True, default=5) == 5


# ===== ExtensionManifest Tests =====

class TestExtensionManifest:
    """Test ExtensionManifest validation and parsing."""

    def test_valid_manifest(self, extension_dir):
        """Test loading a valid manifest."""
        manifest_path = extension_dir / "extension.yml"
        manifest = ExtensionManifest(manifest_path)

        assert manifest.id == "test-ext"
        assert manifest.name == "Test Extension"
        assert manifest.version == "1.0.0"
        assert manifest.description == "A test extension"
        assert len(manifest.commands) == 1
        assert manifest.commands[0]["name"] == "speckit.test-ext.hello"

    def test_core_command_names_match_bundled_templates(self):
        """Core command reservations should stay aligned with bundled templates."""
        commands_dir = Path(__file__).resolve().parent.parent / "templates" / "commands"
        expected = {
            command_file.stem
            for command_file in commands_dir.iterdir()
            if command_file.is_file() and command_file.suffix == ".md"
        }

        assert CORE_COMMAND_NAMES == expected

    def test_load_core_command_names_discovers_from_source_checkout(self, monkeypatch):
        """Discovery must actually read the repo-root templates, not silently
        fall back (#3274).

        The fallback set happens to equal the real command stems today, so an
        equality check against the live tree cannot tell a working loader apart
        from a dead one. Point ``_repo_root`` at a temp tree with *different*
        command names: the old off-by-one path math read nothing and returned
        the baked-in fallback; the fixed loader returns the temp stems.
        """
        from specify_cli.extensions import (
            _load_core_command_names,
            _FALLBACK_CORE_COMMAND_NAMES,
        )
        import specify_cli.extensions as ext

        with tempfile.TemporaryDirectory() as tmp:
            commands = Path(tmp) / "templates" / "commands"
            commands.mkdir(parents=True)
            (commands / "widget.md").write_text("# widget", encoding="utf-8")
            (commands / "gadget.md").write_text("# gadget", encoding="utf-8")
            (commands / "notacommand.txt").write_text("skip me", encoding="utf-8")

            # No wheel bundle in this scenario; force the source-checkout path.
            monkeypatch.setattr(ext, "_locate_core_pack", lambda: None)
            monkeypatch.setattr(ext, "_repo_root", lambda: Path(tmp))

            result = _load_core_command_names()

        assert result == {"widget", "gadget"}
        assert result != _FALLBACK_CORE_COMMAND_NAMES

    def test_load_core_command_names_prefers_wheel_core_pack(self, monkeypatch):
        """When a wheel ``core_pack`` bundle exists, discovery reads
        ``core_pack/commands`` (the force-include target) ahead of the source
        tree (#3274)."""
        from specify_cli.extensions import _load_core_command_names
        import specify_cli.extensions as ext

        with tempfile.TemporaryDirectory() as tmp:
            core_pack = Path(tmp) / "core_pack"
            (core_pack / "commands").mkdir(parents=True)
            (core_pack / "commands" / "sprocket.md").write_text("# sprocket", encoding="utf-8")

            monkeypatch.setattr(ext, "_locate_core_pack", lambda: core_pack)
            # Source fallback should be ignored while the bundle resolves.
            monkeypatch.setattr(ext, "_repo_root", lambda: Path(tmp) / "nonexistent")

            result = _load_core_command_names()

        assert result == {"sprocket"}

    def test_load_core_command_names_falls_back_when_nothing_found(self, monkeypatch):
        """With neither a bundle nor a source tree, discovery returns the
        baked-in fallback so validation still works (#3274)."""
        from specify_cli.extensions import (
            _load_core_command_names,
            _FALLBACK_CORE_COMMAND_NAMES,
        )
        import specify_cli.extensions as ext

        with tempfile.TemporaryDirectory() as tmp:
            monkeypatch.setattr(ext, "_locate_core_pack", lambda: None)
            monkeypatch.setattr(ext, "_repo_root", lambda: Path(tmp) / "nonexistent")

            assert _load_core_command_names() == _FALLBACK_CORE_COMMAND_NAMES

    def test_missing_required_field(self, temp_dir):
        """Test manifest missing required field."""
        import yaml

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump({"schema_version": "1.0"}, f)  # Missing 'extension'

        with pytest.raises(ValidationError, match="Missing required field"):
            ExtensionManifest(manifest_path)

    def test_non_mapping_yaml_raises_validation_error(self, temp_dir):
        """Manifest whose YAML root is a scalar or list raises ValidationError, not TypeError."""
        manifest_path = temp_dir / "extension.yml"
        for bad_content in ("42\n", "[]\n", "null\n"):
            manifest_path.write_text(bad_content)
            with pytest.raises(ValidationError, match="YAML mapping"):
                ExtensionManifest(manifest_path)

    def test_utf8_non_ascii_description_loads(self, temp_dir, valid_manifest_data):
        """Regression for #2325: non-ASCII (UTF-8) description loads on any platform.

        On Windows, Python's default text-mode encoding is the locale codepage
        (e.g. cp1252/GBK), which raises UnicodeDecodeError on UTF-8 bytes
        outside the ASCII range. The loader must open with encoding='utf-8'.
        """
        import yaml

        valid_manifest_data["extension"]["description"] = "中文测试 — émojis 🚀"
        manifest_path = temp_dir / "extension.yml"
        # Write UTF-8 bytes explicitly so the test exercises the read path,
        # not the (locale-dependent) write path.
        manifest_path.write_bytes(
            yaml.safe_dump(valid_manifest_data, allow_unicode=True).encode("utf-8")
        )

        manifest = ExtensionManifest(manifest_path)
        assert manifest.description == "中文测试 — émojis 🚀"

    def test_invalid_utf8_bytes_raises_validation_error(self, temp_dir):
        """Negative case: file containing invalid UTF-8 bytes raises ValidationError, not raw UnicodeDecodeError."""
        manifest_path = temp_dir / "extension.yml"
        # 0xFF/0xFE are not valid UTF-8 lead bytes.
        manifest_path.write_bytes(b"\xff\xfe not valid utf-8 \xff\n")

        with pytest.raises(ValidationError, match="not valid UTF-8"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize(
        "extension_id",
        [
            "Invalid_ID",
            "",
            "../test-ext",
            "test-ext\n",
            "test-ext\r\n",
            "test\next",
            "test-ext ",
            " test-ext",
        ],
    )
    def test_invalid_extension_id(self, temp_dir, valid_manifest_data, extension_id):
        """Test manifest with invalid extension ID format."""
        import yaml

        valid_manifest_data["extension"]["id"] = extension_id
        valid_manifest_data["provides"]["commands"] = []

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid extension ID"):
            ExtensionManifest(manifest_path)

    def test_invalid_version(self, temp_dir, valid_manifest_data):
        """Test manifest with invalid semantic version."""
        import yaml

        valid_manifest_data["extension"]["version"] = "invalid"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid version"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize(
        "bad",
        [
            1.0,            # unquoted YAML float -- the likeliest authoring slip
            5,              # unquoted int
            True,           # YAML `yes`/`true`
            None,           # `speckit_version:` written but left empty
            [">=0.1.0"],    # iterable: slips past SpecifierSet() entirely
            {"min": "0.1"},  # iterable: same
        ],
    )
    def test_non_string_speckit_version(self, temp_dir, valid_manifest_data, bad):
        """A non-string requires.speckit_version must be a ValidationError.

        It was presence-checked only, so it reached ``SpecifierSet(required)`` in
        check_compatibility(), which is guarded by ``except InvalidSpecifier``
        alone. A non-string escapes that guard two ways: scalars raise TypeError
        from the constructor, and a list/dict is iterable so SpecifierSet accepts
        it and the failure surfaces later as ``AttributeError: 'str' object has no
        attribute 'filter'`` from inside .contains().
        """
        import yaml

        valid_manifest_data["requires"]["speckit_version"] = bad

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(
            ValidationError, match="Invalid requires.speckit_version"
        ):
            ExtensionManifest(manifest_path)

    def test_empty_speckit_version(self, temp_dir, valid_manifest_data):
        """A blank requires.speckit_version must be rejected, not treated as any."""
        import yaml

        valid_manifest_data["requires"]["speckit_version"] = "   "

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(
            ValidationError, match="Invalid requires.speckit_version"
        ):
            ExtensionManifest(manifest_path)

    def test_valid_category(self, temp_dir, valid_manifest_data):
        """Test manifest with various category values (free-form string)."""
        import yaml

        for category in ("docs", "code", "process", "integration", "visibility", "custom-category"):
            valid_manifest_data["extension"]["category"] = category
            manifest_path = temp_dir / "extension.yml"
            with open(manifest_path, 'w') as f:
                yaml.dump(valid_manifest_data, f)
            manifest = ExtensionManifest(manifest_path)
            assert manifest.category == category

    def test_valid_effect(self, temp_dir, valid_manifest_data):
        """Test manifest with valid effect values."""
        import yaml

        for effect in sorted(VALID_EFFECTS):
            valid_manifest_data["extension"]["effect"] = effect
            manifest_path = temp_dir / "extension.yml"
            with open(manifest_path, 'w') as f:
                yaml.dump(valid_manifest_data, f)
            manifest = ExtensionManifest(manifest_path)
            assert manifest.effect == effect

    def test_invalid_category(self, temp_dir, valid_manifest_data):
        """Test manifest with empty category raises ValidationError."""
        import yaml

        valid_manifest_data["extension"]["category"] = ""
        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid extension.category"):
            ExtensionManifest(manifest_path)

    def test_invalid_effect(self, temp_dir, valid_manifest_data):
        """Test manifest with invalid effect raises ValidationError."""
        import yaml

        valid_manifest_data["extension"]["effect"] = "write-only"
        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid extension.effect"):
            ExtensionManifest(manifest_path)

    def test_category_and_effect_optional(self, temp_dir, valid_manifest_data):
        """Test that omitting category and effect still passes validation."""
        import yaml

        # Ensure no category/effect in data
        valid_manifest_data["extension"].pop("category", None)
        valid_manifest_data["extension"].pop("effect", None)
        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)
        assert manifest.category is None
        assert manifest.effect is None

    def test_invalid_command_name(self, temp_dir, valid_manifest_data):
        """Test manifest with command name that cannot be auto-corrected raises ValidationError."""
        import yaml

        valid_manifest_data["provides"]["commands"][0]["name"] = "invalid-name"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid command name"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize(
        "bad_file",
        ["../../../outside.md", "../escape.md", "a/../../escape.md", "/abs/outside.md", "C:escape.md", "C:\\Windows\\x.md", "..\\..\\escape.md"],
    )
    def test_command_file_traversal_rejected(self, temp_dir, valid_manifest_data, bad_file):
        """Manifest 'file' field with traversal/absolute path raises ValidationError.

        Defense-in-depth for GHSA-w5fv-7w9x-7fc5.
        """
        import yaml

        valid_manifest_data["provides"]["commands"][0]["file"] = bad_file

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding='utf-8') as f:
            yaml.safe_dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid command 'file'"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("bad_file", [" commands/hello.md", "commands/hello.md ", "\tcommands/hello.md"])
    def test_command_file_whitespace_rejected(self, temp_dir, valid_manifest_data, bad_file):
        """Manifest 'file' with leading/trailing whitespace raises ValidationError."""
        import yaml

        valid_manifest_data["provides"]["commands"][0]["file"] = bad_file

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding='utf-8') as f:
            yaml.safe_dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="leading or trailing whitespace"):
            ExtensionManifest(manifest_path)

    def test_command_name_autocorrect_speckit_prefix(self, temp_dir, valid_manifest_data):
        """Test that 'speckit.command' is auto-corrected to 'speckit.{ext_id}.command'."""
        import yaml

        valid_manifest_data["provides"]["commands"][0]["name"] = "speckit.hello"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.commands[0]["name"] == "speckit.test-ext.hello"
        assert len(manifest.warnings) == 1
        assert "speckit.hello" in manifest.warnings[0]
        assert "speckit.test-ext.hello" in manifest.warnings[0]

    def test_command_name_autocorrect_matching_ext_id_prefix(self, temp_dir, valid_manifest_data):
        """Test that '{ext_id}.command' is auto-corrected to 'speckit.{ext_id}.command'."""
        import yaml

        # Set ext_id to match the legacy namespace so correction is valid
        valid_manifest_data["extension"]["id"] = "docguard"
        valid_manifest_data["provides"]["commands"][0]["name"] = "docguard.guard"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.commands[0]["name"] == "speckit.docguard.guard"
        assert len(manifest.warnings) == 1
        assert "docguard.guard" in manifest.warnings[0]
        assert "speckit.docguard.guard" in manifest.warnings[0]

    def test_command_name_mismatched_namespace_not_corrected(self, temp_dir, valid_manifest_data):
        """Test that 'X.command' is NOT corrected when X doesn't match ext_id."""
        import yaml

        # ext_id is "test-ext" but command uses a different namespace
        valid_manifest_data["provides"]["commands"][0]["name"] = "docguard.guard"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid command name"):
            ExtensionManifest(manifest_path)

    def test_alias_free_form_accepted(self, temp_dir, valid_manifest_data):
        """Aliases are free-form — a 'speckit.command' alias must be accepted unchanged."""
        import yaml

        valid_manifest_data["provides"]["commands"][0]["aliases"] = ["speckit.hello"]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.commands[0]["aliases"] == ["speckit.hello"]
        assert manifest.warnings == []

    def test_command_resources_valid_patterns(self, temp_dir, valid_manifest_data):
        command = valid_manifest_data["provides"]["commands"][0]
        manifest_path = temp_dir / "extension.yml"
        manifest_path.write_text(yaml.safe_dump(valid_manifest_data), encoding="utf-8")
        assert ExtensionManifest(manifest_path).commands[0]["resources"] == []

        command["resources"] = ["references/r.md", "templates/*.md", r"assets\**"]
        manifest_path.write_text(yaml.safe_dump(valid_manifest_data), encoding="utf-8")
        assert ExtensionManifest(manifest_path).commands[0]["resources"] == [
            "references/r.md", "templates/*.md", "assets/**"
        ]

    @pytest.mark.parametrize("resources", [
        None, "x", [1], [""], ["  "], ["/absolute"], [r"C:\absolute"],
        ["a/../b"], [r"a\..\b"], ["!secret"], ["[z-a]"],
    ])
    def test_command_resources_invalid(self, temp_dir, valid_manifest_data, resources):
        valid_manifest_data["provides"]["commands"][0]["resources"] = resources
        manifest_path = temp_dir / "extension.yml"
        manifest_path.write_text(yaml.safe_dump(valid_manifest_data), encoding="utf-8")
        with pytest.raises(ValidationError, match="[Rr]esource"):
            ExtensionManifest(manifest_path)

    def test_valid_command_name_has_no_warnings(self, temp_dir, valid_manifest_data):
        """Test that a correctly-named command produces no warnings."""
        import yaml

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.warnings == []

    def test_no_commands_no_hooks(self, temp_dir, valid_manifest_data):
        """Test manifest with no commands and no hooks provided."""
        import yaml

        valid_manifest_data["provides"]["commands"] = []
        valid_manifest_data.pop("hooks", None)

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="must provide at least one command, hook, or event"):
            ExtensionManifest(manifest_path)

    def test_hooks_only_extension(self, temp_dir, valid_manifest_data):
        """Test manifest with hooks but no commands is valid."""
        import yaml

        valid_manifest_data["provides"]["commands"] = []
        valid_manifest_data["hooks"] = {
            "after_specify": {
                "command": "speckit.test-ext.notify",
                "optional": True,
                "prompt": "Run notification?",
            }
        }

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)
        assert manifest.id == valid_manifest_data["extension"]["id"]
        assert len(manifest.commands) == 0
        assert len(manifest.hooks) == 1

    def test_commands_null_rejected(self, temp_dir, valid_manifest_data):
        """Test manifest with commands: null is rejected."""
        import yaml

        valid_manifest_data["provides"]["commands"] = None

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid provides.commands"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["extension", "requires", "provides"])
    @pytest.mark.parametrize("bad", [None, [], "text"])
    def test_required_section_not_mapping_rejected(
        self, temp_dir, valid_manifest_data, section, bad
    ):
        """A required section that is written but empty or wrongly shaped must
        raise ValidationError, not a raw TypeError/AttributeError.

        REQUIRED_FIELDS only checks key presence, so `provides:` with no value
        passed it and then hit `None.get(...)`. That AttributeError escaped
        list_installed()'s ValidationError-only "Corrupted extension" fallback,
        so one bad extension made `specify extension list` exit 1 instead of
        listing the others.
        """
        import yaml

        valid_manifest_data[section] = bad

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match=f"Invalid {section}"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("field", ["id", "name", "version", "description"])
    @pytest.mark.parametrize("bad", [1.0, 5, None, ["a"], {"a": 1}, True])
    def test_extension_metadata_field_not_string_rejected(
        self, temp_dir, valid_manifest_data, field, bad
    ):
        """A non-string extension.<field> must raise ValidationError, not a raw
        TypeError.

        The loop over these four fields only checked key PRESENCE, then fed the
        values to ``re.match`` (id) and ``packaging.Version`` (version), both of
        which raise a bare TypeError on a non-string. YAML makes that an easy
        authoring slip: unquoted ``version: 1.0`` parses as a float and ``id: 2``
        as an int. TypeError is not a ValidationError, so it escaped
        list_installed()'s "Corrupted extension" fallback and made
        `specify extension list` exit 1 with a raw traceback, hiding every
        healthy extension too. The sibling IntegrationDescriptor already
        type-checks the same four fields.
        """
        import yaml

        valid_manifest_data["extension"][field] = bad

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match=f"Invalid extension.{field}"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("bad", [1.0, 5, None, ["a"], {"a": 1}, True])
    def test_command_name_not_string_rejected(
        self, temp_dir, valid_manifest_data, bad
    ):
        """A non-string command name must raise ValidationError, not a raw
        TypeError from the name-pattern match.

        The sibling ``file`` field was already covered, since
        relative_extension_path_violation() rejects a non-string value; ``name``
        went straight into EXTENSION_COMMAND_NAME_PATTERN.match().
        """
        import yaml

        valid_manifest_data["provides"]["commands"][0]["name"] = bad

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid command name"):
            ExtensionManifest(manifest_path)

    def test_one_bad_manifest_does_not_hide_healthy_extensions(self, temp_dir):
        """End-to-end guard for the symptom: an unquoted ``version: 1.0`` in one
        installed extension must degrade to "Corrupted extension" and still let
        list_installed() report the healthy ones, instead of raising TypeError
        out of the whole call.
        """
        ext_root = temp_dir / ".specify" / "extensions"
        for ext_id, version in (("good-ext", '"1.0.0"'), ("bad-ext", "1.0")):
            ext_path = ext_root / ext_id
            ext_path.mkdir(parents=True, exist_ok=True)
            (ext_path / "extension.yml").write_text(
                f"""schema_version: "1.0"
extension:
  id: {ext_id}
  name: {ext_id}
  version: {version}
  description: desc
requires:
  speckit_version: ">=0.1.0"
provides:
  commands:
    - name: speckit.{ext_id}.hello
      file: commands/hello.md
""",
                encoding="utf-8",
            )
        (ext_root / ".registry").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "extensions": {
                        "good-ext": {"version": "1.0.0", "enabled": True},
                        "bad-ext": {"version": "1.0", "enabled": True},
                    },
                }
            ),
            encoding="utf-8",
        )

        listed = {row["id"]: row for row in ExtensionManager(temp_dir).list_installed()}

        assert set(listed) == {"good-ext", "bad-ext"}
        assert "Corrupted" not in listed["good-ext"]["description"]
        assert "Corrupted" in listed["bad-ext"]["description"]

    def test_empty_provides_mapping_is_still_accepted_with_hooks(
        self, temp_dir, valid_manifest_data
    ):
        """Regression guard: `provides: {}` is a well-SHAPED mapping, so the new
        shape check must not reject it — an extension may provide only hooks."""
        import yaml

        valid_manifest_data["provides"] = {}
        assert valid_manifest_data.get("hooks"), "fixture is expected to define hooks"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        ExtensionManifest(manifest_path)  # must not raise

    def test_empty_provides_and_no_hooks_keeps_its_own_message(
        self, temp_dir, valid_manifest_data
    ):
        """...and with no hooks (or events) either, it reports the "nothing
        provided" message rather than the new shape error."""
        import yaml

        valid_manifest_data["provides"] = {}
        valid_manifest_data.pop("hooks", None)
        valid_manifest_data.pop("events", None)

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(
            ValidationError, match="at least one command, hook, or event"
        ):
            ExtensionManifest(manifest_path)

    def test_hooks_not_dict_rejected(self, temp_dir, valid_manifest_data):
        """Test manifest with hooks as a list is rejected."""
        import yaml

        valid_manifest_data["hooks"] = ["not", "a", "dict"]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid hooks"):
            ExtensionManifest(manifest_path)

    def test_non_dict_hook_entry_raises_validation_error(self, temp_dir, valid_manifest_data):
        """Non-mapping hook entries must raise ValidationError, not silently skip."""
        import yaml

        valid_manifest_data["hooks"]["after_tasks"] = "speckit.test-ext.hello"

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w') as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid hook 'after_tasks'"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("as_list", [False, True])
    @pytest.mark.parametrize("command", [
        pytest.param(["speckit.test-ext.hello"], id="list"),
        pytest.param({"name": "speckit.test-ext.hello"}, id="mapping"),
        pytest.param(123, id="integer"),
        pytest.param(True, id="boolean"),
        pytest.param("  ", id="blank"),
    ])
    def test_hook_command_must_be_a_string(
        self, temp_dir, valid_manifest_data, command, as_list
    ):
        """Reject non-string commands before hook registration can fail (#5080)."""
        entry = {"command": command}
        valid_manifest_data["hooks"]["after_tasks"] = [entry] if as_list else entry
        manifest_path = temp_dir / "extension.yml"
        manifest_path.write_text(yaml.safe_dump(valid_manifest_data), encoding="utf-8")

        with pytest.raises(ValidationError, match="Hook 'after_tasks' missing required 'command' string"):
            ExtensionManifest(manifest_path)

    def test_hook_single_mapping_still_accepted(self, extension_dir):
        """Existing single-mapping hook manifests parse unchanged (regression)."""
        manifest_path = extension_dir / "extension.yml"
        manifest = ExtensionManifest(manifest_path)

        assert "after_tasks" in manifest.hooks
        assert isinstance(manifest.hooks["after_tasks"], dict)
        assert manifest.hooks["after_tasks"]["command"] == "speckit.test-ext.hello"

    def test_hook_list_of_mappings_accepted(self, temp_dir, valid_manifest_data):
        """A hook event may be configured as a list of mappings."""
        import yaml

        valid_manifest_data["provides"]["commands"].append({
            "name": "speckit.test-ext.bye",
            "file": "commands/bye.md",
            "description": "Second test command",
        })
        valid_manifest_data["hooks"]["after_tasks"] = [
            {"command": "speckit.test-ext.hello", "description": "first"},
            {"command": "speckit.test-ext.bye", "description": "second"},
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        entries = manifest.hooks["after_tasks"]
        assert isinstance(entries, list)
        assert [e["command"] for e in entries] == [
            "speckit.test-ext.hello",
            "speckit.test-ext.bye",
        ]

    def test_hook_list_with_non_mapping_entry_rejected(self, temp_dir, valid_manifest_data):
        """A list entry that is not a mapping must raise ValidationError."""
        import yaml

        valid_manifest_data["hooks"]["after_tasks"] = [
            {"command": "speckit.test-ext.hello"},
            "not-a-mapping",
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(
            ValidationError,
            match="Invalid hook 'after_tasks': expected a mapping or list of mappings",
        ):
            ExtensionManifest(manifest_path)

    def test_hook_list_command_refs_normalized(self, temp_dir, valid_manifest_data):
        """Alias-form command refs are lifted to canonical form for every entry
        in a list hook, each emitting a warning."""
        import yaml

        valid_manifest_data["provides"]["commands"].append({
            "name": "speckit.test-ext.bye",
            "file": "commands/bye.md",
            "description": "Second test command",
        })
        valid_manifest_data["hooks"]["after_tasks"] = [
            {"command": "test-ext.hello"},
            {"command": "test-ext.bye"},
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert [e["command"] for e in manifest.hooks["after_tasks"]] == [
            "speckit.test-ext.hello",
            "speckit.test-ext.bye",
        ]
        lifted = [w for w in manifest.warnings if "updated to canonical form" in w]
        assert len(lifted) == 2

    def test_hook_empty_list_rejected(self, temp_dir, valid_manifest_data):
        """An empty list for a hook event is rejected rather than silently
        registering nothing."""
        import yaml

        valid_manifest_data["hooks"]["after_tasks"] = []

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="must contain at least one entry"):
            ExtensionManifest(manifest_path)

    def test_hook_colons_remain_accepted(self, temp_dir, valid_manifest_data):
        """Artifact identifiers must not narrow the existing hook manifest contract."""
        import yaml

        valid_manifest_data["hooks"] = {
            "custom:after": {"command": "/skill:speckit-test-ext-hello"}
        }
        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, "w", encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.hooks["custom:after"]["command"] == (
            "/skill:speckit-test-ext-hello"
        )

    def test_hook_priority_field_validation(self, temp_dir, valid_manifest_data):
        """Hook entry ``priority`` must be a positive integer when provided."""
        import yaml

        manifest_path = temp_dir / "extension.yml"

        valid_manifest_data["hooks"]["after_tasks"] = {
            "command": "speckit.test-ext.hello",
            "priority": "high",
        }
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)
        with pytest.raises(ValidationError, match="invalid 'priority'.*integer"):
            ExtensionManifest(manifest_path)

        valid_manifest_data["hooks"]["after_tasks"]["priority"] = 0
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)
        with pytest.raises(ValidationError, match="invalid 'priority'.*>= 1"):
            ExtensionManifest(manifest_path)

        # bool is a subclass of int, so it must be rejected explicitly.
        valid_manifest_data["hooks"]["after_tasks"]["priority"] = True
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)
        with pytest.raises(ValidationError, match="invalid 'priority'.*integer"):
            ExtensionManifest(manifest_path)

        valid_manifest_data["hooks"]["after_tasks"]["priority"] = 5
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)
        manifest = ExtensionManifest(manifest_path)
        assert manifest.hooks["after_tasks"]["priority"] == 5

    def test_manifest_hash(self, extension_dir):
        """Test manifest hash calculation."""
        manifest_path = extension_dir / "extension.yml"
        manifest = ExtensionManifest(manifest_path)

        hash_value = manifest.get_hash()
        assert hash_value.startswith("sha256:")
        assert len(hash_value) > 10


class TestExtensionManifestTemplatesAndScripts:
    """Tests for the optional provides.templates / provides.scripts sections."""

    def test_templates_and_scripts_declared(self, temp_dir, valid_manifest_data):
        """A manifest declaring templates and scripts exposes them via properties."""
        import yaml

        valid_manifest_data["provides"]["templates"] = [
            {
                "name": "myext-template",
                "file": "templates/myext-template.md",
                "description": "Report scaffold contributed by myext",
            }
        ]
        valid_manifest_data["provides"]["scripts"] = [
            {
                "name": "myext-collect",
                "file": "scripts/bash/myext-collect.sh",
                "description": "Data-collection helper",
                "runtimes": ["bash", "python"],
            }
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)

        assert manifest.templates == valid_manifest_data["provides"]["templates"]
        assert manifest.scripts == valid_manifest_data["provides"]["scripts"]
        assert manifest.warnings == []

    def test_templates_only_extension_is_valid(self, temp_dir, valid_manifest_data):
        """An extension with only a declared template (no commands/hooks/events) is valid."""
        import yaml

        valid_manifest_data["provides"]["commands"] = []
        valid_manifest_data.pop("hooks", None)
        valid_manifest_data["provides"]["templates"] = [
            {"name": "myext-template", "file": "templates/myext-template.md"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)
        assert len(manifest.templates) == 1
        assert len(manifest.commands) == 0

    def test_scripts_only_extension_is_valid(self, temp_dir, valid_manifest_data):
        """An extension with only a declared script (no commands/hooks/events) is valid."""
        import yaml

        valid_manifest_data["provides"]["commands"] = []
        valid_manifest_data.pop("hooks", None)
        valid_manifest_data["provides"]["scripts"] = [
            {"name": "myext-collect", "file": "scripts/bash/myext-collect.sh"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)
        assert len(manifest.scripts) == 1

    def test_no_provides_at_all_still_rejected(self, temp_dir, valid_manifest_data):
        """Without commands, hooks, events, templates, or scripts the manifest is
        still rejected — the relaxed rule only widens what counts, it doesn't
        drop the requirement that an extension provide *something*."""
        import yaml

        valid_manifest_data["provides"]["commands"] = []
        valid_manifest_data.pop("hooks", None)

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="must provide at least one command, hook, or event"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_section_must_be_a_list(self, temp_dir, valid_manifest_data, section):
        """provides.templates / provides.scripts must be a list, not e.g. a mapping."""
        import yaml

        valid_manifest_data["provides"][section] = {"not": "a list"}

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match=f"Invalid provides.{section}: expected a list"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_must_be_a_mapping(self, temp_dir, valid_manifest_data, section):
        """Each provides.templates / provides.scripts entry must be a mapping."""
        import yaml

        valid_manifest_data["provides"][section] = ["not-a-mapping"]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match=f"Each entry in 'provides.{section}' must be a mapping"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_missing_name_or_file(self, temp_dir, valid_manifest_data, section):
        """Each entry requires both 'name' and 'file'."""
        import yaml

        valid_manifest_data["provides"][section] = [{"name": "only-a-name"}]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="missing 'name' or 'file'"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_invalid_name_format(self, temp_dir, valid_manifest_data, section):
        """Names must be lowercase alphanumeric with hyphens only."""
        import yaml

        valid_manifest_data["provides"][section] = [
            {"name": "Bad_Name", "file": f"{section}/bad.txt"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="must be lowercase alphanumeric with hyphens only"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_duplicate_name_rejected(self, temp_dir, valid_manifest_data, section):
        """Two entries in the same section sharing a name are rejected.

        The resolver (PresetResolver._extension_manifest_declared_template)
        returns the first entry matching a name, so a later duplicate would
        be silently unreachable while still counted by ExtensionManifest
        properties -- reject it up front instead.
        """
        import yaml

        valid_manifest_data["provides"][section] = [
            {"name": "dup", "file": f"{section}/a.txt"},
            {"name": "dup", "file": f"{section}/b.txt"},
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match=f"Duplicate .* name 'dup' in 'provides.{section}'"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_path_traversal_rejected(self, temp_dir, valid_manifest_data, section):
        """The 'file' field is checked with the same path-safety policy as commands."""
        import yaml

        valid_manifest_data["provides"][section] = [
            {"name": "escape", "file": "../evil"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="relative path within the extension directory"):
            ExtensionManifest(manifest_path)

    @pytest.mark.parametrize("section", ["templates", "scripts"])
    def test_provides_entry_strategy_rejected(self, temp_dir, valid_manifest_data, section):
        """'strategy' is preset-only; extension-provided artifacts are always 'replace'."""
        import yaml

        valid_manifest_data["provides"][section] = [
            {"name": "has-strategy", "file": f"{section}/x.txt", "strategy": "replace"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="'strategy' is not authorable"):
            ExtensionManifest(manifest_path)

    def test_script_runtimes_accepted(self, temp_dir, valid_manifest_data):
        """A valid 'runtimes' list on a script entry is accepted as-is."""
        import yaml

        valid_manifest_data["provides"]["scripts"] = [
            {
                "name": "myext-collect",
                "file": "scripts/bash/myext-collect.sh",
                "runtimes": ["bash", "powershell", "python"],
            }
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        manifest = ExtensionManifest(manifest_path)
        assert manifest.scripts[0]["runtimes"] == ["bash", "powershell", "python"]

    def test_script_runtimes_must_be_a_list_of_strings(self, temp_dir, valid_manifest_data):
        """A non-list 'runtimes' value is rejected."""
        import yaml

        valid_manifest_data["provides"]["scripts"] = [
            {"name": "myext-collect", "file": "scripts/bash/myext-collect.sh", "runtimes": "bash"}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="expected a list of strings"):
            ExtensionManifest(manifest_path)

    def test_script_runtimes_rejects_unknown_runtime(self, temp_dir, valid_manifest_data):
        """An unrecognized runtime name is rejected with the valid set in the message."""
        import yaml

        valid_manifest_data["provides"]["scripts"] = [
            {"name": "myext-collect", "file": "scripts/bash/myext-collect.sh", "runtimes": ["ruby"]}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="Invalid runtimes.*must be one of"):
            ExtensionManifest(manifest_path)

    def test_provides_entry_description_must_be_a_string(self, temp_dir, valid_manifest_data):
        """An optional 'description' field must be a string when present."""
        import yaml

        valid_manifest_data["provides"]["templates"] = [
            {"name": "myext-template", "file": "templates/myext-template.md", "description": 123}
        ]

        manifest_path = temp_dir / "extension.yml"
        with open(manifest_path, 'w', encoding="utf-8") as f:
            yaml.dump(valid_manifest_data, f)

        with pytest.raises(ValidationError, match="expected a string"):
            ExtensionManifest(manifest_path)


# ===== ExtensionRegistry Tests =====

class TestExtensionRegistry:
    """Test ExtensionRegistry operations."""

    def test_empty_registry(self, temp_dir):
        """Test creating a new empty registry."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)

        assert registry.data["schema_version"] == "1.0"
        assert registry.data["extensions"] == {}
        assert len(registry.list()) == 0

    def test_add_extension(self, temp_dir):
        """Test adding an extension to registry."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)

        metadata = {
            "version": "1.0.0",
            "source": "local",
            "enabled": True,
        }
        registry.add("test-ext", metadata)

        assert registry.is_installed("test-ext")
        ext_data = registry.get("test-ext")
        assert ext_data["version"] == "1.0.0"
        assert "installed_at" in ext_data

    def test_remove_extension(self, temp_dir):
        """Test removing an extension from registry."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "1.0.0"})

        assert registry.is_installed("test-ext")

        registry.remove("test-ext")

        assert not registry.is_installed("test-ext")
        assert registry.get("test-ext") is None

    def test_registry_persistence(self, temp_dir):
        """Test that registry persists to disk."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        # Create registry and add extension
        registry1 = ExtensionRegistry(extensions_dir)
        registry1.add("test-ext", {"version": "1.0.0"})

        # Load new registry instance
        registry2 = ExtensionRegistry(extensions_dir)

        # Should still have the extension
        assert registry2.is_installed("test-ext")
        assert registry2.get("test-ext")["version"] == "1.0.0"

    def test_update_preserves_installed_at(self, temp_dir):
        """Test that update() preserves the original installed_at timestamp."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "1.0.0", "enabled": True})

        # Get original installed_at
        original_data = registry.get("test-ext")
        original_installed_at = original_data["installed_at"]

        # Update with new metadata
        registry.update("test-ext", {"version": "2.0.0", "enabled": False})

        # Verify installed_at is preserved
        updated_data = registry.get("test-ext")
        assert updated_data["installed_at"] == original_installed_at
        assert updated_data["version"] == "2.0.0"
        assert updated_data["enabled"] is False

    def test_update_merges_with_existing(self, temp_dir):
        """Test that update() merges new metadata with existing fields."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {
            "version": "1.0.0",
            "enabled": True,
            "registered_commands": {"claude": ["cmd1", "cmd2"]},
        })

        # Update with partial metadata (only enabled field)
        registry.update("test-ext", {"enabled": False})

        # Verify existing fields are preserved
        updated_data = registry.get("test-ext")
        assert updated_data["enabled"] is False
        assert updated_data["version"] == "1.0.0"  # Preserved
        assert updated_data["registered_commands"] == {"claude": ["cmd1", "cmd2"]}  # Preserved

    def test_update_raises_for_missing_extension(self, temp_dir):
        """Test that update() raises KeyError for non-installed extension."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)

        with pytest.raises(KeyError, match="not installed"):
            registry.update("nonexistent-ext", {"enabled": False})

    def test_restore_overwrites_completely(self, temp_dir):
        """Test that restore() overwrites the registry entry completely."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "2.0.0", "enabled": True})

        # Restore with complete backup data
        backup_data = {
            "version": "1.0.0",
            "enabled": False,
            "installed_at": "2024-01-01T00:00:00+00:00",
            "registered_commands": {"claude": ["old-cmd"]},
        }
        registry.restore("test-ext", backup_data)

        # Verify entry is exactly as restored
        restored_data = registry.get("test-ext")
        assert restored_data == backup_data

    def test_restore_can_recreate_removed_entry(self, temp_dir):
        """Test that restore() can recreate an entry after remove()."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "1.0.0"})

        # Save backup and remove
        backup = registry.get("test-ext").copy()
        registry.remove("test-ext")
        assert not registry.is_installed("test-ext")

        # Restore should recreate the entry
        registry.restore("test-ext", backup)
        assert registry.is_installed("test-ext")
        assert registry.get("test-ext")["version"] == "1.0.0"

    def test_restore_rejects_none_metadata(self, temp_dir):
        """Test restore() raises ValueError for None metadata."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()
        registry = ExtensionRegistry(extensions_dir)

        with pytest.raises(ValueError, match="metadata must be a dict"):
            registry.restore("test-ext", None)

    def test_restore_rejects_non_dict_metadata(self, temp_dir):
        """Test restore() raises ValueError for non-dict metadata."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()
        registry = ExtensionRegistry(extensions_dir)

        with pytest.raises(ValueError, match="metadata must be a dict"):
            registry.restore("test-ext", "not-a-dict")

        with pytest.raises(ValueError, match="metadata must be a dict"):
            registry.restore("test-ext", ["list", "not", "dict"])

    def test_restore_uses_deep_copy(self, temp_dir):
        """Test restore() deep copies metadata to prevent mutation."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()
        registry = ExtensionRegistry(extensions_dir)

        original_metadata = {
            "version": "1.0.0",
            "nested": {"key": "original"},
        }
        registry.restore("test-ext", original_metadata)

        # Mutate the original metadata after restore
        original_metadata["version"] = "MUTATED"
        original_metadata["nested"]["key"] = "MUTATED"

        # Registry should have the original values
        stored = registry.get("test-ext")
        assert stored["version"] == "1.0.0"
        assert stored["nested"]["key"] == "original"

    def test_get_returns_deep_copy(self, temp_dir):
        """Test that get() returns deep copies for nested structures."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        metadata = {
            "version": "1.0.0",
            "registered_commands": {"claude": ["cmd1"]},
        }
        registry.add("test-ext", metadata)

        fetched = registry.get("test-ext")
        fetched["registered_commands"]["claude"].append("cmd2")

        # Internal registry must remain unchanged.
        internal = registry.data["extensions"]["test-ext"]
        assert internal["registered_commands"] == {"claude": ["cmd1"]}

    def test_get_returns_none_for_corrupted_entry(self, temp_dir):
        """Test that get() returns None for corrupted (non-dict) entries."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)

        # Directly corrupt the registry with non-dict entries
        registry.data["extensions"]["corrupted-string"] = "not a dict"
        registry.data["extensions"]["corrupted-list"] = ["not", "a", "dict"]
        registry.data["extensions"]["corrupted-int"] = 42
        registry._save()

        # All corrupted entries should return None
        assert registry.get("corrupted-string") is None
        assert registry.get("corrupted-list") is None
        assert registry.get("corrupted-int") is None
        # Non-existent should also return None
        assert registry.get("nonexistent") is None

    def test_list_returns_deep_copy(self, temp_dir):
        """Test that list() returns deep copies for nested structures."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        metadata = {
            "version": "1.0.0",
            "registered_commands": {"claude": ["cmd1"]},
        }
        registry.add("test-ext", metadata)

        listed = registry.list()
        listed["test-ext"]["registered_commands"]["claude"].append("cmd2")

        # Internal registry must remain unchanged.
        internal = registry.data["extensions"]["test-ext"]
        assert internal["registered_commands"] == {"claude": ["cmd1"]}

    def test_list_returns_empty_dict_for_corrupted_registry(self, temp_dir):
        """Test that list() returns empty dict when extensions is not a dict."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()
        registry = ExtensionRegistry(extensions_dir)

        # Corrupt the registry - extensions is a list instead of dict
        registry.data["extensions"] = ["not", "a", "dict"]
        registry._save()

        # list() should return empty dict, not crash
        result = registry.list()
        assert result == {}

    def test_load_starts_fresh_for_non_utf8_registry(self, temp_dir):
        """A registry file with undecodable bytes must start fresh, not raise.

        ``_load()`` already treats malformed JSON as "corrupted registry,
        start fresh", but a registry whose *bytes* cannot be decoded as UTF-8
        raised a raw ``UnicodeDecodeError`` from the text-mode read before
        JSON parsing began — the same corruption class reaching a different
        exception type. Because the registry is loaded in ``__init__``, that
        traceback broke *every* extension command on the project.
        """
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()
        (extensions_dir / ExtensionRegistry.REGISTRY_FILE).write_bytes(
            b"\xff\xfe not utf-8 \xc3\x28"
        )

        registry = ExtensionRegistry(extensions_dir)

        assert registry.data == {
            "schema_version": ExtensionRegistry.SCHEMA_VERSION,
            "extensions": {},
        }
        assert registry.list() == {}
        assert not registry.is_installed("test-ext")


# ===== ExtensionManager Tests =====

class TestExtensionManager:
    """Test ExtensionManager installation and removal."""

    def test_check_compatibility_valid(self, extension_dir, project_dir):
        """Test compatibility check with valid version."""
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        # Should not raise
        result = manager.check_compatibility(manifest, "0.1.0")
        assert result is True

    def test_check_compatibility_invalid(self, extension_dir, project_dir):
        """Test compatibility check with invalid version."""
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        # Requires >=0.1.0, but we have 0.0.1
        with pytest.raises(CompatibilityError, match="Extension requires spec-kit"):
            manager.check_compatibility(manifest, "0.0.1")

    @pytest.mark.parametrize(
        "bad",
        [1.0, 5, True, None, [">=0.1.0"], {"min": "0.1"}],
    )
    def test_check_compatibility_non_string_specifier(self, project_dir, bad):
        """check_compatibility() must report a non-string as CompatibilityError.

        Defense in depth for the validator check above: this method is public and
        reachable with a hand-built manifest, and ``except InvalidSpecifier`` does
        not cover a non-string. Without the guard, scalars raise a bare TypeError
        and iterables construct fine only to break inside .contains() -- neither
        is a CompatibilityError, so both bypass the CLI's "Compatibility Error"
        handler and exit 1 with a raw traceback naming no field.
        """
        from types import SimpleNamespace

        manager = ExtensionManager(project_dir)
        manifest = SimpleNamespace(requires_speckit_version=bad)

        with pytest.raises(CompatibilityError, match="Invalid version specifier"):
            manager.check_compatibility(manifest, "0.15.2")

    def test_check_compatibility_allows_prerelease_builds(self, extension_dir, project_dir):
        """Prerelease spec-kit builds should satisfy compatible version ranges."""
        manager = ExtensionManager(project_dir)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        result = manager.check_compatibility(manifest, "0.8.8.dev0")
        assert result is True

    def test_install_from_directory(self, extension_dir, project_dir):
        """Test installing extension from directory."""
        manager = ExtensionManager(project_dir)

        manifest = manager.install_from_directory(
            extension_dir,
            "0.1.0",
            register_commands=False  # Skip command registration for now
        )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")

        # Check extension directory was copied
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        assert ext_dir.exists()
        assert (ext_dir / "extension.yml").exists()
        assert (ext_dir / "commands" / "hello.md").exists()

    @pytest.mark.skipif(
        os.name == "nt", reason="POSIX execute bits are not meaningful on Windows"
    )
    def test_install_restores_execute_bit_on_shipped_scripts(
        self, extension_dir, project_dir
    ):
        """Every install route restores execute bits on shipped POSIX scripts.

        ``install_from_directory`` is the single sink all routes funnel through
        (``install_from_zip`` delegates to it; ``extension add``, ``extension
        update``, and bundle installs all call these two methods). copytree /
        zipfile.extractall do not restore a stripped Unix mode, so a shipped
        ``*.sh`` would land non-executable and a documented
        ``.specify/extensions/<id>/scripts/...`` invocation would fail with
        "Permission denied". Guards that every route restores the bit; fails
        without the ensure_executable_scripts() call in install_from_directory.
        """
        import zipfile
        import tempfile

        scripts = extension_dir / "scripts"
        scripts.mkdir()
        script = scripts / "gate.sh"
        script.write_text("#!/usr/bin/env bash\necho hi\n")
        script.chmod(0o644)  # non-executable, as extractall/copytree may leave it

        installed = (
            project_dir / ".specify" / "extensions" / "test-ext" / "scripts" / "gate.sh"
        )
        manager = ExtensionManager(project_dir)

        # Route 1 — install_from_directory (extension add --dev, bundle dir install)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)
        assert os.access(installed, os.X_OK), "directory install left script non-executable"

        # Route 2 — install_from_zip, force=True: the ZIP path (extension add --from,
        # bundle zip) and the remove-then-reinstall shape of `extension update`.
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / "test-ext.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                for f in extension_dir.rglob("*"):
                    if f.is_file():
                        zf.write(f, f.relative_to(extension_dir))
            manager.install_from_zip(zip_path, "0.1.0", force=True)
        assert os.access(installed, os.X_OK), "zip/update install left script non-executable"

    def test_install_from_directory_explicitly_recovers_active_skills_dir(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Extension install should explicitly request active skills-dir recovery."""
        captured = {}

        def fake_register_all(
            self,
            manifest,
            extension_dir,
            project_root,
            link_outputs=False,
            create_missing_active_skills_dir=False,
            **kwargs,
        ):
            captured["create_missing_active_skills_dir"] = (
                create_missing_active_skills_dir
            )
            return {}

        monkeypatch.setattr(
            CommandRegistrar,
            "register_commands_for_all_agents",
            fake_register_all,
        )

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=True)

        assert captured["create_missing_active_skills_dir"] is True

    def test_command_registrar_default_does_not_recover_active_skills_dir(
        self, extension_dir, project_dir, monkeypatch
    ):
        """The extension wrapper should preserve the core registrar's conservative default."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        captured = {}

        def fake_register_all(
            self,
            commands,
            source_id,
            source_dir,
            project_root,
            context_note=None,
            link_outputs=False,
            create_missing_active_skills_dir=False,
            extension_id=None,
            only_agent=None,
            author="github-spec-kit",
            version=None,
            **kwargs,
        ):
            captured["create_missing_active_skills_dir"] = (
                create_missing_active_skills_dir
            )
            captured["extension_id"] = extension_id
            captured["version"] = version
            return {}

        monkeypatch.setattr(
            AgentCommandRegistrar,
            "register_commands_for_all_agents",
            fake_register_all,
        )

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_all_agents(manifest, extension_dir, project_dir)

        assert captured["create_missing_active_skills_dir"] is False
        assert captured["extension_id"] == manifest.id
        assert captured["version"] == manifest.version

    def test_install_duplicate(self, extension_dir, project_dir):
        """Test installing already installed extension."""
        manager = ExtensionManager(project_dir)

        # Install once
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        # Try to install again
        with pytest.raises(ExtensionError, match="already installed"):
            manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

    def test_install_force_reinstall(self, extension_dir, project_dir):
        """Test force-reinstalling an already-installed extension."""
        manager = ExtensionManager(project_dir)

        # Install once
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )
        assert manager.registry.is_installed("test-ext")

        # Force-reinstall
        manifest2 = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False, force=True
        )

        assert manifest2.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        # Check extension directory was recreated
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        assert ext_dir.exists()
        assert (ext_dir / "extension.yml").exists()
        assert (ext_dir / "commands" / "hello.md").exists()

    def test_install_force_config_preserved(self, extension_dir, project_dir):
        """Test that config files are preserved when force-reinstalling."""
        manager = ExtensionManager(project_dir)

        # Install once
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Create a config file in the installed extension directory
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("test: config")

        # Force-reinstall
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False, force=True
        )

        # Config file should still exist after reinstall
        new_config = ext_dir / "test-ext-config.yml"
        assert new_config.exists()
        assert new_config.read_text() == "test: config"

    def test_reinstall_after_keep_config_preserves_config(
        self, extension_dir, project_dir
    ):
        """Reinstalling after `remove --keep-config` must not overwrite preserved config."""
        manager = ExtensionManager(project_dir)

        # Add a packaged default config so the reinstall has a file to overwrite.
        # Without the fix, the packaged default would silently win on reinstall.
        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\nmax_iterations: 1\n")

        # Install once (packaged default is copied into the installed directory)
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Overwrite the installed config with user-customized values
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")

        # Remove while preserving config
        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()
        assert "custom-model" in config_file.read_text()

        # Plain reinstall (no --force) — packaged default is still present in
        # extension_dir, so a naive implementation would overwrite the custom values.
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Preserved config must survive the reinstall and beat the packaged default
        assert config_file.exists()
        assert "custom-model" in config_file.read_text()
        assert "99" in config_file.read_text()
        assert "default-model" not in config_file.read_text()

    def test_reinstall_after_keep_config_preserves_local_config(
        self, extension_dir, project_dir
    ):
        """Local config override files (*-config.local.yml) are also rescued on reinstall."""
        manager = ExtensionManager(project_dir)

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        local_cfg = ext_dir / "test-ext-config.local.yml"
        local_cfg.write_text("local_override: true\n")

        manager.remove("test-ext", keep_config=True)
        assert local_cfg.exists()

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert local_cfg.exists()
        assert "local_override: true" in local_cfg.read_text()

    def test_reinstall_after_legacy_keep_config_preserves_config(
        self, extension_dir, project_dir
    ):
        """Pre-marker keep-config leftovers are still rescued on reinstall."""
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\nmax_iterations: 1\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: legacy-custom-model\nmax_iterations: 99\n")

        manager.remove("test-ext", keep_config=True)
        (ext_dir / ".keep-config").unlink()
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()
        assert "legacy-custom-model" in config_file.read_text()

        packaged_config.write_text("model: upgraded-default-model\nmax_iterations: 2\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert config_file.exists()
        assert "legacy-custom-model" in config_file.read_text()
        assert "99" in config_file.read_text()
        assert "upgraded-default-model" not in config_file.read_text()

    def test_reinstall_with_symlinked_config_rejects_install(
        self, extension_dir, project_dir
    ):
        """A preserved symlinked config must abort reinstall, not be deleted."""
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        if not can_create_symlink(ext_dir.parent if ext_dir.parent.exists() else project_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        manager = ExtensionManager(project_dir)
        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # Replace the installed config with a symlink to a file outside dest_dir.
        config_file = ext_dir / "test-ext-config.yml"
        external_target = project_dir / "external-config.yml"
        external_target.write_text("model: linked-model\n")
        config_file.unlink()
        os.symlink(external_target, config_file)
        assert config_file.is_symlink()

        # `remove --keep-config` follows the symlink via is_file() and keeps it.
        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.is_symlink()

        # Plain reinstall must reject rather than silently delete the link.
        with pytest.raises(ValidationError, match="is a symlink"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # The symlink and its target survive; nothing was silently discarded.
        assert config_file.is_symlink()
        assert external_target.read_text() == "model: linked-model\n"
        assert not manager.registry.is_installed("test-ext")

    def test_reinstall_with_unreadable_kept_config_aborts_with_guidance(
        self, extension_dir, project_dir, monkeypatch
    ):
        """An unreadable kept config must abort reinstall, not crash it.

        The sibling symlink guard four lines above raises ``ValidationError``
        with resolution guidance, but the rescue read itself
        (``cfg_file.read_bytes()``/``stat()``) had no boundary, so a kept
        config that cannot be read (permission or I/O error) crashed the
        reinstall with a raw ``OSError``. It must reject the reinstall while
        dest_dir is untouched so the preserved bytes are never rescued
        half-read or lost to the rmtree below.
        """
        manager = ExtensionManager(project_dir)
        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        kept_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.is_file()

        # Simulate a kept config that can no longer be read (e.g. a
        # permission or I/O error) without touching real permissions so the
        # test also runs on platforms where chmod is a no-op.
        original_read_bytes = Path.read_bytes

        def failing_read_bytes(self_path, *args, **kwargs):
            if self_path == config_file:
                raise PermissionError(13, "Permission denied")
            return original_read_bytes(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_bytes", failing_read_bytes)

        with pytest.raises(ValidationError, match="cannot be read"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # The kept config survives untouched; nothing was rescued half-read.
        monkeypatch.undo()
        assert config_file.read_bytes() == kept_bytes
        assert not manager.registry.is_installed("test-ext")

    def test_retry_with_symlinked_live_config_aborts_and_preserves_both(
        self, extension_dir, project_dir, monkeypatch
    ):
        """A live config replaced by a symlink on retry is a conflict, not overwritten."""
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        if not can_create_symlink(project_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        staged_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")

        staging_dir = manager._rescue_staging_dir("test-ext")

        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                dst = args[1]
                Path(dst).mkdir(parents=True, exist_ok=True)
                (Path(dst) / "_partial.txt").write_text("partial")
                raise OSError("simulated disk full")
            return original_copytree(*args, **kwargs)

        monkeypatch.setattr(_ext_module.shutil, "copytree", flaky_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()

        # Simulate the user replacing the live config with a symlink before retry.
        external_target = project_dir / "external-config.yml"
        external_target.write_text("model: newer-linked-model\n")
        config_file.unlink()
        os.symlink(external_target, config_file)
        assert config_file.is_symlink()

        with pytest.raises(ValidationError, match="Preserved extension config conflict"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # Both copies survive: the live symlink choice and the staged backup.
        assert config_file.is_symlink()
        assert external_target.read_text() == "model: newer-linked-model\n"
        assert staging_dir.exists()
        assert (staging_dir / "test-ext-config.yml").read_bytes() == staged_bytes
        assert not manager.registry.is_installed("test-ext")

    def test_copytree_failure_restores_stranded_config(
        self, extension_dir, project_dir, monkeypatch
    ):
        """A copytree failure must not permanently lose a preserved config.

        When copytree raises after the existing directory has been removed, the
        rollback path must write the rescued bytes back to dest_dir and restore
        the original file mode, while leaving the extension unregistered.
        """
        import stat

        manager = ExtensionManager(project_dir)

        # Add a packaged default config so copytree would overwrite it on success.
        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        # Install once so the extension is on disk.
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")

        # Set a known, non-default mode so we can assert it survives the rollback.
        if platform.system() != "Windows":
            config_file.chmod(0o640)
        original_bytes = config_file.read_bytes()
        original_mode = config_file.stat().st_mode

        # Remove while preserving the config — it is now a stranded file.
        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()

        # Make copytree create a partial destination then raise so the rollback
        # path is exercised.

        def failing_copytree(src, dst, **kwargs):
            Path(dst).mkdir(parents=True, exist_ok=True)
            (Path(dst) / "_partial.txt").write_text("partial")
            raise OSError("simulated disk full")

        monkeypatch.setattr(_ext_module.shutil, "copytree", failing_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # The preserved config must have been written back by the rollback path.
        assert config_file.exists(), "rollback must recreate the config file"
        assert config_file.read_bytes() == original_bytes

        # On POSIX, the original file mode must be faithfully restored.
        if platform.system() != "Windows":
            restored_mode = config_file.stat().st_mode
            assert stat.S_IMODE(restored_mode) == stat.S_IMODE(original_mode)

        # The extension must remain unregistered after the failed install.
        assert not manager.registry.is_installed("test-ext")

    def test_extensionignore_load_failure_preserves_kept_config(
        self, extension_dir, project_dir
    ):
        """An .extensionignore load failure must not lose a preserved config.

        `.extensionignore` is loaded/validated before the rescue staging
        directory is read or created (and thus before dest_dir is deleted), so a
        ValidationError raised for invalid UTF-8 must abort the reinstall while
        leaving the kept config authoritative in its documented location. It must
        NOT publish a stale staging copy that a later retry — after the user
        fixes the ignore file and edits the kept config — would reload and use to
        silently overwrite the newer bytes.
        """
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        original_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()

        # Author an .extensionignore that is not valid UTF-8 so the loader
        # raises before rescue staging is read or created.
        (extension_dir / ".extensionignore").write_bytes(b"\xff\xfe invalid\n")

        with pytest.raises(ValidationError, match="not valid UTF-8"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # The kept config must remain in its documented location, untouched.
        assert config_file.exists(), "config must survive the ignore-load failure"
        assert config_file.read_bytes() == original_bytes
        assert not manager.registry.is_installed("test-ext")

        # No rescue staging may have been published, so a later retry reads the
        # live (possibly newly edited) config rather than stale staged bytes.
        staging_dir = manager._rescue_staging_dir("test-ext")
        assert not staging_dir.exists()

        # Simulate the user fixing the ignore file and editing the kept config,
        # then retrying: the retry must adopt the newer bytes, never a stale
        # staged copy.
        (extension_dir / ".extensionignore").write_text("*.log\n")
        config_file.write_text("model: newer-model\n")
        newer_bytes = config_file.read_bytes()

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert manager.registry.is_installed("test-ext")
        assert config_file.read_bytes() == newer_bytes

    def test_force_reinstall_extensionignore_invalid_utf8_preserves_install(
        self, extension_dir, project_dir
    ):
        """A forced reinstall with invalid UTF-8 in .extensionignore preserves the existing install.

        `.extensionignore` is loaded and validated before `remove()` tears down
        the existing installation, so a ValidationError must leave the registry
        entry, installed package files, and rendered outputs completely intact.
        """
        import copy

        skills_dir = project_dir / ".claude" / "skills"
        skills_dir.mkdir(parents=True)

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=True
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        rendered_skill = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert rendered_skill.exists()

        registry_before = copy.deepcopy(manager.registry.get("test-ext"))
        assert registry_before is not None
        installed_before = {
            p.relative_to(ext_dir).as_posix(): p.read_bytes()
            for p in ext_dir.rglob("*")
            if p.is_file()
        }
        rendered_before = {
            p.relative_to(skills_dir).as_posix(): p.read_bytes()
            for p in skills_dir.rglob("*")
            if p.is_file()
        }

        # Modify the source command and write invalid UTF-8 to .extensionignore
        # so the forced reinstall must abort before removing or overwriting anything.
        (extension_dir / "commands" / "hello.md").write_text(
            "---\ndescription: \"Updated\"\n---\n\n# Updated\n\n$ARGUMENTS\n"
        )
        (extension_dir / ".extensionignore").write_bytes(b"caf\xe9/\n")

        with pytest.raises(ValidationError, match=r"\.extensionignore is not valid UTF-8"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=True, force=True
            )

        assert manager.registry.is_installed("test-ext")
        assert manager.registry.get("test-ext") == registry_before
        assert {
            p.relative_to(ext_dir).as_posix(): p.read_bytes()
            for p in ext_dir.rglob("*")
            if p.is_file()
        } == installed_before
        assert {
            p.relative_to(skills_dir).as_posix(): p.read_bytes()
            for p in skills_dir.rglob("*")
            if p.is_file()
        } == rendered_before
        assert not (project_dir / ".specify" / "extensions" / ".backup" / "test-ext").exists()

    def test_retry_after_staging_backup_restores_stranded_config(
        self, extension_dir, project_dir, monkeypatch
    ):
        """A retry after an interrupted install restores the rescued config.

        When the live config is unchanged since the interrupted attempt (it
        still matches the staged backup), the retry proceeds and yields the
        preserved bytes, and the staging directory is cleaned up on success.
        """
        import stat

        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")

        if platform.system() != "Windows":
            config_file.chmod(0o640)
        original_bytes = config_file.read_bytes()
        original_mode = config_file.stat().st_mode

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()

        staging_dir = manager._rescue_staging_dir("test-ext")
        assert not staging_dir.exists()

        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                dst = args[1]
                Path(dst).mkdir(parents=True, exist_ok=True)
                (Path(dst) / "_partial.txt").write_text("partial")
                raise OSError("simulated disk full")
            return original_copytree(*args, **kwargs)

        monkeypatch.setattr(_ext_module.shutil, "copytree", flaky_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()
        assert (staging_dir / "test-ext-config.yml").exists()

        # The rollback restored the preserved bytes to the live config, so it
        # still agrees with the staged backup — the retry proceeds normally.
        assert config_file.read_bytes() == original_bytes

        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        assert config_file.read_bytes() == original_bytes
        assert not (ext_dir / "_partial.txt").exists()
        assert not staging_dir.exists()

        if platform.system() != "Windows":
            restored_mode = config_file.stat().st_mode
            assert stat.S_IMODE(restored_mode) == stat.S_IMODE(original_mode)

    def test_retry_restores_config_from_staging_when_live_absent(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Retry succeeds using only staging when the live config is absent.

        After a copytree failure, staging is complete and the rollback writes
        the config back to dest_dir.  If a power loss interrupts that rollback
        the config may be absent on the next attempt.  The retry-from-staging
        branch (``if staging_is_complete``) must restore the config from staging
        alone so the original bytes and mode are recovered even when no live copy
        is present.  This is the critical path that distinguishes the staging
        branch from the live-dir fallback.
        """
        import stat

        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")

        if platform.system() != "Windows":
            config_file.chmod(0o640)
        original_bytes = config_file.read_bytes()
        original_mode = config_file.stat().st_mode

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()

        staging_dir = manager._rescue_staging_dir("test-ext")
        assert not staging_dir.exists()

        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                dst = args[1]
                Path(dst).mkdir(parents=True, exist_ok=True)
                (Path(dst) / "_partial.txt").write_text("partial")
                raise OSError("simulated disk full")
            return original_copytree(*args, **kwargs)

        monkeypatch.setattr(_ext_module.shutil, "copytree", flaky_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # Staging is complete after the first failure.
        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()
        assert (staging_dir / "test-ext-config.yml").exists()

        # Simulate a power loss that prevented the rollback from writing the
        # config back: delete the live copy so the retry must rely on staging.
        config_file.unlink()
        assert not config_file.exists()

        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        # The staging branch must restore the original bytes even though no live
        # copy was present — proving staging (not the live-dir fallback) was used.
        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        assert config_file.read_bytes() == original_bytes
        assert not (ext_dir / "_partial.txt").exists()
        assert not staging_dir.exists()

        if platform.system() != "Windows":
            restored_mode = config_file.stat().st_mode
            assert stat.S_IMODE(restored_mode) == stat.S_IMODE(original_mode)

    def test_retry_ignores_live_only_packaged_config_after_registry_failure(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Retry should keep packaged live-only configs that still match source."""
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        original_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")

        live_only_packaged = extension_dir / "test-ext-config.local.yml"
        live_only_packaged.write_text("new_default: true\n")

        original_add = manager.registry.add
        add_calls = 0

        def flaky_add(*args, **kwargs):
            nonlocal add_calls
            add_calls += 1
            if add_calls == 1:
                raise OSError("simulated registry failure")
            return original_add(*args, **kwargs)

        monkeypatch.setattr(manager.registry, "add", flaky_add)

        with pytest.raises(OSError, match="simulated registry failure"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        staging_dir = manager._rescue_staging_dir("test-ext")
        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()
        assert config_file.read_bytes() == original_bytes
        assert (
            ext_dir / "test-ext-config.local.yml"
        ).read_text() == "new_default: true\n"

        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        assert config_file.read_bytes() == original_bytes
        assert (
            ext_dir / "test-ext-config.local.yml"
        ).read_text() == "new_default: true\n"
        assert not staging_dir.exists()

    def test_retry_with_edited_live_config_aborts_and_preserves_both(
        self, extension_dir, project_dir, monkeypatch
    ):
        """A retry must not silently overwrite a config edited after a crash.

        A complete staging directory proves only that staging finished, not
        that dest_dir was modified. If the user edits the live kept config
        before retrying, the retry must detect the divergence, preserve both
        copies, and abort rather than blindly restoring the older staged bytes.
        """
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        staged_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")

        staging_dir = manager._rescue_staging_dir("test-ext")

        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                dst = args[1]
                Path(dst).mkdir(parents=True, exist_ok=True)
                (Path(dst) / "_partial.txt").write_text("partial")
                raise OSError("simulated disk full")
            return original_copytree(*args, **kwargs)

        monkeypatch.setattr(_ext_module.shutil, "copytree", flaky_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()

        # Simulate the user editing the live config before retrying so it now
        # diverges from the staged backup.
        config_file.write_text("model: newer-edited-model\n")
        edited_bytes = config_file.read_bytes()
        assert edited_bytes != staged_bytes

        with pytest.raises(ValidationError, match="Preserved extension config conflict"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # Both copies must survive: the edited live config and the staged backup.
        assert config_file.read_bytes() == edited_bytes
        assert staging_dir.exists()
        assert (staging_dir / "test-ext-config.yml").read_bytes() == staged_bytes
        assert not manager.registry.is_installed("test-ext")

    def test_retry_with_unreadable_staged_config_aborts_and_preserves_both(
        self, extension_dir, project_dir, monkeypatch
    ):
        """An unreadable staged backup must abort the retry, not crash it.

        Every sibling read in the retry path (the live twin, the packaged
        baseline check, the mode sidecar) already catches ``OSError``, but the
        staged file's own ``stat()``/``read_bytes()`` had no boundary, so a
        staged config that cannot be read crashed the reinstall with a raw
        ``OSError`` instead of the conflict guidance. It must be treated like
        an uncomparable live config: preserve both copies and abort while
        dest_dir is untouched.
        """
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        live_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")

        staging_dir = manager._rescue_staging_dir("test-ext")

        original_copytree = shutil.copytree
        copytree_calls = 0

        def flaky_copytree(*args, **kwargs):
            nonlocal copytree_calls
            copytree_calls += 1
            if copytree_calls == 1:
                dst = args[1]
                Path(dst).mkdir(parents=True, exist_ok=True)
                (Path(dst) / "_partial.txt").write_text("partial")
                raise OSError("simulated disk full")
            return original_copytree(*args, **kwargs)

        monkeypatch.setattr(_ext_module.shutil, "copytree", flaky_copytree)

        with pytest.raises(OSError, match="simulated disk full"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        assert staging_dir.exists()
        assert (staging_dir / ".rescue-complete").exists()
        staged_file = staging_dir / "test-ext-config.yml"
        assert staged_file.is_file()

        # Simulate a staged backup that can no longer be read (e.g. a
        # permission or I/O error) without touching real permissions so the
        # test also runs on platforms where chmod is a no-op.
        original_read_bytes = Path.read_bytes

        def failing_read_bytes(self_path, *args, **kwargs):
            if self_path == staged_file:
                raise PermissionError(13, "Permission denied")
            return original_read_bytes(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_bytes", failing_read_bytes)

        with pytest.raises(ValidationError, match="Preserved extension config conflict"):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # Both copies must survive: the live config and the staged backup.
        monkeypatch.undo()
        assert config_file.read_bytes() == live_bytes
        assert staging_dir.exists()
        assert staged_file.is_file()
        assert not manager.registry.is_installed("test-ext")

    @pytest.mark.parametrize(
        "failure_mode",
        [
            pytest.param("mkdir", id="mkdir"),
            pytest.param("os_open", id="os_open"),
            pytest.param("fsync", id="fsync"),
        ],
    )
    def test_staging_failure_aborts_before_dest_dir_removal(
        self, extension_dir, project_dir, monkeypatch, failure_mode
    ):
        """Staging failures abort the install before dest_dir is removed.

        When mkdir, os.open, or fsync fails while publishing rescue staging,
        the install must abort before removing dest_dir so the preserved
        config bytes remain authoritative, any partial staging is cleaned up
        rather than trusted on retry, and the extension stays unregistered.
        """
        import errno as _errno

        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("model: custom-model\nmax_iterations: 99\n")
        original_bytes = config_file.read_bytes()

        manager.remove("test-ext", keep_config=True)
        assert not manager.registry.is_installed("test-ext")
        assert config_file.exists()

        staging_dir = manager._rescue_staging_dir("test-ext")
        assert not staging_dir.exists()

        if failure_mode == "mkdir":
            original_mkdir = Path.mkdir

            def failing_mkdir(self_path, *args, **kwargs):
                if self_path == staging_dir:
                    raise OSError("staging mkdir failed")
                return original_mkdir(self_path, *args, **kwargs)

            monkeypatch.setattr(Path, "mkdir", failing_mkdir)

        elif failure_mode == "os_open":
            original_os_open = _ext_module.os.open

            def failing_os_open(path, flags, mode=0o777, *args, **kwargs):
                # Fail only for file creation (O_CREAT) inside the staging
                # directory so other os.open calls (e.g. directory fsync) are
                # unaffected.
                if str(staging_dir) in str(path) and (flags & os.O_CREAT):
                    raise OSError(_errno.ENOSPC, "No space left on device")
                return original_os_open(path, flags, mode, *args, **kwargs)

            monkeypatch.setattr(_ext_module.os, "open", failing_os_open)

        else:  # "fsync"
            def failing_fsync_fd(fd: int) -> None:
                # Simulate a real storage error (EIO) that the helper propagates.
                raise OSError(_errno.EIO, "Input/output error")

            monkeypatch.setattr(_ext_module, "_fsync_fd", failing_fsync_fd)

        with pytest.raises(OSError):
            manager.install_from_directory(
                extension_dir, "0.1.0", register_commands=False
            )

        # dest_dir must still exist — the install aborted before rmtree.
        assert ext_dir.exists(), "dest_dir must survive a staging failure"
        assert config_file.read_bytes() == original_bytes, (
            "preserved config must remain authoritative"
        )
        # Partial staging must have been cleaned up and not left as complete.
        assert not staging_dir.exists() or not (
            staging_dir / ".rescue-complete"
        ).exists(), "incomplete staging must not be trusted"
        assert not manager.registry.is_installed("test-ext")

    def test_rescue_staging_dir_is_fixed_length_for_long_ids(self, project_dir):
        """The rescue staging component length must not grow with the ID length.

        Manifest validation caps the ID character set but not its length, so a
        very long (but valid) ID must not lengthen the single staging path
        component past a filesystem's per-component byte limit.
        """
        manager = ExtensionManager(project_dir)

        short_dir = manager._rescue_staging_dir("a")
        long_id = "a" * 250
        long_dir = manager._rescue_staging_dir(long_id)

        # Same fixed component length regardless of ID length.
        assert len(short_dir.name) == len(long_dir.name)
        # Comfortably within the common 255-byte component limit.
        assert len(long_dir.name.encode("utf-8")) <= 255
        # Distinct IDs still map to distinct staging directories.
        assert manager._rescue_staging_dir("b") != short_dir

    def test_failed_install_without_keep_config_does_not_rescue_defaults(
        self, extension_dir, project_dir, monkeypatch
    ):
        """A dir left by a partially-failed install must not trigger the rescue path.

        Any install that copies files but then fails during command, skill, or
        hook registration also leaves a complete dest_dir with no registry entry.
        On a later retry from an updated package this branch must not treat the
        previous package's default config as user-preserved data and restore it
        over the new defaults.  Only directories explicitly left by
        ``remove --keep-config`` (which writes a ``.keep-config`` marker) should
        trigger the rescue path.
        """
        manager = ExtensionManager(project_dir)

        packaged_config = extension_dir / "test-ext-config.yml"
        packaged_config.write_text("model: default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"

        # Simulate a partially-failed install: the extension directory is present
        # with the packaged default config but there is no .keep-config marker and
        # the extension is not in the registry.  This matches what happens when
        # copytree succeeds but command/hook registration raises afterwards.
        manager.registry.remove("test-ext")
        assert not manager.registry.is_installed("test-ext")
        assert ext_dir.exists()
        assert not (ext_dir / ".keep-config").exists()

        # Update the packaged config so a retry with the new package would use
        # different defaults — the old defaults must NOT be rescued.
        packaged_config.write_text("model: updated-default-model\n")

        manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False
        )

        assert manager.registry.is_installed("test-ext")
        # The new packaged default must win; the old default was not user data.
        assert config_file.read_text() == "model: updated-default-model\n"

    def test_install_force_without_existing(self, extension_dir, project_dir):
        """Test force-install when extension is NOT already installed (works normally)."""
        manager = ExtensionManager(project_dir)

        manifest = manager.install_from_directory(
            extension_dir, "0.1.0", register_commands=False, force=True
        )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")

    def test_install_from_install_dir_is_rejected_without_data_loss(
        self, extension_dir, project_dir
    ):
        """Installing from an extension's own install dir must fail without
        deleting it (regression for issue #2990)."""
        manager = ExtensionManager(project_dir)

        # Install once so the extension lives at its install destination.
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)
        install_dir = project_dir / ".specify" / "extensions" / "test-ext"
        assert install_dir.exists()

        # Re-installing from that same directory with --force must be rejected.
        with pytest.raises(ValidationError, match="install destination"):
            manager.install_from_directory(
                install_dir, "0.1.0", register_commands=False, force=True
            )

        # The directory and its contents must be left intact (no data loss).
        assert install_dir.exists()
        assert (install_dir / "extension.yml").exists()
        assert (install_dir / "commands" / "hello.md").exists()

    def test_install_from_install_dir_is_rejected_when_resolve_fails(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Resolution failures must not bypass the self-install guard."""
        manager = ExtensionManager(project_dir)

        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)
        install_dir = project_dir / ".specify" / "extensions" / "test-ext"

        original_resolve = Path.resolve

        def fail_resolve(self, *args, **kwargs):
            if self in {install_dir, manager.extensions_dir / "test-ext"}:
                raise OSError("cannot resolve path")
            return original_resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", fail_resolve)

        with pytest.raises(ValidationError, match="install destination"):
            manager.install_from_directory(
                install_dir, "0.1.0", register_commands=False, force=True
            )

        assert install_dir.exists()
        assert (install_dir / "extension.yml").exists()
        assert (install_dir / "commands" / "hello.md").exists()

    def test_install_zip_force_reinstall(self, extension_dir, project_dir):
        """Test force-reinstalling from ZIP when already installed."""
        import zipfile
        import tempfile

        manager = ExtensionManager(project_dir)

        # Install once from directory
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        # Create a ZIP of the extension in a temp directory (not NamedTemporaryFile,
        # which can fail on Windows due to file locking).
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = Path(tmpdir) / "test-ext.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                for f in extension_dir.rglob("*"):
                    if f.is_file():
                        zf.write(f, f.relative_to(extension_dir))

            # Force-reinstall from ZIP
            manifest = manager.install_from_zip(
                zip_path, "0.1.0", force=True, catalog_name="extension-catalog"
            )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        assert manager.registry.get("test-ext")["source"] == {
            "kind": "catalog",
            "catalog": "extension-catalog",
        }
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        assert ext_dir.exists()

    def test_install_from_zip_rejects_symlink_entry(
        self, extension_dir, project_dir, temp_dir
    ):
        """Extension ZIPs delegate to the shared symlink-safe extractor."""
        import stat
        import zipfile

        zip_path = temp_dir / "symlink-extension.zip"
        link = zipfile.ZipInfo("templates/escape")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(zip_path, "w") as zf:
            for file_path in extension_dir.rglob("*"):
                if file_path.is_file():
                    zf.write(file_path, file_path.relative_to(extension_dir))
            zf.writestr(link, "../../outside")

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="Unsafe symlink"):
            manager.install_from_zip(zip_path, "0.1.0")

        assert not manager.registry.is_installed("test-ext")

    @pytest.mark.skipif(os.name == "nt", reason="requires replacing an open file")
    def test_install_from_zip_uses_open_archive_after_path_replacement(
        self, extension_dir, project_dir, temp_dir
    ):
        """An authoritative archive stream must survive pathname replacement."""
        import zipfile

        zip_path = temp_dir / "original-extension.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:
            for file_path in extension_dir.rglob("*"):
                if file_path.is_file():
                    archive.write(file_path, file_path.relative_to(extension_dir))

        manager = ExtensionManager(project_dir)
        with zip_path.open("rb") as archive_file:
            zip_path.unlink()
            with zipfile.ZipFile(zip_path, "w"):
                pass
            manifest = manager.install_from_zip(
                zip_path,
                "0.1.0",
                archive_file=archive_file,
            )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")

    @pytest.mark.parametrize("suffix", [".tar.gz", ".tgz"])
    @pytest.mark.parametrize("nested", [False, True])
    def test_install_from_tar_archive(
        self, extension_dir, project_dir, temp_dir, suffix, nested
    ):
        """Tar archives install with the same flat/nested behavior as ZIP."""
        import tarfile

        archive_path = temp_dir / f"test-ext{suffix}"
        with tarfile.open(archive_path, "w:gz") as archive:
            for file_path in extension_dir.rglob("*"):
                if file_path.is_file():
                    relative = file_path.relative_to(extension_dir)
                    arcname = Path("test-ext-v1") / relative if nested else relative
                    archive.add(file_path, arcname=arcname)

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_archive(
            archive_path, "0.1.0", catalog_name="extension-catalog"
        )

        assert manifest.id == "test-ext"
        assert manager.registry.is_installed("test-ext")
        assert manager.registry.get("test-ext")["source"] == {
            "kind": "catalog",
            "catalog": "extension-catalog",
        }

    def test_install_from_tar_rejects_symlink_entry(
        self, extension_dir, project_dir, temp_dir
    ):
        import tarfile

        archive_path = temp_dir / "symlink-extension.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            for file_path in extension_dir.rglob("*"):
                if file_path.is_file():
                    archive.add(
                        file_path,
                        arcname=file_path.relative_to(extension_dir),
                    )
            link = tarfile.TarInfo("templates/escape")
            link.type = tarfile.SYMTYPE
            link.linkname = "../../outside"
            archive.addfile(link)

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="Unsafe symlink"):
            manager.install_from_archive(archive_path, "0.1.0")
        assert not manager.registry.is_installed("test-ext")
        assert not manager.registry.is_installed("test-ext")

    def test_install_duplicate_error_mentions_force(self, extension_dir, project_dir):
        """Test that duplicate install error message suggests --force."""
        manager = ExtensionManager(project_dir)

        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        with pytest.raises(ExtensionError, match="--force"):
            manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

    def test_install_rejects_extension_id_in_core_namespace(self, temp_dir, project_dir):
        """Install should reject extension IDs that shadow core commands."""
        import yaml

        ext_dir = temp_dir / "analyze-ext"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "analyze",
                "name": "Analyze Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.analyze.extra",
                        "file": "commands/cmd.md",
                    }
                ]
            },
        }

        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="conflicts with core command namespace"):
            manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    def test_install_accepts_free_form_alias(self, temp_dir, project_dir):
        """Aliases are free-form — a short 'speckit.shortcut' alias must be preserved unchanged."""
        import yaml

        ext_dir = temp_dir / "alias-shortcut"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "alias-shortcut",
                "name": "Alias Shortcut",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.alias-shortcut.cmd",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.shortcut"],
                    }
                ]
            },
        }

        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        manifest = manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        assert manifest.commands[0]["aliases"] == ["speckit.shortcut"]
        assert manifest.warnings == []

    def test_install_rejects_namespace_squatting(self, temp_dir, project_dir):
        """Install should reject commands and aliases outside the extension namespace."""
        import yaml

        ext_dir = temp_dir / "squat-ext"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "squat-ext",
                "name": "Squat Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.other-ext.cmd",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.squat-ext.ok"],
                    }
                ]
            },
        }

        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="must use extension namespace 'squat-ext'"):
            manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    def test_install_rejects_command_collision_with_installed_extension(self, temp_dir, project_dir):
        """Install should reject names already claimed by an installed legacy extension."""
        import yaml

        first_dir = temp_dir / "ext-one"
        first_dir.mkdir()
        (first_dir / "commands").mkdir()
        first_manifest = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-one",
                "name": "Extension One",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-one.sync",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.shared.sync"],
                    }
                ]
            },
        }
        (first_dir / "extension.yml").write_text(yaml.dump(first_manifest))
        (first_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")
        installed_ext_dir = project_dir / ".specify" / "extensions" / "ext-one"
        installed_ext_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(first_dir, installed_ext_dir)

        second_dir = temp_dir / "ext-two"
        second_dir.mkdir()
        (second_dir / "commands").mkdir()
        second_manifest = {
            "schema_version": "1.0",
            "extension": {
                "id": "shared",
                "name": "Shared Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.shared.sync",
                        "file": "commands/cmd.md",
                    }
                ]
            },
        }
        (second_dir / "extension.yml").write_text(yaml.dump(second_manifest))
        (second_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        manager.registry.add("ext-one", {"version": "1.0.0", "source": "local"})

        with pytest.raises(ValidationError, match="already provided by extension 'ext-one'"):
            manager.install_from_directory(second_dir, "0.1.0", register_commands=False)

    @pytest.fixture
    def extension_source(self, temp_dir):
        def extension_source(ext_id, alias):
            source = temp_dir / ext_id
            (source / "commands").mkdir(parents=True)
            (source / "commands" / "hello.md").write_text(
                f"---\ndescription: {ext_id}\n---\n\nHello from {ext_id}\n"
            )
            (source / "extension.yml").write_text(yaml.safe_dump({
                "schema_version": "1.0",
                "extension": {"id": ext_id, "name": ext_id, "version": "1.0.0", "description": "Test"},
                "requires": {"speckit_version": ">=0.1.0"},
                "provides": {"commands": [{
                    "name": f"speckit.{ext_id}.hello", "file": "commands/hello.md",
                    "aliases": [alias],
                }]},
            }))
            return source

        return extension_source

    @pytest.mark.parametrize(("first", "second", "output"), [
        ("shared.sync", "shared-sync", "speckit-shared-sync"),
        ("speckit-shared-sync", "speckit.speckit-shared-sync", "speckit-speckit-shared-sync"),
    ])
    def test_install_warns_and_skips_alias_with_same_skill_output_name(
        self, extension_source, project_dir, first, second, output
    ):
        """A second extension must not overwrite an installed alias skill (#5081)."""
        (project_dir / ".specify" / "init-options.json").write_text(
            json.dumps({"ai": "claude", "ai_skills": True, "script": "py"})
        )
        (project_dir / ".claude" / "skills").mkdir(parents=True)

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_source("alpha", first), "0.1.0")
        skill = project_dir / ".claude" / "skills" / output / "SKILL.md"
        original = skill.read_bytes()
        assert b"alpha" in original

        source = extension_source("beta", second)
        for force in (False, True):
            with pytest.warns(UserWarning, match="Skipping.*alpha") as warnings:
                manager.install_from_directory(source, "0.1.0", force=force)
            assert second in str(warnings[0].message)
            assert manager.registry.is_installed("beta")
            assert skill.read_bytes() == original
        # Simulate a project installed before collision checks were introduced.
        metadata = manager.registry.get("beta")
        registered = metadata["registered_commands"]
        registered["claude"].append(second)
        manager.registry.update("beta", {"registered_commands": registered})
        unshared = project_dir / ".claude" / "skills" / "speckit-beta-hello" / "SKILL.md"
        assert unshared.is_file()
        assert manager.remove("beta")
        assert not unshared.exists()
        assert manager.registry.is_installed("alpha")
        assert skill.read_bytes() == original

    def test_install_keeps_alias_when_primary_skill_is_claimed(self, project_dir, extension_source):
        (project_dir / ".specify" / "init-options.json").write_text(
            json.dumps({"ai": "codex", "ai_skills": True, "script": "py"})
        )
        skills = project_dir / ".agents" / "skills"
        skills.mkdir(parents=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_source("alpha", "beta.hello"), "0.1.0")
        primary = skills / "speckit-beta-hello" / "SKILL.md"
        original = primary.read_bytes()
        with pytest.warns(UserWarning, match="Skipping.*beta.hello.*alpha"):
            manager.install_from_directory(extension_source("beta", "beta-alt"), "0.1.0")
        assert primary.read_bytes() == original
        assert b"beta" in (skills / "speckit-beta-alt" / "SKILL.md").read_bytes()
        assert manager.registry.get("beta")["registered_commands"]["codex"] == ["beta-alt"]

    def test_disabled_amp_skill_blocks_codex_alias(self, project_dir, extension_source):
        options = project_dir / ".specify" / "init-options.json"
        options.write_text(json.dumps({"ai": "amp", "ai_skills": True, "script": "py"}))
        skills = project_dir / ".agents" / "skills"
        skills.mkdir(parents=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_source("alpha", "alpha-alt"), "0.1.0")
        assert "speckit-alpha-hello" in manager.registry.get("alpha")["registered_skills"]
        skill = skills / "speckit-alpha-hello" / "SKILL.md"
        original = skill.read_bytes()
        manager.registry.update("alpha", {"enabled": False})
        options.write_text(json.dumps({"ai": "codex", "ai_skills": True, "script": "py"}))
        with pytest.warns(UserWarning, match="Skipping.*alpha-hello.*alpha"):
            manager.install_from_directory(extension_source("beta", "alpha-hello"), "0.1.0")
        assert skill.read_bytes() == original
        assert (skills / "speckit-beta-hello" / "SKILL.md").is_file()
        assert manager.remove("beta")
        assert skill.read_bytes() == original

    @pytest.mark.parametrize("agent", ["codex", "claude"])
    def test_registered_skill_claim_survives_changed_marker(self, project_dir, extension_source, agent):
        manager = ExtensionManager(project_dir)
        skills = project_dir / ".agents" / "skills"
        skills.mkdir(parents=True)
        if agent == "claude":
            claude = project_dir / ".claude"
            claude.mkdir()
            try:
                (claude / "skills").symlink_to(skills, target_is_directory=True)
            except OSError:
                pytest.skip("directory symlinks unavailable")
        skill = skills / "speckit-alpha-hello" / "SKILL.md"
        skill.parent.mkdir()
        skill.write_text("edited marker")
        manager.registry.add("alpha", {"registered_skills": ["speckit-alpha-hello"]})
        source = extension_source("beta", "alpha-hello")
        with pytest.warns(UserWarning, match="Skipping.*alpha-hello.*alpha"):
            CommandRegistrar(project_dir).register_commands_for_agent(
                agent, ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert skill.read_text() == "edited marker"

    def test_recorded_resource_blocks_nested_alias(self, project_dir, extension_source):
        manager = ExtensionManager(project_dir)
        skill = project_dir / ".agents" / "skills" / "speckit-alpha-hello" / "child" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("alpha resource")
        manager.registry.add("alpha", {"registered_skills": ["speckit-alpha-hello"],
            "skill_resource_hashes": {"project": {
            skill.relative_to(project_dir).as_posix(): hashlib.sha256(skill.read_bytes()).hexdigest()
        }}})
        source = extension_source("beta", "alpha.hello/child")
        with pytest.warns(UserWarning, match="Skipping.*alpha.hello/child.*alpha"):
            CommandRegistrar(project_dir).register_commands_for_agent(
                "codex", ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert skill.read_text() == "alpha resource"

    def test_unrelated_resource_record_cannot_claim_command_output(self, project_dir, extension_source):
        manager = ExtensionManager(project_dir)
        command = project_dir / ".forge" / "commands" / "speckit-shared-sync.md"
        command.parent.mkdir(parents=True)
        command.write_text("unrelated")
        manager.registry.add("alpha", {
            "registered_skills": ["speckit-alpha-hello"],
            "skill_resource_hashes": {"project": {command.relative_to(project_dir).as_posix(): "digest"}},
        })
        source = extension_source("beta", "shared.sync")
        registered = CommandRegistrar(project_dir).register_commands_for_agent(
            "forge", ExtensionManifest(source / "extension.yml"), source, project_dir
        )
        assert "shared.sync" in registered
        assert "Hello from beta" in command.read_text()

    def test_forced_resource_copy_preserves_nested_skill(self, project_dir, extension_source):
        options = project_dir / ".specify" / "init-options.json"
        options.write_text(json.dumps({"ai": "codex", "ai_skills": True, "script": "py"}))
        manager = ExtensionManager(project_dir)
        child = project_dir / ".agents" / "skills" / "speckit-beta-hello" / "child" / "SKILL.md"
        child.parent.mkdir(parents=True)
        child.write_text("alpha")
        manager.registry.add("alpha", {"registered_commands": {"zed": ["beta.hello/child"]}})
        source = extension_source("beta", "beta-alt")
        data = yaml.safe_load((source / "extension.yml").read_text())
        data["provides"]["commands"][0]["resources"] = ["child/SKILL.md"]
        (source / "extension.yml").write_text(yaml.safe_dump(data))
        (source / "child").mkdir()
        (source / "child" / "SKILL.md").write_text("beta")
        with pytest.warns(UserWarning, match="Skipped resource.*alpha"):
            manager.install_from_directory(source, "0.1.0", force=True)
        assert child.read_text() == "alpha"
        assert manager.remove("beta")
        assert child.read_text() == "alpha"

    def test_case_variant_forge_alias_preserves_recorded_output(self, project_dir, extension_source):
        manager = ExtensionManager(project_dir)
        command = project_dir / ".forge" / "commands" / "Shared.Sync.md"
        command.parent.mkdir(parents=True)
        command.write_text("alpha")
        manager.registry.add("alpha", {"registered_commands": {"forge": ["Shared.Sync"]}})
        source = extension_source("beta", "shared.sync")
        with pytest.warns(UserWarning, match="Skipping.*shared.sync.*alpha"):
            CommandRegistrar(project_dir).register_commands_for_agent(
                "forge", ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert command.read_text() == "alpha"

    def test_forced_skill_refresh_preserves_native_alias(self, project_dir, extension_source):
        options = project_dir / ".specify" / "init-options.json"
        options.write_text(json.dumps({"ai": "codex", "ai_skills": True, "script": "py"}))
        skills = project_dir / ".agents" / "skills"
        skills.mkdir(parents=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_source("alpha", "beta.hello"), "0.1.0")
        skill = skills / "speckit-beta-hello" / "SKILL.md"
        original = skill.read_bytes()
        options.write_text(json.dumps({"ai": "amp", "ai_skills": True, "script": "py"}))
        source = extension_source("beta", "beta-alt")
        manifest = ExtensionManifest(source / "extension.yml")
        with pytest.warns(UserWarning, match="Skipping.*beta.hello.*alpha"):
            assert manager._register_extension_skills(manifest, source, force=True) == []
        assert skill.read_bytes() == original

    def test_agent_cleanup_preserves_other_agent_shared_registration(self, project_dir):
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {"registered_commands": {"zed": ["shared.sync"]}})
        manager.registry.add(
            "beta", {"registered_commands": {"codex": ["shared-sync", "beta-only"]}}
        )
        skills = project_dir / ".agents" / "skills"
        shared = skills / "speckit-shared-sync" / "SKILL.md"
        unshared = skills / "speckit-beta-only" / "SKILL.md"
        for file in (shared, unshared):
            file.parent.mkdir(parents=True)
            file.write_text("keep")
        manager.unregister_agent_artifacts("codex", commands_only=True)
        assert shared.read_text() == "keep"
        assert not unshared.exists()

    def test_inactive_generic_output_survives_forge_alias(self, project_dir, extension_source):
        manager = ExtensionManager(project_dir)
        command = project_dir / ".forge" / "commands" / "speckit-shared-sync.md"
        command.parent.mkdir(parents=True)
        command.write_bytes(b"edited generic")
        manager.registry.add("alpha", {
            "registered_commands": {"generic": ["speckit-shared-sync"]},
            "generic_artifact_hashes": {
                command.relative_to(project_dir).as_posix(): hashlib.sha256(b"generic").hexdigest(),
            },
        })
        source = extension_source("beta", "shared.sync")
        registrar = CommandRegistrar(project_dir)
        with pytest.warns(UserWarning, match="Skipping.*shared.sync.*alpha"):
            registered = registrar.register_commands_for_agent(
                "forge", ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert registered == ["speckit.beta.hello"]
        assert command.read_bytes() == b"edited generic"
        registrar.unregister_commands(
            {"forge": [*registered, "shared.sync"]}, project_dir, extension_id="beta"
        )
        assert command.read_bytes() == b"edited generic"
        assert not (command.parent / "speckit-beta-hello.md").exists()

    def test_inactive_generic_dev_link_survives_forge_alias(self, project_dir, extension_source):
        manager = ExtensionManager(project_dir)
        cache = project_dir / ".specify" / "extensions" / "alpha" / "rendered.md"
        cache.parent.mkdir(parents=True)
        cache.write_text("alpha")
        command = project_dir / ".forge" / "commands" / "speckit-shared-sync.md"
        command.parent.mkdir(parents=True)
        try:
            command.symlink_to(cache)
        except OSError:
            pytest.skip("file symlinks unavailable")
        manager.registry.add("alpha", {
            "generic_artifact_hashes": {command.relative_to(project_dir).as_posix(): "edited"},
        })
        source = extension_source("beta", "shared.sync")
        registrar = CommandRegistrar(project_dir)
        with pytest.warns(UserWarning, match="Skipping.*shared.sync.*alpha"):
            registered = registrar.register_commands_for_agent(
                "forge", ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert "shared.sync" not in registered
        assert command.is_symlink()
        assert command.read_text() == "alpha"

    def test_supplemental_skill_claims_only_existing_root(self, project_dir, extension_source):
        skills = project_dir / ".agents" / "skills" / "speckit-shared-sync"
        skills.mkdir(parents=True)
        (skills / "SKILL.md").write_text("edited marker")
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {"registered_skills": ["speckit-shared-sync"]})
        source = extension_source("beta", "shared.sync")
        registrar = CommandRegistrar(project_dir)
        registered = registrar.register_commands_for_agent(
            "claude", ExtensionManifest(source / "extension.yml"), source, project_dir
        )
        assert "shared.sync" in registered
        assert (project_dir / ".claude" / "skills" / "speckit-shared-sync" / "SKILL.md").is_file()
        with pytest.warns(UserWarning, match="Skipping.*shared.sync.*alpha"):
            other = registrar.register_commands_for_agent(
                "codex", ExtensionManifest(source / "extension.yml"), source, project_dir
            )
        assert "shared.sync" not in other
        assert (skills / "SKILL.md").read_text() == "edited marker"

    @pytest.mark.parametrize("fail_after_registration", [False, True])
    def test_force_update_keeps_newly_colliding_owner(
        self, project_dir, extension_source, monkeypatch, fail_after_registration
    ):
        import copy

        options = project_dir / ".specify" / "init-options.json"
        options.write_text(json.dumps({"ai": "claude", "ai_skills": True, "script": "py"}))
        (project_dir / ".claude" / "skills").mkdir(parents=True)
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_source("alpha", "shared.sync"), "0.1.0")
        source = extension_source("beta", "beta-old")
        manager.install_from_directory(source, "0.1.0")
        shared = project_dir / ".claude" / "skills" / "speckit-shared-sync" / "SKILL.md"
        original = shared.read_bytes()
        owner_metadata = copy.deepcopy(manager.registry.get("alpha"))
        manifest = yaml.safe_load((source / "extension.yml").read_text())
        manifest["provides"]["commands"][0]["aliases"] = ["shared-sync", "beta-old"]
        (source / "extension.yml").write_text(yaml.safe_dump(manifest))
        if fail_after_registration:
            def fail_hooks(*args, **kwargs):
                raise RuntimeError("failed after registration")
            monkeypatch.setattr("specify_cli.extensions.HookExecutor.register_hooks", fail_hooks)
            with pytest.raises(RuntimeError, match="failed after registration"):
                with pytest.warns(UserWarning, match="Skipping.*shared-sync.*alpha"):
                    manager.install_from_directory(source, "0.1.0", force=True)
        else:
            with pytest.warns(UserWarning, match="Skipping.*shared-sync.*alpha"):
                manager.install_from_directory(source, "0.1.0", force=True)
            assert "shared-sync" not in manager.registry.get("beta")["registered_commands"]["claude"]
        assert shared.read_bytes() == original
        assert manager.registry.get("alpha") == owner_metadata

    def test_shared_copilot_companion_survives_cleanup(self, project_dir):
        manager = ExtensionManager(project_dir)
        name = "Shared.Sync" if os.name == "nt" else "shared.sync"
        manager.registry.add("alpha", {"registered_commands": {"copilot": [name]}})
        outputs = [
            project_dir / ".github" / "agents" / "shared.sync.agent.md",
            project_dir / ".github" / "prompts" / "shared.sync.prompt.md",
        ]
        for output in outputs:
            output.parent.mkdir(parents=True)
            output.write_bytes(b"keep")
        separate = outputs[1].with_name("beta.prompt.md")
        separate.write_bytes(b"remove")
        CommandRegistrar(project_dir).unregister_commands(
            {"copilot": ["shared.sync", "beta"]}, project_dir, extension_id="beta"
        )
        assert all(output.read_bytes() == b"keep" for output in outputs)
        assert not separate.exists()

    @pytest.mark.parametrize("cleanup", ["remove", "agent", "supplemental"])
    def test_shared_skill_resources_survive_cleanup(self, project_dir, cleanup):
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {"registered_commands": {"zed": ["shared.sync"]}})
        skills = project_dir / ".agents" / "skills"
        names = ["speckit-shared-sync", "speckit-beta-only"]
        hashes = {}
        for name in names:
            directory = skills / name
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text("---\nmetadata:\n  source: extension:beta\n---\nskill")
            resource = directory / "data.txt"
            resource.write_bytes(b"data")
            hashes[resource.relative_to(project_dir).as_posix()] = hashlib.sha256(b"data").hexdigest()
        metadata = {"skill_resource_hashes": {"project": hashes}}
        if cleanup == "supplemental":
            metadata["registered_skills"] = names
        else:
            metadata["registered_commands"] = {"codex": ["shared-sync", "beta-only"]}
        manager.registry.add("beta", metadata)
        if cleanup == "agent":
            manager.unregister_agent_artifacts("codex", commands_only=True)
        else:
            assert manager.remove("beta")
        assert (skills / names[0] / "SKILL.md").is_file()
        assert (skills / names[0] / "data.txt").read_bytes() == b"data"
        assert not (skills / names[1]).exists()

    def test_cleanup_preserves_shared_commands_in_both_opencode_roots(self, project_dir):
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {"registered_commands": {"opencode": ["shared"]}})
        roots = [project_dir / ".opencode" / name for name in ("commands", "command")]
        for root in roots:
            root.mkdir(parents=True)
            (root / "shared.md").write_text("keep")
            (root / "beta-only.md").write_text("remove")
        CommandRegistrar(project_dir).unregister_commands(
            {"opencode": ["shared", "beta-only"]}, project_dir, extension_id="beta"
        )
        for root in roots:
            assert (root / "shared.md").read_text() == "keep"
            assert not (root / "beta-only.md").exists()

    def test_linked_skills_root_preserves_other_extension_output(
        self, project_dir, extension_source
    ):
        """Two agent roots pointing to one directory share output ownership."""
        skills = project_dir / ".agents" / "skills"
        skills.mkdir(parents=True)
        claude = project_dir / ".claude"
        claude.mkdir()
        try:
            (claude / "skills").symlink_to(skills, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks unavailable")
        shared = skills / "speckit-shared-sync" / "SKILL.md"
        shared.parent.mkdir()
        shared.write_text("alpha")
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {
            "registered_commands": {"codex": ["shared.sync"]}
        })
        source = extension_source("beta", "shared-sync")
        registrar = CommandRegistrar(project_dir)
        with pytest.warns(UserWarning, match="Skipping.*shared-sync.*alpha"):
            registered = registrar.register_commands_for_agent(
                "claude", ExtensionManifest(source / "extension.yml"), source,
                project_dir,
            )
        assert shared.read_text() == "alpha"
        assert "shared-sync" not in registered
        registrar.unregister_commands(
            {"claude": ["shared-sync", *registered]}, project_dir, extension_id="beta"
        )
        assert shared.read_text() == "alpha"

    def test_supplemental_cleanup_keeps_nested_native_skill(self, project_dir):
        """Removing a parent skill cannot recursively remove another owner's child."""
        manager = ExtensionManager(project_dir)
        manager.registry.add("alpha", {
            "registered_commands": {"zed": ["beta.hello/child"]}
        })
        parent = project_dir / ".agents" / "skills" / "speckit-beta-hello"
        parent.mkdir(parents=True)
        marker = parent / "SKILL.md"
        marker.write_text("---\nmetadata:\n  source: extension:beta\n---\nbeta")
        resource = parent / "data.txt"
        resource.write_bytes(b"beta")
        child = parent / "child" / "SKILL.md"
        child.parent.mkdir()
        child.write_text("alpha")
        child_resource = child.parent / "data.txt"
        child_resource.write_bytes(b"shared")
        manager.registry.add("beta", {
            "registered_skills": ["speckit-beta-hello"],
            "skill_resource_hashes": {"project": {
                resource.relative_to(project_dir).as_posix(): hashlib.sha256(b"beta").hexdigest(),
                child_resource.relative_to(project_dir).as_posix(): hashlib.sha256(b"shared").hexdigest(),
            }},
        })
        assert manager.remove("beta")
        assert child.read_text() == "alpha"
        assert child_resource.read_bytes() == b"shared"
        assert not marker.exists()
        assert not resource.exists()

    def test_install_rejects_alias_shadowing_core_command(self, temp_dir, project_dir):
        """An alias equal to a core command's qualified name must not install.

        Regression test for #4555: a primary name is namespace-checked
        against CORE_COMMAND_NAMES, but aliases are intentionally free-form
        and previously went unchecked against core commands entirely, so an
        extension could claim e.g. 'speckit.tasks' as an alias and
        shadow the core command of the same name.
        """
        import yaml

        ext_dir = temp_dir / "probe-ext"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "probe",
                "name": "Probe",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.probe.tasks",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.tasks"],
                    }
                ]
            },
        }

        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="conflicts with core command"):
            manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    @pytest.mark.parametrize("alias", ["tasks", "speckit-tasks"])
    def test_install_rejects_equivalent_alias_shadowing_core_command(
        self, temp_dir, project_dir, alias
    ):
        """Plain and hyphenated alias spellings must be rejected too.

        Regression test for the reviewer follow-up on #4555: agent-specific
        name transformation (``CommandRegistrar._compute_output_name`` and the
        Cline/Forge/Junie formatters) collapses ``speckit.tasks``,
        ``tasks``, and ``speckit-tasks`` to the same on-disk
        command name, so all three spellings must be rejected, not just the
        exact dotted one.
        """
        import yaml

        ext_dir = temp_dir / "probe-ext"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "probe",
                "name": "Probe",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.probe.tasks",
                        "file": "commands/cmd.md",
                        "aliases": [alias],
                    }
                ]
            },
        }

        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nBody")

        manager = ExtensionManager(project_dir)
        with pytest.raises(ValidationError, match="conflicts with core command"):
            manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    def test_remove_extension(self, extension_dir, project_dir):
        """Test removing an installed extension."""
        manager = ExtensionManager(project_dir)

        # Install extension
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        assert ext_dir.exists()

        # Remove extension
        result = manager.remove("test-ext", keep_config=False)

        assert result is True
        assert not manager.registry.is_installed("test-ext")
        assert not ext_dir.exists()

    def test_remove_nonexistent(self, project_dir):
        """Test removing non-existent extension."""
        manager = ExtensionManager(project_dir)

        result = manager.remove("nonexistent")
        assert result is False

    def test_list_installed(self, extension_dir, project_dir):
        """Test listing installed extensions."""
        manager = ExtensionManager(project_dir)

        # Initially empty
        assert len(manager.list_installed()) == 0

        # Install extension
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        # Should have one extension
        installed = manager.list_installed()
        assert len(installed) == 1
        assert installed[0]["id"] == "test-ext"
        assert installed[0]["name"] == "Test Extension"
        assert installed[0]["version"] == "1.0.0"
        assert installed[0]["command_count"] == 1
        assert installed[0]["hook_count"] == 1

    def test_config_backup_on_remove(self, extension_dir, project_dir):
        """Test that config files are backed up on removal."""
        manager = ExtensionManager(project_dir)

        # Install extension
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        # Create a config file
        ext_dir = project_dir / ".specify" / "extensions" / "test-ext"
        config_file = ext_dir / "test-ext-config.yml"
        config_file.write_text("test: config")

        # Remove extension (without keep_config)
        manager.remove("test-ext", keep_config=False)

        # Check backup was created (now in subdirectory per extension)
        backup_dir = project_dir / ".specify" / "extensions" / ".backup" / "test-ext"
        backup_file = backup_dir / "test-ext-config.yml"
        assert backup_file.exists()
        assert backup_file.read_text() == "test: config"


# ===== CommandRegistrar Tests =====

class TestCommandRegistrar:
    """Test CommandRegistrar command registration."""

    def test_kiro_cli_agent_config_present(self):
        """Kiro CLI should be mapped to .kiro/prompts and legacy q removed."""
        assert "kiro-cli" in CommandRegistrar.AGENT_CONFIGS
        assert CommandRegistrar.AGENT_CONFIGS["kiro-cli"]["dir"] == ".kiro/prompts"
        assert "q" not in CommandRegistrar.AGENT_CONFIGS

    def test_codex_agent_config_present(self):
        """Codex should be mapped to .agents/skills."""
        assert "codex" in CommandRegistrar.AGENT_CONFIGS
        assert CommandRegistrar.AGENT_CONFIGS["codex"]["dir"] == ".agents/skills"
        assert CommandRegistrar.AGENT_CONFIGS["codex"]["extension"] == "/SKILL.md"

    def test_pi_agent_config_present(self):
        """Pi should be mapped to .pi/prompts."""
        assert "pi" in CommandRegistrar.AGENT_CONFIGS
        cfg = CommandRegistrar.AGENT_CONFIGS["pi"]
        assert cfg["dir"] == ".pi/prompts"
        assert cfg["format"] == "markdown"
        assert cfg["args"] == "$ARGUMENTS"
        assert cfg["extension"] == ".md"

    def test_qwen_agent_config_is_markdown(self):
        """Qwen should use Markdown format with $ARGUMENTS (not TOML)."""
        assert "qwen" in CommandRegistrar.AGENT_CONFIGS
        cfg = CommandRegistrar.AGENT_CONFIGS["qwen"]
        assert cfg["dir"] == ".qwen/commands"
        assert cfg["format"] == "markdown"
        assert cfg["args"] == "$ARGUMENTS"
        assert cfg["extension"] == ".md"

    def test_parse_frontmatter_valid(self):
        """Test parsing valid YAML frontmatter."""
        content = """---
description: "Test command"
tools:
  - tool1
  - tool2
---

# Command body
$ARGUMENTS
"""
        registrar = CommandRegistrar()
        frontmatter, body = registrar.parse_frontmatter(content)

        assert frontmatter["description"] == "Test command"
        assert frontmatter["tools"] == ["tool1", "tool2"]
        assert "Command body" in body
        assert "$ARGUMENTS" in body

    def test_parse_frontmatter_no_frontmatter(self):
        """Test parsing content without frontmatter."""
        content = "# Just a command\n$ARGUMENTS"

        registrar = CommandRegistrar()
        frontmatter, body = registrar.parse_frontmatter(content)

        assert frontmatter == {}
        assert body == content

    @pytest.mark.parametrize(
        ("content", "expected_frontmatter", "expected_body"),
        [
            (
                "\ufeff---\ndescription: Test command\n---\n\n# Command body\n",
                {"description": "Test command"},
                "# Command body",
            ),
            (
                "\ufeff---\r\ndescription: Test command\r\n---\r\n\r\n# Command body\r\n",
                {"description": "Test command"},
                "# Command body",
            ),
            (
                "\ufeff# Just a command\n$ARGUMENTS",
                {},
                "\ufeff# Just a command\n$ARGUMENTS",
            ),
            (
                "\ufeff\ufeff---\ndescription: Test command\n---\n\n# Command body\n",
                {},
                "\ufeff\ufeff---\ndescription: Test command\n---\n\n# Command body\n",
            ),
            (
                "\ufeff---\ndescription: Test command\n",
                {},
                "\ufeff---\ndescription: Test command\n",
            ),
            (
                "# Command body\n\ufeffKeep this marker",
                {},
                "# Command body\n\ufeffKeep this marker",
            ),
        ],
        ids=(
            "lf",
            "crlf",
            "bom-without-frontmatter",
            "double-bom",
            "bom-unterminated-frontmatter",
            "non-leading-bom",
        ),
    )
    def test_parse_frontmatter_handles_leading_bom(
        self, content, expected_frontmatter, expected_body
    ):
        """Strip one leading BOM only when YAML frontmatter follows it."""
        registrar = CommandRegistrar()

        frontmatter, body = registrar.parse_frontmatter(content)

        assert frontmatter == expected_frontmatter
        assert body == expected_body

    def test_parse_frontmatter_non_mapping_returns_empty_dict(self):
        """Non-mapping YAML frontmatter should not crash downstream renderers."""
        content = """---
- item1
- item2
---

# Command body
"""
        registrar = CommandRegistrar()
        frontmatter, body = registrar.parse_frontmatter(content)

        assert frontmatter == {}
        assert "Command body" in body

    def test_parse_frontmatter_dash_in_value(self):
        """A ``---`` inside a frontmatter value must not close the block early."""
        content = """---
description: Separate sections with --- markers
argument-hint: "[name]"
---
Real body starts here.
"""
        registrar = CommandRegistrar()
        frontmatter, body = registrar.parse_frontmatter(content)

        assert frontmatter["description"] == "Separate sections with --- markers"
        assert frontmatter["argument-hint"] == "[name]"
        assert body == "Real body starts here."

    def test_render_frontmatter(self):
        """Test rendering frontmatter to YAML."""
        frontmatter = {
            "description": "Test command",
            "tools": ["tool1", "tool2"]
        }

        registrar = CommandRegistrar()
        output = registrar.render_frontmatter(frontmatter)

        assert output.startswith("---\n")
        assert output.endswith("---\n")
        assert "description: Test command" in output

    def test_render_frontmatter_unicode(self):
        """Test rendering frontmatter preserves non-ASCII characters."""
        frontmatter = {
            "description": "Prüfe Konformität der Implementierung"
        }

        registrar = CommandRegistrar()
        output = registrar.render_frontmatter(frontmatter)

        assert "Prüfe Konformität" in output
        assert "\\u" not in output

    def test_render_frontmatter_keeps_long_description_on_one_line(self):
        """A long description must not be folded across lines.

        PyYAML wraps plain scalars at ~80 columns by default, which splits a
        long ``description`` onto a continuation line. The YAML stays valid,
        but the rendered frontmatter then differs in shape from the
        hand-written core command templates, where ``description`` is always a
        single line -- and consumers that read frontmatter line-wise see a
        truncated description followed by a stray line.
        """
        long_description = (
            "Execute the implementation plan by processing and executing all "
            "tasks defined in tasks.md"
        )
        frontmatter = {"name": "speckit-implement", "description": long_description}

        registrar = CommandRegistrar()
        output = registrar.render_frontmatter(frontmatter)

        assert f"description: {long_description}\n" in output

        body = output.split("---\n")[1]
        assert yaml.safe_load(body)["description"] == long_description

    def test_adjust_script_paths_does_not_mutate_input(self):
        """Path adjustments should not mutate caller-owned frontmatter dicts."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar
        registrar = AgentCommandRegistrar()
        original = {
            "scripts": {
                "sh": "../../scripts/bash/setup-plan.sh {ARGS}",
                "ps": "../../scripts/powershell/setup-plan.ps1 {ARGS}",
            }
        }
        before = json.loads(json.dumps(original))

        adjusted = registrar._adjust_script_paths(original)

        assert original == before
        assert adjusted["scripts"]["sh"] == ".specify/scripts/bash/setup-plan.sh {ARGS}"
        assert adjusted["scripts"]["ps"] == ".specify/scripts/powershell/setup-plan.ps1 {ARGS}"

    def test_adjust_script_paths_preserves_extension_local_paths(self):
        """Extension-local script paths should not be rewritten into .specify/.specify."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar
        registrar = AgentCommandRegistrar()
        original = {
            "scripts": {
                "sh": ".specify/extensions/test-ext/scripts/setup.sh {ARGS}",
                "ps": "scripts/powershell/setup-plan.ps1 {ARGS}",
            }
        }

        adjusted = registrar._adjust_script_paths(original)

        assert adjusted["scripts"]["sh"] == ".specify/extensions/test-ext/scripts/setup.sh {ARGS}"
        assert adjusted["scripts"]["ps"] == ".specify/scripts/powershell/setup-plan.ps1 {ARGS}"

    def test_adjust_script_paths_rewrites_extension_top_level_scripts(self):
        """Extension command-local scripts should resolve under the installed extension."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        original = {
            "scripts": {
                "sh": "scripts/bash/resolve-skill.sh {ARGS}",
                "ps": "../../scripts/powershell/setup-plan.ps1 -Json",
            }
        }

        adjusted = registrar._adjust_script_paths(original, extension_id="test-ext")

        assert (
            adjusted["scripts"]["sh"]
            == ".specify/extensions/test-ext/scripts/bash/resolve-skill.sh {ARGS}"
        )
        assert (
            adjusted["scripts"]["ps"]
            == ".specify/scripts/powershell/setup-plan.ps1 -Json"
        )

    def test_rewrite_project_relative_paths_preserves_extension_local_body_paths(self):
        """Body rewrites should preserve extension-local assets while fixing top-level refs."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        body = (
            "Read `.specify/extensions/test-ext/templates/spec.md`\n"
            "Run scripts/bash/setup-plan.sh\n"
        )

        rewritten = AgentCommandRegistrar.rewrite_project_relative_paths(body)

        assert ".specify/extensions/test-ext/templates/spec.md" in rewritten
        assert ".specify/scripts/bash/setup-plan.sh" in rewritten

    def test_rewrite_project_relative_paths_uses_extension_context_for_scripts(self):
        """Extension source bodies treat top-level scripts/ as extension-local."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        body = (
            "Run scripts/bash/ensure-skills.sh\n"
            "Fallback ../../scripts/bash/setup-plan.sh\n"
            "Read templates/checklist.md\n"
        )

        rewritten = AgentCommandRegistrar.rewrite_project_relative_paths(
            body, extension_id="test-ext"
        )

        assert ".specify/extensions/test-ext/scripts/bash/ensure-skills.sh" in rewritten
        assert ".specify/scripts/bash/setup-plan.sh" in rewritten
        assert ".specify/templates/checklist.md" in rewritten

    def test_rewrite_project_relative_paths_idempotency(self):
        """Repeated applications must produce identical results with no double prefixing."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        samples = [
            ("Run scripts/bash/setup-plan.sh --json", None, "Run .specify/scripts/bash/setup-plan.sh --json"),
            ("Run ./scripts/bash/setup-plan.sh --json", None, "Run .specify/scripts/bash/setup-plan.sh --json"),
            ("Run ../../scripts/bash/setup-plan.sh", None, "Run .specify/scripts/bash/setup-plan.sh"),
            ("Run ../../../scripts/bash/setup-plan.sh", None, "Run .specify/scripts/bash/setup-plan.sh"),
            ("Read memory/constitution.md", None, "Read .specify/memory/constitution.md"),
            ("Read /memory/constitution.md", None, "Read .specify/memory/constitution.md"),
            ("Read ./memory/constitution.md", None, "Read .specify/memory/constitution.md"),
            ("Read ../../memory/constitution.md", None, "Read .specify/memory/constitution.md"),
            ("Read templates/spec.md", None, "Read .specify/templates/spec.md"),
            ("Read ./templates/spec.md", None, "Read .specify/templates/spec.md"),
            ("Read ../../templates/spec.md", None, "Read .specify/templates/spec.md"),
            ("Run .specify/scripts/bash/setup-plan.sh", None, "Run .specify/scripts/bash/setup-plan.sh"),
            ("Read .specify/memory/constitution.md", None, "Read .specify/memory/constitution.md"),
            ("Read .specify/templates/spec.md", None, "Read .specify/templates/spec.md"),
            ("Run scripts/tool.sh", "my-ext", "Run .specify/extensions/my-ext/scripts/tool.sh"),
            ("Run ./scripts/tool.sh", "my-ext", "Run .specify/extensions/my-ext/scripts/tool.sh"),
            ("Run ../../scripts/tool.sh", "my-ext", "Run .specify/scripts/tool.sh"),
            (
                "Run .specify/extensions/my-ext/scripts/tool.sh",
                "my-ext",
                "Run .specify/extensions/my-ext/scripts/tool.sh",
            ),
            (
                "--template=../../templates/spec.md",
                None,
                "--template=.specify/templates/spec.md",
            ),
            (
                "SCRIPT=../../scripts/bash/run.sh",
                None,
                "SCRIPT=.specify/scripts/bash/run.sh",
            ),
            (
                "--template=templates/spec.md",
                None,
                "--template=.specify/templates/spec.md",
            ),
            (
                "SCRIPT=scripts/bash/run.sh",
                "my-ext",
                "SCRIPT=.specify/extensions/my-ext/scripts/bash/run.sh",
            ),
        ]

        for text, ext_id, expected in samples:
            once = AgentCommandRegistrar.rewrite_project_relative_paths(text, extension_id=ext_id)
            assert once == expected
            twice = AgentCommandRegistrar.rewrite_project_relative_paths(once, extension_id=ext_id)
            assert twice == expected
            thrice = AgentCommandRegistrar.rewrite_project_relative_paths(twice, extension_id=ext_id)
            assert thrice == expected
            assert ".specify/.specify/" not in thrice
            assert ".specify.specify/" not in thrice

    def test_rewrite_project_relative_paths_various_delimiters(self):
        """Paths enclosed by backticks, quotes, brackets, parens, and = should be rewritten."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        body = (
            "Inline `scripts/bash/run.sh` and \"scripts/bash/run.sh\" and 'scripts/bash/run.sh'\n"
            "Parens (scripts/bash/run.sh) and brackets [scripts/bash/run.sh]\n"
            "Braces {scripts/bash/run.sh} and angles <scripts/bash/run.sh>\n"
            "Flag --template=../../templates/spec.md and assign SCRIPT=../../scripts/bash/run.sh\n"
            "Start of text: scripts/bash/run.sh\n"
        )
        rewritten = AgentCommandRegistrar.rewrite_project_relative_paths(body)

        assert "`.specify/scripts/bash/run.sh`" in rewritten
        assert "\".specify/scripts/bash/run.sh\"" in rewritten
        assert "'.specify/scripts/bash/run.sh'" in rewritten
        assert "(.specify/scripts/bash/run.sh)" in rewritten
        assert "[.specify/scripts/bash/run.sh]" in rewritten
        assert "{.specify/scripts/bash/run.sh}" in rewritten
        assert "<.specify/scripts/bash/run.sh>" in rewritten
        assert "--template=.specify/templates/spec.md" in rewritten
        assert "SCRIPT=.specify/scripts/bash/run.sh" in rewritten
        assert rewritten.splitlines()[-1] == "Start of text: .specify/scripts/bash/run.sh"

        # Verify idempotency on multiline text with diverse delimiters
        again = AgentCommandRegistrar.rewrite_project_relative_paths(rewritten)
        assert again == rewritten
        assert ".specify/.specify/" not in again

    def test_rewrite_project_relative_paths_punctuation_and_shell_operator_boundaries(self):
        """Parent-relative paths rewrite after punctuation/shell operators.

        Two or more ``../`` segments are a repo-root signal and must not
        depend on the delimiter allowlist. A single ``../`` stays untouched,
        including when ``extension_id`` is set, so it is not routed to root
        ``.specify/scripts/`` or to extension-local scripts. Bare
        ``scripts/`` / ``templates/`` / ``memory/`` paths still require a
        recognized boundary so ``myscripts/`` and ``run;scripts/`` stay
        untouched.
        """
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        samples = [
            ("run;../../scripts/a.sh", None, "run;.specify/scripts/a.sh"),
            ("path:../../templates/a.md", None, "path:.specify/templates/a.md"),
            ("run&&../../scripts/a.sh", None, "run&&.specify/scripts/a.sh"),
            ("run||../../scripts/a.sh", None, "run||.specify/scripts/a.sh"),
            ("cmd|../../scripts/a.sh", None, "cmd|.specify/scripts/a.sh"),
            ("x,../../memory/constitution.md", None, "x,.specify/memory/constitution.md"),
            ("run;../../../scripts/a.sh", None, "run;.specify/scripts/a.sh"),
            (
                "run;../../scripts/a.sh",
                "my-ext",
                "run;.specify/scripts/a.sh",
            ),
            (
                "foo/../../scripts/a.sh",
                None,
                "foo/.specify/scripts/a.sh",
            ),
            # Bare paths still need a recognized boundary.
            ("run;scripts/a.sh", None, "run;scripts/a.sh"),
            ("path:templates/a.md", None, "path:templates/a.md"),
            ("run&&scripts/a.sh", None, "run&&scripts/a.sh"),
            ("myscripts/a.sh", None, "myscripts/a.sh"),
            # ``../`` must not match inside an identifier or extra dots.
            ("not../scripts/a.sh", None, "not../scripts/a.sh"),
            ("..../scripts/a.sh", None, "..../scripts/a.sh"),
            # One ``../`` is one directory up, not the repository root.
            ("Run ../scripts/a.sh", None, "Run ../scripts/a.sh"),
            ("Run ../scripts/a.sh", "my-ext", "Run ../scripts/a.sh"),
            ("run;../scripts/a.sh", "my-ext", "run;../scripts/a.sh"),
            ("Read ../memory/constitution.md", "my-ext", "Read ../memory/constitution.md"),
            ("Read ../templates/spec.md", "my-ext", "Read ../templates/spec.md"),
        ]

        for text, ext_id, expected in samples:
            once = AgentCommandRegistrar.rewrite_project_relative_paths(
                text, extension_id=ext_id
            )
            assert once == expected, text
            twice = AgentCommandRegistrar.rewrite_project_relative_paths(
                once, extension_id=ext_id
            )
            assert twice == expected, text

    def test_rewrite_project_relative_paths_non_string_or_empty(self):
        """Non-string and falsy inputs should be returned as-is."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        assert AgentCommandRegistrar.rewrite_project_relative_paths("") == ""
        assert AgentCommandRegistrar.rewrite_project_relative_paths(None) is None
        assert AgentCommandRegistrar.rewrite_project_relative_paths(123) == 123

    def test_render_toml_command_handles_embedded_triple_double_quotes(self):
        """TOML renderer should stay valid when body includes triple double-quotes."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar
        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "x"},
            'line1\n"""danger"""\nline2',
            "extension:test-ext",
        )

        assert "prompt = '''" in output
        assert '"""danger"""' in output

    def test_render_toml_command_escapes_when_both_triple_quote_styles_exist(self):
        """If body has both triple quote styles, fall back to escaped basic string."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar
        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "x"},
            'a """ b\nc \'\'\' d',
            "extension:test-ext",
        )

        assert 'prompt = "' in output
        assert "\\n" in output
        assert "\\\"\\\"\\\"" in output

    def test_render_toml_command_preserves_multiline_description(self):
        """Multiline descriptions should render as parseable TOML with preserved semantics."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "first line\nsecond line\n"},
            "body",
            "extension:test-ext",
        )

        parsed = tomllib.loads(output)

        assert parsed["description"] == "first line\nsecond line\n"

    @pytest.mark.parametrize(
        ("body", "expected_form"),
        [
            pytest.param("Do work", 'prompt = """\n', id="single-line"),
            pytest.param("", 'prompt = """\n', id="empty"),
            pytest.param("Do work\n", 'prompt = """\n', id="trailing-newline"),
            pytest.param(
                "\nleading newline", 'prompt = """\n', id="leading-newline"
            ),
            pytest.param('ends with quote"', '\\\n"""', id="trailing-quote"),
            pytest.param(
                'ends with two quotes""', '\\\n"""', id="trailing-two-quotes"
            ),
            pytest.param("first line\nsecond line", 'prompt = """\n', id="multiline"),
            pytest.param(
                r"a body with a \ backslash", "prompt = '''\n", id="literal"
            ),
            pytest.param(
                "a \\ body ending with '",
                'prompt = "',
                id="literal-trailing-quote",
            ),
            pytest.param(
                'contains """ and ends with \'',
                'prompt = "',
                id="triple-double-trailing-quote",
            ),
        ],
    )
    def test_render_toml_command_round_trips_prompt_exactly(
        self, body, expected_form
    ):
        """Every TOML prompt form must round-trip an LF body exactly."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "x"}, body, "extension:test-ext"
        )

        assert expected_form in output
        assert tomllib.loads(output)["prompt"] == body

    @pytest.mark.parametrize(
        ("description", "expected"),
        [
            (None, ""),                    # "description:" with no value
            (42, "42"),                    # unquoted number
            (True, "True"),                # unquoted boolean
            (["a", "b"], "['a', 'b']"),    # was silently concatenated to "ab"
        ],
    )
    def test_render_toml_command_coerces_non_string_description(
        self, description, expected
    ):
        """Frontmatter comes from yaml.safe_load, so description can be any type.

        _render_basic_toml_string iterates the value and calls ord() per
        character, so a non-string raised a raw TypeError and a list of
        single-character items was silently concatenated into a wrong value.
        render_yaml_command (same class) already coerces; this brings the TOML
        branch to parity.
        """
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": description}, "body", "extension:test-ext"
        )

        parsed = tomllib.loads(output)
        assert parsed["description"] == expected

    def test_render_toml_command_escapes_control_characters(self):
        """Control characters and a lone CR must be escaped so the TOML parses.

        TOML forbids literal control characters (U+0000–U+001F except tab and
        newline, plus U+007F) in any string, and treats a bare CR outside a
        CRLF pair as illegal. The renderer used to emit these raw — into a
        basic string (single-line) or a ``\"\"\"`` multiline string (for a lone
        CR) — producing a command file that fails to parse."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        body = "start\x00null\x01ctrl\x1besc\x7fdel\rlone-cr end"
        output = registrar.render_toml_command(
            {"description": "d"}, body, "extension:test-ext"
        )

        parsed = tomllib.loads(output)
        assert parsed["prompt"] == body

    def test_render_toml_command_preserves_backslashes_in_body(self):
        """A backslash in the body (e.g. a Windows path) must not break TOML.

        A multiline basic string ("\"\"\"") processes backslash escapes, so
        ``C:\\Users`` (``\\U``) would render as invalid TOML; the body must
        round-trip with backslashes intact.
        """
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "x"},
            r"Run C:\Users\dev\tool.exe then report.",
            "extension:test-ext",
        )
        parsed = tomllib.loads(output)  # must not raise
        assert parsed["prompt"] == r"Run C:\Users\dev\tool.exe then report."

    def test_render_toml_command_handles_trailing_backslash(self):
        """A body ending in a backslash must round-trip without corruption."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        output = registrar.render_toml_command(
            {"description": "x"},
            "path ends with sep\\",
            "extension:test-ext",
        )
        parsed = tomllib.loads(output)
        assert parsed["prompt"] == "path ends with sep\\"

    def test_render_toml_command_backslash_with_both_triple_quotes_escapes(self):
        """Body with a backslash and both triple-quote styles → escaped basic string."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        registrar = AgentCommandRegistrar()
        body = "a \\ b\nc \"\"\" d\ne ''' f"
        output = registrar.render_toml_command({"description": "x"}, body, "extension:test-ext")
        parsed = tomllib.loads(output)
        assert parsed["prompt"] == body

    def test_register_commands_for_claude(self, extension_dir, project_dir):
        """Test registering commands for Claude agent."""
        # Create .claude directory
        claude_dir = project_dir / ".claude" / "skills"
        claude_dir.mkdir(parents=True)

        ExtensionManager(project_dir)  # Initialize manager (side effects only)
        manifest = ExtensionManifest(extension_dir / "extension.yml")

        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_claude(
            manifest,
            extension_dir,
            project_dir
        )

        assert len(registered) == 1
        assert "speckit.test-ext.hello" in registered

        # Check command file was created
        cmd_file = claude_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert cmd_file.exists()

        content = cmd_file.read_text()
        assert "description: Test hello command" in content
        assert "test-ext" in content

    def test_register_commands_handles_bom_prefixed_frontmatter(
        self, extension_dir, project_dir
    ):
        """A BOM-prefixed command keeps its metadata when registered."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        source_file = extension_dir / "commands" / "hello.md"
        source_file.write_text(
            "\ufeff---\ndescription: BOM command\n---\n\n# Command body\n",
            encoding="utf-8",
        )
        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = AgentCommandRegistrar()

        registered = registrar.register_commands(
            "claude",
            manifest.commands,
            manifest.id,
            extension_dir,
            project_dir,
            extension_id=manifest.id,
            author=manifest.data["extension"].get("author"),
            version=manifest.version,
        )

        assert registered == ["speckit.test-ext.hello"]
        output_file = (
            project_dir
            / ".claude"
            / "skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        )
        output = output_file.read_text(encoding="utf-8")
        rendered_frontmatter, _ = registrar.parse_frontmatter(output)
        assert rendered_frontmatter["description"] == "BOM command"
        assert "\ufeff" not in output

    def test_command_with_aliases(self, project_dir, temp_dir):
        """Test registering a command with aliases."""
        import yaml

        # Create extension with command alias
        ext_dir = temp_dir / "ext-alias"
        ext_dir.mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-alias",
                "name": "Extension with Alias",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {
                "speckit_version": ">=0.1.0",
            },
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-alias.cmd",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.ext-alias.shortcut"],
                    }
                ]
            },
        }

        with open(ext_dir / "extension.yml", 'w') as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\n\nTest")

        claude_dir = project_dir / ".claude" / "skills"
        claude_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_claude(manifest, ext_dir, project_dir)

        assert len(registered) == 2
        assert "speckit.ext-alias.cmd" in registered
        assert "speckit.ext-alias.shortcut" in registered
        assert (claude_dir / "speckit-ext-alias-cmd" / "SKILL.md").exists()
        assert (claude_dir / "speckit-ext-alias-shortcut" / "SKILL.md").exists()

    def test_unregister_commands_for_codex_skills_uses_mapped_names(self, project_dir):
        """Codex skill cleanup should use the same mapped names as registration."""
        skills_dir = project_dir / ".agents" / "skills"
        (skills_dir / "speckit-specify").mkdir(parents=True)
        (skills_dir / "speckit-specify" / "SKILL.md").write_text("body")
        (skills_dir / "speckit-shortcut").mkdir(parents=True)
        (skills_dir / "speckit-shortcut" / "SKILL.md").write_text("body")

        registrar = CommandRegistrar()
        registrar.unregister_commands(
            {"codex": ["speckit.specify", "speckit.shortcut"]},
            project_dir,
        )

        assert not (skills_dir / "speckit-specify" / "SKILL.md").exists()
        assert not (skills_dir / "speckit-shortcut" / "SKILL.md").exists()

    def test_unregister_commands_handles_legacy_dot_notated_files(self, project_dir):
        """Unregister should clean up both legacy dot-notated and new hyphenated files."""
        # 1. Mock an agent that uses hyphenated/formatted names (e.g. Cline)
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar
        registrar = AgentCommandRegistrar()

        # We'll use "cline" since it has format_name
        assert "cline" in registrar.AGENT_CONFIGS
        cline_config = registrar.AGENT_CONFIGS["cline"]
        cline_dir = project_dir / cline_config["dir"]
        cline_dir.mkdir(parents=True, exist_ok=True)

        # 2. Create both legacy and new files
        # Command name: speckit.git.commit
        # Formatted name: speckit-git-commit
        cmd_name = "speckit.git.commit"
        formatted_name = "speckit-git-commit"

        legacy_file = cline_dir / f"{cmd_name}.md"
        formatted_file = cline_dir / f"{formatted_name}.md"

        legacy_file.write_text("legacy body")
        formatted_file.write_text("formatted body")

        assert legacy_file.exists()
        assert formatted_file.exists()

        # 3. Call unregister
        registrar.unregister_commands({"cline": [cmd_name]}, project_dir)

        # 4. Verify both are gone
        assert not legacy_file.exists(), "Legacy dot-notated file should be removed"
        assert (
            not formatted_file.exists()
        ), "Formatted hyphenated file should be removed"

    def test_register_commands_for_all_agents_distinguishes_codex_from_amp(self, extension_dir, project_dir):
        """A Codex project under .agents/skills should not implicitly activate Amp."""
        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_all_agents(manifest, extension_dir, project_dir)

        assert "codex" in registered
        assert "amp" not in registered
        assert not (project_dir / ".agents" / "commands").exists()

    def test_codex_skill_registration_writes_skill_frontmatter(self, extension_dir, project_dir):
        """Codex SKILL.md output should use skills-oriented frontmatter."""
        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, extension_dir, project_dir)

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        assert skill_file.exists()

        content = skill_file.read_text()
        assert "name: speckit-test-ext-hello" in content
        assert "description: Test hello command" in content
        assert "compatibility:" in content
        assert "metadata:" in content
        assert "source: test-ext:commands/hello.md" in content
        assert "<!-- Extension:" not in content

    def test_codex_skill_registration_uses_dollar_command_refs(
        self, extension_dir, project_dir
    ):
        """Codex extension skills use the native dollar invocation prefix."""
        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)
        command = extension_dir / "commands" / "hello.md"
        command.write_text(
            "---\ndescription: Test hello command\n---\n\nRun __SPECKIT_COMMAND_PLAN__.",
            encoding="utf-8",
        )

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "codex", manifest, extension_dir, project_dir
        )

        skill_file = skills_dir / "speckit-test-ext-hello" / "SKILL.md"
        content = skill_file.read_text(encoding="utf-8")
        assert "$speckit-plan" in content
        assert "/speckit-plan" not in content

    def test_codex_skill_registration_resolves_script_placeholders(self, project_dir, temp_dir):
        """Codex SKILL.md overrides should resolve script placeholders."""
        import yaml

        ext_dir = temp_dir / "ext-scripted"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-scripted",
                "name": "Scripted Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-scripted.plan",
                        "file": "commands/plan.md",
                        "description": "Scripted command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "plan.md").write_text(
            """---
description: "Scripted command"
scripts:
  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"
  ps: ../../scripts/powershell/setup-plan.ps1 -Json
---

Run {SCRIPT}
Agent __AGENT__
"""
        )

        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text('{"ai":"codex","ai_skills":true,"script":"sh"}')

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        skill_file = skills_dir / "speckit-ext-scripted-plan" / "SKILL.md"
        assert skill_file.exists()

        content = skill_file.read_text()
        assert "{SCRIPT}" not in content
        assert "__AGENT__" not in content
        assert "{ARGS}" not in content
        assert '.specify/scripts/bash/setup-plan.sh --json "$ARGUMENTS"' in content

    def test_command_mode_registration_strips_scripts_key(self, project_dir, temp_dir):
        """Extension commands rendered in command mode (non-SKILL.md agents)
        must not leak the build-time ``scripts:`` key into agent-facing
        frontmatter, matching the core template render (#4554)."""
        import yaml

        ext_dir = temp_dir / "ext-scripted-commands"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-scripted-commands",
                "name": "Scripted Commands Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-scripted-commands.plan",
                        "file": "commands/plan.md",
                        "description": "Scripted command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "plan.md").write_text(
            "---\n"
            "description: Scripted command\n"
            "scripts:\n"
            '  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"\n'
            "  ps: ../../scripts/powershell/setup-plan.ps1 -Json\n"
            "---\n\n"
            "Run {SCRIPT}\n"
        )

        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text('{"ai":"copilot","script":"sh"}')

        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("copilot", manifest, ext_dir, project_dir)

        command_file = agents_dir / "speckit.ext-scripted-commands.plan.agent.md"
        assert command_file.exists()

        content = command_file.read_text()
        assert "{SCRIPT}" not in content
        assert '.specify/scripts/bash/setup-plan.sh --json "$ARGUMENTS"' in content
        assert "scripts:" not in content
        assert "sh:" not in content

    @pytest.mark.parametrize("agent_name,skills_path", [
        ("codex", ".agents/skills"),
        ("kimi", ".kimi-code/skills"),
        ("claude", ".claude/skills"),
        ("cursor-agent", ".cursor/skills"),
        ("trae", ".trae/skills"),
        ("agy", ".agents/skills"),
    ])
    def test_all_skill_agents_register_commands_with_resolved_placeholders(
        self, project_dir, temp_dir, agent_name, skills_path
    ):
        """All SKILL.md agents must produce fully resolved SKILL.md files when commands are registered."""
        import yaml

        ext_dir = temp_dir / f"ext-{agent_name}"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": f"ext-{agent_name}",
                "name": "Scripted Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": f"speckit.ext-{agent_name}.run",
                        "file": "commands/run.md",
                        "description": "Scripted command",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "run.md").write_text(
            "---\n"
            "description: Scripted command\n"
            "scripts:\n"
            '  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"\n'
            "---\n\n"
            "Run {SCRIPT}\n"
            "Agent is __AGENT__.\n"
        )

        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(f'{{"ai":"{agent_name}","script":"sh"}}')

        skills_dir = project_dir
        for part in skills_path.split("/"):
            skills_dir = skills_dir / part
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(agent_name, manifest, ext_dir, project_dir)

        skill_dir_name = f"speckit-ext-{agent_name}-run"
        skill_file = skills_dir / skill_dir_name / "SKILL.md"
        assert skill_file.exists(), f"SKILL.md not created for {agent_name}"

        content = skill_file.read_text()
        assert "{SCRIPT}" not in content, f"{{SCRIPT}} not resolved for {agent_name}"
        assert "__AGENT__" not in content, f"__AGENT__ not resolved for {agent_name}"
        assert "{ARGS}" not in content, f"{{ARGS}} not resolved for {agent_name}"
        assert '.specify/scripts/bash/setup-plan.sh' in content

    def test_codex_skill_alias_frontmatter_matches_alias_name(self, project_dir, temp_dir):
        """Codex alias skills should render their own matching `name:` frontmatter."""
        import yaml

        ext_dir = temp_dir / "ext-alias-skill"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-alias-skill",
                "name": "Alias Skill Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-alias-skill.cmd",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.ext-alias-skill.shortcut"],
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Alias skill\n---\n\nBody\n")

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        primary = skills_dir / "speckit-ext-alias-skill-cmd" / "SKILL.md"
        alias = skills_dir / "speckit-ext-alias-skill-shortcut" / "SKILL.md"

        assert primary.exists()
        assert alias.exists()
        assert "name: speckit-ext-alias-skill-cmd" in primary.read_text()
        assert "name: speckit-ext-alias-skill-shortcut" in alias.read_text()

    def test_codex_skill_registration_uses_fallback_script_variant_without_init_options(
        self, project_dir, temp_dir
    ):
        """Codex placeholder substitution should still work without init-options.json."""
        import yaml

        ext_dir = temp_dir / "ext-script-fallback"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-script-fallback",
                "name": "Script fallback",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-script-fallback.plan",
                        "file": "commands/plan.md",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "plan.md").write_text(
            """---
description: "Fallback scripted command"
scripts:
  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"
  ps: ../../scripts/powershell/setup-plan.ps1 -Json
---

Run {SCRIPT}
"""
        )

        # Intentionally do NOT create .specify/init-options.json
        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        skill_file = skills_dir / "speckit-ext-script-fallback-plan" / "SKILL.md"
        assert skill_file.exists()

        content = skill_file.read_text()
        assert "{SCRIPT}" not in content
        if platform.system().lower().startswith("win"):
            assert ".specify/scripts/powershell/setup-plan.ps1 -Json" in content
        else:
            assert '.specify/scripts/bash/setup-plan.sh --json "$ARGUMENTS"' in content

    def test_codex_skill_registration_handles_non_dict_init_options(
        self, project_dir, temp_dir
    ):
        """Non-dict init-options payloads should not crash skill placeholder resolution."""
        import yaml

        ext_dir = temp_dir / "ext-script-list-init"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-script-list-init",
                "name": "List init options",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-script-list-init.plan",
                        "file": "commands/plan.md",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "plan.md").write_text(
            """---
description: "List init scripted command"
scripts:
  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"
---

Run {SCRIPT}
"""
        )

        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text("[]")

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        content = (skills_dir / "speckit-ext-script-list-init-plan" / "SKILL.md").read_text()
        assert '.specify/scripts/bash/setup-plan.sh --json "$ARGUMENTS"' in content

    def test_codex_skill_registration_fallback_prefers_powershell_on_windows(
        self, project_dir, temp_dir, monkeypatch
    ):
        """Without init metadata, Windows fallback should prefer ps scripts over sh."""
        import yaml

        monkeypatch.setattr(
            "specify_cli.integrations.base.platform.system", lambda: "Windows"
        )

        ext_dir = temp_dir / "ext-script-windows-fallback"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-script-windows-fallback",
                "name": "Script fallback windows",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-script-windows-fallback.plan",
                        "file": "commands/plan.md",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "plan.md").write_text(
            """---
description: "Windows fallback scripted command"
scripts:
  sh: ../../scripts/bash/setup-plan.sh --json "{ARGS}"
  ps: ../../scripts/powershell/setup-plan.ps1 -Json
---

Run {SCRIPT}
"""
        )

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        skill_file = skills_dir / "speckit-ext-script-windows-fallback-plan" / "SKILL.md"
        assert skill_file.exists()

        content = skill_file.read_text()
        assert ".specify/scripts/powershell/setup-plan.ps1 -Json" in content
        assert ".specify/scripts/bash/setup-plan.sh" not in content

    @staticmethod
    def _make_subdir_extension(temp_dir, ext_id="echelon", aliases=None):
        """Create an extension whose command body references bundled subdirs."""
        import yaml

        ext_dir = temp_dir / ext_id
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()
        (ext_dir / "agents" / "control").mkdir(parents=True)
        (ext_dir / "knowledge-base").mkdir()
        (ext_dir / "templates").mkdir()
        (ext_dir / "specs" / "001-internal").mkdir(parents=True)

        command = {
            "name": f"speckit.{ext_id}.run",
            "file": "commands/run.md",
            "description": "Run",
        }
        if aliases:
            command["aliases"] = aliases
        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": ext_id,
                "name": "Echelon",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {"commands": [command]},
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands" / "run.md").write_text(
            "---\ndescription: Run\n---\n\n"
            "Read agents/control/commander.md for instructions.\n"
            "Load knowledge-base/agent-scores.yaml for calibration.\n"
            "Use templates/kill-report.md as output format.\n"
            "Artifacts go to specs/001-internal/plan.md.\n"
            "See commands/run.md for the source.\n"
        )
        return ext_dir

    def test_codex_skill_registration_rewrites_extension_subdir_paths(
        self, project_dir, temp_dir
    ):
        """Extension-relative subdir refs must point at the installed location."""
        ext_dir = self._make_subdir_extension(temp_dir)

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        content = (skills_dir / "speckit-echelon-run" / "SKILL.md").read_text()
        assert ".specify/extensions/echelon/agents/control/commander.md" in content
        assert ".specify/extensions/echelon/knowledge-base/agent-scores.yaml" in content
        assert ".specify/extensions/echelon/templates/kill-report.md" in content
        assert "Read agents/" not in content
        # specs/ refs point at the user's project artifacts, never the extension
        assert "to specs/001-internal/plan.md" in content
        assert ".specify/extensions/echelon/specs/" not in content
        # commands/ refs are slash-command sources, not runtime reads
        assert "See commands/run.md" in content

    def test_skill_registration_rewrites_extension_subdir_paths_in_aliases(
        self, project_dir, temp_dir
    ):
        """Alias skills reuse the rewritten body."""
        ext_dir = self._make_subdir_extension(
            temp_dir, ext_id="ext-alias-paths", aliases=["speckit.ext-alias-paths.go"]
        )

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        alias_content = (
            skills_dir / "speckit-ext-alias-paths-go" / "SKILL.md"
        ).read_text()
        assert (
            ".specify/extensions/ext-alias-paths/agents/control/commander.md"
            in alias_content
        )
        assert "Read agents/" not in alias_content

    def test_markdown_registration_rewrites_extension_subdir_paths(
        self, project_dir, temp_dir
    ):
        """Markdown-format agents get the same rewrite via the shared path."""
        ext_dir = self._make_subdir_extension(temp_dir, ext_id="ext-md-paths")

        amp_dir = project_dir / ".agents" / "commands"
        amp_dir.mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent("amp", manifest, ext_dir, project_dir)

        content = (amp_dir / "speckit.ext-md-paths.run.md").read_text()
        assert ".specify/extensions/ext-md-paths/agents/control/commander.md" in content
        assert "Read agents/" not in content

    def test_rewrite_extension_paths_only_rewrites_existing_subdirs(self, temp_dir):
        """Only directories present in the extension are rewritten."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        ext_dir = temp_dir / "ext-existing"
        (ext_dir / "agents").mkdir(parents=True)
        (ext_dir / ".hidden").mkdir()

        text = (
            "Read agents/one.md then knowledge-base/two.md.\n"
            "Also ./agents/three.md but not /agents/abs.md.\n"
            "Keep .hidden/secret.md alone.\n"
        )
        rewritten = AgentCommandRegistrar.rewrite_extension_paths(
            text, "ext-existing", ext_dir
        )

        assert ".specify/extensions/ext-existing/agents/one.md" in rewritten
        assert "Also .specify/extensions/ext-existing/agents/three.md" in rewritten
        # absolute paths keep their meaning
        assert "not /agents/abs.md" in rewritten
        # knowledge-base/ does not exist in this extension: left untouched
        assert "then knowledge-base/two.md" in rewritten
        assert ".hidden/secret.md" in rewritten
        assert ".specify/extensions/ext-existing/.hidden/" not in rewritten

    def test_rewrite_extension_paths_handles_regex_special_replacement_text(
        self, temp_dir
    ):
        """subdir/extension_id containing regex-replacement-special characters
        (e.g. backslash / group references) must not raise or be misinterpreted
        by re.sub's replacement template (#2101).

        The subdir name uses brackets rather than a backslash: on Windows,
        "\\" is a path separator, so a subdir literally named "assets\\q"
        would create nested directories "assets/q" instead of a single
        directory, and iterdir() would then only discover "assets" - never
        exercising the intended replacement text. extension_id isn't used to
        create a directory, so it's free to contain a real backslash/"\\1"
        to verify the callable replacement treats it literally.
        """
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        ext_dir = temp_dir / "ext-backslash"
        weird_subdir = "assets[q]"
        (ext_dir / weird_subdir).mkdir(parents=True)
        # sanity-check the cross-platform assumption above
        assert [p.name for p in ext_dir.iterdir()] == [weird_subdir]

        text = f"Read {weird_subdir}/file.md but not /{weird_subdir}/abs.md.\n"
        rewritten = AgentCommandRegistrar.rewrite_extension_paths(
            text, "ext\\1", ext_dir
        )

        assert f".specify/extensions/ext\\1/{weird_subdir}/file.md" in rewritten
        # absolute paths are still left untouched
        assert f"/{weird_subdir}/abs.md" in rewritten

    def test_rewrite_extension_paths_missing_dir_returns_text(self, temp_dir):
        """A missing extension directory leaves the text unchanged."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        text = "Read agents/one.md."
        assert (
            AgentCommandRegistrar.rewrite_extension_paths(
                text, "gone", temp_dir / "does-not-exist"
            )
            == text
        )

    def test_register_commands_for_copilot(self, extension_dir, project_dir):
        """Test registering commands for Copilot agent with .agent.md extension."""
        # Create .github/agents directory (Copilot project)
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")

        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_agent(
            "copilot", manifest, extension_dir, project_dir
        )

        assert len(registered) == 1
        assert "speckit.test-ext.hello" in registered

        # Verify command file uses .agent.md extension
        cmd_file = agents_dir / "speckit.test-ext.hello.agent.md"
        assert cmd_file.exists()

        # Verify NO plain .md file was created
        plain_md_file = agents_dir / "speckit.test-ext.hello.md"
        assert not plain_md_file.exists()

        content = cmd_file.read_text()
        assert "description: Test hello command" in content
        assert "test-ext" in content

    def test_dev_register_commands_symlinks_rendered_copilot_agent(
        self, extension_dir, project_dir, temp_dir
    ):
        """Dev-mode registration should symlink agent files to rendered outputs."""
        if not can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_agent(
            "copilot",
            manifest,
            extension_dir,
            project_dir,
            link_outputs=True,
        )

        assert registered == ["speckit.test-ext.hello"]

        cmd_file = agents_dir / "speckit.test-ext.hello.agent.md"
        assert cmd_file.is_symlink()

        target = cmd_file.resolve()
        assert ".specify-dev" in target.parts
        assert target.is_file()
        assert "Extension: test-ext" in cmd_file.read_text(encoding="utf-8")

    def test_dev_register_commands_replaces_codex_dev_symlink(
        self, extension_dir, project_dir, temp_dir
    ):
        """Codex dev registration should replace prior symlinks with real files."""
        if not can_create_symlink(temp_dir):
            pytest.skip("Current platform/user cannot create symlinks")

        skill_file = (
            project_dir
            / ".agents"
            / "skills"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        )
        skill_file.parent.mkdir(parents=True)
        cache_file = (
            extension_dir
            / ".specify-dev"
            / "agent-commands"
            / "codex"
            / "speckit-test-ext-hello"
            / "SKILL.md"
        )
        cache_file.parent.mkdir(parents=True)
        cache_file.write_text("old linked content", encoding="utf-8")
        os.symlink(os.path.relpath(cache_file, skill_file.parent), skill_file)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "codex",
            manifest,
            extension_dir,
            project_dir,
            link_outputs=True,
        )

        assert skill_file.exists()
        assert not skill_file.is_symlink()
        assert "name: speckit-test-ext-hello" in skill_file.read_text(
            encoding="utf-8"
        )
        assert cache_file.read_text(encoding="utf-8") == "old linked content"

    def test_dev_register_commands_falls_back_to_copy_when_symlink_fails(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Dev-mode registration stays functional when symlinks are unavailable."""
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        def raise_symlink_error(target, link):
            raise OSError("symlink unavailable")

        monkeypatch.setattr("specify_cli.agents.os.symlink", raise_symlink_error)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "copilot",
            manifest,
            extension_dir,
            project_dir,
            link_outputs=True,
        )

        cmd_file = agents_dir / "speckit.test-ext.hello.agent.md"
        assert cmd_file.exists()
        assert not cmd_file.is_symlink()
        assert "Extension: test-ext" in cmd_file.read_text(encoding="utf-8")
        assert (
            extension_dir
            / ".specify-dev"
            / "agent-commands"
            / "copilot"
            / "speckit.test-ext.hello.agent.md"
        ).exists()

    def test_dev_register_commands_falls_back_to_copy_when_relpath_fails(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Dev-mode registration stays functional across Windows drive roots."""
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        def raise_relpath_error(path, start=None):
            raise ValueError("path is on mount 'D:', start on mount 'C:'")

        monkeypatch.setattr("specify_cli.agents.os.path.relpath", raise_relpath_error)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "copilot",
            manifest,
            extension_dir,
            project_dir,
            link_outputs=True,
        )

        cmd_file = agents_dir / "speckit.test-ext.hello.agent.md"
        assert cmd_file.exists()
        assert not cmd_file.is_symlink()
        assert "Extension: test-ext" in cmd_file.read_text(encoding="utf-8")
        assert (
            extension_dir
            / ".specify-dev"
            / "agent-commands"
            / "copilot"
            / "speckit.test-ext.hello.agent.md"
        ).exists()

    def test_dev_register_commands_falls_back_to_copy_when_cache_write_fails(
        self, extension_dir, project_dir, monkeypatch
    ):
        """Dev-mode registration stays functional when the dev cache is unwritable."""
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)
        original_write_text = Path.write_text

        def raise_cache_write_error(path, *args, **kwargs):
            if ".specify-dev" in path.parts:
                raise OSError("cache is not writable")
            return original_write_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", raise_cache_write_error)

        manifest = ExtensionManifest(extension_dir / "extension.yml")
        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "copilot",
            manifest,
            extension_dir,
            project_dir,
            link_outputs=True,
        )

        cmd_file = agents_dir / "speckit.test-ext.hello.agent.md"
        assert cmd_file.exists()
        assert not cmd_file.is_symlink()
        assert "Extension: test-ext" in cmd_file.read_text(encoding="utf-8")
        assert not (
            extension_dir
            / ".specify-dev"
            / "agent-commands"
            / "copilot"
            / "speckit.test-ext.hello.agent.md"
        ).exists()

    def test_dev_register_commands_rejects_cache_path_traversal(self, temp_dir):
        """Dev-mode cache writes must stay inside the agent cache root."""
        from specify_cli.agents import CommandRegistrar as AgentCommandRegistrar

        source_dir = temp_dir / "extension"
        source_dir.mkdir()
        commands_dir = temp_dir / "commands"
        commands_dir.mkdir()

        with pytest.raises(ValueError, match="escapes directory"):
            AgentCommandRegistrar._write_registered_output(
                commands_dir / "safe.md",
                "content",
                source_dir,
                "copilot",
                "../escaped",
                ".md",
                True,
            )

        assert not (
            source_dir
            / ".specify-dev"
            / "agent-commands"
            / "escaped.md"
        ).exists()

    def test_copilot_companion_prompt_created(self, extension_dir, project_dir):
        """Test that companion .prompt.md files are created in .github/prompts/."""
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")

        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "copilot", manifest, extension_dir, project_dir
        )

        # Verify companion .prompt.md file exists
        prompt_file = project_dir / ".github" / "prompts" / "speckit.test-ext.hello.prompt.md"
        assert prompt_file.exists()

        # Verify content has correct agent frontmatter
        content = prompt_file.read_text()
        assert content == "---\nagent: speckit.test-ext.hello\n---\n"

    def test_copilot_aliases_get_companion_prompts(self, project_dir, temp_dir):
        """Test that aliases also get companion .prompt.md files for Copilot."""
        import yaml

        ext_dir = temp_dir / "ext-alias-copilot"
        ext_dir.mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "ext-alias-copilot",
                "name": "Extension with Alias",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.ext-alias-copilot.cmd",
                        "file": "commands/cmd.md",
                        "aliases": ["speckit.ext-alias-copilot.shortcut"],
                    }
                ]
            },
        }

        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)

        (ext_dir / "commands").mkdir()
        (ext_dir / "commands" / "cmd.md").write_text(
            "---\ndescription: Test\n---\n\nTest"
        )

        # Set up Copilot project
        (project_dir / ".github" / "agents").mkdir(parents=True)

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar = CommandRegistrar()
        registered = registrar.register_commands_for_agent(
            "copilot", manifest, ext_dir, project_dir
        )

        assert len(registered) == 2

        # Both primary and alias get companion .prompt.md
        prompts_dir = project_dir / ".github" / "prompts"
        assert (prompts_dir / "speckit.ext-alias-copilot.cmd.prompt.md").exists()
        assert (prompts_dir / "speckit.ext-alias-copilot.shortcut.prompt.md").exists()

    def test_non_copilot_agent_no_companion_file(self, extension_dir, project_dir):
        """Test that non-copilot agents do NOT create .prompt.md files."""
        claude_dir = project_dir / ".claude" / "skills"
        claude_dir.mkdir(parents=True)

        manifest = ExtensionManifest(extension_dir / "extension.yml")

        registrar = CommandRegistrar()
        registrar.register_commands_for_agent(
            "claude", manifest, extension_dir, project_dir
        )

        # No .github/prompts directory should exist
        prompts_dir = project_dir / ".github" / "prompts"
        assert not prompts_dir.exists()

    def test_unregister_skill_removes_parent_directory(self, project_dir, temp_dir):
        """Unregistering a SKILL.md command should remove the empty parent subdirectory."""
        import yaml

        ext_dir = temp_dir / "cleanup-ext"
        ext_dir.mkdir()
        (ext_dir / "commands").mkdir()

        manifest_data = {
            "schema_version": "1.0",
            "extension": {
                "id": "cleanup-ext",
                "name": "Cleanup Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.cleanup-ext.run",
                        "file": "commands/run.md",
                        "description": "Run",
                    }
                ]
            },
        }
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(manifest_data, f)
        (ext_dir / "commands" / "run.md").write_text("---\ndescription: Run\n---\n\nBody")

        skills_dir = project_dir / ".agents" / "skills"
        skills_dir.mkdir(parents=True)

        registrar = CommandRegistrar()
        from specify_cli.extensions import ExtensionManifest
        manifest = ExtensionManifest(ext_dir / "extension.yml")
        registrar.register_commands_for_agent("codex", manifest, ext_dir, project_dir)

        skill_subdir = skills_dir / "speckit-cleanup-ext-run"
        assert skill_subdir.exists(), "Skill subdirectory should exist after registration"
        assert (skill_subdir / "SKILL.md").exists()

        registrar.unregister_commands({"codex": ["speckit.cleanup-ext.run"]}, project_dir)

        assert not (skill_subdir / "SKILL.md").exists(), "SKILL.md should be removed"
        assert not skill_subdir.exists(), "Empty parent subdirectory should be removed"


# ===== Utility Function Tests =====

class TestVersionSatisfies:
    """Test version_satisfies utility function."""

    def test_version_satisfies_simple(self):
        """Test simple version comparison."""
        assert version_satisfies("1.0.0", ">=1.0.0")
        assert version_satisfies("1.0.1", ">=1.0.0")
        assert not version_satisfies("0.9.9", ">=1.0.0")

    def test_version_satisfies_range(self):
        """Test version range."""
        assert version_satisfies("1.5.0", ">=1.0.0,<2.0.0")
        assert not version_satisfies("2.0.0", ">=1.0.0,<2.0.0")
        assert not version_satisfies("0.9.0", ">=1.0.0,<2.0.0")

    def test_version_satisfies_complex(self):
        """Test complex version specifier."""
        assert version_satisfies("1.0.5", ">=1.0.0,!=1.0.3")
        assert not version_satisfies("1.0.3", ">=1.0.0,!=1.0.3")

    def test_version_satisfies_prerelease(self):
        """Prerelease builds should satisfy compatible lower bounds, but not higher bounds."""
        assert version_satisfies("0.8.8.dev0", ">=0.2.0")
        assert not version_satisfies("0.2.0.dev0", ">=0.2.0")
        assert not version_satisfies("0.8.7.dev1", ">=0.8.8")

    def test_version_satisfies_invalid(self):
        """Test invalid version strings."""
        assert not version_satisfies("invalid", ">=1.0.0")
        assert not version_satisfies("1.0.0", "invalid specifier")


# ===== Integration Tests =====

class TestIntegration:
    """Integration tests for complete workflows."""

    def test_full_install_and_remove_workflow(self, extension_dir, project_dir):
        """Test complete installation and removal workflow."""
        # Create Claude directory
        (project_dir / ".claude" / "skills").mkdir(parents=True)

        manager = ExtensionManager(project_dir)

        # Install
        manager.install_from_directory(
            extension_dir,
            "0.1.0",
            register_commands=True
        )

        # Verify installation
        assert manager.registry.is_installed("test-ext")
        installed = manager.list_installed()
        assert len(installed) == 1
        assert installed[0]["id"] == "test-ext"

        # Verify command registered
        cmd_file = project_dir / ".claude" / "skills" / "speckit-test-ext-hello" / "SKILL.md"
        assert cmd_file.exists()

        # Verify registry has registered commands (now a dict keyed by agent)
        metadata = manager.registry.get("test-ext")
        registered_commands = metadata["registered_commands"]
        # Check that the command is registered for at least one agent
        assert any(
            "speckit.test-ext.hello" in cmds
            for cmds in registered_commands.values()
        )

        # Remove
        result = manager.remove("test-ext")
        assert result is True

        # Verify removal
        assert not manager.registry.is_installed("test-ext")
        assert not cmd_file.exists()
        assert len(manager.list_installed()) == 0

    def test_copilot_cleanup_removes_prompt_files(self, extension_dir, project_dir):
        """Test that removing a Copilot extension also removes .prompt.md files."""
        agents_dir = project_dir / ".github" / "agents"
        agents_dir.mkdir(parents=True)

        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=True)

        # Verify copilot was detected and registered
        metadata = manager.registry.get("test-ext")
        assert "copilot" in metadata["registered_commands"]

        # Verify files exist before cleanup
        agent_file = agents_dir / "speckit.test-ext.hello.agent.md"
        prompt_file = project_dir / ".github" / "prompts" / "speckit.test-ext.hello.prompt.md"
        assert agent_file.exists()
        assert prompt_file.exists()

        # Use the extension manager to remove — exercises the copilot prompt cleanup code
        result = manager.remove("test-ext")
        assert result is True

        assert not agent_file.exists()
        assert not prompt_file.exists()

    def test_multiple_extensions(self, temp_dir, project_dir):
        """Test installing multiple extensions."""
        import yaml

        # Create two extensions
        for i in range(1, 3):
            ext_dir = temp_dir / f"ext{i}"
            ext_dir.mkdir()

            manifest_data = {
                "schema_version": "1.0",
                "extension": {
                    "id": f"ext{i}",
                    "name": f"Extension {i}",
                    "version": "1.0.0",
                    "description": f"Extension {i}",
                },
                "requires": {"speckit_version": ">=0.1.0"},
                "provides": {
                    "commands": [
                        {
                            "name": f"speckit.ext{i}.cmd",
                            "file": "commands/cmd.md",
                        }
                    ]
                },
            }

            with open(ext_dir / "extension.yml", 'w') as f:
                yaml.dump(manifest_data, f)

            (ext_dir / "commands").mkdir()
            (ext_dir / "commands" / "cmd.md").write_text("---\ndescription: Test\n---\nTest")

        manager = ExtensionManager(project_dir)

        # Install both
        manager.install_from_directory(temp_dir / "ext1", "0.1.0", register_commands=False)
        manager.install_from_directory(temp_dir / "ext2", "0.1.0", register_commands=False)

        # Verify both installed
        installed = manager.list_installed()
        assert len(installed) == 2
        assert {ext["id"] for ext in installed} == {"ext1", "ext2"}

        # Remove first
        manager.remove("ext1")

        # Verify only second remains
        installed = manager.list_installed()
        assert len(installed) == 1
        assert installed[0]["id"] == "ext2"


# ===== Extension Catalog Tests =====


class TestExtensionCatalog:
    """Test extension catalog functionality."""

    def test_catalog_initialization(self, temp_dir):
        """Test catalog initialization."""
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        assert catalog.project_root == project_dir
        assert catalog.cache_dir == project_dir / ".specify" / "extensions" / ".cache"

    def test_cache_directory_creation(self, temp_dir):
        """Test catalog cache directory is created when fetching."""
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog data
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "test-ext": {
                    "name": "Test Extension",
                    "id": "test-ext",
                    "version": "1.0.0",
                    "description": "Test",
                }
            },
        }

        # Manually save to cache to test cache reading
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com/catalog.json",
                }
            )
        )

        # Should use cache
        result = catalog.fetch_catalog()
        assert result == catalog_data

    def test_cache_expiration(self, temp_dir):
        """Test that expired cache is not used."""
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        # Create expired cache
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog_data = {"schema_version": "1.0", "extensions": {}}
        catalog.cache_file.write_text(json.dumps(catalog_data))

        # Set cache time to 2 hours ago (expired)
        expired_time = datetime.now(timezone.utc).timestamp() - 7200
        expired_datetime = datetime.fromtimestamp(expired_time, tz=timezone.utc)
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": expired_datetime.isoformat(),
                    "catalog_url": "http://test.com/catalog.json",
                }
            )
        )

        # Cache should be invalid
        assert not catalog.is_cache_valid()

    def test_search_all_extensions(self, temp_dir):
        """Test searching all extensions without filters."""
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        # Use a single-catalog config so community extensions don't interfere
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira integration",
                    "author": "Stats Perform",
                    "tags": ["issue-tracking", "jira"],
                    "verified": True,
                },
                "linear": {
                    "name": "Linear Integration",
                    "id": "linear",
                    "version": "0.9.0",
                    "description": "Linear integration",
                    "author": "Community",
                    "tags": ["issue-tracking"],
                    "verified": False,
                },
            },
        }

        # Save to cache
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Search without filters
        results = catalog.search()
        assert len(results) == 2




    def test_search_by_query(self, temp_dir):
        """Test searching by query text."""
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        # Use a single-catalog config so community extensions don't interfere
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira issue tracking",
                    "tags": ["jira"],
                },
                "linear": {
                    "name": "Linear Integration",
                    "id": "linear",
                    "version": "1.0.0",
                    "description": "Linear project management",
                    "tags": ["linear"],
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Search for "jira"
        results = catalog.search(query="jira")
        assert len(results) == 1
        assert results[0]["id"] == "jira"

    def test_search_by_tag(self, temp_dir):
        """Test searching by tag."""
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        # Use a single-catalog config so community extensions don't interfere
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira",
                    "tags": ["issue-tracking", "jira"],
                },
                "linear": {
                    "name": "Linear",
                    "id": "linear",
                    "version": "1.0.0",
                    "description": "Linear",
                    "tags": ["issue-tracking", "linear"],
                },
                "github": {
                    "name": "GitHub",
                    "id": "github",
                    "version": "1.0.0",
                    "description": "GitHub",
                    "tags": ["vcs", "github"],
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Search by tag "issue-tracking"
        results = catalog.search(tag="issue-tracking")
        assert len(results) == 2
        assert {r["id"] for r in results} == {"jira", "linear"}

    def test_search_tolerates_non_string_tags(self, temp_dir):
        """Non-string catalog tags must not crash tag/query search.

        Catalog JSON is user-editable, so ``tags`` may contain non-strings
        (e.g. ``tags: [1, 2]``). The tag filter (``t.lower()``) and the query
        searchable-text ``" ".join(...)`` both assume strings; a numeric tag
        must be skipped rather than raising AttributeError/TypeError.
        """
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Mixed string / non-string tags, mirroring hand-edited catalog JSON.
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira",
                    "tags": ["issue-tracking", 1, 2],
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Tag filter: numeric tags skipped, string tag still matches.
        results = catalog.search(tag="issue-tracking")
        assert {r["id"] for r in results} == {"jira"}

        # Query search: numeric tags skipped, no crash, string fields match.
        results = catalog.search(query="jira")
        assert {r["id"] for r in results} == {"jira"}


    def test_search_tolerates_non_string_author_and_name(self, temp_dir):
        """Non-string catalog author/name must not crash author/query search.

        Catalog JSON is user-editable, so ``author`` and ``name`` may be
        non-strings. The author filter (``.lower()``) and the query
        searchable-text ``" ".join(...)`` both assume strings; a numeric
        value must be coerced rather than raising AttributeError/TypeError.
        """
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Numeric author/name, mirroring hand-edited catalog JSON.
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": 123,
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira",
                    "author": 456,
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Author filter: non-string author coerced, no AttributeError.
        results = catalog.search(author="456")
        assert {r["id"] for r in results} == {"jira"}

        # Query search: non-string name coerced into searchable text.
        results = catalog.search(query="123")
        assert {r["id"] for r in results} == {"jira"}

    def test_search_verified_only(self, temp_dir):
        """Test searching verified extensions only."""
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        # Use a single-catalog config so community extensions don't interfere
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira",
                    "verified": True,
                },
                "linear": {
                    "name": "Linear",
                    "id": "linear",
                    "version": "1.0.0",
                    "description": "Linear",
                    "verified": False,
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Search verified only
        results = catalog.search(verified_only=True)
        assert len(results) == 1
        assert results[0]["id"] == "jira"

    def test_get_extension_info(self, temp_dir):
        """Test getting specific extension info."""
        import yaml as yaml_module

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        # Use a single-catalog config so community extensions don't interfere
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "test-catalog",
                            "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                            "priority": 1,
                            "install_allowed": True,
                        }
                    ]
                },
                f,
            )

        catalog = ExtensionCatalog(project_dir)

        # Create mock catalog
        catalog_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira integration",
                    "author": "Stats Perform",
                },
            },
        }

        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": "http://test.com",
                }
            )
        )

        # Get extension info
        info = catalog.get_extension_info("jira")
        assert info is not None
        assert info["id"] == "jira"
        assert info["name"] == "Jira Integration"

        # Non-existent extension
        info = catalog.get_extension_info("nonexistent")
        assert info is None

    def test_clear_cache(self, temp_dir):
        """Test clearing catalog cache."""
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        # Create cache
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text("{}")
        catalog.cache_metadata_file.write_text("{}")

        assert catalog.cache_file.exists()
        assert catalog.cache_metadata_file.exists()

        # Clear cache
        catalog.clear_cache()

        assert not catalog.cache_file.exists()
        assert not catalog.cache_metadata_file.exists()

    # --- _make_request / GitHub auth ---

    def _make_catalog(self, temp_dir):
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        return ExtensionCatalog(project_dir)

    def _inject_github_config(self, monkeypatch, token_env="GH_TOKEN"):
        from tests.specify_cli.authentication.helpers import inject_github_config
        inject_github_config(monkeypatch, token_env)

    def test_make_request_no_token_no_auth_header(self, temp_dir, monkeypatch):
        """Without a token, requests carry no Authorization header."""
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://raw.githubusercontent.com/org/repo/main/catalog.json")
        assert "Authorization" not in req.headers

    def test_make_request_whitespace_only_github_token_ignored(self, temp_dir, monkeypatch):
        """A whitespace-only GITHUB_TOKEN is treated as unset."""
        monkeypatch.setenv("GITHUB_TOKEN", "   ")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://raw.githubusercontent.com/org/repo/main/catalog.json")
        assert "Authorization" not in req.headers

    def test_make_request_whitespace_github_token_falls_back_to_gh_token(self, temp_dir, monkeypatch):
        """When GITHUB_TOKEN is whitespace-only, GH_TOKEN is used as fallback."""
        monkeypatch.setenv("GITHUB_TOKEN", "   ")
        monkeypatch.setenv("GH_TOKEN", "ghp_fallback")
        self._inject_github_config(monkeypatch, token_env="GH_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://raw.githubusercontent.com/org/repo/main/catalog.json")
        assert req.get_header("Authorization") == "Bearer ghp_fallback"

    def test_make_request_github_token_added_for_raw_githubusercontent(self, temp_dir, monkeypatch):
        """GITHUB_TOKEN is attached for raw.githubusercontent.com URLs."""
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://raw.githubusercontent.com/org/repo/main/catalog.json")
        assert req.get_header("Authorization") == "Bearer ghp_testtoken"

    def test_make_request_gh_token_fallback(self, temp_dir, monkeypatch):
        """GH_TOKEN is used when GITHUB_TOKEN is absent."""
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setenv("GH_TOKEN", "ghp_ghtoken")
        self._inject_github_config(monkeypatch, token_env="GH_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://github.com/org/repo/releases/download/v1/ext.zip")
        assert req.get_header("Authorization") == "Bearer ghp_ghtoken"

    def test_make_request_gh_token_takes_precedence_over_github_token(self, temp_dir, monkeypatch):
        """When auth.json uses GH_TOKEN, that token is used regardless of GITHUB_TOKEN."""
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_secondary")
        monkeypatch.setenv("GH_TOKEN", "ghp_primary")
        self._inject_github_config(monkeypatch, token_env="GH_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://api.github.com/repos/org/repo")
        assert req.get_header("Authorization") == "Bearer ghp_primary"

    def test_make_request_no_auth_for_non_matching_host(self, temp_dir, monkeypatch):
        """Auth is NOT attached to hosts not listed in auth.json."""
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://internal.example.com/catalog.json")
        assert "Authorization" not in req.headers

    def test_make_request_no_auth_when_no_config(self, temp_dir, monkeypatch):
        """No auth header when no auth.json config exists."""
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://github.com/org/repo/releases/download/v1/ext.zip")
        assert "Authorization" not in req.headers

    def test_make_request_token_added_for_api_github_com(self, temp_dir, monkeypatch):
        """GITHUB_TOKEN is attached for api.github.com URLs."""
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://api.github.com/repos/org/repo/releases/assets/1")
        assert req.get_header("Authorization") == "Bearer ghp_testtoken"

    def test_make_request_token_added_for_codeload_github_com(self, temp_dir, monkeypatch):
        """GITHUB_TOKEN is attached for codeload.github.com URLs (GitHub archive redirects)."""
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)
        req = catalog._make_request("https://codeload.github.com/org/repo/zip/refs/tags/v1.0.0")
        assert req.get_header("Authorization") == "Bearer ghp_testtoken"

    def test_fetch_single_catalog_sends_auth_header(self, temp_dir, monkeypatch):
        """_fetch_single_catalog passes Authorization header when a provider is configured."""
        from unittest.mock import patch, MagicMock

        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)

        catalog_data = {"schema_version": "1.0", "extensions": {}}
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(catalog_data).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://raw.githubusercontent.com/org/repo/main/catalog.json"

        captured = {}
        mock_opener = MagicMock()

        def fake_open(req, timeout=None):
            captured["req"] = req
            return mock_response

        mock_opener.open.side_effect = fake_open

        entry = CatalogEntry(
            url="https://raw.githubusercontent.com/org/repo/main/catalog.json",
            name="private",
            priority=1,
            install_allowed=True,
        )

        with patch("specify_cli.authentication.http.urllib.request.build_opener", return_value=mock_opener):
            catalog._fetch_single_catalog(entry, force_refresh=True)

        assert captured["req"].get_header("Authorization") == "Bearer ghp_testtoken"

    def test_fetch_single_catalog_revalidates_redirected_url(self, temp_dir):
        """An HTTPS catalog URL that redirects to http:// must be rejected AFTER
        the redirect. _open_url follows redirects (auth stripped on downgrade),
        so without re-validating response.geturl() the http payload would still
        be fetched and trusted — and it supplies each extension's download_url +
        sha256, defeating sha256 verification. Parity with the
        integrations/presets/workflows catalog fetchers."""
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)

        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(
            {"schema_version": "1.0", "extensions": {}}
        ).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "http://evil.test/catalog.json"

        entry = CatalogEntry(
            url="https://good.example/catalog.json",
            name="c",
            priority=1,
            install_allowed=True,
        )
        with patch.object(catalog, "_open_url", return_value=mock_response):
            with pytest.raises(ExtensionError, match="HTTPS"):
                catalog._fetch_single_catalog(entry, force_refresh=True)

    def test_fetch_single_catalog_validates_every_redirect_hop(self, temp_dir):
        """A redirect_validator is passed to _open_url and rejects a non-HTTPS
        INTERMEDIATE hop — closing the https -> http -> attacker-https chain a
        terminal-URL-only check would miss."""
        catalog = self._make_catalog(temp_dir)
        captured = {}

        def fake_open(url, timeout=None, extra_headers=None, redirect_validator=None):
            captured["rv"] = redirect_validator
            redirect_validator("https://good.example/catalog.json", "http://evil.test/hop")
            raise AssertionError("redirect_validator should have raised")

        catalog._open_url = fake_open
        entry = CatalogEntry(
            url="https://good.example/catalog.json",
            name="c",
            priority=1,
            install_allowed=True,
        )
        with pytest.raises(ExtensionError, match="HTTPS"):
            catalog._fetch_single_catalog(entry, force_refresh=True)
        assert captured["rv"] is not None

    def test_fetch_catalog_legacy_revalidates_redirected_url(self, temp_dir):
        """The legacy single-catalog fetch_catalog() path also rejects an
        HTTPS -> http redirected payload (final geturl() check) — it previously
        parsed the body with no redirect check."""
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(
            {"schema_version": "1.0", "extensions": {}}
        ).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "http://evil.test/catalog.json"

        with patch.object(catalog, "_open_url", return_value=mock_response):
            with pytest.raises(ExtensionError, match="HTTPS"):
                catalog.fetch_catalog(force_refresh=True)

    def test_fetch_catalog_legacy_validates_every_redirect_hop(self, temp_dir):
        """The legacy fetch_catalog() path also validates every INTERMEDIATE hop
        (not just the terminal URL): it must supply a redirect_validator that
        rejects an insecure hop, so an https -> http -> https chain is caught."""
        catalog = self._make_catalog(temp_dir)
        captured = {}

        def fake_open(url, timeout=None, extra_headers=None, redirect_validator=None):
            captured["rv"] = redirect_validator
            redirect_validator(url, "http://evil.test/hop")
            raise AssertionError("redirect_validator should have raised")

        catalog._open_url = fake_open
        with pytest.raises(ExtensionError, match="HTTPS"):
            catalog.fetch_catalog(force_refresh=True)
        assert captured["rv"] is not None

    @pytest.mark.parametrize(
        "payload",
        [
            # Root is not a JSON object.
            [],
            "oops",
            42,
            None,
            # Root is fine but ``extensions`` is the wrong type.
            {"schema_version": "1.0", "extensions": []},
            {"schema_version": "1.0", "extensions": "oops"},
            {"schema_version": "1.0", "extensions": None},
            {"schema_version": "1.0", "extensions": 42},
        ],
    )
    def test_fetch_single_catalog_rejects_malformed_payload(self, temp_dir, payload):
        """Malformed catalog payloads raise ExtensionError, not AttributeError.

        Without this guard, a payload like ``{"extensions": []}`` would pass the
        key-presence check and then crash with ``AttributeError: 'list' object
        has no attribute 'items'`` deep inside ``_get_merged_extensions``. The
        sibling integration catalog reader already validates both the root
        object and the nested mapping (see ``integrations/catalog.py``); the
        extension catalog must stay consistent.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)

        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(payload).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        entry = CatalogEntry(
            url="https://example.com/catalog.json",
            name="default",
            priority=1,
            install_allowed=True,
        )

        with patch.object(catalog, "_open_url", return_value=mock_response):
            with pytest.raises(ExtensionError, match="Invalid catalog format"):
                catalog._fetch_single_catalog(entry, force_refresh=True)

    @pytest.mark.parametrize(
        "cached_payload",
        [
            [],
            "oops",
            42,
            None,
            {"schema_version": "1.0", "extensions": []},
            {"schema_version": "1.0", "extensions": "oops"},
            {"schema_version": "1.0", "extensions": None},
        ],
    )
    def test_fetch_single_catalog_rejects_malformed_cached_payload(
        self, temp_dir, cached_payload
    ):
        """A poisoned cache silently falls back to the network instead of
        crashing — cached payloads pass through the same shape validation
        as freshly-fetched ones.

        Without this, a cache poisoned by an older spec-kit version (or a
        manual edit, or an upstream that briefly served a bad payload
        before the network guards landed) would re-crash every invocation
        of ``_get_merged_extensions`` despite the cache being "valid" by
        age. The recovery contract is: if the cached payload fails
        validation, drop it and refetch — never propagate
        ``AttributeError`` to the caller.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)

        # Poison the default-URL cache. ``DEFAULT_CATALOG_URL`` is the
        # branch that goes through ``is_cache_valid()`` (the non-default
        # branch uses per-URL hashed cache files but the same code path
        # below).
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(cached_payload))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                }
            )
        )

        # Network refetch returns a valid payload so the recovery path
        # can complete.
        valid = {
            "schema_version": "1.0",
            "extensions": {"foo": {"name": "Foo", "version": "1.0.0"}},
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(valid).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        entry = CatalogEntry(
            url=ExtensionCatalog.DEFAULT_CATALOG_URL,
            name="default",
            priority=1,
            install_allowed=True,
        )

        with patch.object(catalog, "_open_url", return_value=mock_response):
            result = catalog._fetch_single_catalog(entry, force_refresh=False)

        # The poisoned cache was discarded and the network payload returned.
        assert result == valid

    @pytest.mark.parametrize(
        "payload",
        [
            # Root is not a JSON object.
            [],
            "oops",
            42,
            None,
            # Root is fine but ``extensions`` is the wrong type.
            {"schema_version": "1.0", "extensions": []},
            {"schema_version": "1.0", "extensions": "oops"},
            {"schema_version": "1.0", "extensions": None},
        ],
    )
    def test_fetch_catalog_rejects_malformed_payload(self, temp_dir, payload):
        """Legacy ``fetch_catalog`` reuses the same shape-validation helper.

        Before this change ``fetch_catalog`` only checked key presence — so
        a payload like ``42`` would crash with
        ``TypeError: argument of type 'int' is not iterable`` during the
        ``"schema_version" in catalog_data`` check, and an entry mapping
        of the wrong type would crash downstream. Reusing
        ``_validate_catalog_payload`` keeps the network-side behaviour of
        the legacy single-catalog method consistent with the multi-catalog
        ``_fetch_single_catalog`` path.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(payload).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        with patch.object(catalog, "_open_url", return_value=mock_response):
            with pytest.raises(ExtensionError, match="Invalid catalog format"):
                catalog.fetch_catalog(force_refresh=True)

    def test_fetch_catalog_recovers_from_unreadable_cache(self, temp_dir):
        """An unreadable / wrong-encoded cache file silently refetches.

        The cache contract is best-effort: a JSON-decode failure, an OS
        read failure (permissions / disk / handle limit), or an invalid
        text encoding on a cache file written by an older client must
        all fall through to the network fetch rather than crash the
        caller. Covers Copilot's review point that the previous
        ``except (json.JSONDecodeError,)`` was too narrow.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)
        # Write invalid UTF-8 bytes to the cache file so ``read_text``
        # raises ``UnicodeDecodeError`` (a subclass of ``UnicodeError``).
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_bytes(b"\xff\xfe\x00not-utf-8")
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                }
            ),
            encoding="utf-8",
        )

        valid = {
            "schema_version": "1.0",
            "extensions": {"foo": {"name": "Foo", "version": "1.0.0"}},
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(valid).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        with patch.object(catalog, "_open_url", return_value=mock_response):
            result = catalog.fetch_catalog(force_refresh=False)

        # Recovered via network rather than crashing on the unreadable cache.
        assert result == valid

    def test_fetch_catalog_recovers_from_unreadable_metadata(self, temp_dir):
        """A wrongly-encoded metadata file degrades to a cache miss.

        ``is_cache_valid`` is consulted *before* the cache payload is
        read; if the metadata file itself can't be decoded (e.g. it was
        written on a Windows host whose default codec isn't UTF-8) the
        validity check must return ``False`` rather than propagate
        ``UnicodeDecodeError``. Without that guard, a corrupted metadata
        file would crash every invocation instead of falling through to
        a network refetch.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text("{}", encoding="utf-8")
        # Bytes that are not valid UTF-8 — ``read_text(encoding="utf-8")``
        # will raise ``UnicodeDecodeError`` (subclass of ``UnicodeError``).
        catalog.cache_metadata_file.write_bytes(b"\xff\xfe\x00bad")

        # is_cache_valid must absorb the decode failure, not crash.
        assert catalog.is_cache_valid() is False

        valid = {
            "schema_version": "1.0",
            "extensions": {"foo": {"name": "Foo", "version": "1.0.0"}},
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(valid).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        with patch.object(catalog, "_open_url", return_value=mock_response):
            result = catalog.fetch_catalog(force_refresh=False)

        assert result == valid

    @pytest.mark.parametrize(
        "non_mapping_metadata",
        [
            "[]",       # JSON array
            '"oops"',   # JSON string
            "42",       # JSON number
            "true",     # JSON bool
            "null",     # JSON null
        ],
    )
    def test_is_cache_valid_handles_non_mapping_metadata(
        self, temp_dir, non_mapping_metadata
    ):
        """Metadata that parses to a non-mapping degrades to cache-invalid.

        The cache-validity check calls ``metadata.get("cached_at", "")``
        immediately after ``json.loads``. If the metadata file is valid
        JSON but parses to a non-mapping (``[]``, ``"oops"``, ``42``,
        ``true``, ``null``), ``.get`` raises ``AttributeError`` — which
        previously slipped past the except tuple and crashed the
        caller. The contract documented on ``is_cache_valid`` says any
        decode/shape failure should return ``False`` so ``fetch_catalog``
        falls through to a network refetch. This test pins that
        contract across every JSON non-mapping root type so a regression
        in the except clause can't silently re-introduce the crash.
        """
        catalog = self._make_catalog(temp_dir)
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text("{}", encoding="utf-8")
        catalog.cache_metadata_file.write_text(
            non_mapping_metadata, encoding="utf-8"
        )

        # Must not raise — the contract is "any decode/shape failure → False".
        assert catalog.is_cache_valid() is False

    def test_fetch_catalog_writes_cache_as_utf8(self, temp_dir, monkeypatch):
        """Cache + metadata writes pass ``encoding="utf-8"``, observably.

        The earlier version of this test claimed to assert UTF-8 at the
        byte level but actually only round-tripped a non-ASCII string
        through ``json.dumps`` and ``read_text(encoding="utf-8")``.
        Because ``json.dumps`` defaults to ``ensure_ascii=True``, "café"
        was serialized as the all-ASCII escape ``caf\\u00e9`` before it
        ever reached ``write_text`` — the bytes on disk were identical
        regardless of the encoding kwarg, so a locale-encoded write
        would have round-tripped just fine. The drift Copilot's review
        flagged wasn't actually being caught.

        Fix: directly observe the ``encoding`` argument passed to every
        ``write_text`` call made against the cache directory. This is
        the production code's encoding choice, which is exactly what
        the regression guard cares about; non-ASCII payload tricks are
        unnecessary because the assertion is about the kwarg, not the
        bytes.
        """
        from unittest.mock import patch, MagicMock
        from pathlib import Path as _PathCls

        catalog = self._make_catalog(temp_dir)
        payload = {
            "schema_version": "1.0",
            "extensions": {"foo": {"name": "Foo", "version": "1.0.0"}},
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(payload).encode("utf-8")).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        # Record every ``write_text`` call's encoding kwarg so the
        # assertion observes the production writer's argument directly.
        recorded: list[dict] = []
        real_write_text = _PathCls.write_text

        def recording_write_text(self, data, *args, **kwargs):
            recorded.append(
                {"path": str(self), "encoding": kwargs.get("encoding")}
            )
            return real_write_text(self, data, *args, **kwargs)

        monkeypatch.setattr(_PathCls, "write_text", recording_write_text)

        with patch.object(catalog, "_open_url", return_value=mock_response):
            catalog.fetch_catalog(force_refresh=True)

        # Filter to writes inside the catalog's cache directory so
        # unrelated writes from other machinery don't pollute the
        # assertion.
        cache_writes = [
            r for r in recorded if str(catalog.cache_dir) in r["path"]
        ]
        assert cache_writes, "fetch_catalog made no writes to the cache dir"
        for record in cache_writes:
            assert record["encoding"] == "utf-8", (
                f"write_text on {record['path']} used encoding "
                f"{record['encoding']!r}; expected 'utf-8'"
            )

    def test_fetch_catalog_survives_unwritable_cache(self, temp_dir, monkeypatch):
        """An unwritable cache dir doesn't fail a successful fetch.

        Cache writes are best-effort, mirroring the read side and the
        ``integrations/catalog.py`` precedent: if ``mkdir``/``write_text``
        raises ``OSError`` (read-only checkout, permissions), the
        already-fetched-and-validated payload must still be returned
        rather than surfacing the cache failure to the caller.
        """
        from unittest.mock import patch, MagicMock
        from pathlib import Path as _PathCls

        catalog = self._make_catalog(temp_dir)
        valid = {
            "schema_version": "1.0",
            "extensions": {"foo": {"name": "Foo", "version": "1.0.0"}},
        }
        def make_response():
            mock_response = MagicMock()
            mock_response.read.side_effect = io.BytesIO(json.dumps(valid).encode()).read
            mock_response.__enter__ = lambda s: s
            mock_response.__exit__ = MagicMock(return_value=False)
            mock_response.geturl.return_value = "https://example.com/catalog.json"
            return mock_response

        # Simulate an unwritable cache dir: every write_text under the
        # cache directory raises PermissionError (an OSError subclass).
        real_write_text = _PathCls.write_text

        def failing_write_text(self, data, *args, **kwargs):
            if str(catalog.cache_dir) in str(self):
                raise PermissionError("cache dir is read-only")
            return real_write_text(self, data, *args, **kwargs)

        monkeypatch.setattr(_PathCls, "write_text", failing_write_text)

        with patch.object(catalog, "_open_url", side_effect=lambda *a, **kw: make_response()):
            # Legacy single-catalog path.
            assert catalog.fetch_catalog(force_refresh=True) == valid

            # Multi-catalog path.
            entry = CatalogEntry(
                url="https://example.com/catalog.json",
                name="default",
                priority=1,
                install_allowed=True,
            )
            assert catalog._fetch_single_catalog(entry, force_refresh=True) == valid

    def test_get_merged_extensions_skips_non_mapping_entries(self, temp_dir):
        """Per-entry guard: one malformed entry shouldn't poison the merge.

        ``_fetch_single_catalog`` validates that ``extensions`` is a mapping,
        but it doesn't (and shouldn't) validate every entry inside it — a
        single bad entry in an otherwise-valid catalog should be skipped, not
        crash the whole resolve path. Mirrors the per-entry skip in
        ``integrations/catalog.py``: a malformed entry returns no error,
        valid entries continue to merge normally.
        """
        from unittest.mock import patch, MagicMock

        catalog = self._make_catalog(temp_dir)
        # Mix of valid entry, list-shaped entry, and string-shaped entry.
        payload = {
            "schema_version": "1.0",
            "extensions": {
                "good": {"name": "Good", "version": "1.0.0"},
                "bad-list": [],
                "bad-str": "oops",
            },
        }
        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(json.dumps(payload).encode()).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        entry = CatalogEntry(
            url="https://example.com/catalog.json",
            name="default",
            priority=1,
            install_allowed=True,
        )

        with patch.object(catalog, "_open_url", return_value=mock_response), \
             patch.object(catalog, "get_active_catalogs", return_value=[entry]):
            merged = catalog._get_merged_extensions(force_refresh=True)

        # Only the well-formed entry survives; the two malformed entries are
        # silently dropped rather than raising or crashing.
        assert [ext["id"] for ext in merged] == ["good"]

    @pytest.mark.parametrize("bad_body", [b"\xff", b"not json"])
    def test_merged_extensions_skips_invalid_catalog_response(
        self, temp_dir, capsys, bad_body
    ):
        """A broken source must not hide extensions from a healthy source."""
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        bad = CatalogEntry("https://example.com/bad.json", "bad", 1, True)
        good = CatalogEntry("https://example.com/good.json", "good", 2, True)
        good_body = json.dumps({
            "schema_version": "1.0",
            "extensions": {"healthy": {"name": "Healthy", "version": "1.0.0"}},
        }).encode()

        def open_catalog(url, **_kwargs):
            response = MagicMock()
            body = bad_body if url == bad.url else good_body
            response.read.side_effect = io.BytesIO(body).read
            response.geturl.return_value = url
            response.__enter__.return_value = response
            return response

        with patch.object(catalog, "get_active_catalogs", return_value=[bad, good]), \
             patch.object(catalog, "_open_url", side_effect=open_catalog):
            merged = catalog._get_merged_extensions(force_refresh=True)

        assert [ext["id"] for ext in merged] == ["healthy"]
        assert merged[0]["_catalog_name"] == "good"
        assert "Could not fetch catalog 'bad'" in capsys.readouterr().err

        with patch.object(catalog, "get_active_catalogs", return_value=[bad]), \
             patch.object(catalog, "_open_url", side_effect=open_catalog), \
             pytest.raises(ExtensionError, match="Failed to fetch any extension catalog"):
            catalog._get_merged_extensions(force_refresh=True)

    def test_download_extension_sends_auth_header(self, temp_dir, monkeypatch):
        """download_extension passes Authorization header when a provider is configured."""
        from unittest.mock import patch, MagicMock
        import zipfile
        import io

        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)

        # Build a minimal valid ZIP in memory
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("extension.yml", "id: test-ext\nname: Test\nversion: 1.0.0\n")
        zip_bytes = zip_buf.getvalue()

        release_response = MagicMock()
        release_response.read.side_effect = io.BytesIO(json.dumps(
            {
                "assets": [
                    {
                        "name": "test-ext.zip",
                        "url": "https://api.github.com/repos/org/repo/releases/assets/1",
                    }
                ]
            }
        ).encode()).read
        release_response.__enter__ = lambda s: s
        release_response.__exit__ = MagicMock(return_value=False)

        asset_response = MagicMock()
        asset_response.read.side_effect = io.BytesIO(zip_bytes).read
        asset_response.__enter__ = lambda s: s
        asset_response.__exit__ = MagicMock(return_value=False)

        captured = []
        mock_opener = MagicMock()

        def fake_open(req, timeout=None):
            captured.append(req)
            if req.full_url.endswith("/releases/tags/v1"):
                return release_response
            return asset_response

        mock_opener.open.side_effect = fake_open

        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://github.com/org/repo/releases/download/v1/test-ext.zip",
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch("specify_cli.authentication.http.urllib.request.build_opener", return_value=mock_opener):
            catalog.download_extension("test-ext", target_dir=temp_dir)

        assert captured[0].full_url == "https://api.github.com/repos/org/repo/releases/tags/v1"
        assert captured[0].get_header("Authorization") == "Bearer ghp_testtoken"
        assert captured[1].full_url == "https://api.github.com/repos/org/repo/releases/assets/1"
        assert captured[1].get_header("Authorization") == "Bearer ghp_testtoken"
        assert captured[1].get_header("Accept") == "application/octet-stream"

    def _make_zip_bytes(self):
        """Build a minimal valid extension ZIP in memory for download tests."""
        import zipfile
        import io

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("extension.yml", "id: test-ext\nname: Test\nversion: 1.0.0\n")
        return buf.getvalue()

    def _mock_response(self, data):
        """Build a context-manager mock HTTP response returning ``data``."""
        from unittest.mock import MagicMock

        resp = MagicMock()
        resp.read.side_effect = io.BytesIO(data).read
        # Configure the context-manager protocol explicitly so `with resp`
        # yields `resp` itself, independent of how the protocol is invoked.
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_fetch_single_catalog_rejects_oversized_body_without_cache(
        self, temp_dir, monkeypatch
    ):
        """Catalog bounds are enforced at the extension call site."""
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        entry = CatalogEntry(
            url="https://example.com/catalog.json",
            name="default",
            priority=1,
            install_allowed=True,
        )
        body = b'{"schema_version":"1.0","extensions":{}}'
        response = self._mock_response(body)
        response.geturl.return_value = entry.url
        monkeypatch.setattr(_ext_module, "MAX_JSON_CATALOG_BYTES", len(body) - 1)

        with patch.object(catalog, "_open_url", return_value=response):
            with pytest.raises(ExtensionError, match="exceeds maximum size"):
                catalog._fetch_single_catalog(entry, force_refresh=True)

        assert not catalog.cache_dir.exists() or not any(catalog.cache_dir.iterdir())

    def test_download_extension_rejects_oversized_body_without_output(
        self, temp_dir, monkeypatch
    ):
        """Package bounds fail before checksum verification or disk writes."""
        from unittest.mock import patch
        from specify_cli._download_security import (
            read_response_limited as real_read_response_limited,
        )

        catalog = self._make_catalog(temp_dir)
        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://example.com/test-ext.zip",
        }

        def read_with_tiny_limit(response, **kwargs):
            kwargs.pop("max_bytes", None)
            return real_read_response_limited(response, max_bytes=4, **kwargs)

        monkeypatch.setattr(
            _ext_module,
            "read_response_limited",
            read_with_tiny_limit,
        )
        with patch.object(_ext_module, "verify_archive_sha256") as verify, \
             patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(
                 catalog,
                 "_open_url",
                 return_value=self._mock_response(b"12345"),
             ):
            with pytest.raises(ExtensionError, match="exceeds maximum size"):
                catalog.download_extension("test-ext", target_dir=temp_dir)

        verify.assert_not_called()
        assert not (temp_dir / "test-ext-1.0.0.zip").exists()

    def test_download_extension_rejects_unsafe_output_filename(self, temp_dir):
        """Catalog-controlled IDs cannot escape the requested target directory."""
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        outside_stem = temp_dir.parent / "outside-extension"
        extension_id = str(outside_stem)
        ext_info = {
            "id": extension_id,
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://example.com/test-ext.zip",
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(catalog, "_open_url") as open_url:
            with pytest.raises(ExtensionError, match="filename"):
                catalog.download_extension(extension_id, target_dir=temp_dir)

        open_url.assert_not_called()
        assert not Path(f"{outside_stem}-1.0.0.zip").exists()

    def test_download_extension_accepts_matching_sha256(self, temp_dir):
        """A catalog ``sha256`` that matches the archive is accepted."""
        import hashlib
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        zip_bytes = self._make_zip_bytes()
        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://example.com/test-ext.zip",
            "sha256": hashlib.sha256(zip_bytes).hexdigest(),
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(catalog, "_open_url", return_value=self._mock_response(zip_bytes)):
            zip_path = catalog.download_extension("test-ext", target_dir=temp_dir)

        assert zip_path.read_bytes() == zip_bytes

    def test_download_extension_rejects_sha256_mismatch(self, temp_dir):
        """A catalog ``sha256`` that does not match the downloaded archive
        aborts the install — a tampered or swapped archive is rejected.
        """
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        zip_bytes = self._make_zip_bytes()
        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://example.com/test-ext.zip",
            "sha256": "0" * 64,  # deliberately wrong
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(catalog, "_open_url", return_value=self._mock_response(zip_bytes)):
            with pytest.raises(ExtensionError, match="[Ii]ntegrity"):
                catalog.download_extension("test-ext", target_dir=temp_dir)

    def test_download_extension_malformed_url_raises_extension_error(self, temp_dir):
        """A catalog ``download_url`` with a malformed authority (e.g. an
        unterminated IPv6 bracket) surfaces a clean ``ExtensionError`` rather
        than leaking a raw ``ValueError`` from ``urlparse``/``.hostname`` past
        the command handler (which only catches ``ExtensionError``).
        """
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        for bad_url in (
            "https://[::1",
            "https://[not-an-ip]/x",
            "https://example.com:65536/x",
            "https:///x",
            123,
        ):
            ext_info = {
                "id": "test-ext",
                "name": "Test Extension",
                "version": "1.0.0",
                "download_url": bad_url,
            }
            with patch.object(catalog, "get_extension_info", return_value=ext_info), \
                 patch.object(catalog, "_open_url") as open_url:
                with pytest.raises(ExtensionError, match="malformed"):
                    catalog.download_extension("test-ext", target_dir=temp_dir)
                open_url.assert_not_called()

    def test_download_extension_without_sha256_still_succeeds(self, temp_dir):
        """Entries without ``sha256`` keep working (backwards compatible)."""
        from unittest.mock import patch

        catalog = self._make_catalog(temp_dir)
        zip_bytes = self._make_zip_bytes()
        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://example.com/test-ext.zip",
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(catalog, "_open_url", return_value=self._mock_response(zip_bytes)):
            zip_path = catalog.download_extension("test-ext", target_dir=temp_dir)

        assert zip_path.read_bytes() == zip_bytes

    def test_download_extension_accepts_direct_github_rest_asset_url(self, temp_dir, monkeypatch):
        """download_extension can use a GitHub REST release asset URL directly."""
        from unittest.mock import patch, MagicMock
        import zipfile
        import io

        monkeypatch.setenv("GITHUB_TOKEN", "ghp_testtoken")
        self._inject_github_config(monkeypatch, token_env="GITHUB_TOKEN")
        catalog = self._make_catalog(temp_dir)

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("extension.yml", "id: test-ext\nname: Test\nversion: 1.0.0\n")
        zip_bytes = zip_buf.getvalue()

        asset_response = MagicMock()
        asset_response.read.side_effect = io.BytesIO(zip_bytes).read
        asset_response.__enter__ = lambda s: s
        asset_response.__exit__ = MagicMock(return_value=False)

        captured = []
        mock_opener = MagicMock()

        def fake_open(req, timeout=None):
            captured.append(req)
            return asset_response

        mock_opener.open.side_effect = fake_open

        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": "https://api.github.com/repos/org/repo/releases/assets/1",
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch("specify_cli.authentication.http.urllib.request.build_opener", return_value=mock_opener):
            catalog.download_extension("test-ext", target_dir=temp_dir)

        assert len(captured) == 1
        assert captured[0].full_url == "https://api.github.com/repos/org/repo/releases/assets/1"
        assert captured[0].get_header("Authorization") == "Bearer ghp_testtoken"
        assert captured[0].get_header("Accept") == "application/octet-stream"

    @pytest.mark.parametrize("suffix", [".tar.gz", ".tgz"])
    def test_download_extension_preserves_tar_archive_format(
        self, temp_dir, suffix
    ):
        import tarfile
        from unittest.mock import patch

        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            content = b"extension:\n  id: test-ext\n"
            member = tarfile.TarInfo("extension.yml")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
        archive_bytes = archive_buffer.getvalue()
        catalog = self._make_catalog(temp_dir)
        ext_info = {
            "id": "test-ext",
            "name": "Test Extension",
            "version": "1.0.0",
            "download_url": f"https://example.com/test-ext{suffix}",
        }

        with patch.object(catalog, "get_extension_info", return_value=ext_info), \
             patch.object(catalog, "_open_url", return_value=self._mock_response(archive_bytes)):
            archive_path = catalog.download_extension("test-ext", target_dir=temp_dir)

        assert archive_path.name == "test-ext-1.0.0.tar.gz"
        assert archive_path.read_bytes() == archive_bytes



# ===== CatalogEntry Tests =====

class TestCatalogEntry:
    """Test CatalogEntry dataclass."""

    def test_catalog_entry_creation(self):
        """Test creating a CatalogEntry."""
        entry = CatalogEntry(
            url="https://example.com/catalog.json",
            name="test",
            priority=1,
            install_allowed=True,
        )
        assert entry.url == "https://example.com/catalog.json"
        assert entry.name == "test"
        assert entry.priority == 1
        assert entry.install_allowed is True


# ===== Catalog Stack Tests =====

class TestCatalogStack:
    """Test multi-catalog stack support."""

    def _make_project(self, temp_dir: Path) -> Path:
        """Create a minimal spec-kit project directory."""
        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()
        return project_dir

    def _write_catalog_config(self, project_dir: Path, catalogs: list) -> None:
        """Write extension-catalogs.yml to project .specify dir."""
        import yaml as yaml_module

        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump({"catalogs": catalogs}, f)

    def _write_valid_cache(
        self, catalog: ExtensionCatalog, extensions: dict, url: str = "http://test.com"
    ) -> None:
        """Populate the primary cache file with mock extension data."""
        catalog_data = {"schema_version": "1.0", "extensions": extensions}
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(catalog_data))
        catalog.cache_metadata_file.write_text(
            json.dumps(
                {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": url,
                }
            )
        )

    # --- get_active_catalogs ---

    def test_default_stack(self, temp_dir):
        """Default stack includes default and community catalogs."""
        project_dir = self._make_project(temp_dir)
        catalog = ExtensionCatalog(project_dir)

        entries = catalog.get_active_catalogs()

        assert len(entries) == 2
        assert entries[0].url == ExtensionCatalog.DEFAULT_CATALOG_URL
        assert entries[0].name == "default"
        assert entries[0].priority == 1
        assert entries[0].install_allowed is True
        assert entries[1].url == ExtensionCatalog.COMMUNITY_CATALOG_URL
        assert entries[1].name == "community"
        assert entries[1].priority == 2
        assert entries[1].install_allowed is False

    def test_env_var_overrides_default_stack(self, temp_dir, monkeypatch):
        """SPECKIT_CATALOG_URL replaces the entire default stack."""
        project_dir = self._make_project(temp_dir)
        custom_url = "https://example.com/catalog.json"
        monkeypatch.setenv("SPECKIT_CATALOG_URL", custom_url)

        catalog = ExtensionCatalog(project_dir)
        entries = catalog.get_active_catalogs()

        assert len(entries) == 1
        assert entries[0].url == custom_url
        assert entries[0].install_allowed is True

    def test_env_var_invalid_url_raises(self, temp_dir, monkeypatch):
        """SPECKIT_CATALOG_URL with http:// (non-localhost) raises ValidationError."""
        project_dir = self._make_project(temp_dir)
        monkeypatch.setenv("SPECKIT_CATALOG_URL", "http://example.com/catalog.json")

        catalog = ExtensionCatalog(project_dir)
        with pytest.raises(ValidationError, match="HTTPS"):
            catalog.get_active_catalogs()

    def test_project_config_overrides_defaults(self, temp_dir):
        """Project-level extension-catalogs.yml overrides default stack."""
        project_dir = self._make_project(temp_dir)
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "custom",
                    "url": "https://example.com/catalog.json",
                    "priority": 1,
                    "install_allowed": True,
                }
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        entries = catalog.get_active_catalogs()

        assert len(entries) == 1
        assert entries[0].url == "https://example.com/catalog.json"
        assert entries[0].name == "custom"

    def test_project_config_sorted_by_priority(self, temp_dir):
        """Catalog entries are sorted by priority (ascending)."""
        project_dir = self._make_project(temp_dir)
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "secondary",
                    "url": "https://example.com/secondary.json",
                    "priority": 5,
                    "install_allowed": False,
                },
                {
                    "name": "primary",
                    "url": "https://example.com/primary.json",
                    "priority": 1,
                    "install_allowed": True,
                },
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        entries = catalog.get_active_catalogs()

        assert len(entries) == 2
        assert entries[0].name == "primary"
        assert entries[1].name == "secondary"

    def test_project_config_invalid_url_raises(self, temp_dir):
        """Project config with HTTP (non-localhost) URL raises ValidationError."""
        project_dir = self._make_project(temp_dir)
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "bad",
                    "url": "http://example.com/catalog.json",
                    "priority": 1,
                    "install_allowed": True,
                }
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        with pytest.raises(ValidationError, match="HTTPS"):
            catalog.get_active_catalogs()

    def test_empty_project_config_raises_error(self, temp_dir):
        """Empty catalogs list in config raises ValidationError (fail-closed for security)."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump({"catalogs": []}, f)

        catalog = ExtensionCatalog(project_dir)

        # Fail-closed: empty config should raise, not fall back to defaults
        with pytest.raises(ValidationError) as exc_info:
            catalog.get_active_catalogs()
        assert "contains no 'catalogs' entries" in str(exc_info.value)

    def test_catalog_entries_without_urls_raises_error(self, temp_dir):
        """Catalog entries without URLs raise ValidationError (fail-closed for security)."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        with open(config_path, "w") as f:
            yaml_module.dump({
                "catalogs": [
                    {"name": "no-url-catalog", "priority": 1},
                    {"name": "another-no-url", "description": "Also missing URL"},
                ]
            }, f)

        catalog = ExtensionCatalog(project_dir)

        # Fail-closed: entries without URLs should raise, not fall back to defaults
        with pytest.raises(ValidationError) as exc_info:
            catalog.get_active_catalogs()
        assert "none have valid URLs" in str(exc_info.value)

    # --- _load_catalog_config ---

    def test_load_catalog_config_missing_file(self, temp_dir):
        """Returns None when config file doesn't exist."""
        project_dir = self._make_project(temp_dir)
        catalog = ExtensionCatalog(project_dir)

        result = catalog._load_catalog_config(project_dir / ".specify" / "nonexistent.yml")
        assert result is None

    def test_load_catalog_config_localhost_rejected(self, temp_dir):
        """Localhost HTTP URLs are rejected before fetching."""
        project_dir = self._make_project(temp_dir)
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "local",
                    "url": "http://localhost:8000/catalog.json",
                    "priority": 1,
                    "install_allowed": True,
                }
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        with pytest.raises(ValidationError, match="HTTPS"):
            catalog.get_active_catalogs()

    @pytest.mark.parametrize(
        "config_content", ["[]\n", "false\n", "0\n", "''\n", "- item\n"]
    )
    def test_load_catalog_config_rejects_non_mapping_roots(
        self, temp_dir, config_content
    ):
        """Malformed roots raise ValidationError, not fallback or AttributeError."""
        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        config_path.write_text(config_content, encoding="utf-8")

        catalog = ExtensionCatalog(project_dir)

        with pytest.raises(
            ValidationError, match="expected a YAML mapping at the root"
        ) as exc_info:
            catalog.get_active_catalogs()
        assert str(config_path) in str(exc_info.value)

    def test_load_catalog_config_rejects_boolean_priority(self, temp_dir):
        """Boolean priorities are rejected instead of being coerced to 1 or 0."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "bad-priority",
                            "url": "https://example.com/catalog.json",
                            "priority": True,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        catalog = ExtensionCatalog(project_dir)

        with pytest.raises(
            ValidationError, match="Invalid priority|expected integer"
        ) as exc_info:
            catalog.get_active_catalogs()
        assert str(config_path) in str(exc_info.value)

    def test_load_catalog_config_rejects_infinite_priority(self, temp_dir):
        """A ``priority: .inf`` yields a clean validation error, not an uncaught
        OverflowError from int(float('inf'))."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml_module.dump(
                {
                    "catalogs": [
                        {
                            "name": "inf-priority",
                            "url": "https://example.com/catalog.json",
                            "priority": float("inf"),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        catalog = ExtensionCatalog(project_dir)

        with pytest.raises(
            ValidationError, match="Invalid priority|expected integer"
        ) as exc_info:
            catalog.get_active_catalogs()
        assert str(config_path) in str(exc_info.value)

    def test_load_catalog_config_defaults_blank_names(self, temp_dir):
        """Blank and null names normalize by valid catalog order."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml_module.dump(
                {
                    "catalogs": [
                        {"name": "skipped", "url": "   "},
                        {"name": None, "url": "https://one.example.com/catalog.json"},
                        {"name": "   ", "url": "https://two.example.com/catalog.json"},
                    ]
                }
            ),
            encoding="utf-8",
        )

        catalog = ExtensionCatalog(project_dir)

        assert [entry.name for entry in catalog.get_active_catalogs()] == [
            "catalog-1",
            "catalog-2",
        ]

    @pytest.mark.parametrize(
        ("url", "expected_detail"),
        [
            ("relative/catalog.json", "HTTPS"),
            ("https:///no-host", "valid URL with a host"),
        ],
    )
    def test_load_catalog_config_invalid_url_includes_context(
        self, temp_dir, url, expected_detail
    ):
        """Invalid catalog URLs include the config path and entry index."""
        import yaml as yaml_module

        project_dir = self._make_project(temp_dir)
        config_path = project_dir / ".specify" / "extension-catalogs.yml"
        config_path.write_text(
            yaml_module.dump({"catalogs": [{"name": "bad", "url": url}]}),
            encoding="utf-8",
        )

        catalog = ExtensionCatalog(project_dir)

        with pytest.raises(ValidationError) as exc_info:
            catalog.get_active_catalogs()
        message = str(exc_info.value)
        assert "Invalid catalog URL" in message
        assert str(config_path) in message
        assert "index 0" in message
        assert expected_detail in message

    # --- Merge conflict resolution ---

    def test_merge_conflict_higher_priority_wins(self, temp_dir):
        """When same extension id is in two catalogs, higher priority wins."""
        project_dir = self._make_project(temp_dir)

        # Write project config with two catalogs
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "primary",
                    "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                    "priority": 1,
                    "install_allowed": True,
                },
                {
                    "name": "secondary",
                    "url": ExtensionCatalog.COMMUNITY_CATALOG_URL,
                    "priority": 2,
                    "install_allowed": False,
                },
            ],
        )

        catalog = ExtensionCatalog(project_dir)

        # Write primary cache with jira v2.0.0
        primary_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "2.0.0",
                    "description": "Primary Jira",
                }
            },
        }
        catalog.cache_dir.mkdir(parents=True, exist_ok=True)
        catalog.cache_file.write_text(json.dumps(primary_data))
        catalog.cache_metadata_file.write_text(
            json.dumps({"cached_at": datetime.now(timezone.utc).isoformat(), "catalog_url": "http://test.com"})
        )

        # Write secondary cache (URL-hash-based) with jira v1.0.0 (should lose)
        import hashlib

        url_hash = hashlib.sha256(ExtensionCatalog.COMMUNITY_CATALOG_URL.encode()).hexdigest()[:16]
        secondary_cache = catalog.cache_dir / f"catalog-{url_hash}.json"
        secondary_meta = catalog.cache_dir / f"catalog-{url_hash}-metadata.json"
        secondary_data = {
            "schema_version": "1.0",
            "extensions": {
                "jira": {
                    "name": "Jira Integration Community",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Community Jira",
                },
                "linear": {
                    "name": "Linear",
                    "id": "linear",
                    "version": "0.9.0",
                    "description": "Linear from secondary",
                },
            },
        }
        secondary_cache.write_text(json.dumps(secondary_data))
        secondary_meta.write_text(
            json.dumps({"cached_at": datetime.now(timezone.utc).isoformat(), "catalog_url": ExtensionCatalog.COMMUNITY_CATALOG_URL})
        )

        results = catalog.search()
        jira_results = [r for r in results if r["id"] == "jira"]
        assert len(jira_results) == 1
        # Primary catalog wins
        assert jira_results[0]["version"] == "2.0.0"
        assert jira_results[0]["_catalog_name"] == "primary"
        assert jira_results[0]["_install_allowed"] is True

        # linear comes from secondary
        linear_results = [r for r in results if r["id"] == "linear"]
        assert len(linear_results) == 1
        assert linear_results[0]["_catalog_name"] == "secondary"
        assert linear_results[0]["_install_allowed"] is False

    def test_install_allowed_false_from_get_extension_info(self, temp_dir):
        """get_extension_info includes _install_allowed from source catalog."""
        project_dir = self._make_project(temp_dir)

        # Single catalog that is install_allowed=False
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "discovery",
                    "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                    "priority": 1,
                    "install_allowed": False,
                }
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        self._write_valid_cache(
            catalog,
            {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira integration",
                }
            },
        )

        info = catalog.get_extension_info("jira")
        assert info is not None
        assert info["_install_allowed"] is False
        assert info["_catalog_name"] == "discovery"

    def test_search_results_include_catalog_metadata(self, temp_dir):
        """Search results include _catalog_name and _install_allowed."""
        project_dir = self._make_project(temp_dir)
        self._write_catalog_config(
            project_dir,
            [
                {
                    "name": "org",
                    "url": ExtensionCatalog.DEFAULT_CATALOG_URL,
                    "priority": 1,
                    "install_allowed": True,
                }
            ],
        )

        catalog = ExtensionCatalog(project_dir)
        self._write_valid_cache(
            catalog,
            {
                "jira": {
                    "name": "Jira Integration",
                    "id": "jira",
                    "version": "1.0.0",
                    "description": "Jira integration",
                }
            },
        )

        results = catalog.search()
        assert len(results) == 1
        assert results[0]["_catalog_name"] == "org"
        assert results[0]["_install_allowed"] is True


class TestExtensionIgnore:
    """Test .extensionignore support during extension installation."""

    @pytest.mark.parametrize("excluded", ["extension.yml", "commands/hello.md"])
    def test_declared_files_are_not_exempt(self, temp_dir, valid_manifest_data, excluded):
        """Filtering does not implicitly protect manifests or declared command files."""
        ext_dir = self._make_extension(
            temp_dir, valid_manifest_data, ignore_content=excluded + "\n"
        )
        project = temp_dir / "project"
        (project / ".specify").mkdir(parents=True)
        manager = ExtensionManager(project)

        manifest = manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        assert manager.registry.is_installed(manifest.id)
        assert not (project / ".specify/extensions" / manifest.id / excluded).exists()

    def _make_extension(self, temp_dir, valid_manifest_data, extra_files=None, ignore_content=None):
        """Helper to create an extension directory with optional extra files and .extensionignore."""
        import yaml

        ext_dir = temp_dir / "ignored-ext"
        ext_dir.mkdir()

        # Write manifest
        with open(ext_dir / "extension.yml", "w") as f:
            yaml.dump(valid_manifest_data, f)

        # Create commands directory with a command file
        commands_dir = ext_dir / "commands"
        commands_dir.mkdir()
        (commands_dir / "hello.md").write_text(
            "---\ndescription: \"Test hello command\"\n---\n\n# Hello\n\n$ARGUMENTS\n"
        )

        # Create any extra files/dirs
        if extra_files:
            for rel_path, content in extra_files.items():
                p = ext_dir / rel_path
                p.parent.mkdir(parents=True, exist_ok=True)
                if content is None:
                    # Create directory
                    p.mkdir(parents=True, exist_ok=True)
                else:
                    p.write_text(content)

        # Write .extensionignore. Pinned to UTF-8 so non-ASCII patterns
        # in tests (see ``test_extensionignore_utf8_patterns``) survive
        # the round-trip on Windows runners with non-UTF-8 default locales.
        if ignore_content is not None:
            (ext_dir / ".extensionignore").write_text(
                ignore_content, encoding="utf-8"
            )

        return ext_dir

    def test_no_extensionignore(self, temp_dir, valid_manifest_data):
        """Without .extensionignore, all files are copied."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={"README.md": "# Hello", "tests/test_foo.py": "pass"},
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "README.md").exists()
        assert (dest / "tests" / "test_foo.py").exists()

    def test_extensionignore_excludes_files(self, temp_dir, valid_manifest_data):
        """Files matching .extensionignore patterns are excluded."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "README.md": "# Hello",
                "tests/test_foo.py": "pass",
                "tests/test_bar.py": "pass",
                ".github/workflows/ci.yml": "on: push",
            },
            ignore_content="tests/\n.github/\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # Included
        assert (dest / "README.md").exists()
        assert (dest / "extension.yml").exists()
        assert (dest / "commands" / "hello.md").exists()
        # Excluded
        assert not (dest / "tests").exists()
        assert not (dest / ".github").exists()

    def test_extensionignore_glob_patterns(self, temp_dir, valid_manifest_data):
        """Glob patterns like *.pyc are respected."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "README.md": "# Hello",
                "helpers.pyc": b"\x00".decode("latin-1"),
                "commands/cache.pyc": b"\x00".decode("latin-1"),
            },
            ignore_content="*.pyc\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "README.md").exists()
        assert not (dest / "helpers.pyc").exists()
        assert not (dest / "commands" / "cache.pyc").exists()

    def test_extensionignore_comments_and_blanks(self, temp_dir, valid_manifest_data):
        """Comments and blank lines in .extensionignore are ignored."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={"README.md": "# Hello", "notes.txt": "some notes"},
            ignore_content="# This is a comment\n\nnotes.txt\n\n# Another comment\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "README.md").exists()
        assert not (dest / "notes.txt").exists()

    def test_extensionignore_itself_excluded(self, temp_dir, valid_manifest_data):
        """.extensionignore is never copied to the destination."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            ignore_content="# nothing special here\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "extension.yml").exists()
        assert not (dest / ".extensionignore").exists()

    def test_extensionignore_relative_path_match(self, temp_dir, valid_manifest_data):
        """Patterns matching relative paths work correctly."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "docs/guide.md": "# Guide",
                "docs/internal/draft.md": "draft",
                "README.md": "# Hello",
            },
            ignore_content="docs/internal/draft.md\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "docs" / "guide.md").exists()
        assert not (dest / "docs" / "internal" / "draft.md").exists()

    def test_extensionignore_dotdot_pattern_is_noop(self, temp_dir, valid_manifest_data):
        """Patterns with '..' should not escape the extension root."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={"README.md": "# Hello"},
            ignore_content="../sibling/\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # Everything should still be copied — the '..' pattern matches nothing inside
        assert (dest / "README.md").exists()
        assert (dest / "extension.yml").exists()
        assert (dest / "commands" / "hello.md").exists()

    def test_extensionignore_absolute_path_pattern_is_noop(self, temp_dir, valid_manifest_data):
        """Absolute path patterns should not match anything."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={"README.md": "# Hello", "passwd": "sensitive"},
            ignore_content="/etc/passwd\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # Nothing matches — /etc/passwd is anchored to root and there's no 'etc' dir
        assert (dest / "README.md").exists()
        assert (dest / "passwd").exists()

    def test_extensionignore_empty_file(self, temp_dir, valid_manifest_data):
        """An empty .extensionignore should exclude only itself."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={"README.md": "# Hello", "notes.txt": "notes"},
            ignore_content="",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "README.md").exists()
        assert (dest / "notes.txt").exists()
        assert (dest / "extension.yml").exists()
        # .extensionignore itself is still excluded
        assert not (dest / ".extensionignore").exists()

    def test_extensionignore_windows_backslash_patterns(self, temp_dir, valid_manifest_data):
        """Backslash patterns (Windows-style) are normalised to forward slashes."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "docs/internal/draft.md": "draft",
                "docs/guide.md": "# Guide",
            },
            ignore_content="docs\\internal\\draft.md\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert (dest / "docs" / "guide.md").exists()
        assert not (dest / "docs" / "internal" / "draft.md").exists()

    def test_extensionignore_utf8_patterns(self, temp_dir, valid_manifest_data):
        """Non-ASCII patterns in .extensionignore work on every locale.

        ``Path.read_text`` defaults to the system locale codec on Windows
        (cp1252 / gb2312 / cp932). Without an explicit ``encoding="utf-8"``,
        a pattern like ``ドキュメント/`` written by a UTF-8 host becomes
        mojibake on a cp1252 host and silently fails to match — leaking
        files the author intended to exclude. The existing
        ``test_extensionignore_windows_backslash_patterns`` already shows
        the codebase treats this as a Windows-author-friendly file; UTF-8
        is part of that same contract.
        """
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "ドキュメント/private.md": "secret",
                "ドキュメント/public.md": "public",
                "docs/guide.md": "# Guide",
                "café/résumé.txt": "draft",
            },
            ignore_content="ドキュメント/\ncafé/\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # Multibyte patterns excluded.
        assert not (dest / "ドキュメント").exists()
        assert not (dest / "café").exists()
        # ASCII path with no matching pattern is unaffected.
        assert (dest / "docs" / "guide.md").exists()

    def test_extensionignore_invalid_utf8_raises_validation_error(
        self, temp_dir, valid_manifest_data
    ):
        """A non-UTF-8 ``.extensionignore`` surfaces as ``ValidationError``.

        Pinning ``encoding="utf-8"`` on the reader means an
        ``.extensionignore`` written in some other codec (cp1252, etc.)
        now triggers ``UnicodeDecodeError`` instead of silently
        mojibake-ing patterns. Wrap that exception as ``ValidationError``
        with a pointer to the offending byte — the same pattern
        ``ExtensionManifest._load_yaml`` uses for ``extension.yml`` —
        so installation aborts with a user-friendly message instead of a
        raw Python traceback.
        """
        ext_dir = self._make_extension(temp_dir, valid_manifest_data)
        # Write an .extensionignore whose bytes are not valid UTF-8.
        # 0xE9 is 'é' in cp1252 but an invalid lead byte in UTF-8.
        (ext_dir / ".extensionignore").write_bytes(b"caf\xe9/\n")

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        with pytest.raises(
            ValidationError, match=r"\.extensionignore is not valid UTF-8"
        ):
            manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

    def test_extensionignore_star_does_not_cross_directories(self, temp_dir, valid_manifest_data):
        """'*' should NOT match across directory boundaries (gitignore semantics)."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "docs/api.draft.md": "draft",
                "docs/sub/api.draft.md": "nested draft",
            },
            ignore_content="docs/*.draft.md\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # docs/*.draft.md should only match directly inside docs/, NOT subdirs
        assert not (dest / "docs" / "api.draft.md").exists()
        assert (dest / "docs" / "sub" / "api.draft.md").exists()

    def test_extensionignore_doublestar_crosses_directories(self, temp_dir, valid_manifest_data):
        """'**' should match across directory boundaries."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "docs/api.draft.md": "draft",
                "docs/sub/api.draft.md": "nested draft",
                "docs/guide.md": "guide",
            },
            ignore_content="docs/**/*.draft.md\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        assert not (dest / "docs" / "api.draft.md").exists()
        assert not (dest / "docs" / "sub" / "api.draft.md").exists()
        assert (dest / "docs" / "guide.md").exists()

    def test_extensionignore_negation_pattern(self, temp_dir, valid_manifest_data):
        """'!' negation re-includes a previously excluded file."""
        ext_dir = self._make_extension(
            temp_dir,
            valid_manifest_data,
            extra_files={
                "docs/guide.md": "# Guide",
                "docs/internal.md": "internal",
                "docs/api.md": "api",
            },
            ignore_content="docs/*.md\n!docs/api.md\n",
        )

        proj_dir = temp_dir / "project"
        proj_dir.mkdir()
        (proj_dir / ".specify").mkdir()

        manager = ExtensionManager(proj_dir)
        manager.install_from_directory(ext_dir, "0.1.0", register_commands=False)

        dest = proj_dir / ".specify" / "extensions" / "test-ext"
        # docs/*.md excludes all .md in docs, but !docs/api.md re-includes it
        assert not (dest / "docs" / "guide.md").exists()
        assert not (dest / "docs" / "internal.md").exists()
        assert (dest / "docs" / "api.md").exists()




class TestDownloadExtensionBundled:
    """Tests for download_extension handling of bundled extensions."""

    def test_download_extension_raises_for_bundled(self, temp_dir):
        """download_extension should raise a clear error for bundled extensions without a URL."""
        from unittest.mock import patch

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        bundled_ext_info = {
            "name": "Git Branching Workflow",
            "id": "git",
            "version": "1.0.0",
            "description": "Git workflow",
            "bundled": True,
        }

        with patch.object(catalog, "get_extension_info", return_value=bundled_ext_info):
            with pytest.raises(ExtensionError, match="bundled with spec-kit"):
                catalog.download_extension("git")

    def test_download_extension_allows_bundled_with_url(self, temp_dir):
        """download_extension should allow bundled extensions that have a download_url (newer version)."""
        from unittest.mock import patch, MagicMock
        import urllib.request

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        bundled_with_url = {
            "name": "Git Branching Workflow",
            "id": "git",
            "version": "2.0.0",
            "description": "Git workflow",
            "bundled": True,
            "download_url": "https://example.com/git-2.0.0.zip",
        }

        mock_response = MagicMock()
        mock_response.read.side_effect = io.BytesIO(_MINIMAL_ZIP_BYTES).read
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        mock_response.geturl.return_value = "https://example.com/catalog.json"

        with patch.object(catalog, "get_extension_info", return_value=bundled_with_url), \
             patch.object(urllib.request, "urlopen", return_value=mock_response):
            result = catalog.download_extension("git")
            assert result.name == "git-2.0.0.zip"

    def test_download_extension_raises_no_url_for_non_bundled(self, temp_dir):
        """download_extension should raise 'no download URL' for non-bundled extensions without URL."""
        from unittest.mock import patch

        project_dir = temp_dir / "project"
        project_dir.mkdir()
        (project_dir / ".specify").mkdir()

        catalog = ExtensionCatalog(project_dir)

        non_bundled_ext_info = {
            "name": "Some Extension",
            "id": "some-ext",
            "version": "1.0.0",
            "description": "Test",
        }

        with patch.object(catalog, "get_extension_info", return_value=non_bundled_ext_info):
            with pytest.raises(ExtensionError, match="has no download URL"):
                catalog.download_extension("some-ext")






class TestExtensionPriority:
    """Test extension priority-based resolution."""

    def test_list_by_priority_empty(self, temp_dir):
        """Test list_by_priority on empty registry."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        result = registry.list_by_priority()

        assert result == []

    def test_list_by_priority_single(self, temp_dir):
        """Test list_by_priority with single extension."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "1.0.0", "priority": 5})

        result = registry.list_by_priority()

        assert len(result) == 1
        assert result[0][0] == "test-ext"
        assert result[0][1]["priority"] == 5

    def test_list_by_priority_ordering(self, temp_dir):
        """Test list_by_priority returns extensions sorted by priority."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        # Add in non-priority order
        registry.add("ext-low", {"version": "1.0.0", "priority": 20})
        registry.add("ext-high", {"version": "1.0.0", "priority": 1})
        registry.add("ext-mid", {"version": "1.0.0", "priority": 10})

        result = registry.list_by_priority()

        assert len(result) == 3
        # Lower priority number = higher precedence (first)
        assert result[0][0] == "ext-high"
        assert result[1][0] == "ext-mid"
        assert result[2][0] == "ext-low"

    def test_list_by_priority_default(self, temp_dir):
        """Test list_by_priority uses default priority of 10."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        # Add without explicit priority
        registry.add("ext-default", {"version": "1.0.0"})
        registry.add("ext-high", {"version": "1.0.0", "priority": 1})
        registry.add("ext-low", {"version": "1.0.0", "priority": 20})

        result = registry.list_by_priority()

        assert len(result) == 3
        # ext-high (1), ext-default (10), ext-low (20)
        assert result[0][0] == "ext-high"
        assert result[1][0] == "ext-default"
        assert result[2][0] == "ext-low"

    def test_list_by_priority_invalid_priority_defaults(self, temp_dir):
        """Malformed priority values fall back to the default priority."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("ext-high", {"version": "1.0.0", "priority": 1})
        registry.data["extensions"]["ext-invalid"] = {
            "version": "1.0.0",
            "priority": "high",
        }
        registry._save()

        result = registry.list_by_priority()

        assert [item[0] for item in result] == ["ext-high", "ext-invalid"]
        assert result[1][1]["priority"] == 10

    def test_list_by_priority_excludes_disabled(self, temp_dir):
        """Test that list_by_priority excludes disabled extensions by default."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("ext-enabled", {"version": "1.0.0", "enabled": True, "priority": 5})
        registry.add("ext-disabled", {"version": "1.0.0", "enabled": False, "priority": 1})
        registry.add("ext-default", {"version": "1.0.0", "priority": 10})  # no enabled field = True

        # Default: exclude disabled
        by_priority = registry.list_by_priority()
        ext_ids = [p[0] for p in by_priority]
        assert "ext-enabled" in ext_ids
        assert "ext-default" in ext_ids
        assert "ext-disabled" not in ext_ids

    def test_list_by_priority_includes_disabled_when_requested(self, temp_dir):
        """Test that list_by_priority includes disabled extensions when requested."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("ext-enabled", {"version": "1.0.0", "enabled": True, "priority": 5})
        registry.add("ext-disabled", {"version": "1.0.0", "enabled": False, "priority": 1})

        # Include disabled
        by_priority = registry.list_by_priority(include_disabled=True)
        ext_ids = [p[0] for p in by_priority]
        assert "ext-enabled" in ext_ids
        assert "ext-disabled" in ext_ids
        # Disabled ext has lower priority number, so it comes first when included
        assert ext_ids[0] == "ext-disabled"

    def test_install_with_priority(self, extension_dir, project_dir):
        """Test that install_from_directory stores priority."""
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False, priority=5)

        metadata = manager.registry.get("test-ext")
        assert metadata["priority"] == 5

    def test_install_default_priority(self, extension_dir, project_dir):
        """Test that install_from_directory uses default priority of 10."""
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        metadata = manager.registry.get("test-ext")
        assert metadata["priority"] == 10

    def test_list_installed_includes_priority(self, extension_dir, project_dir):
        """Test that list_installed includes priority in returned data."""
        manager = ExtensionManager(project_dir)
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False, priority=3)

        installed = manager.list_installed()

        assert len(installed) == 1
        assert installed[0]["priority"] == 3

    def test_priority_preserved_on_update(self, temp_dir):
        """Test that registry update preserves priority."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)
        registry.add("test-ext", {"version": "1.0.0", "priority": 5, "enabled": True})

        # Update with new metadata (no priority specified)
        registry.update("test-ext", {"enabled": False})

        updated = registry.get("test-ext")
        assert updated["priority"] == 5  # Preserved
        assert updated["enabled"] is False  # Updated

    def test_corrupted_extension_entry_not_picked_up_as_unregistered(self, project_dir):
        """Corrupted registry entries are still tracked and NOT picked up as unregistered."""
        extensions_dir = project_dir / ".specify" / "extensions"

        valid_dir = extensions_dir / "valid-ext" / "templates"
        valid_dir.mkdir(parents=True)
        (valid_dir / "other-template.md").write_text("# Valid\n")

        broken_dir = extensions_dir / "broken-ext" / "templates"
        broken_dir.mkdir(parents=True)
        (broken_dir / "target-template.md").write_text("# Broken Target\n")

        registry = ExtensionRegistry(extensions_dir)
        registry.add("valid-ext", {"version": "1.0.0", "priority": 10})
        # Corrupt the entry - should still be tracked, not picked up as unregistered
        registry.data["extensions"]["broken-ext"] = "corrupted"
        registry._save()

        from specify_cli.presets import PresetResolver

        resolver = PresetResolver(project_dir)
        # Corrupted extension templates should NOT be resolved
        resolved = resolver.resolve("target-template")
        assert resolved is None

        # Valid extension template should still resolve
        valid_resolved = resolver.resolve("other-template")
        assert valid_resolved is not None
        assert "Valid" in valid_resolved.read_text()




class TestExtensionPriorityBackwardsCompatibility:
    """Test backwards compatibility for extensions installed before priority feature."""

    def test_legacy_extension_without_priority_field(self, temp_dir):
        """Extensions installed before priority feature should default to 10."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        # Simulate legacy registry entry without priority field
        registry = ExtensionRegistry(extensions_dir)
        registry.data["extensions"]["legacy-ext"] = {
            "version": "1.0.0",
            "source": "local",
            "enabled": True,
            "installed_at": "2025-01-01T00:00:00Z",
            # No "priority" field - simulates pre-feature extension
        }
        registry._save()

        # Reload registry
        registry2 = ExtensionRegistry(extensions_dir)

        # list_by_priority should use default of 10
        result = registry2.list_by_priority()
        assert len(result) == 1
        assert result[0][0] == "legacy-ext"
        # Priority defaults to 10 and is normalized in returned metadata
        assert result[0][1]["priority"] == 10

    def test_legacy_extension_in_list_installed(self, extension_dir, project_dir):
        """list_installed returns priority=10 for legacy extensions without priority field."""
        manager = ExtensionManager(project_dir)

        # Install extension normally
        manager.install_from_directory(extension_dir, "0.1.0", register_commands=False)

        # Manually remove priority to simulate legacy extension
        ext_data = manager.registry.data["extensions"]["test-ext"]
        del ext_data["priority"]
        manager.registry._save()

        # list_installed should still return priority=10
        installed = manager.list_installed()
        assert len(installed) == 1
        assert installed[0]["priority"] == 10

    def test_mixed_legacy_and_new_extensions_ordering(self, temp_dir):
        """Legacy extensions (no priority) sort with default=10 among prioritized extensions."""
        extensions_dir = temp_dir / "extensions"
        extensions_dir.mkdir()

        registry = ExtensionRegistry(extensions_dir)

        # Add extension with explicit priority=5
        registry.add("ext-with-priority", {"version": "1.0.0", "priority": 5})

        # Add legacy extension without priority (manually)
        registry.data["extensions"]["legacy-ext"] = {
            "version": "1.0.0",
            "source": "local",
            "enabled": True,
            # No priority field
        }
        registry._save()

        # Add extension with priority=15
        registry.add("ext-low-priority", {"version": "1.0.0", "priority": 15})

        # Reload and check ordering
        registry2 = ExtensionRegistry(extensions_dir)
        result = registry2.list_by_priority()

        assert len(result) == 3
        # Order: ext-with-priority (5), legacy-ext (defaults to 10), ext-low-priority (15)
        assert result[0][0] == "ext-with-priority"
        assert result[1][0] == "legacy-ext"
        assert result[2][0] == "ext-low-priority"


class _StubManifest(ExtensionManifest):
    """ExtensionManifest stub for HookExecutor tests.

    Subclasses the real manifest so it satisfies ``register_hooks``'s type
    while bypassing the file-based parsing/validation pipeline. The inherited
    ``id`` and ``hooks`` properties read from ``data``, so populating ``data``
    is enough.
    """

    def __init__(self, ext_id: str, hooks: dict):
        self.data = {"extension": {"id": ext_id}, "hooks": hooks}


class TestHookExecutorRegistration:
    """Tests for HookExecutor.register_hooks / get_hooks_for_event with
    multi-entry hook events and per-entry priority ordering."""

    def test_register_hooks_single_mapping_back_compat(self, project_dir):
        """Single-mapping form continues to register exactly one entry with
        default priority."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.go"}})
        )

        config = executor.get_project_config()
        entries = config["hooks"]["after_tasks"]
        assert len(entries) == 1
        assert entries[0]["extension"] == "ext-a"
        assert entries[0]["command"] == "speckit.ext-a.go"
        assert entries[0]["priority"] == DEFAULT_HOOK_PRIORITY

    def test_register_hooks_multiple_entries_same_event(self, project_dir):
        """A list of mappings registers each entry under the same event."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.first", "description": "1st"},
                        {"command": "speckit.ext-a.second", "description": "2nd"},
                    ]
                },
            )
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert len(entries) == 2
        assert [e["command"] for e in entries] == [
            "speckit.ext-a.first",
            "speckit.ext-a.second",
        ]
        assert all(e["extension"] == "ext-a" for e in entries)

    def test_register_hooks_dedup_on_extension_and_command(self, project_dir):
        """Re-registering the same (extension, command) updates in place
        rather than appending a duplicate entry."""
        executor = HookExecutor(project_dir)
        manifest = _StubManifest(
            "ext-a",
            {
                "after_tasks": [
                    {"command": "speckit.ext-a.first", "description": "v1"},
                    {"command": "speckit.ext-a.second", "description": "v1"},
                ]
            },
        )
        executor.register_hooks(manifest)

        manifest.hooks["after_tasks"][0]["description"] = "v2"
        executor.register_hooks(manifest)

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert len(entries) == 2
        first = next(e for e in entries if e["command"] == "speckit.ext-a.first")
        assert first["description"] == "v2"

    def test_register_hooks_shape_change_removes_orphans(self, project_dir):
        """Reinstalling with a shorter hook shape (list → single mapping, or a
        shrunk list) purges the dropped commands instead of leaving orphans."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.first"},
                        {"command": "speckit.ext-a.second"},
                    ]
                },
            )
        )

        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.first"}})
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert [e["command"] for e in entries] == ["speckit.ext-a.first"]

    def test_register_hooks_single_to_list_reinstall_adds_entries(self, project_dir):
        """Reinstalling a single-mapping hook as a list adds the new entries."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.first"}})
        )
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.first"},
                        {"command": "speckit.ext-a.second"},
                    ]
                },
            )
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert [e["command"] for e in entries] == [
            "speckit.ext-a.first",
            "speckit.ext-a.second",
        ]

    def test_register_hooks_skips_entry_without_command(self, project_dir):
        """An entry lacking a command is skipped (defensive; validated
        manifests never reach this state)."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.go"},
                        {"optional": True},
                    ]
                },
            )
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert [e["command"] for e in entries] == ["speckit.ext-a.go"]

    def test_register_hooks_skips_non_dict_entry(self, project_dir):
        """A non-dict entry in a hook list is skipped rather than crashing
        (defensive; validated manifests never reach this state)."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {"after_tasks": [{"command": "speckit.ext-a.go"}, "not-a-mapping"]},
            )
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert [e["command"] for e in entries] == ["speckit.ext-a.go"]

    def test_register_hooks_purges_dropped_event_orphans(self, project_dir):
        """Re-registering without an event it previously declared purges this
        extension's entries from that event, scoped to this extension."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": {"command": "speckit.ext-a.tasks"},
                    "after_plan": {"command": "speckit.ext-a.plan"},
                    "after_implement": {"command": "speckit.ext-a.impl"},
                },
            )
        )
        executor.register_hooks(
            _StubManifest("ext-b", {"after_plan": {"command": "speckit.ext-b.plan"}})
        )

        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.tasks"}})
        )

        hooks = executor.get_project_config()["hooks"]
        assert [e["command"] for e in hooks["after_tasks"]] == ["speckit.ext-a.tasks"]
        assert [e["command"] for e in hooks["after_plan"]] == ["speckit.ext-b.plan"]
        assert "after_implement" not in hooks

    def test_register_hooks_dropping_all_hooks_purges_orphans(self, project_dir):
        """Reinstalling with an empty hooks mapping still purges this
        extension's entries, scoped to this extension."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.go"}})
        )
        executor.register_hooks(
            _StubManifest("ext-b", {"after_tasks": {"command": "speckit.ext-b.go"}})
        )

        executor.register_hooks(_StubManifest("ext-a", {}))

        hooks = executor.get_project_config()["hooks"]
        assert [e["command"] for e in hooks["after_tasks"]] == ["speckit.ext-b.go"]

    def test_register_hooks_empty_hooks_purge_survives_corrupt_entry(self, project_dir):
        """A corrupt non-dict entry already on disk does not break the
        empty-hooks orphan purge; it is dropped and valid entries survive."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.go"}})
        )
        executor.register_hooks(
            _StubManifest("ext-b", {"after_tasks": {"command": "speckit.ext-b.go"}})
        )
        config = executor.get_project_config()
        config["hooks"]["after_tasks"].append("corrupt-non-dict-entry")
        executor.save_project_config(config)

        executor.register_hooks(_StubManifest("ext-a", {}))

        hooks = executor.get_project_config()["hooks"]
        assert [e["command"] for e in hooks["after_tasks"]] == ["speckit.ext-b.go"]

    def test_register_hooks_duplicate_command_moves_to_end(self, project_dir):
        """A command repeated in one manifest keeps the last value and the last
        insertion position, so equal-priority tie order is 'last wins'."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.dup", "description": "first"},
                        {"command": "speckit.ext-a.other"},
                        {"command": "speckit.ext-a.dup", "description": "last"},
                    ]
                },
            )
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert [e["command"] for e in entries] == [
            "speckit.ext-a.other",
            "speckit.ext-a.dup",
        ]
        assert entries[-1]["description"] == "last"

    def test_register_hooks_preserves_other_extensions(self, project_dir):
        """Re-registering one extension must not disturb another extension's
        entries on the same event."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.go"}})
        )
        executor.register_hooks(
            _StubManifest("ext-b", {"after_tasks": {"command": "speckit.ext-b.go"}})
        )

        executor.register_hooks(
            _StubManifest("ext-a", {"after_tasks": {"command": "speckit.ext-a.go"}})
        )

        entries = executor.get_project_config()["hooks"]["after_tasks"]
        assert sorted(e["extension"] for e in entries) == ["ext-a", "ext-b"]

    def test_get_hooks_for_event_sorts_by_priority(self, project_dir):
        """Returned entries are sorted by priority ascending; equal priorities
        preserve insertion order via stable sort."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.mid", "priority": 10},
                        {"command": "speckit.ext-a.first", "priority": 1},
                        {"command": "speckit.ext-a.late", "priority": 20},
                        {"command": "speckit.ext-a.mid-tied", "priority": 10},
                    ]
                },
            )
        )

        ordered = executor.get_hooks_for_event("after_tasks")
        assert [e["command"] for e in ordered] == [
            "speckit.ext-a.first",
            "speckit.ext-a.mid",
            "speckit.ext-a.mid-tied",
            "speckit.ext-a.late",
        ]

    def test_get_hooks_for_event_orders_across_extensions(self, project_dir):
        """Priority controls execution order across extensions regardless of
        install order (Issue #2378 use case)."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-report",
                {"after_plan": {"command": "speckit.ext-report.run", "priority": 20}},
            )
        )
        executor.register_hooks(
            _StubManifest(
                "ext-verify",
                {"after_plan": {"command": "speckit.ext-verify.run", "priority": 5}},
            )
        )

        ordered = executor.get_hooks_for_event("after_plan")
        assert [e["command"] for e in ordered] == [
            "speckit.ext-verify.run",
            "speckit.ext-report.run",
        ]

    def test_get_hooks_for_event_treats_missing_priority_as_default(self, project_dir):
        """Entries persisted before priority was introduced should be sorted
        as if their priority equaled DEFAULT_HOOK_PRIORITY."""
        executor = HookExecutor(project_dir)
        # Legacy on-disk entry with no priority key.
        # register_hooks now always sets one, so write this state directly.
        executor.save_project_config({
            "installed": [],
            "settings": {"auto_execute_hooks": True},
            "hooks": {
                "after_tasks": [
                    {
                        "extension": "legacy",
                        "command": "speckit.legacy.go",
                        "enabled": True,
                    },
                    {
                        "extension": "newer",
                        "command": "speckit.newer.first",
                        "enabled": True,
                        "priority": 1,
                    },
                ]
            },
        })

        ordered = executor.get_hooks_for_event("after_tasks")
        assert [e["command"] for e in ordered] == [
            "speckit.newer.first",
            "speckit.legacy.go",
        ]

    def test_get_hooks_for_event_tolerates_corrupted_priority(self, project_dir):
        """A corrupted on-disk ``priority`` (non-numeric, None, or < 1) is
        normalized to the default instead of raising during sort."""
        executor = HookExecutor(project_dir)
        executor.save_project_config({
            "installed": [],
            "settings": {"auto_execute_hooks": True},
            "hooks": {
                "after_tasks": [
                    {
                        "extension": "corrupt",
                        "command": "speckit.corrupt.go",
                        "enabled": True,
                        "priority": "not-a-number",
                    },
                    {
                        "extension": "early",
                        "command": "speckit.early.go",
                        "enabled": True,
                        "priority": 1,
                    },
                ]
            },
        })

        ordered = executor.get_hooks_for_event("after_tasks")
        assert [e["command"] for e in ordered] == [
            "speckit.early.go",
            "speckit.corrupt.go",
        ]

    def test_unregister_hooks_removes_all_extension_entries(self, project_dir):
        """unregister_hooks removes every entry for the extension regardless
        of how many were registered to a given event."""
        executor = HookExecutor(project_dir)
        executor.register_hooks(
            _StubManifest(
                "ext-a",
                {
                    "after_tasks": [
                        {"command": "speckit.ext-a.first"},
                        {"command": "speckit.ext-a.second"},
                    ]
                },
            )
        )
        executor.register_hooks(
            _StubManifest("ext-b", {"after_tasks": {"command": "speckit.ext-b.solo"}})
        )

        executor.unregister_hooks("ext-a")

        entries = executor.get_project_config()["hooks"].get("after_tasks", [])
        assert [e["extension"] for e in entries] == ["ext-b"]


class TestHookInvocationRendering:
    """Test hook invocation formatting for different agent modes."""

    def test_kimi_hooks_render_skill_invocation(self, project_dir):
        """Kimi projects should render /skill:speckit-* invocations."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "kimi", "ai_skills": False}))

        hook_executor = HookExecutor(project_dir)
        message = hook_executor.format_hook_message(
            "before_plan",
            [
                {
                    "extension": "test-ext",
                    "command": "speckit.plan",
                    "optional": False,
                }
            ],
        )

        assert "Executing: `/skill:speckit-plan`" in message
        assert "EXECUTE_COMMAND: speckit.plan" in message
        assert "EXECUTE_COMMAND_INVOCATION: /skill:speckit-plan" in message

    def test_codex_hooks_render_dollar_skill_invocation(self, project_dir):
        """Codex projects with skills mode should render $speckit-* invocations."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "codex", "ai_skills": True}))

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "speckit.tasks",
                "optional": False,
            }
        )

        assert execution["command"] == "speckit.tasks"
        assert execution["invocation"] == "$speckit-tasks"

    def test_zcode_hooks_render_dollar_skill_invocation(self, project_dir):
        """ZCode projects with skills mode should render $speckit-* invocations."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "zcode", "ai_skills": True}))

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "speckit.tasks",
                "optional": False,
            }
        )

        assert execution["command"] == "speckit.tasks"
        assert execution["invocation"] == "$speckit-tasks"

    def test_non_boolean_ai_skills_keeps_default_hook_invocation(self, project_dir):
        """Corrupted truthy ai_skills values should not enable skill invocation."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(
            json.dumps({"ai": "codex", "ai_skills": "false"}), encoding="utf-8"
        )

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "speckit.tasks",
                "optional": False,
            }
        )

        assert execution["command"] == "speckit.tasks"
        assert execution["invocation"] == "/speckit.tasks"

    def test_cline_hooks_render_hyphenated_invocation(self, project_dir):
        """Cline projects should render /speckit-* invocations."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "cline"}))

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "speckit.tasks",
                "optional": False,
            }
        )

        assert execution["command"] == "speckit.tasks"
        assert execution["invocation"] == "/speckit-tasks"

    def test_cline_hooks_render_extension_command(self, project_dir):
        """Cline projects should render /speckit-my-ext-cmd for extension hooks."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "cline"}))

        hook_executor = HookExecutor(project_dir)
        # Test with a non-speckit. command
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "my-extension.do-something",
                "optional": False,
            }
        )

        assert execution["command"] == "my-extension.do-something"
        assert execution["invocation"] == "/speckit-my-extension-do-something"

    def test_forge_hooks_render_hyphenated_invocation(self, project_dir):
        """Forge projects should render /speckit-* invocations (like Cline)."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "forge"}))

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "speckit.tasks",
                "optional": False,
            }
        )

        assert execution["command"] == "speckit.tasks"
        assert execution["invocation"] == "/speckit-tasks"

    def test_forge_hooks_render_extension_command(self, project_dir):
        """Forge projects should render /speckit-my-ext-cmd for extension hooks."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "forge"}))

        hook_executor = HookExecutor(project_dir)
        execution = hook_executor.execute_hook(
            {
                "extension": "test-ext",
                "command": "my-extension.do-something",
                "optional": False,
            }
        )

        assert execution["command"] == "my-extension.do-something"
        assert execution["invocation"] == "/speckit-my-extension-do-something"

    def test_non_skill_command_keeps_slash_invocation(self, project_dir):
        """Custom hook commands should keep slash invocation style."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "kimi", "ai_skills": False}))

        hook_executor = HookExecutor(project_dir)
        message = hook_executor.format_hook_message(
            "before_tasks",
            [
                {
                    "extension": "test-ext",
                    "command": "pre_tasks_test",
                    "optional": False,
                }
            ],
        )

        assert "Executing: `/pre_tasks_test`" in message
        assert "EXECUTE_COMMAND: pre_tasks_test" in message
        assert "EXECUTE_COMMAND_INVOCATION: /pre_tasks_test" in message

    def test_extension_command_uses_hyphenated_skill_invocation(self, project_dir):
        """Multi-segment extension command ids should map to hyphenated skills."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "kimi", "ai_skills": False}))

        hook_executor = HookExecutor(project_dir)
        message = hook_executor.format_hook_message(
            "after_tasks",
            [
                {
                    "extension": "test-ext",
                    "command": "speckit.test-ext.hello",
                    "optional": False,
                }
            ],
        )

        assert "Executing: `/skill:speckit-test-ext-hello`" in message
        assert "EXECUTE_COMMAND: speckit.test-ext.hello" in message
        assert "EXECUTE_COMMAND_INVOCATION: /skill:speckit-test-ext-hello" in message

    def test_hook_executor_caches_init_options_lookup(self, project_dir, monkeypatch):
        """Init options should be loaded once per executor instance."""
        calls = {"count": 0}

        def fake_load_init_options(_project_root):
            calls["count"] += 1
            return {"ai": "kimi", "ai_skills": False}

        monkeypatch.setattr("specify_cli.load_init_options", fake_load_init_options)

        hook_executor = HookExecutor(project_dir)
        assert hook_executor._render_hook_invocation("speckit.plan") == "/skill:speckit-plan"
        assert hook_executor._render_hook_invocation("speckit.tasks") == "/skill:speckit-tasks"
        assert calls["count"] == 1

    def test_hook_message_falls_back_when_invocation_is_empty(self, project_dir):
        """Hook messages should still render actionable command placeholders."""
        init_options = project_dir / ".specify" / "init-options.json"
        init_options.parent.mkdir(parents=True, exist_ok=True)
        init_options.write_text(json.dumps({"ai": "kimi", "ai_skills": False}))

        hook_executor = HookExecutor(project_dir)
        message = hook_executor.format_hook_message(
            "after_tasks",
            [
                {
                    "extension": "test-ext",
                    "command": None,
                    "optional": False,
                }
            ],
        )

        assert "Executing: `/<missing command>`" in message
        assert "EXECUTE_COMMAND: <missing command>" in message
        assert "EXECUTE_COMMAND_INVOCATION: /<missing command>" in message










def test_extension_wrapper_resolves_ghes_asset_when_host_configured(tmp_path, monkeypatch):
    """End-to-end wiring: auth.json github host → GHES asset resolution."""
    from specify_cli.authentication import http as _auth_http
    from specify_cli.authentication.config import AuthConfigEntry
    from specify_cli.extensions import ExtensionCatalog

    monkeypatch.setattr(_auth_http, "_config_override", [
        AuthConfigEntry(hosts=("ghes.example",), provider="github",
                        auth="bearer", token="t"),
    ])
    catalog = ExtensionCatalog(tmp_path)

    captured = []

    @contextmanager
    def fake_open(url, timeout=None, extra_headers=None):
        captured.append(url)
        resp = MagicMock()
        resp.read.side_effect = io.BytesIO(json.dumps({
            "assets": [{"name": "ext.zip",
                        "url": "https://ghes.example/api/v3/repos/o/r/releases/assets/7"}]
        }).encode()).read
        yield resp

    monkeypatch.setattr(catalog, "_open_url", fake_open)

    resolved = catalog._resolve_github_release_asset_api_url(
        "https://ghes.example/o/r/releases/download/v1/ext.zip"
    )
    assert resolved == "https://ghes.example/api/v3/repos/o/r/releases/assets/7"
    assert captured == ["https://ghes.example/api/v3/repos/o/r/releases/tags/v1"]


class TestConfigManagerNonMappingYaml:
    """A non-mapping YAML config root must not crash config/hook resolution."""

    def _make(self, tmp_path, body: str):
        ext_dir = tmp_path / ".specify" / "extensions" / "jira"
        ext_dir.mkdir(parents=True)
        (ext_dir / "jira-config.yml").write_text(body, encoding="utf-8")
        return ConfigManager(tmp_path, "jira")

    def test_get_config_coerces_list_root(self, tmp_path):
        """A YAML list root previously raised AttributeError in _merge_configs."""
        cm = self._make(tmp_path, "- foo\n- bar\n")
        assert cm.get_config() == {}

    def test_get_config_coerces_scalar_root(self, tmp_path):
        cm = self._make(tmp_path, "just a string\n")
        assert cm.get_config() == {}

    def test_has_value_and_get_value_do_not_raise(self, tmp_path):
        cm = self._make(tmp_path, "- foo\n")
        assert cm.has_value("anything") is False
        assert cm.get_value("anything") is None

    def test_valid_local_config_layers_over_list_root_project_config(self, tmp_path):
        """A malformed project config must not block a valid local config."""
        ext_dir = tmp_path / ".specify" / "extensions" / "jira"
        ext_dir.mkdir(parents=True)
        (ext_dir / "jira-config.yml").write_text("- foo\n- bar\n", encoding="utf-8")
        (ext_dir / "local-config.yml").write_text(
            "notifications:\n  enabled: true\n", encoding="utf-8"
        )
        cm = ConfigManager(tmp_path, "jira")
        assert cm.get_value("notifications.enabled") is True

    def test_hook_condition_returns_false_without_raising(self, tmp_path):
        """`config.x is set` on a scalar-root config must evaluate cleanly.

        Before the fix, _merge_configs raised AttributeError and the
        exception was swallowed by should_execute_hook, silently disabling
        every config-based hook for the extension. Assert on
        _evaluate_condition directly so the crash isn't masked.
        """
        ext_dir = tmp_path / ".specify" / "extensions" / "jira"
        ext_dir.mkdir(parents=True)
        (ext_dir / "jira-config.yml").write_text("just a string\n", encoding="utf-8")
        executor = HookExecutor(tmp_path)
        assert executor._evaluate_condition("config.x is set", "jira") is False


class TestConfigManagerNonMappingManifestConfigSection:
    """A non-mapping `config:` section in extension.yml must not crash.

    Distinct from TestConfigManagerNonMappingYaml above: that class covers a
    malformed *root* of the project ``<id>-config.yml`` file, which
    ``_load_yaml_config`` already coerces to ``{}``. Here the YAML root of
    ``extension.yml`` is a well-formed mapping, but its own ``config:`` key
    (read by ``_get_extension_defaults`` for ``config.defaults``) is given
    the wrong shape -- e.g. a list instead of a mapping. That is one level
    deeper than ``_load_yaml_config``'s guard and was previously unchecked.
    """

    def _make(self, tmp_path, config_yaml_body: str):
        ext_dir = tmp_path / ".specify" / "extensions" / "jira"
        ext_dir.mkdir(parents=True)
        (ext_dir / "extension.yml").write_text(config_yaml_body, encoding="utf-8")
        return ConfigManager(tmp_path, "jira")

    def test_get_config_coerces_list_config_section(self, tmp_path):
        """A list `config:` section previously raised AttributeError.

        ``manifest_data.get("config", {}).get("defaults", {})`` assumed the
        'config' value was already a mapping; a list value made the chained
        `.get()` raise ``AttributeError: 'list' object has no attribute
        'get'`` instead of degrading like every other malformed config
        source in this class.
        """
        cm = self._make(tmp_path, "config:\n  - foo\n  - bar\n")
        assert cm.get_config() == {}

    def test_get_config_coerces_scalar_config_section(self, tmp_path):
        cm = self._make(tmp_path, "config: just-a-string\n")
        assert cm.get_config() == {}

    def test_get_config_coerces_non_mapping_defaults(self, tmp_path):
        """A non-mapping `config.defaults` value degrades to {} as well."""
        cm = self._make(tmp_path, "config:\n  defaults:\n    - foo\n")
        assert cm.get_config() == {}

    def test_valid_defaults_still_load(self, tmp_path):
        """The fix must not regress the well-formed shape."""
        cm = self._make(
            tmp_path,
            "config:\n  defaults:\n    feature:\n      enabled: true\n",
        )
        assert cm.get_value("feature.enabled") is True

    def test_hook_condition_returns_false_without_raising(self, tmp_path):
        """`config.x is set` against a malformed manifest config must not raise.

        Before the fix, _get_extension_defaults raised AttributeError and the
        exception was swallowed by should_execute_hook, silently disabling
        every config-based hook for the extension. Assert on
        _evaluate_condition directly so the crash isn't masked.
        """
        ext_dir = tmp_path / ".specify" / "extensions" / "jira"
        ext_dir.mkdir(parents=True)
        (ext_dir / "extension.yml").write_text("config:\n  - foo\n", encoding="utf-8")
        executor = HookExecutor(tmp_path)
        assert executor._evaluate_condition("config.x is set", "jira") is False


class TestConfigManagerTopLevelManifestDefaults:
    """A top-level `defaults:` in extension.yml must be loaded (#5084).

    The extension template and docs/extensions/api.md put defaults under a
    top-level ``defaults:`` key, but ``_get_extension_defaults`` only read
    ``config.defaults``, so an extension built from the template silently had
    no defaults at runtime.
    """

    def _make(self, tmp_path, manifest_body: str):
        ext_dir = tmp_path / ".specify" / "extensions" / "myext"
        ext_dir.mkdir(parents=True)
        (ext_dir / "extension.yml").write_text(manifest_body, encoding="utf-8")
        return ConfigManager(tmp_path, "myext")

    def test_top_level_defaults_load(self, tmp_path):
        cm = self._make(tmp_path, "defaults:\n  feature:\n    enabled: true\n")
        assert cm.get_config() == {"feature": {"enabled": True}}

    def test_shipped_template_defaults_load(self, tmp_path):
        """The defaults in extensions/template/extension.yml reach get_config()."""
        template = (
            Path(__file__).resolve().parent.parent
            / "extensions" / "template" / "extension.yml"
        ).read_text(encoding="utf-8")
        expected = yaml.safe_load(template)["defaults"]
        assert expected, "template no longer ships example defaults"
        cm = self._make(tmp_path, template)
        assert cm.get_config() == expected

    def test_config_defaults_win_on_conflict(self, tmp_path):
        cm = self._make(
            tmp_path,
            "defaults:\n  feature:\n    enabled: true\n    auto_sync: true\n"
            "config:\n  defaults:\n    feature:\n      auto_sync: false\n",
        )
        assert cm.get_config() == {"feature": {"enabled": True, "auto_sync": False}}

    def test_project_config_merges_over_top_level_defaults(self, tmp_path):
        cm = self._make(
            tmp_path, "defaults:\n  feature:\n    enabled: true\n    auto_sync: true\n"
        )
        (cm.extension_dir / "myext-config.yml").write_text(
            "feature:\n  enabled: false\n", encoding="utf-8"
        )
        assert cm.get_config() == {"feature": {"enabled": False, "auto_sync": True}}

    def test_non_mapping_top_level_defaults_is_ignored(self, tmp_path):
        cm = self._make(
            tmp_path,
            "defaults:\n  - foo\nconfig:\n  defaults:\n    feature:\n      enabled: true\n",
        )
        assert cm.get_config() == {"feature": {"enabled": True}}

    @pytest.mark.parametrize(
        "config_section",
        [
            "config:\n  - foo\n",
            "config: just-a-string\n",
            "config:\n  defaults:\n    - foo\n",
            "config:\n  defaults: just-a-string\n",
        ],
        ids=["list-config", "scalar-config", "list-defaults", "scalar-defaults"],
    )
    def test_top_level_defaults_survive_non_mapping_config(self, tmp_path, config_section):
        """A malformed `config` or `config.defaults` must not drop valid top-level defaults."""
        cm = self._make(
            tmp_path, "defaults:\n  feature:\n    enabled: true\n" + config_section
        )
        assert cm.get_config() == {"feature": {"enabled": True}}

    def test_hook_condition_sees_top_level_default(self, tmp_path):
        self._make(tmp_path, "defaults:\n  feature:\n    enabled: true\n")
        executor = HookExecutor(tmp_path)
        assert executor._evaluate_condition("config.feature.enabled is set", "myext") is True


class TestConfigManagerEnvPrefixCollision:
    """Prefix-colliding env vars must not crash or clobber nested config."""

    def test_scalar_then_nested_yields_nested(self, tmp_path, monkeypatch):
        """SPECKIT_X_CONNECTION=x then SPECKIT_X_CONNECTION_URL=y.

        The scalar-first order previously raised TypeError ('str' object
        does not support item assignment) when the walk indexed into 'x'.
        """
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION", "x")
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION_URL", "y")
        cm = ConfigManager(tmp_path, "testext")
        assert cm._get_env_config() == {"connection": {"url": "y"}}

    def test_nested_then_scalar_does_not_clobber(self, tmp_path, monkeypatch):
        """Reverse order previously returned {'connection': 'x'}, losing url."""
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION_URL", "y")
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION", "x")
        cm = ConfigManager(tmp_path, "testext")
        assert cm._get_env_config() == {"connection": {"url": "y"}}

    def test_colliding_env_does_not_disable_hook_condition(self, tmp_path, monkeypatch):
        """`config.connection.url is set` must stay True under colliding env.

        Before the fix the TypeError propagated into should_execute_hook's
        blanket `except Exception: return False`, silently disabling the hook.
        """
        ext_dir = tmp_path / ".specify" / "extensions" / "testext"
        ext_dir.mkdir(parents=True)
        (ext_dir / "testext-config.yml").write_text(
            "connection:\n  url: https://example.com\n", encoding="utf-8"
        )
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION", "x")
        monkeypatch.setenv("SPECKIT_TESTEXT_CONNECTION_URL", "y")
        executor = HookExecutor(tmp_path)
        # Exercise the public API: before the fix the TypeError was swallowed
        # by should_execute_hook's `except Exception: return False`, so the
        # hook was silently disabled (False); after the fix it returns True.
        assert executor.should_execute_hook(
            {"condition": "config.connection.url is set", "extension": "testext"}
        ) is True

    def test_malformed_env_names_ignored(self, tmp_path, monkeypatch):
        """A name with no key (SPECKIT_X_) or empty parts (consecutive
        underscores) must not create an entry under an empty key."""
        monkeypatch.setenv("SPECKIT_TESTEXT_", "orphan")  # no key at all
        monkeypatch.setenv("SPECKIT_TESTEXT_A__B", "z")   # empty middle part
        cm = ConfigManager(tmp_path, "testext")
        cfg = cm._get_env_config()
        assert "" not in cfg
        assert cfg == {"a": {"b": "z"}}


class TestConfigManagerCrossExtensionEnvLeak:
    """Cross-extension env-var leak: a longer, co-installed sibling ID must
    own its own env vars instead of leaking them into a shorter-prefix sibling.

    Before the fix, ``SPECKIT_GIT_HOOKS_URL`` (intended for a ``git-hooks``
    extension) also surfaced inside the ``git`` extension's config as
    ``{'hooks': {'url': ...}}`` because ``SPECKIT_GIT_`` is a strict prefix of
    ``SPECKIT_GIT_HOOKS_``.
    """

    def _install(self, project_root, ext_id):
        extensions_dir = project_root / ".specify" / "extensions"
        (extensions_dir / ext_id).mkdir(parents=True)
        # Register in the extension registry — the registry is the source of
        # truth for "installed" (a bare directory can be a config-only leftover
        # from ``ExtensionManager.remove(..., keep_config=True)``).
        ExtensionRegistry(extensions_dir).add(ext_id, {})

    def test_sibling_owns_longer_prefix_env(self, tmp_path, monkeypatch):
        """SPECKIT_GIT_HOOKS_URL belongs to git-hooks when co-installed with git."""
        self._install(tmp_path, "git")
        self._install(tmp_path, "git-hooks")
        monkeypatch.setenv("SPECKIT_GIT_URL", "for_git")
        monkeypatch.setenv("SPECKIT_GIT_HOOKS_URL", "for_git_hooks")

        git_cfg = ConfigManager(tmp_path, "git")._get_env_config()
        gh_cfg = ConfigManager(tmp_path, "git-hooks")._get_env_config()

        # 'git' must NOT see the git-hooks var — no cross-extension leak.
        assert git_cfg == {"url": "for_git"}
        # 'git-hooks' still receives its own var (unchanged behaviour).
        assert gh_cfg == {"url": "for_git_hooks"}

    def test_no_sibling_installed_keeps_legacy_absorption(self, tmp_path, monkeypatch):
        """Without a longer-prefix sibling installed, the legacy behaviour is
        preserved: ``SPECKIT_GIT_HOOKS_URL`` is absorbed as a nested key of
        the ``git`` extension. This keeps the fix strictly to the *collision*
        case and avoids surprising users who deliberately set a nested key
        via env with no sibling to disambiguate against.
        """
        self._install(tmp_path, "git")
        monkeypatch.setenv("SPECKIT_GIT_HOOKS_URL", "for_git_hooks")

        cfg = ConfigManager(tmp_path, "git")._get_env_config()
        assert cfg == {"hooks": {"url": "for_git_hooks"}}

    def test_non_prefix_sibling_ignored(self, tmp_path, monkeypatch):
        """A sibling whose ID does not extend our own is not a collision.

        e.g. current='git' and sibling='not-git' — 'not-git' normalized to
        'NOT_GIT' does not start with 'GIT_', so its presence must not
        influence git's env-var interpretation.
        """
        self._install(tmp_path, "git")
        self._install(tmp_path, "not-git")
        monkeypatch.setenv("SPECKIT_GIT_HOOKS_URL", "for_git_hooks")

        cfg = ConfigManager(tmp_path, "git")._get_env_config()
        assert cfg == {"hooks": {"url": "for_git_hooks"}}

    def test_boundary_prevents_false_positive(self, tmp_path, monkeypatch):
        """Sibling ID 'hook' (not 'hooks') must NOT eat env keys starting
        with 'hooks'. The trailing-underscore boundary in the sibling prefix
        prevents this false positive.
        """
        self._install(tmp_path, "git")
        self._install(tmp_path, "git-hook")
        monkeypatch.setenv("SPECKIT_GIT_HOOKS_URL", "for_git_key_hooks")

        # git-hook's prefix is 'HOOK_', which does not match 'HOOKS_URL',
        # so 'git' keeps the env var (single-installed semantics).
        cfg = ConfigManager(tmp_path, "git")._get_env_config()
        assert cfg == {"hooks": {"url": "for_git_key_hooks"}}

    def test_missing_extensions_dir_does_not_crash(self, tmp_path, monkeypatch):
        """A ConfigManager built against a project without ``.specify/extensions``
        (fresh project, ad-hoc test harness) must still evaluate env config
        rather than raising from the sibling scan.
        """
        # Note: no _install call — extensions dir intentionally absent.
        monkeypatch.setenv("SPECKIT_TESTEXT_URL", "v")

        cfg = ConfigManager(tmp_path, "testext")._get_env_config()
        assert cfg == {"url": "v"}

    def test_config_only_leftover_not_treated_as_sibling(self, tmp_path, monkeypatch):
        """A directory left behind by ``remove(..., keep_config=True)`` must
        NOT be treated as an installed sibling.

        ``ExtensionManager.remove(keep_config=True)`` preserves the extension
        directory (config files remain, dormant, for a possible reinstall) but
        removes the registry entry. The sibling scan is sourced from the
        registry, so a leftover ``git-hooks/`` directory without a registry
        entry must not silently discard ``SPECKIT_GIT_HOOKS_*`` from ``git``.
        """
        self._install(tmp_path, "git")
        # Simulate ``remove('git-hooks', keep_config=True)``: dir present,
        # config file preserved, but no registry entry.
        gh_dir = tmp_path / ".specify" / "extensions" / "git-hooks"
        gh_dir.mkdir(parents=True)
        (gh_dir / "git-hooks-config.yml").write_text("url: leftover\n")
        # Sanity: git-hooks is NOT registered.
        registry = ExtensionRegistry(tmp_path / ".specify" / "extensions")
        assert "git-hooks" not in registry.keys()

        monkeypatch.setenv("SPECKIT_GIT_HOOKS_URL", "for_git")

        cfg = ConfigManager(tmp_path, "git")._get_env_config()
        # git absorbs the var (no registered sibling owns it).
        assert cfg == {"hooks": {"url": "for_git"}}

    def test_non_utf8_registry_does_not_crash(self, tmp_path, monkeypatch):
        """A registry file with invalid text encoding must NOT propagate
        ``UnicodeDecodeError`` out of the sibling scan and abort every
        config read. ``ExtensionRegistry._load()`` catches ``JSONDecodeError``
        / ``FileNotFoundError`` only, so ``_sibling_extension_ids`` must
        additionally swallow ``UnicodeError`` and degrade to the documented
        pre-fix behaviour.
        """
        extensions_dir = tmp_path / ".specify" / "extensions"
        extensions_dir.mkdir(parents=True)
        # Write bytes that are not valid UTF-8 to the registry file.
        (extensions_dir / ExtensionRegistry.REGISTRY_FILE).write_bytes(
            b"\xff\xfe invalid utf-8 registry \xc3\x28"
        )
        monkeypatch.setenv("SPECKIT_TESTEXT_URL", "v")

        # Must not raise; must fall back to the "no siblings" path.
        cfg = ConfigManager(tmp_path, "testext")._get_env_config()
        assert cfg == {"url": "v"}





# ===== Extension Config Scaffolding Tests =====


class TestExtensionConfigScaffolding:
    """Test automatic config scaffolding during add/enable lifecycle."""

    def _make_extension(self, ext_dir, config_entries=None):
        """Create a minimal extension with optional config templates."""
        ext_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": "1.0",
            "extension": {
                "id": "test-ext",
                "name": "Test Extension",
                "version": "1.0.0",
                "description": "Test extension",
                "author": "Test",
                "repository": "https://github.com/test/test",
                "license": "MIT",
                "homepage": "https://github.com/test/test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [{
                    "name": "speckit.test-ext.example",
                    "file": "commands/example.md",
                    "description": "Example command",
                }],
            },
            "tags": ["test"],
        }
        if config_entries:
            manifest["provides"]["config"] = config_entries
        import yaml
        (ext_dir / "extension.yml").write_text(yaml.dump(manifest, default_flow_style=False))
        # Create command file so validation passes
        (ext_dir / "commands").mkdir(exist_ok=True)
        (ext_dir / "commands" / "example.md").write_text("# Example")
        return manifest

    def test_scaffold_config_deploys_template(self, tmp_path):
        """Config template lands where ConfigManager reads it, not in .specify/ root."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "config-template.yml",
            "description": "Test config",
            "required": True,
        }])
        (ext_dir / "config-template.yml").write_text("setting: default")

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == ["test-config.yml"]
        assert skipped == []
        assert failed == []
        # ConfigManager._get_project_config() reads
        # .specify/extensions/<id>/<name>, so that is where scaffolding must
        # put it. Deploying to the .specify/ root left the file somewhere the
        # extension never looks.
        assert (ext_dir / "test-config.yml").exists()
        assert (ext_dir / "test-config.yml").read_text() == "setting: default"
        assert not (specify_dir / "test-config.yml").exists()

    def test_scaffold_config_preserves_existing(self, tmp_path):
        """Existing config files should never be overwritten."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "config-template.yml",
            "description": "Test config",
            "required": True,
        }])
        (ext_dir / "config-template.yml").write_text("setting: default")
        (ext_dir / "test-config.yml").write_text("setting: custom")

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == ["test-config.yml"]
        assert failed == []
        assert (ext_dir / "test-config.yml").read_text() == "setting: custom"

    def test_scaffold_config_no_config_section(self, tmp_path):
        """Extensions without config section should return empty list."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir)

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == []

    def test_scaffold_config_missing_template_file(self, tmp_path):
        """Missing template files should be reported as failed."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "nonexistent.yml",
            "description": "Test config",
        }])

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["test-config.yml"]

    def test_scaffold_config_rejects_path_traversal(self, tmp_path):
        """Config names with path traversal should be rejected."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[
            {"name": "../etc/passwd", "template": "config.yml"},
            {"name": "safe.yml", "template": "../../secrets.yml"},
            {"name": "/absolute/path.yml", "template": "config.yml"},
        ])
        (ext_dir / "config.yml").write_text("safe: true")

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["../etc/passwd", "safe.yml", "/absolute/path.yml"]

    def test_scaffold_config_rejects_directory_template(self, tmp_path):
        """Directory templates should be rejected (must be regular files)."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "config-dir",
        }])
        (ext_dir / "config-dir").mkdir()

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["test-config.yml"]

    def test_scaffold_config_rejects_symlink_template(self, tmp_path):
        """Symlink templates should not be copied."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "config-link.yml",
        }])
        real_template = ext_dir / "config-template.yml"
        real_template.write_text("setting: default")
        (ext_dir / "config-link.yml").symlink_to(real_template)

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["test-config.yml"]
        assert not (specify_dir / "test-config.yml").exists()

    def test_scaffold_config_malformed_manifest(self, tmp_path):
        """Malformed config sections should not crash."""
        from specify_cli.extensions import ExtensionManager, ExtensionManifest
        import yaml
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        manifest_data = self._make_extension(ext_dir)
        manifest_data["provides"]["config"] = "not-a-list"
        (ext_dir / "extension.yml").write_text(yaml.dump(manifest_data))

        manifest = ExtensionManifest(ext_dir / "extension.yml")
        assert manifest.config == []

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["provides.config"]

    def test_scaffold_config_missing_manifest_returns_consistent_result(self, tmp_path):
        """A missing extension manifest should return the documented tuple."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        (project / ".specify").mkdir(parents=True)

        manager = ExtensionManager(project)

        assert manager.scaffold_config("missing") == ([], [], [])

    def test_scaffold_config_rejects_symlinked_config_root(self, tmp_path):
        """A symlinked .specify must not become the containment root.

        Resolving .specify first and trusting the result lets a symlink point
        anywhere: every target then satisfies relative_to and copy2 writes
        outside the project.
        """
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        project.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (project / ".specify").symlink_to(outside, target_is_directory=True)

        ext_dir = outside / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.yml",
            "template": "config-template.yml",
            "description": "Test config",
            "required": True,
        }])
        (ext_dir / "config-template.yml").write_text("setting: default")

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == []
        assert skipped == []
        assert failed == ["provides.config"]
        assert not (outside / "extensions" / "test-ext" / "test-config.yml").exists()

    def test_scaffold_config_rejects_targets_removal_would_not_preserve(self, tmp_path):
        """Only top-level *-config.yml targets are scaffolded.

        remove(keep_config=True) rmtree's every subdirectory and keeps only
        top-level -config.yml / -config.local.yml files, and the backup path
        globs the same pattern. Scaffolding anything else would hand the user a
        file that `extension add --force` silently replaces with the template
        default.
        """
        from specify_cli.extensions import ExtensionManager
        for target in ("nested/test-config.yml", "settings.yml", "test-config.yaml"):
            project = tmp_path / f"project-{target.replace('/', '_')}"
            specify_dir = project / ".specify"
            specify_dir.mkdir(parents=True)
            ext_dir = specify_dir / "extensions" / "test-ext"
            self._make_extension(ext_dir, config_entries=[{
                "name": target,
                "template": "config-template.yml",
                "description": "Test config",
                "required": True,
            }])
            (ext_dir / "config-template.yml").write_text("setting: default")

            manager = ExtensionManager(project)
            deployed, skipped, failed = manager.scaffold_config("test-ext")

            assert deployed == [], target
            assert skipped == [], target
            assert failed == [target], target

    def test_scaffold_config_accepts_local_override_name(self, tmp_path):
        """*-config.local.yml is preserved by removal, so it may be scaffolded."""
        from specify_cli.extensions import ExtensionManager
        project = tmp_path / "project"
        specify_dir = project / ".specify"
        specify_dir.mkdir(parents=True)
        ext_dir = specify_dir / "extensions" / "test-ext"
        self._make_extension(ext_dir, config_entries=[{
            "name": "test-config.local.yml",
            "template": "config-template.yml",
            "description": "Test config",
            "required": True,
        }])
        (ext_dir / "config-template.yml").write_text("setting: default")

        manager = ExtensionManager(project)
        deployed, skipped, failed = manager.scaffold_config("test-ext")

        assert deployed == ["test-config.local.yml"]
        assert failed == []


def test_ensure_executable_scripts_only_selected_files(tmp_path, monkeypatch):
    import os
    from specify_cli import ensure_executable_scripts

    if os.name == "nt":
        pytest.skip("POSIX permissions required")
    selected = tmp_path / "selected.sh"
    other = tmp_path / "other.sh"
    nonshebang = tmp_path / "nonshebang.sh"
    for path in (selected, other, nonshebang):
        path.write_text("echo ok\n" if path == nonshebang else "#!/bin/sh\necho ok\n")
        path.chmod(0o600)
    ensure_executable_scripts(tmp_path, files=[selected, nonshebang])
    assert selected.stat().st_mode & 0o100
    assert not other.stat().st_mode & 0o111
    assert not nonshebang.stat().st_mode & 0o111
    monkeypatch.setattr("specify_cli.os.name", "nt")
    ensure_executable_scripts(tmp_path, files=[other])
    assert not other.stat().st_mode & 0o111
