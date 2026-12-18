"""Tests for preset layer resolution and composition in specify_cli.presets._resolver."""

import json
from pathlib import Path

import pytest
import yaml

from specify_cli.extensions import ExtensionRegistry
from specify_cli.presets import (
    PresetManager,
    PresetRegistry,
    PresetResolver,
    PresetValidationError,
)
from specify_cli.presets._manifest import PresetSectionValidationError
from tests.specify_cli.presets._helpers import (
    CORE_TEMPLATE_NAMES,
    install_self_test_preset,
)
from tests.specify_cli.presets._helpers import create_pack as _create_pack
from tests.parity_helpers import install_section_stack


@pytest.mark.parametrize("kind", ["template", "command"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_section_replacement_preserves_raw_document(tmp_path, kind, newline):
    base = "---\ndescription: 'Keep exact quoting'\n---\n\n# Doc\n## Target\nold\n### Child\nnested\n## Next\nupstream"
    base = base.replace("\n", newline)
    name, _ = install_section_stack(tmp_path, base, "new\n", kind=kind)
    expected = base[:base.index("old")] + "new\n" + base[base.index("## Next"):]
    assert PresetResolver(tmp_path).resolve_content(name, kind) == expected


@pytest.mark.parametrize(
    "content,code,count",
    [("# Missing\n", "SECTION_NOT_FOUND", 0), ("## Target\n## TARGET!\n", "SECTION_AMBIGUOUS", 2)],
)
def test_section_replacement_selection_errors(tmp_path, content, code, count):
    name, body = install_section_stack(tmp_path, content, "")
    with pytest.raises(PresetValidationError) as caught:
        PresetResolver(tmp_path).resolve_content(name)
    details = json.loads(str(caught.value))
    assert details["code"] == code
    assert details["match_count"] == count
    assert details["contribution"] == str(body)
    assert details["preset"] == "team"


def test_section_invalid_declaration_cannot_fall_back_to_whole_file(tmp_path):
    name, _ = install_section_stack(tmp_path, "## Target\nold\n", "wrong full file", selector=None)
    with pytest.raises(PresetValidationError, match="selector"):
        PresetResolver(tmp_path).resolve_content(name)


def test_section_without_base_fails_explicitly(tmp_path):
    name, _ = install_section_stack(tmp_path, "## Target\nold\n", "new\n")
    (tmp_path / ".specify/templates" / f"{name}.md").unlink()
    with pytest.raises(PresetValidationError, match="no replace base"):
        PresetResolver(tmp_path).resolve_content(name)


@pytest.mark.parametrize("unreadable", ["body", "base"])
def test_section_unreadable_input_fails_explicitly(tmp_path, unreadable):
    name, body = install_section_stack(tmp_path, "## Target\nold\n", "new\n")
    path = body if unreadable == "body" else tmp_path / ".specify/templates" / f"{name}.md"
    path.write_bytes(b"\xff")
    with pytest.raises(PresetValidationError, match="Could not read"):
        PresetResolver(tmp_path).resolve_content(name)


@pytest.mark.parametrize("field", ["file", "name", "type", "version", "schema_version"])
def test_invalid_section_manifest_never_uses_convention_fallback(tmp_path, field):
    name, body = install_section_stack(tmp_path, "## Target\nold\n", "new\n")
    manifest_path = body.parent / "preset.yml"
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if field == "version":
        data["preset"][field] = 5
    elif field == "schema_version":
        data[field] = "invalid"
    else:
        data["provides"]["templates"][0][field] = 5
    manifest_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    conventional = body.parent / "templates" / f"{name}.md"
    conventional.parent.mkdir()
    conventional.write_text("Wrong full-file fallback\n", encoding="utf-8")
    with pytest.raises(PresetValidationError):
        PresetResolver(tmp_path).resolve_content(name)


@pytest.mark.parametrize("kind", ["template", "command"])
@pytest.mark.parametrize("winner", ["override", "preset", "wrapped-preset"])
def test_hidden_invalid_section_presets_do_not_block_replace(tmp_path, kind, winner):
    name, body = install_section_stack(
        tmp_path, "## Target\nold\n", "invalid lower contribution\n", selector=None, kind=kind,
    )
    expected = "# Winning replacement\n"
    presets = body.parent.parent
    data = yaml.safe_load((body.parent / "preset.yml").read_text(encoding="utf-8"))
    registry = PresetRegistry(presets)
    registry.add("team", {"priority": 20, "enabled": True})
    if winner == "override":
        override = tmp_path / ".specify/templates/overrides" / f"{name}.md"
        override.parent.mkdir()
        override.write_bytes(expected.encode("utf-8"))
    else:
        for preset_id, priority, strategy, content in [
            ("winner", 10, "replace", expected),
            *([("outer", 5, "wrap", "before\n{CORE_TEMPLATE}\nafter")] if winner == "wrapped-preset" else []),
        ]:
            directory = presets / preset_id
            directory.mkdir()
            manifest = json.loads(json.dumps(data))
            manifest["preset"]["id"] = preset_id
            entry = manifest["provides"]["templates"][0]
            entry["strategy"] = strategy
            del entry["selector"]
            (directory / "preset.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
            (directory / "body.md").write_bytes(content.encode("utf-8"))
            registry.add(preset_id, {"priority": priority, "enabled": True})
        if winner == "wrapped-preset":
            expected = f"before\n{expected}\nafter"
    resolver = PresetResolver(tmp_path)
    assert resolver.resolve_content(name, kind) == expected


class TestPresetResolver:
    """Test PresetResolver priority stack."""

    def test_resolve_core_template(self, project_dir):
        """Test resolving a core template."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert result.name == "spec-template.md"
        assert "Core Spec Template" in result.read_text()

    def test_resolve_nonexistent(self, project_dir):
        """Test resolving a nonexistent template returns None."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("nonexistent-template")
        assert result is None

    def test_resolver_ignores_traversing_registry_ids(self, project_dir):
        """Registry IDs cannot escape preset or extension install roots."""
        for registry_dir, registry_key, outside_name in (
            ("presets", "presets", "outside-preset"),
            ("extensions", "extensions", "outside-extension"),
        ):
            outside = project_dir.parent / outside_name
            (outside / "templates").mkdir(parents=True)
            (outside / "templates" / "spec-template.md").write_text(
                f"# Sensitive {registry_key}\n",
                encoding="utf-8",
            )
            installed = project_dir / ".specify" / registry_dir
            installed.mkdir(parents=True, exist_ok=True)
            (installed / ".registry").write_text(
                json.dumps(
                    {
                        registry_key: {
                            f"../../../{outside_name}": {
                                "enabled": True,
                                "priority": 1,
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

        content = PresetResolver(project_dir).resolve_content("spec-template")

        assert content is not None
        assert "Core Spec Template" in content
        assert "Sensitive" not in content

    def test_resolve_higher_priority_pack_wins(self, project_dir, temp_dir, valid_pack_data):
        """Test that a pack with lower priority number wins over higher number."""
        manager = PresetManager(project_dir)

        # Create pack A (priority 10 — lower precedence)
        pack_a_dir = temp_dir / "pack-a"
        pack_a_dir.mkdir()
        data_a = {**valid_pack_data}
        data_a["preset"] = {**valid_pack_data["preset"], "id": "pack-a", "name": "Pack A"}
        with open(pack_a_dir / "preset.yml", 'w') as f:
            yaml.dump(data_a, f)
        (pack_a_dir / "templates").mkdir()
        (pack_a_dir / "templates" / "spec-template.md").write_text("# From Pack A\n")

        # Create pack B (priority 1 — higher precedence)
        pack_b_dir = temp_dir / "pack-b"
        pack_b_dir.mkdir()
        data_b = {**valid_pack_data}
        data_b["preset"] = {**valid_pack_data["preset"], "id": "pack-b", "name": "Pack B"}
        with open(pack_b_dir / "preset.yml", 'w') as f:
            yaml.dump(data_b, f)
        (pack_b_dir / "templates").mkdir()
        (pack_b_dir / "templates" / "spec-template.md").write_text("# From Pack B\n")

        # Install A first (priority 10), B second (priority 1)
        manager.install_from_directory(pack_a_dir, "0.1.5", priority=10)
        manager.install_from_directory(pack_b_dir, "0.1.5", priority=1)

        # Pack B should win because lower priority number
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert "From Pack B" in result.read_text()

    def test_resolve_override_takes_priority(self, project_dir):
        """Test that project overrides take priority over core."""
        # Create override
        overrides_dir = project_dir / ".specify" / "templates" / "overrides"
        overrides_dir.mkdir(parents=True)
        override = overrides_dir / "spec-template.md"
        override.write_text("# Override Spec Template\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert "Override Spec Template" in result.read_text()

    def test_resolve_pack_takes_priority_over_core(self, project_dir, pack_dir):
        """Test that installed packs take priority over core templates."""
        # Install the pack
        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert "Custom Spec Template" in result.read_text()

    def _install_pack_with_manifest_file(self, project_dir, *, extra_file=False):
        """Create a pack whose manifest declares a NON-convention file: path.

        Returns the pack dir under the project. The declared file lives at
        custom/spec.md (not the convention templates/spec-template.md).
        """
        presets_dir = project_dir / ".specify" / "presets"
        pack_dir = presets_dir / "mypack"
        (pack_dir / "custom").mkdir(parents=True)
        (pack_dir / "custom" / "spec.md").write_text(
            "# Manifest-declared Spec\n", encoding="utf-8"
        )
        if extra_file:
            # An undeclared convention-path file the manifest points away from.
            (pack_dir / "templates").mkdir()
            (pack_dir / "templates" / "spec-template.md").write_text(
                "# Stray Convention Spec\n", encoding="utf-8"
            )
        manifest = {
            "schema_version": "1.0",
            "preset": {
                "id": "mypack",
                "name": "My Pack",
                "version": "1.0.0",
                "description": "declares a non-convention file path",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "templates": [
                    {
                        "type": "template",
                        "name": "spec-template",
                        "file": "custom/spec.md",
                        "strategy": "replace",
                    }
                ]
            },
        }
        with open(pack_dir / "preset.yml", "w") as f:
            yaml.dump(manifest, f)
        PresetRegistry(presets_dir).add(
            "mypack", {"version": "1.0.0", "priority": 10}
        )
        return pack_dir

    def test_resolve_uses_manifest_declared_file_path(self, project_dir):
        """resolve() must honor a manifest-declared non-convention file: path.

        Previously the tier-2 loop was convention-only, so it returned the
        core template and resolve_with_source() misattributed source='core',
        diverging from collect_all_layers()/resolve_content().
        """
        pack_dir = self._install_pack_with_manifest_file(project_dir)
        resolver = PresetResolver(project_dir)

        result = resolver.resolve("spec-template")
        assert result == pack_dir / "custom" / "spec.md"
        assert "Manifest-declared Spec" in result.read_text()

        sourced = resolver.resolve_with_source("spec-template")
        assert sourced is not None
        assert "mypack" in sourced["source"]
        # resolve() must agree with collect_all_layers()'s top layer.
        layers = resolver.collect_all_layers("spec-template")
        assert Path(layers[0]["path"]) == pack_dir / "custom" / "spec.md"

    def test_resolve_manifest_file_wins_over_undeclared_convention_file(
        self, project_dir
    ):
        """A stray convention-path file must not shadow the manifest's file:."""
        pack_dir = self._install_pack_with_manifest_file(
            project_dir, extra_file=True
        )
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result == pack_dir / "custom" / "spec.md"
        assert "Manifest-declared Spec" in result.read_text()

    def test_resolve_skips_convention_when_manifest_file_missing(self, project_dir):
        """When the manifest declares a file: that does not exist, resolve()
        must NOT fall back to a convention file in the same pack (that would
        mask a typo) — it skips the pack and resolves core instead."""
        presets_dir = project_dir / ".specify" / "presets"
        pack_dir = presets_dir / "mypack"
        # Manifest declares custom/spec.md (MISSING); a convention file exists
        # in the pack and must NOT be used.
        (pack_dir / "templates").mkdir(parents=True)
        (pack_dir / "templates" / "spec-template.md").write_text(
            "# Stray Convention Spec\n", encoding="utf-8"
        )
        manifest = {
            "schema_version": "1.0",
            "preset": {
                "id": "mypack",
                "name": "My Pack",
                "version": "1.0.0",
                "description": "declares a missing file path",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "templates": [
                    {
                        "type": "template",
                        "name": "spec-template",
                        "file": "custom/spec.md",
                        "strategy": "replace",
                    }
                ]
            },
        }
        with open(pack_dir / "preset.yml", "w") as f:
            yaml.dump(manifest, f)
        PresetRegistry(presets_dir).add(
            "mypack", {"version": "1.0.0", "priority": 10}
        )

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        content = result.read_text()
        assert "Stray Convention Spec" not in content  # pack convention skipped
        assert "Core Spec Template" in content  # fell through to core

    def test_resolve_skips_convention_when_manifest_file_is_directory(
        self, project_dir
    ):
        """When the manifest's file: path resolves to a DIRECTORY (not a regular
        file), resolve()/collect_all_layers() must treat it as missing — exists()
        would accept it and downstream read_text() on a directory would crash.
        The pack is skipped (no convention fallback), so core wins."""
        presets_dir = project_dir / ".specify" / "presets"
        pack_dir = presets_dir / "mypack"
        # Declared file: custom/spec.md is created as a DIRECTORY.
        (pack_dir / "custom" / "spec.md").mkdir(parents=True)
        # A convention file also exists and must NOT be used.
        (pack_dir / "templates").mkdir(parents=True)
        (pack_dir / "templates" / "spec-template.md").write_text(
            "# Stray Convention Spec\n", encoding="utf-8"
        )
        manifest = {
            "schema_version": "1.0",
            "preset": {
                "id": "mypack",
                "name": "My Pack",
                "version": "1.0.0",
                "description": "declares a file: that is actually a directory",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "templates": [
                    {
                        "type": "template",
                        "name": "spec-template",
                        "file": "custom/spec.md",
                        "strategy": "replace",
                    }
                ]
            },
        }
        with open(pack_dir / "preset.yml", "w") as f:
            yaml.dump(manifest, f)
        PresetRegistry(presets_dir).add(
            "mypack", {"version": "1.0.0", "priority": 10}
        )

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert result.is_file()  # never a directory
        content = result.read_text()
        assert "Stray Convention Spec" not in content  # pack convention skipped
        assert "Core Spec Template" in content  # fell through to core
        # collect_all_layers() must agree: the directory is not a layer.
        layers = resolver.collect_all_layers("spec-template")
        assert all(Path(layer["path"]).is_file() for layer in layers)
        assert all(
            Path(layer["path"]) != pack_dir / "custom" / "spec.md"
            for layer in layers
        )

    def test_resolve_override_takes_priority_over_pack(self, project_dir, pack_dir):
        """Test that overrides take priority over installed packs."""
        # Install the pack
        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        # Create override
        overrides_dir = project_dir / ".specify" / "templates" / "overrides"
        overrides_dir.mkdir(parents=True)
        override = overrides_dir / "spec-template.md"
        override.write_text("# Override Spec Template\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        assert "Override Spec Template" in result.read_text()

    def test_resolve_extension_provided_templates(self, project_dir):
        """Test resolving templates provided by extensions."""
        # Create extension with templates
        ext_dir = project_dir / ".specify" / "extensions" / "my-ext"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "custom-template.md"
        ext_template.write_text("# Extension Custom Template\n")

        # Register extension in registry
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("my-ext", {"version": "1.0.0", "priority": 10})

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("custom-template")
        assert result is not None
        assert "Extension Custom Template" in result.read_text()

    def test_resolve_disabled_extension_templates_skipped(self, project_dir):
        """Test that disabled extension templates are not resolved."""
        # Create extension with templates
        ext_dir = project_dir / ".specify" / "extensions" / "disabled-ext"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "disabled-template.md"
        ext_template.write_text("# Disabled Extension Template\n")

        # Register extension as disabled
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("disabled-ext", {"version": "1.0.0", "priority": 1, "enabled": False})

        # Template should NOT be resolved because extension is disabled
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("disabled-template")
        assert result is None, "Disabled extension template should not be resolved"

    def test_resolve_disabled_extension_not_picked_up_as_unregistered(self, project_dir):
        """Test that disabled extensions are not picked up via unregistered dir scan."""
        # Create extension directory with templates
        ext_dir = project_dir / ".specify" / "extensions" / "test-disabled-ext"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "unique-disabled-template.md"
        ext_template.write_text("# Should Not Resolve\n")

        # Register the extension but disable it
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("test-disabled-ext", {"version": "1.0.0", "enabled": False})

        # Verify the template is NOT resolved (even though the directory exists)
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("unique-disabled-template")
        assert result is None, "Disabled extension should not be picked up as unregistered"

    @pytest.mark.parametrize(
        "registry_bytes",
        [b"{ not valid json", b'{"extensions": []}', b"[]"],
        ids=["invalid_json", "non_mapping_extensions", "non_mapping_root"],
    )
    def test_resolve_fails_closed_on_corrupt_extension_registry(
        self, project_dir, registry_bytes
    ):
        """A corrupt extension registry must fail closed rather than let the
        directory scan admit every on-disk extension as enabled."""
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_templates_dir = extensions_dir / "sneaky-ext" / "templates"
        ext_templates_dir.mkdir(parents=True)
        (ext_templates_dir / "custom-template.md").write_text(
            "# Should not be served\n"
        )
        (extensions_dir / ".registry").write_bytes(registry_bytes)

        resolver = PresetResolver(project_dir)
        with pytest.raises(PresetValidationError, match="Invalid extension registry"):
            resolver._get_all_extensions_by_priority()
        with pytest.raises(PresetValidationError, match="Invalid extension registry"):
            resolver.resolve("custom-template")

    def test_resolve_fails_closed_when_registry_is_directory(self, project_dir):
        """A directory at the registry path must fail closed, not be treated as
        an absent registry that enables every on-disk extension."""
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_templates_dir = extensions_dir / "sneaky-ext" / "templates"
        ext_templates_dir.mkdir(parents=True)
        (ext_templates_dir / "custom-template.md").write_text(
            "# Should not be served\n"
        )
        (extensions_dir / ".registry").mkdir()

        resolver = PresetResolver(project_dir)
        with pytest.raises(PresetValidationError, match="Invalid extension registry"):
            resolver.resolve("custom-template")

    def test_resolve_fails_closed_when_registry_is_broken_symlink(self, project_dir):
        """A dangling ``.registry`` symlink must fail closed. ``Path.exists()``
        follows symlinks and would mistake it for an absent registry, reopening
        the fail-open directory scan."""
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_templates_dir = extensions_dir / "sneaky-ext" / "templates"
        ext_templates_dir.mkdir(parents=True)
        (ext_templates_dir / "custom-template.md").write_text(
            "# Should not be served\n"
        )
        (extensions_dir / ".registry").symlink_to(
            extensions_dir / "does-not-exist"
        )

        registry = ExtensionRegistry(extensions_dir)
        assert registry.is_corrupt()
        resolver = PresetResolver(project_dir)
        with pytest.raises(PresetValidationError, match="Invalid extension registry"):
            resolver.resolve("custom-template")

    def test_resolve_pack_over_extension(self, project_dir, pack_dir, temp_dir, valid_pack_data):
        """Test that pack templates take priority over extension templates."""
        # Create extension with templates
        ext_dir = project_dir / ".specify" / "extensions" / "my-ext"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "spec-template.md"
        ext_template.write_text("# Extension Spec Template\n")

        # Install a pack with the same template
        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("spec-template")
        assert result is not None
        # Pack should win over extension
        assert "Custom Spec Template" in result.read_text()

    def test_resolve_with_source_core(self, project_dir):
        """Test resolve_with_source for core template."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("spec-template")
        assert result is not None
        assert result["source"] == "core"
        assert "spec-template.md" in result["path"]

    def test_resolve_with_source_core_name_starting_with_overrides(self, project_dir):
        """A core filename sharing the overrides prefix is still core."""
        core = project_dir / ".specify" / "templates" / "overrides-report.md"
        core.write_text("# Core report\n")

        result = PresetResolver(project_dir).resolve_with_source("overrides-report")

        assert result == {"path": str(core), "source": "core"}

    def test_resolve_with_source_override(self, project_dir):
        """Test resolve_with_source for override template."""
        overrides_dir = project_dir / ".specify" / "templates" / "overrides"
        overrides_dir.mkdir(parents=True)
        override = overrides_dir / "spec-template.md"
        override.write_text("# Override\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("spec-template")
        assert result is not None
        assert result["source"] == "project override"

    def test_resolve_with_source_pack(self, project_dir, pack_dir):
        """Test resolve_with_source for pack template."""
        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("spec-template")
        assert result is not None
        assert "test-pack" in result["source"]
        assert "v1.0.0" in result["source"]

    def test_resolve_with_source_extension(self, project_dir):
        """Test resolve_with_source for extension-provided template."""
        ext_dir = project_dir / ".specify" / "extensions" / "my-ext"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "unique-template.md"
        ext_template.write_text("# Unique\n")

        # Register extension in registry
        extensions_dir = project_dir / ".specify" / "extensions"
        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("my-ext", {"version": "1.0.0", "priority": 10})

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("unique-template")
        assert result is not None
        assert result["source"] == "extension:my-ext v1.0.0"

    def test_resolve_with_source_not_found(self, project_dir):
        """Test resolve_with_source for nonexistent template."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("nonexistent")
        assert result is None

    def test_resolve_skips_hidden_extension_dirs(self, project_dir):
        """Test that hidden directories in extensions are skipped."""
        ext_dir = project_dir / ".specify" / "extensions" / ".backup"
        ext_templates_dir = ext_dir / "templates"
        ext_templates_dir.mkdir(parents=True)
        ext_template = ext_templates_dir / "hidden-template.md"
        ext_template.write_text("# Hidden\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("hidden-template")
        assert result is None

    def test_collect_all_layers_finds_bundled_core_without_specify_commands(
        self, project_dir
    ):
        """Tier-5 fallback locates the bundled core command when
        .specify/templates/commands/ has no matching file.

        Regression test for #3086: a stale ``.parent`` chain made the
        source-checkout fallback resolve to ``src/templates/...`` (which does
        not exist), so ``wrap`` presets found no base layer. The fallback must
        resolve against the real repo-root ``templates/commands`` tree.
        """
        # project_dir's commands dir is empty, so tier-4 cannot satisfy this.
        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("speckit.implement", "command")
        assert layers, "expected a bundled core base layer to be found"
        assert layers[-1]["source"] == "core (bundled)"
        assert layers[-1]["path"].parts[-2:] == ("commands", "implement.md")

    def test_resolve_command_falls_back_to_bundled_core(self, project_dir):
        """resolve() tier-5 returns the bundled core command when
        .specify/templates/commands/ lacks it (regression for #3086)."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("speckit.implement", "command")
        assert result is not None
        assert result.parts[-2:] == ("commands", "implement.md")


class TestResolveCore:
    """Test PresetResolver.resolve_core() skips the installed-presets tier."""

    def test_resolve_core_does_not_return_preset_files(self, project_dir):
        """resolve_core must not return files from .specify/presets/."""
        preset_cmd_dir = project_dir / ".specify" / "presets" / "my-preset" / "commands"
        preset_cmd_dir.mkdir(parents=True)
        (preset_cmd_dir / "specify.md").write_text("---\ndescription: preset wrap\n---\n\nwrap body\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_core("specify", "command")
        # The preset file must never be returned — but the bundled core may be.
        if result is not None:
            assert "presets" not in result.parts

    def test_resolve_core_returns_core_template(self, project_dir):
        """resolve_core falls through to core templates (tier 4)."""
        core_cmd_dir = project_dir / ".specify" / "templates" / "commands"
        core_cmd_dir.mkdir(parents=True, exist_ok=True)
        (core_cmd_dir / "specify.md").write_text("---\ndescription: core\n---\n\ncore body\n")

        # Also place a preset file — resolve_core must still return the core
        preset_cmd_dir = project_dir / ".specify" / "presets" / "my-preset" / "commands"
        preset_cmd_dir.mkdir(parents=True)
        (preset_cmd_dir / "specify.md").write_text("---\ndescription: preset wrap\n---\n\nwrap body\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_core("specify", "command")
        assert result is not None
        assert "presets" not in result.parts
        assert result.parts[-3:] == ("templates", "commands", "specify.md")

    def test_resolve_core_returns_override(self, project_dir):
        """resolve_core returns tier-1 override if present."""
        override_dir = project_dir / ".specify" / "templates" / "overrides"
        override_dir.mkdir(parents=True)
        (override_dir / "specify.md").write_text("---\ndescription: override\n---\n\noverride body\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_core("specify", "command")
        assert result is not None
        assert result.parts[-2:] == ("overrides", "specify.md")

    def test_resolve_core_returns_extension_template(self, project_dir):
        """resolve_core returns extension templates (tier 3)."""
        ext_cmd_dir = project_dir / ".specify" / "extensions" / "myext" / "commands"
        ext_cmd_dir.mkdir(parents=True)
        (ext_cmd_dir / "myext-cmd.md").write_text("---\ndescription: ext\n---\n\next body\n")

        resolver = PresetResolver(project_dir)
        result = resolver.resolve_core("myext-cmd", "command")
        assert result is not None
        assert result.parts[-4:-1] == ("extensions", "myext", "commands")

    def test_resolve_core_returns_none_when_nothing_found(self, project_dir):
        """resolve_core returns None when no file found in tiers 1/3/4."""
        resolver = PresetResolver(project_dir)
        result = resolver.resolve_core("nonexistent", "command")
        assert result is None

    def test_resolve_extension_command_via_manifest_skips_oserror_manifests(self, project_dir):
        """resolve_extension_command_via_manifest skips extensions whose manifest raises OSError."""
        import unittest.mock as mock

        ext_dir = project_dir / ".specify" / "extensions" / "bad-ext"
        cmd_dir = ext_dir / "commands"
        cmd_dir.mkdir(parents=True)
        (cmd_dir / "mycmd.md").write_text("---\ndescription: d\n---\n\nbody\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: bad-ext\n  name: Bad\n  version: 1.0.0\n"
            "  description: d\n  author: a\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n  commands:\n"
            "    - name: speckit.bad-ext.mycmd\n"
            "      file: commands/mycmd.md\n"
            "      description: My command\n"
        )

        resolver = PresetResolver(project_dir)
        # Simulate a permission error when opening the manifest file.
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            result = resolver.resolve_extension_command_via_manifest("speckit.bad-ext.mycmd")

        assert result is None, "OSError during manifest load must be silently skipped"


class TestExtensionPriorityResolution:
    """Test extension priority resolution with registered and unregistered extensions."""

    def test_unregistered_beats_registered_with_lower_precedence(self, project_dir):
        """Unregistered extension (implicit priority 10) beats registered with priority 20."""
        extensions_dir = project_dir / ".specify" / "extensions"
        extensions_dir.mkdir(parents=True, exist_ok=True)

        # Create registered extension with priority 20 (lower precedence than 10)
        registered_dir = extensions_dir / "registered-ext"
        (registered_dir / "templates").mkdir(parents=True)
        (registered_dir / "templates" / "test-template.md").write_text("# From Registered\n")

        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("registered-ext", {"version": "1.0.0", "priority": 20})

        # Create unregistered extension directory (implicit priority 10)
        unregistered_dir = extensions_dir / "unregistered-ext"
        (unregistered_dir / "templates").mkdir(parents=True)
        (unregistered_dir / "templates" / "test-template.md").write_text("# From Unregistered\n")

        # Unregistered (priority 10) should beat registered (priority 20)
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("test-template")
        assert result is not None
        assert "From Unregistered" in result.read_text()

    def test_registered_with_higher_precedence_beats_unregistered(self, project_dir):
        """Registered extension with priority 5 beats unregistered (implicit priority 10)."""
        extensions_dir = project_dir / ".specify" / "extensions"
        extensions_dir.mkdir(parents=True, exist_ok=True)

        # Create registered extension with priority 5 (higher precedence than 10)
        registered_dir = extensions_dir / "registered-ext"
        (registered_dir / "templates").mkdir(parents=True)
        (registered_dir / "templates" / "test-template.md").write_text("# From Registered\n")

        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("registered-ext", {"version": "1.0.0", "priority": 5})

        # Create unregistered extension directory (implicit priority 10)
        unregistered_dir = extensions_dir / "unregistered-ext"
        (unregistered_dir / "templates").mkdir(parents=True)
        (unregistered_dir / "templates" / "test-template.md").write_text("# From Unregistered\n")

        # Registered (priority 5) should beat unregistered (priority 10)
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("test-template")
        assert result is not None
        assert "From Registered" in result.read_text()

    def test_unregistered_attribution_with_priority_ordering(self, project_dir):
        """Test resolve_with_source correctly attributes unregistered extension."""
        extensions_dir = project_dir / ".specify" / "extensions"
        extensions_dir.mkdir(parents=True, exist_ok=True)

        # Create registered extension with priority 20
        registered_dir = extensions_dir / "registered-ext"
        (registered_dir / "templates").mkdir(parents=True)
        (registered_dir / "templates" / "test-template.md").write_text("# From Registered\n")

        ext_registry = ExtensionRegistry(extensions_dir)
        ext_registry.add("registered-ext", {"version": "1.0.0", "priority": 20})

        # Create unregistered extension (implicit priority 10)
        unregistered_dir = extensions_dir / "unregistered-ext"
        (unregistered_dir / "templates").mkdir(parents=True)
        (unregistered_dir / "templates" / "test-template.md").write_text("# From Unregistered\n")

        # Attribution should show unregistered extension
        resolver = PresetResolver(project_dir)
        result = resolver.resolve_with_source("test-template")
        assert result is not None
        assert "unregistered-ext" in result["source"]
        assert "(unregistered)" in result["source"]

    def test_same_priority_sorted_alphabetically(self, project_dir):
        """Extensions with same priority are sorted alphabetically by ID."""
        extensions_dir = project_dir / ".specify" / "extensions"
        extensions_dir.mkdir(parents=True, exist_ok=True)

        # Create two unregistered extensions (both implicit priority 10)
        # "aaa-ext" should come before "zzz-ext" alphabetically
        zzz_dir = extensions_dir / "zzz-ext"
        (zzz_dir / "templates").mkdir(parents=True)
        (zzz_dir / "templates" / "test-template.md").write_text("# From ZZZ\n")

        aaa_dir = extensions_dir / "aaa-ext"
        (aaa_dir / "templates").mkdir(parents=True)
        (aaa_dir / "templates" / "test-template.md").write_text("# From AAA\n")

        # AAA should win due to alphabetical ordering at same priority
        resolver = PresetResolver(project_dir)
        result = resolver.resolve("test-template")
        assert result is not None
        assert "From AAA" in result.read_text()


class TestSelfTestPreset:
    """Template resolution using the bundled self-test preset."""

    def test_self_test_overrides_all_core_templates(self, project_dir):
        """Test that installing self-test overrides every core template."""
        # Set up core templates in the project
        templates_dir = project_dir / ".specify" / "templates"
        for name in CORE_TEMPLATE_NAMES:
            (templates_dir / f"{name}.md").write_text(f"# Core {name}\n")

        # Install self-test preset
        manager = PresetManager(project_dir)
        install_self_test_preset(manager)

        # Every core template should now resolve from the preset
        resolver = PresetResolver(project_dir)
        for name in CORE_TEMPLATE_NAMES:
            result = resolver.resolve(name)
            assert result is not None, f"{name} did not resolve"
            content = result.read_text()
            assert "preset:self-test" in content, (
                f"{name} resolved but not from self-test preset"
            )

    def test_self_test_resolve_with_source(self, project_dir):
        """Test that resolve_with_source attributes templates to self-test."""
        templates_dir = project_dir / ".specify" / "templates"
        for name in CORE_TEMPLATE_NAMES:
            (templates_dir / f"{name}.md").write_text(f"# Core {name}\n")

        manager = PresetManager(project_dir)
        install_self_test_preset(manager)

        resolver = PresetResolver(project_dir)
        for name in CORE_TEMPLATE_NAMES:
            result = resolver.resolve_with_source(name)
            assert result is not None, f"{name} did not resolve"
            assert "self-test" in result["source"], (
                f"{name} source is '{result['source']}', expected self-test"
            )

    def test_self_test_override_resolves_constitution_template(self, project_dir):
        """The preset override of constitution-template resolves to the preset file."""
        templates_dir = project_dir / ".specify" / "templates"
        (templates_dir / "constitution-template.md").write_text("# Core constitution\n")

        manager = PresetManager(project_dir)
        install_self_test_preset(manager)

        resolver = PresetResolver(project_dir)
        result = resolver.resolve("constitution-template", "template")
        assert result is not None
        assert "preset:self-test" in result.read_text()


class TestPresetEnableDisable:
    """Disabled presets are excluded from template resolution."""









    def test_disabled_preset_excluded_from_resolution(self, project_dir, pack_dir):
        """Test that disabled presets are excluded from template resolution."""
        # Install preset with a template
        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        # Create a template in the preset directory
        preset_template = project_dir / ".specify" / "presets" / "test-pack" / "templates" / "test-template.md"
        preset_template.parent.mkdir(parents=True, exist_ok=True)
        preset_template.write_text("# Template from test-pack")

        resolver = PresetResolver(project_dir)

        # Template should be found when enabled
        result = resolver.resolve("test-template", "template")
        assert result is not None
        assert "test-pack" in str(result)

        # Disable the preset
        manager.registry.update("test-pack", {"enabled": False})

        # Template should NOT be found when disabled
        resolver2 = PresetResolver(project_dir)
        result2 = resolver2.resolve("test-template", "template")
        assert result2 is None


class TestWrapStrategy:
    """Resolution of extension command, template, and script layers."""

    def test_extension_command_resolves_via_extension_directory(self, project_dir):
        """Extension commands (e.g. speckit.git.feature) resolve from the extension directory.

        Both _register_skills and register_commands pass the full cmd_name to
        _substitute_core_template, which tries the full name first via PresetResolver
        and finds speckit.git.feature.md in the extension commands directory.
        """
        from specify_cli.presets import _substitute_core_template
        from specify_cli.agents import CommandRegistrar

        # Place the template where a real extension would install it
        ext_cmd_dir = project_dir / ".specify" / "extensions" / "git" / "commands"
        ext_cmd_dir.mkdir(parents=True, exist_ok=True)
        (ext_cmd_dir / "speckit.git.feature.md").write_text(
            "---\ndescription: git feature core\n---\n\n# Git Feature Core\n"
        )
        # Ensure a hyphenated or dot-separated fallback does NOT exist
        assert not (project_dir / ".specify" / "templates" / "commands" / "git.feature.md").exists()
        assert not (project_dir / ".specify" / "templates" / "commands" / "git-feature.md").exists()

        registrar = CommandRegistrar()
        body = "## Wrapper\n\n{CORE_TEMPLATE}\n"

        # Both call sites now pass the full cmd_name
        result, _ = _substitute_core_template(body, "speckit.git.feature", project_dir, registrar)

        assert "# Git Feature Core" in result
        assert "{CORE_TEMPLATE}" not in result

    def test_extension_command_resolves_via_manifest_when_filename_differs(self, project_dir):
        """Extension commands whose filename differs from the command name resolve via extension.yml.

        The selftest extension maps speckit.selftest.extension → commands/selftest.md.
        Name-based lookup would look for commands/speckit.selftest.extension.md and fail;
        manifest-based lookup must find the actual file declared in the manifest.
        """
        from specify_cli.presets import _substitute_core_template
        from specify_cli.agents import CommandRegistrar

        ext_dir = project_dir / ".specify" / "extensions" / "selftest"
        cmd_dir = ext_dir / "commands"
        cmd_dir.mkdir(parents=True, exist_ok=True)

        # File is named selftest.md, NOT speckit.selftest.extension.md
        (cmd_dir / "selftest.md").write_text(
            "---\ndescription: selftest core\n---\n\n# Selftest Core\n"
        )
        # Manifest maps the command name to the actual file
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: selftest\n  name: Self-Test\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  commands:\n"
            "    - name: speckit.selftest.extension\n"
            "      file: commands/selftest.md\n"
            "      description: Selftest command\n"
        )

        registrar = CommandRegistrar()
        body = "## Wrapper\n\n{CORE_TEMPLATE}\n"
        result, _ = _substitute_core_template(body, "speckit.selftest.extension", project_dir, registrar)

        assert "# Selftest Core" in result
        assert "{CORE_TEMPLATE}" not in result

    def test_extension_template_resolves_via_manifest_when_filename_differs(self, project_dir):
        """provides.templates entries resolve via extension.yml when the file
        doesn't sit at the conventional path.

        Regression coverage for #4010: manifest-declared templates/scripts
        must actually be consulted by the resolver, not just accepted by
        manifest validation.
        """
        ext_dir = project_dir / ".specify" / "extensions" / "reportext"
        tmpl_dir = ext_dir / "templates" / "nested"
        tmpl_dir.mkdir(parents=True, exist_ok=True)

        # File lives at a path convention-based lookup (templates/<name>.md)
        # would never find.
        (tmpl_dir / "actual.md").write_text("# Report Scaffold\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: reportext\n  name: Report Ext\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  templates:\n"
            "    - name: report-scaffold\n"
            "      file: templates/nested/actual.md\n"
            "      description: Report scaffold\n"
        )

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("report-scaffold", "template")
        assert layers, "expected the manifest-declared template to resolve"
        assert layers[0]["path"] == tmpl_dir / "actual.md"
        assert layers[0]["strategy"] == "replace"

    def test_extension_script_resolves_via_manifest_when_filename_differs(self, project_dir):
        """provides.scripts entries resolve via extension.yml when the file
        doesn't sit at the conventional path."""
        ext_dir = project_dir / ".specify" / "extensions" / "collectext"
        script_dir = ext_dir / "scripts" / "bash"
        script_dir.mkdir(parents=True, exist_ok=True)

        # File is under scripts/bash/, not directly under scripts/, so
        # convention-based lookup (scripts/<name>.sh) would never find it.
        (script_dir / "collect.sh").write_text("#!/usr/bin/env bash\necho collect\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: collectext\n  name: Collect Ext\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  scripts:\n"
            "    - name: myext-collect\n"
            "      file: scripts/bash/collect.sh\n"
            "      description: Data-collection helper\n"
            "      runtimes: [bash]\n"
        )

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("myext-collect", "script")
        assert layers, "expected the manifest-declared script to resolve"
        assert layers[0]["path"] == script_dir / "collect.sh"
        assert layers[0]["strategy"] == "replace"

    def test_extension_template_convention_lookup_unaffected_when_undeclared(self, project_dir):
        """An extension template with no manifest entry still resolves via
        the pre-existing filename convention (no regression)."""
        ext_dir = project_dir / ".specify" / "extensions" / "conventionext"
        tmpl_dir = ext_dir / "templates"
        tmpl_dir.mkdir(parents=True, exist_ok=True)
        (tmpl_dir / "legacy-template.md").write_text("# Legacy Template\n")
        # No extension.yml at all -- purely convention-based, unregistered extension.

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("legacy-template", "template")
        assert layers, "expected convention-based lookup to still find the template"
        assert layers[0]["path"] == tmpl_dir / "legacy-template.md"

    def test_extension_manifest_wins_over_stale_conventional_file(self, project_dir):
        """A declared entry is authoritative even when a stale file also sits at
        the conventional path (templates/<name>.md) — the manifest must win,
        not the convention lookup, per #4010's acceptance criteria."""
        ext_dir = project_dir / ".specify" / "extensions" / "bothpathsext"
        (ext_dir / "templates").mkdir(parents=True, exist_ok=True)
        (ext_dir / "custom").mkdir(parents=True, exist_ok=True)

        # Stale file at the conventional path -- must NOT win.
        (ext_dir / "templates" / "report-scaffold.md").write_text("# Stale\n")
        # Declared file at a non-conventional path -- must win.
        (ext_dir / "custom" / "bar.md").write_text("# Actual\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: bothpathsext\n  name: Both Paths Ext\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  templates:\n"
            "    - name: report-scaffold\n"
            "      file: custom/bar.md\n"
            "      description: Report scaffold\n"
        )

        resolver = PresetResolver(project_dir)

        layers = resolver.collect_all_layers("report-scaffold", "template")
        assert layers, "expected the manifest-declared template to resolve"
        assert layers[0]["path"] == ext_dir / "custom" / "bar.md"

        resolved = resolver.resolve("report-scaffold", "template")
        assert resolved == ext_dir / "custom" / "bar.md"

        with_source = resolver.resolve_with_source("report-scaffold", "template")
        assert with_source["path"] == str(ext_dir / "custom" / "bar.md")

    def test_extension_manifest_declared_but_missing_file_does_not_fall_back(self, project_dir):
        """A declared entry whose file is missing is authoritative -- the
        resolver must not silently mask the typo by falling back to a
        conventional file that happens to also exist."""
        ext_dir = project_dir / ".specify" / "extensions" / "missingfileext"
        (ext_dir / "scripts").mkdir(parents=True, exist_ok=True)

        # A conventional file exists, but the manifest declares a different,
        # non-existent file for the same name.
        (ext_dir / "scripts" / "myext-collect.sh").write_text("#!/usr/bin/env bash\necho legacy\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: missingfileext\n  name: Missing File Ext\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  scripts:\n"
            "    - name: myext-collect\n"
            "      file: scripts/does-not-exist.sh\n"
            "      description: Data-collection helper\n"
        )

        resolver = PresetResolver(project_dir)

        assert resolver.collect_all_layers("myext-collect", "script") == []
        assert resolver.resolve("myext-collect", "script") is None

    def test_extension_script_resolve_and_resolve_with_source_parity(self, project_dir):
        """resolve() and resolve_with_source() must find a manifest-declared
        script at a non-conventional path, matching collect_all_layers()."""
        ext_dir = project_dir / ".specify" / "extensions" / "collectext2"
        script_dir = ext_dir / "scripts" / "bash"
        script_dir.mkdir(parents=True, exist_ok=True)

        (script_dir / "collect.sh").write_text("#!/usr/bin/env bash\necho collect\n")
        (ext_dir / "extension.yml").write_text(
            "schema_version: '1.0'\n"
            "extension:\n  id: collectext2\n  name: Collect Ext 2\n  version: 1.0.0\n"
            "  description: test\n  author: test\n  repository: https://example.com\n"
            "  license: MIT\n"
            "requires:\n  speckit_version: '>=0.2.0'\n"
            "provides:\n"
            "  scripts:\n"
            "    - name: myext-collect2\n"
            "      file: scripts/bash/collect.sh\n"
            "      description: Data-collection helper\n"
            "      runtimes: [bash]\n"
        )

        resolver = PresetResolver(project_dir)

        resolved = resolver.resolve("myext-collect2", "script")
        assert resolved == script_dir / "collect.sh"

        with_source = resolver.resolve_with_source("myext-collect2", "script")
        assert with_source is not None
        assert with_source["path"] == str(script_dir / "collect.sh")
        assert with_source["source"] == "extension:collectext2 (unregistered)"


class TestResolveContent:
    """Test PresetResolver.resolve_content() composition."""

    def test_resolve_content_core_template(self, project_dir):
        """Test resolve_content returns core template when no composition."""
        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Core Spec Template" in content

    def test_resolve_content_nonexistent(self, project_dir):
        """Test resolve_content returns None for nonexistent template."""
        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("nonexistent")
        assert content is None

    def test_resolve_content_non_mapping_command_frontmatter(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """Valid YAML that is not a mapping must not crash composition.

        ``_parse_fm_yaml`` returned whatever ``yaml.safe_load`` produced, and the
        caller then called ``.pop`` on it, so ``preset add`` surfaced a raw
        ``AttributeError``. ``CommandRegistrar.parse_frontmatter`` already treats
        a non-dict result as ``{}``; the resolver now agrees.
        """
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {
            **valid_pack_data["preset"],
            "id": "odd-frontmatter-pack",
            "name": "Odd Frontmatter",
        }
        pack_data["provides"] = {
            "templates": [
                {
                    "type": "command",
                    "name": "speckit.demo",
                    "file": "commands/speckit.demo.md",
                    "strategy": "append",
                }
            ]
        }
        pack_dir = temp_dir / "odd-frontmatter-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", "w") as f:
            yaml.dump(pack_data, f)
        (pack_dir / "commands").mkdir()
        (pack_dir / "commands" / "speckit.demo.md").write_text(
            "---\njust a note\n---\nAPPENDED\n", encoding="utf-8"
        )
        core_command = project_dir / ".specify" / "templates" / "commands" / "speckit.demo.md"
        core_command.parent.mkdir(parents=True, exist_ok=True)
        core_command.write_text("---\ndescription: core\n---\nCORE BODY\n", encoding="utf-8")

        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        content = PresetResolver(project_dir).resolve_content("speckit.demo", "command")

        assert content is not None
        assert "CORE BODY" in content
        assert "APPENDED" in content
        assert "just a note" not in content

    def test_resolve_content_unreadable_winning_layer_returns_none(self, project_dir):
        """An undecodable winning layer must yield None, not a raw traceback.

        ``collect_all_layers`` deliberately keeps a non-UTF-8 legacy command
        layer (with its ``replace`` default) so unrelated commands still
        resolve. ``resolve_content`` then read that same file without a
        boundary, so the tolerated layer crashed with ``UnicodeDecodeError``
        at composition time — reachable from ``specify preset add`` via
        ``_register_commands``. The documented contract is "Composed content
        string, or None if not found".
        """
        presets_dir = project_dir / ".specify" / "presets"
        command_path = (
            presets_dir / "legacy-pack" / "commands" / "speckit.legacy.md"
        )
        command_path.parent.mkdir(parents=True)
        command_path.write_bytes(b"\xff\xfe")
        PresetRegistry(presets_dir).add(
            "legacy-pack", {"version": "1.0.0", "priority": 10}
        )

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("speckit.legacy", "command")
        assert content is None

    def test_resolve_content_unreadable_base_under_composing_layer(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """An undecodable base beneath a valid composing layer yields None.

        Covers the base-read guard: the winning layer composes (append), so
        resolution reads the base layer beneath it — here the core template,
        corrupted to non-UTF-8 — and must return None instead of crashing.
        """
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "append-pack", "name": "Append"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "append-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Appended Section\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        core_spec = project_dir / ".specify" / "templates" / "spec-template.md"
        core_spec.write_bytes(b"\xff\xfe")

        resolver = PresetResolver(project_dir)
        assert resolver.resolve_content("spec-template") is None

    def test_resolve_content_unreadable_composing_layer(
        self, project_dir, temp_dir, valid_pack_data, monkeypatch
    ):
        """An unreadable composing layer over a valid base yields None.

        Covers the composition-loop read and the ``OSError`` half of the
        boundary: the base (core template) reads fine, but the append layer
        raises a mocked ``PermissionError`` — mocked so the case also holds
        under privileged CI where permission bits are not enforced.
        """
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "append-pack", "name": "Append"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "append-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Appended Section\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        layer_path = (
            project_dir / ".specify" / "presets" / "append-pack"
            / "templates" / "spec-template.md"
        )
        assert layer_path.is_file()
        original_read_text = Path.read_text

        def failing_read_text(self_path, *args, **kwargs):
            if self_path == layer_path:
                raise PermissionError(13, "Permission denied")
            return original_read_text(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", failing_read_text)

        resolver = PresetResolver(project_dir)
        assert resolver.resolve_content("spec-template") is None

    def test_resolve_content_replace_strategy(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with default replace strategy."""
        manager = PresetManager(project_dir)
        manager.install_from_directory(
            _create_pack(temp_dir, valid_pack_data, "replace-pack",
                         "# Replaced Content\n"),
            "0.1.5"
        )

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Replaced Content" in content
        assert "Core Spec Template" not in content

    def test_resolve_content_append_strategy(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with append strategy."""
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "append-pack", "name": "Append"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "append-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Appended Section\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Core Spec Template" in content
        assert "Appended Section" in content
        # Core should come first, appended after
        assert content.index("Core Spec Template") < content.index("Appended Section")

    def test_resolve_content_prepend_strategy(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with prepend strategy."""
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "prepend-pack", "name": "Prepend"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "prepend",
            }]
        }
        pack_dir = temp_dir / "prepend-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Security Header\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Security Header" in content
        assert "Core Spec Template" in content
        # Prepended content should come first
        assert content.index("Security Header") < content.index("Core Spec Template")

    def test_resolve_content_wrap_strategy(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with wrap strategy for templates."""
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "wrap-pack", "name": "Wrap"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "wrap",
            }]
        }
        pack_dir = temp_dir / "wrap-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text(
            "# Wrapper Start\n\n{CORE_TEMPLATE}\n\n# Wrapper End\n"
        )

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Wrapper Start" in content
        assert "Core Spec Template" in content
        assert "Wrapper End" in content
        # Wrapper should surround core
        assert content.index("Wrapper Start") < content.index("Core Spec Template")
        assert content.index("Core Spec Template") < content.index("Wrapper End")

    def test_resolve_content_wrap_strategy_script(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with wrap strategy for scripts uses $CORE_SCRIPT."""
        # Create core script
        scripts_dir = project_dir / ".specify" / "templates" / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "test-script.sh").write_text("echo 'core script'\n")

        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "script-wrap", "name": "Script Wrap"}
        pack_data["provides"] = {
            "templates": [{
                "type": "script",
                "name": "test-script",
                "file": "scripts/test-script.sh",
                "strategy": "wrap",
            }]
        }
        pack_dir = temp_dir / "script-wrap"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "scripts").mkdir()
        (pack_dir / "scripts" / "test-script.sh").write_text(
            "#!/bin/bash\necho 'before'\n$CORE_SCRIPT\necho 'after'\n"
        )

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("test-script", "script")
        assert content is not None
        assert "echo 'before'" in content
        assert "echo 'core script'" in content
        assert "echo 'after'" in content

    def test_resolve_content_multi_preset_chain(self, project_dir, temp_dir, valid_pack_data):
        """Test multi-preset composition chain: prepend + append stacking."""
        # Create preset A (priority 1): prepend security header
        pack_a_data = {**valid_pack_data}
        pack_a_data["preset"] = {**valid_pack_data["preset"], "id": "preset-a", "name": "A"}
        pack_a_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "prepend",
            }]
        }
        pack_a_dir = temp_dir / "preset-a"
        pack_a_dir.mkdir()
        with open(pack_a_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_a_data, f)
        (pack_a_dir / "templates").mkdir()
        (pack_a_dir / "templates" / "spec-template.md").write_text("## Security Header\n")

        # Create preset B (priority 2): append compliance footer
        pack_b_data = {**valid_pack_data}
        pack_b_data["preset"] = {**valid_pack_data["preset"], "id": "preset-b", "name": "B"}
        pack_b_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_b_dir = temp_dir / "preset-b"
        pack_b_dir.mkdir()
        with open(pack_b_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_b_data, f)
        (pack_b_dir / "templates").mkdir()
        (pack_b_dir / "templates" / "spec-template.md").write_text("## Compliance Footer\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_a_dir, "0.1.5", priority=1)
        manager.install_from_directory(pack_b_dir, "0.1.5", priority=2)

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        # Result: <security header> + <core> + <compliance footer>
        assert "Security Header" in content
        assert "Core Spec Template" in content
        assert "Compliance Footer" in content
        assert content.index("Security Header") < content.index("Core Spec Template")
        assert content.index("Core Spec Template") < content.index("Compliance Footer")

    def test_resolve_content_override_trumps_composition(self, project_dir, temp_dir, valid_pack_data):
        """Test that project overrides trump composition (replace at top priority)."""
        # Install a composing preset
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "append-pack", "name": "Append"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "append-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Appended\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        # Create project override (replaces everything)
        overrides_dir = project_dir / ".specify" / "templates" / "overrides"
        overrides_dir.mkdir(parents=True)
        (overrides_dir / "spec-template.md").write_text("# Override Only\n")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content is not None
        assert "Override Only" in content
        # Override replaces, so appended content should not be visible
        assert "Core Spec Template" not in content

    def test_resolve_content_command_type(self, project_dir, temp_dir, valid_pack_data):
        """Test resolve_content with command template type."""
        # Create core command using stem naming (matches real layout: plan.md, not speckit.plan.md)
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "plan.md").write_text("# Core Plan Command\n")

        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "cmd-append", "name": "CmdAppend"}
        pack_data["provides"] = {
            "templates": [{
                "type": "command",
                "name": "speckit.plan",
                "file": "commands/speckit.plan.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "cmd-append"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "commands").mkdir()
        (pack_dir / "commands" / "speckit.plan.md").write_text("## Additional Instructions\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("speckit.plan", "command")
        assert content is not None
        assert "Core Plan Command" in content
        assert "Additional Instructions" in content

    def test_resolve_content_command_frontmatter_stripping(self, project_dir, temp_dir, valid_pack_data):
        """Test that command composition strips frontmatter from lower layers
        and reattaches only the highest-priority frontmatter."""
        # Create core command with frontmatter
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "check.md").write_text(
            "---\ndescription: Core check command\n---\nCore body content\n"
        )

        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "fm-test", "name": "FmTest"}
        pack_data["provides"] = {
            "templates": [{
                "type": "command",
                "name": "speckit.check",
                "file": "commands/speckit.check.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "fm-test"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "commands").mkdir()
        (pack_dir / "commands" / "speckit.check.md").write_text(
            "---\ndescription: Preset check override\n---\nPreset body content\n"
        )

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("speckit.check", "command")
        assert content is not None
        # Should have the preset (highest-priority) frontmatter
        assert "Preset check override" in content
        # Should have both bodies
        assert "Core body content" in content
        assert "Preset body content" in content
        # Core frontmatter should NOT appear in the body
        assert content.count("---") == 2  # only one frontmatter block (opening + closing)

    @pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
    def test_resolve_content_legacy_bom_frontmatter_strategy(
        self, project_dir, temp_dir, valid_pack_data, newline
    ):
        """A frontmatter strategy after a UTF-8 BOM is still honoured."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "bom-legacy.md").write_text(
            "Core body content\n", encoding="utf-8"
        )
        preset_content = (
            "\ufeff---\ndescription: BOM preset\nstrategy: append\n---\n"
            "Appended body content\n"
        ).replace("\n", newline)
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "bom-legacy-pack",
            preset_content,
            template_type="command",
            template_name="speckit.bom-legacy",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("speckit.bom-legacy", "command")
        content = resolver.resolve_content("speckit.bom-legacy", "command")

        assert layers[0]["strategy"] == "append"
        assert content is not None
        assert "Core body content" in content
        assert "Appended body content" in content

    def test_resolve_content_strips_bom_frontmatter_from_composed_command(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """A BOM-prefixed layer's frontmatter must not leak into the body."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "bom-compose.md").write_text(
            "---\ndescription: Core command\n---\nCore body content\n",
            encoding="utf-8",
        )
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "bom-compose-pack",
            "\ufeff---\ndescription: BOM preset\nstrategy: append\n---\n"
            "Appended body content\n",
            strategy="append",
            template_type="command",
            template_name="speckit.bom-compose",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        content = PresetResolver(project_dir).resolve_content(
            "speckit.bom-compose", "command"
        )

        assert content is not None
        assert "\ufeff" not in content
        assert "strategy: append" not in content
        assert "Appended body content" in content
        frontmatter = yaml.safe_load(content.split("---", 2)[1])
        assert frontmatter == {"description": "BOM preset"}

    @pytest.mark.parametrize(
        "preset_content",
        [
            "\ufeffPlain appended content\n",
            "\ufeff---\ndescription: Unterminated frontmatter\nAppended body content\n",
        ],
        ids=["no-frontmatter", "unterminated-frontmatter"],
    )
    def test_resolve_content_keeps_bom_without_complete_frontmatter(
        self, project_dir, temp_dir, valid_pack_data, preset_content
    ):
        """Without complete frontmatter the layer is appended unchanged."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        core_content = "Core body content\n"
        (commands_dir / "bom-guard.md").write_text(
            core_content, encoding="utf-8"
        )
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "bom-guard-pack",
            preset_content,
            strategy="append",
            template_type="command",
            template_name="speckit.bom-guard",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        content = PresetResolver(project_dir).resolve_content(
            "speckit.bom-guard", "command"
        )

        # No complete frontmatter means content stays unchanged, matching #5562.
        assert content == core_content + "\n\n" + preset_content

    @pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
    @pytest.mark.parametrize(
        ("opening", "closing"),
        [
            ("---", "--- "),
            ("---", "---\t"),
            ("--- ", "---"),
            ("---\t", "---"),
        ],
        ids=["end-space", "end-tab", "start-space", "start-tab"],
    )
    def test_resolve_content_strips_frontmatter_with_trailing_whitespace_on_fences(
        self, project_dir, temp_dir, valid_pack_data, opening, closing, newline
    ):
        """A space or tab after a frontmatter delimiter must not leak the block."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "fence-ws-compose.md").write_text(
            "---\ndescription: Core command\n---\nCore body content\n",
            encoding="utf-8",
        )
        preset_content = (
            f"{opening}\ndescription: Fence whitespace preset\nstrategy: append\n{closing}\n"
            "Appended body content\n"
        ).replace("\n", newline)
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "fence-ws-compose-pack",
            preset_content,
            strategy="append",
            template_type="command",
            template_name="speckit.fence-ws-compose",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        content = PresetResolver(project_dir).resolve_content(
            "speckit.fence-ws-compose", "command"
        )

        assert content is not None
        assert "strategy: append" not in content
        assert "Appended body content" in content
        assert "Core body content" in content
        frontmatter = yaml.safe_load(content.split("---", 2)[1])
        assert frontmatter == {"description": "Fence whitespace preset"}
        assert content.count("---") == 2

    @pytest.mark.parametrize(
        ("opening", "closing"),
        [
            ("---", "--- "),
            ("---", "---\t"),
            ("--- ", "---"),
            ("---\t", "---"),
        ],
        ids=["end-space", "end-tab", "start-space", "start-tab"],
    )
    def test_resolve_content_legacy_frontmatter_strategy_with_trailing_whitespace_on_fences(
        self, project_dir, temp_dir, valid_pack_data, opening, closing
    ):
        """A frontmatter strategy is still honoured when a delimiter has trailing whitespace."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        (commands_dir / "fence-ws-legacy.md").write_text(
            "Core body content\n", encoding="utf-8"
        )
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "fence-ws-legacy-pack",
            f"{opening}\ndescription: Fence whitespace preset\nstrategy: append\n{closing}\n"
            "Appended body content\n",
            template_type="command",
            template_name="speckit.fence-ws-legacy",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("speckit.fence-ws-legacy", "command")
        content = resolver.resolve_content("speckit.fence-ws-legacy", "command")

        assert layers[0]["strategy"] == "append"
        assert content is not None
        assert "Core body content" in content
        assert "Appended body content" in content
        assert "strategy: append" not in content

    @pytest.mark.parametrize(
        ("opening", "closing"),
        [
            ("---- ", "---"),
            (" ---", "---"),
            ("---", "---- "),
            ("---", "--- text"),
            ("---", " ---"),
        ],
        ids=[
            "start-four-dashes",
            "start-indented",
            "end-four-dashes",
            "end-text-after-dashes",
            "end-indented",
        ],
    )
    def test_resolve_content_keeps_layer_without_exact_frontmatter_fences(
        self, project_dir, temp_dir, valid_pack_data, opening, closing
    ):
        """Only ``---`` delimits frontmatter: longer, labelled or indented lines do not."""
        commands_dir = project_dir / ".specify" / "templates" / "commands"
        commands_dir.mkdir(parents=True, exist_ok=True)
        core_content = "Core body content\n"
        (commands_dir / "fence-exact.md").write_text(core_content, encoding="utf-8")
        preset_content = (
            f"{opening}\ndescription: Not a fence\nstrategy: append\n{closing}\n"
            "Appended body content\n"
        )
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "fence-exact-pack",
            preset_content,
            strategy="append",
            template_type="command",
            template_name="speckit.fence-exact",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

        content = PresetResolver(project_dir).resolve_content(
            "speckit.fence-exact", "command"
        )

        # No complete frontmatter means the layer is appended unchanged.
        assert content == core_content + "\n\n" + preset_content

    @pytest.mark.parametrize("prefix", ["", "\ufeff"], ids=["plain", "bom"])
    def test_legacy_frontmatter_replace_section_requires_manifest_declaration(
        self, project_dir, valid_pack_data, prefix
    ):
        """replace-section in command frontmatter is rejected, BOM or not."""
        presets_dir = project_dir / ".specify" / "presets"
        presets_dir.mkdir(parents=True)
        _create_pack(
            presets_dir,
            valid_pack_data,
            "replace-section-pack",
            prefix + "---\nstrategy: replace-section\n---\nReplacement body\n",
            template_type="command",
            template_name="speckit.replace-section",
        )
        PresetRegistry(presets_dir).add(
            "replace-section-pack", {"version": "1.0.0", "priority": 10}
        )

        with pytest.raises(
            PresetSectionValidationError,
            match="Declare replace-section and selector",
        ):
            PresetResolver(project_dir).collect_all_layers(
                "speckit.replace-section", "command"
            )

    def test_resolve_content_blank_line_separator(self, project_dir, temp_dir, valid_pack_data):
        """Test that prepend/append use blank line separator."""
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "sep-test", "name": "SepTest"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "sep-test"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("appended")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        # Should have blank line separator
        assert "\n\n" in content

    def test_resolve_content_replace_over_wrap(self, project_dir, temp_dir, valid_pack_data):
        """Top-priority replace layer should win even if a lower layer uses wrap."""
        # Install a low-priority wrap preset (with no placeholder — would fail if evaluated)
        wrap_data = {**valid_pack_data}
        wrap_data["preset"] = {**valid_pack_data["preset"], "id": "wrap-lo", "name": "WrapLo"}
        wrap_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "wrap",
            }]
        }
        wrap_dir = temp_dir / "wrap-lo"
        wrap_dir.mkdir()
        with open(wrap_dir / "preset.yml", "w") as f:
            yaml.dump(wrap_data, f)
        (wrap_dir / "templates").mkdir()
        # Intentionally missing {CORE_TEMPLATE} — would error if composition ran
        (wrap_dir / "templates" / "spec-template.md").write_text("wrapper without placeholder")

        manager = PresetManager(project_dir)
        manager.install_from_directory(wrap_dir, "0.1.5", priority=10)

        # Install a high-priority replace preset
        rep_data = {**valid_pack_data}
        rep_data["preset"] = {**valid_pack_data["preset"], "id": "rep-hi", "name": "RepHi"}
        rep_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
            }]
        }
        rep_dir = temp_dir / "rep-hi"
        rep_dir.mkdir()
        with open(rep_dir / "preset.yml", "w") as f:
            yaml.dump(rep_data, f)
        (rep_dir / "templates").mkdir()
        (rep_dir / "templates" / "spec-template.md").write_text("# Replaced content\n")

        manager.install_from_directory(rep_dir, "0.1.5", priority=1)

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("spec-template")
        assert content == "# Replaced content\n"

    @pytest.mark.parametrize("strategy", ["append", "prepend", "wrap"])
    def test_resolve_content_rewrites_extension_base_subdir_paths(
        self, project_dir, temp_dir, strategy
    ):
        """Composing over an extension-provided base command must resolve the
        extension's own subdir references (agents/, knowledge-base/) to their
        installed location (#2101), not just when the extension wins outright.
        """
        extension_dir = project_dir / ".specify" / "extensions" / "fakeext"
        (extension_dir / "commands").mkdir(parents=True, exist_ok=True)
        (extension_dir / "agents" / "control").mkdir(parents=True, exist_ok=True)
        (extension_dir / "agents" / "control" / "commander.md").write_text("# Commander\n")
        (extension_dir / "commands" / "cmd.md").write_text(
            "---\ndescription: Extension fakeext cmd\n---\n\n"
            "Read agents/control/commander.md for context.\n"
        )
        extension_manifest = {
            "schema_version": "1.0",
            "extension": {
                "id": "fakeext",
                "name": "Fake Extension",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "commands": [
                    {
                        "name": "speckit.fakeext.cmd",
                        "file": "commands/cmd.md",
                        "description": "Fake extension command",
                    }
                ]
            },
        }
        with open(extension_dir / "extension.yml", "w") as f:
            yaml.dump(extension_manifest, f)

        preset_dir = temp_dir / f"ext-base-{strategy}"
        preset_dir.mkdir()
        (preset_dir / "commands").mkdir()
        overlay_body = (
            "{CORE_TEMPLATE}\n## Extra\n" if strategy == "wrap" else "## Extra\n"
        )
        (preset_dir / "commands" / "speckit.fakeext.cmd.md").write_text(
            f"---\ndescription: Preset overlay\n---\n\n{overlay_body}"
        )
        preset_manifest = {
            "schema_version": "1.0",
            "preset": {
                "id": f"ext-base-{strategy}",
                "name": "Ext Base",
                "version": "1.0.0",
                "description": "Test",
            },
            "requires": {"speckit_version": ">=0.1.0"},
            "provides": {
                "templates": [
                    {
                        "type": "command",
                        "name": "speckit.fakeext.cmd",
                        "file": "commands/speckit.fakeext.cmd.md",
                        "strategy": strategy,
                    }
                ]
            },
        }
        with open(preset_dir / "preset.yml", "w") as f:
            yaml.dump(preset_manifest, f)

        manager = PresetManager(project_dir)
        manager.install_from_directory(preset_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        content = resolver.resolve_content("speckit.fakeext.cmd", "command")
        assert content is not None
        assert ".specify/extensions/fakeext/agents/control/commander.md" in content
        assert "Read agents/control" not in content
        assert "## Extra" in content


class TestCollectAllLayers:
    """Test PresetResolver.collect_all_layers() method."""

    def test_non_utf8_legacy_command_keeps_replace_strategy(self, project_dir):
        presets_dir = project_dir / ".specify" / "presets"
        command_path = (
            presets_dir / "legacy-pack" / "commands" / "speckit.legacy.md"
        )
        command_path.parent.mkdir(parents=True)
        command_path.write_bytes(b"\xff\xfe")
        PresetRegistry(presets_dir).add(
            "legacy-pack", {"version": "1.0.0", "priority": 10}
        )

        layers = PresetResolver(project_dir).collect_all_layers(
            "speckit.legacy", "command"
        )

        assert layers[0]["path"] == command_path
        assert layers[0]["strategy"] == "replace"

    def test_single_core_layer(self, project_dir):
        """Test collecting layers with only core template."""
        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("spec-template")
        assert len(layers) == 1
        assert layers[0]["source"] == "core"
        assert layers[0]["strategy"] == "replace"

    def test_layers_include_presets(self, project_dir, temp_dir, valid_pack_data):
        """Test that layers include installed preset."""
        manager = PresetManager(project_dir)
        pack_dir = _create_pack(temp_dir, valid_pack_data, "test-pack",
                                "# From Pack\n")
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("spec-template")
        assert len(layers) == 2
        # Highest priority first
        assert "test-pack" in layers[0]["source"]
        assert layers[1]["source"] == "core"

    def test_layers_order_matches_priority(self, project_dir, temp_dir, valid_pack_data):
        """Test that layers are ordered by priority (highest first)."""
        manager = PresetManager(project_dir)
        for pid, prio in [("pack-lo", 10), ("pack-hi", 1)]:
            d = {**valid_pack_data}
            d["preset"] = {**valid_pack_data["preset"], "id": pid, "name": pid}
            p = temp_dir / pid
            p.mkdir()
            with open(p / "preset.yml", 'w') as f:
                yaml.dump(d, f)
            (p / "templates").mkdir()
            (p / "templates" / "spec-template.md").write_text(f"# {pid}\n")
            manager.install_from_directory(p, "0.1.5", priority=prio)

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("spec-template")
        assert len(layers) == 3  # pack-hi, pack-lo, core
        assert "pack-hi" in layers[0]["source"]
        assert "pack-lo" in layers[1]["source"]
        assert layers[2]["source"] == "core"

    def test_layers_read_strategy_from_manifest(self, project_dir, temp_dir, valid_pack_data):
        """Test that layers read strategy from preset manifest."""
        pack_data = {**valid_pack_data}
        pack_data["preset"] = {**valid_pack_data["preset"], "id": "strat-pack", "name": "Strat"}
        pack_data["provides"] = {
            "templates": [{
                "type": "template",
                "name": "spec-template",
                "file": "templates/spec-template.md",
                "strategy": "append",
            }]
        }
        pack_dir = temp_dir / "strat-pack"
        pack_dir.mkdir()
        with open(pack_dir / "preset.yml", 'w') as f:
            yaml.dump(pack_data, f)
        (pack_dir / "templates").mkdir()
        (pack_dir / "templates" / "spec-template.md").write_text("## Footer\n")

        manager = PresetManager(project_dir)
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        layers = resolver.collect_all_layers("spec-template")
        # Preset layer should have strategy=append
        assert layers[0]["strategy"] == "append"
        # Core layer should be replace
        assert layers[1]["strategy"] == "replace"


class TestResolveScriptChain:
    """Test PresetResolver.resolve_script_chain() (#4551).

    Unlike resolve_content(), which splices script content together ahead
    of time, this returns the ordered *files* that PresetManager's
    materializer (_reconcile_script_chain) walks to write a fixed-path
    generated launcher per layer -- this resolver call itself is unchanged
    by the materialization pivot; only when it's invoked (at reconcile
    time, not script-invocation time) and what consumes its output did.
    """

    def test_missing_script_returns_empty(self, project_dir):
        resolver = PresetResolver(project_dir)
        assert resolver.resolve_script_chain("does-not-exist") == []

    def test_single_core_layer(self, project_dir):
        """A script with no overrides resolves to a one-entry chain."""
        core_script = (
            project_dir / ".specify" / "templates" / "scripts" / "solo-script.sh"
        )
        core_script.parent.mkdir(parents=True, exist_ok=True)
        core_script.write_text("echo core\n")

        resolver = PresetResolver(project_dir)
        chain = resolver.resolve_script_chain("solo-script")
        assert chain == [core_script]

    def test_wrap_over_core_orders_top_first(
        self, project_dir, temp_dir, valid_pack_data
    ):
        core_script = (
            project_dir / ".specify" / "templates" / "scripts" / "wrapped.sh"
        )
        core_script.parent.mkdir(parents=True, exist_ok=True)
        core_script.write_text("echo core\n")

        manager = PresetManager(project_dir)
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "wrap-pack",
            "echo before\n$CORE_SCRIPT\necho after\n",
            strategy="wrap",
            template_type="script",
            template_name="wrapped",
        )
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        chain = resolver.resolve_script_chain("wrapped")
        assert len(chain) == 2
        assert chain[0].read_text().startswith("echo before")
        assert chain[1] == core_script

    def test_replace_layer_terminates_chain(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """A "replace" layer wins outright; nothing below it is reachable."""
        core_script = (
            project_dir / ".specify" / "templates" / "scripts" / "overridden.sh"
        )
        core_script.parent.mkdir(parents=True, exist_ok=True)
        core_script.write_text("echo core\n")

        manager = PresetManager(project_dir)
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "replace-pack",
            "echo replaced\n",
            strategy="replace",
            template_type="script",
            template_name="overridden",
        )
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        chain = resolver.resolve_script_chain("overridden")
        assert len(chain) == 1
        assert chain[0].read_text() == "echo replaced\n"

    def test_no_replace_base_returns_empty(self, project_dir, temp_dir, valid_pack_data):
        """A wrap-only stack with no core/replace layer can't terminate."""
        manager = PresetManager(project_dir)
        pack_dir = _create_pack(
            temp_dir,
            valid_pack_data,
            "dangling-wrap",
            "echo before\n$CORE_SCRIPT\n",
            strategy="wrap",
            template_type="script",
            template_name="dangling",
        )
        manager.install_from_directory(pack_dir, "0.1.5")

        resolver = PresetResolver(project_dir)
        assert resolver.resolve_script_chain("dangling") == []

    def test_priority_change_reorders_chain_without_reinstall(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """Changing priority alone (no reinstall) must reorder the next
        resolve_script_chain() call — this is the property
        PresetManager.reconcile_scripts_for_preset() relies on when
        set-priority re-materializes the chain afterward."""
        core_script = (
            project_dir / ".specify" / "templates" / "scripts" / "reorder-me.sh"
        )
        core_script.parent.mkdir(parents=True, exist_ok=True)
        core_script.write_text("echo core\n")

        manager = PresetManager(project_dir)
        for pid, prio in [("layer-a", 5), ("layer-b", 10)]:
            pack_dir = _create_pack(
                temp_dir,
                valid_pack_data,
                pid,
                f"echo {pid} before\n$CORE_SCRIPT\necho {pid} after\n",
                strategy="wrap",
                template_type="script",
                template_name="reorder-me",
            )
            manager.install_from_directory(pack_dir, "0.1.5", priority=prio)

        resolver = PresetResolver(project_dir)
        chain_before = resolver.resolve_script_chain("reorder-me")
        assert "layer-a" in str(chain_before[0])

        manager.registry.update("layer-a", {"priority": 20})

        chain_after = resolver.resolve_script_chain("reorder-me")
        assert "layer-b" in str(chain_after[0])
        assert "layer-a" in str(chain_after[1])


    def test_wrap_missing_core_script_placeholder_is_rejected(
        self, project_dir, temp_dir, valid_pack_data
    ):
        core = project_dir / ".specify" / "templates" / "scripts" / "bad-wrap.sh"
        core.parent.mkdir(parents=True, exist_ok=True)
        core.write_text("echo core\n")
        pack_dir = _create_pack(
            temp_dir, valid_pack_data, "bad-wrap-pack", "echo no placeholder\n",
            strategy="wrap", template_type="script", template_name="bad-wrap",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")
        with pytest.raises(PresetValidationError, match="CORE_SCRIPT"):
            PresetResolver(project_dir).resolve_script_chain("bad-wrap")

    def test_builtin_bash_script_is_found_as_core_base(
        self, project_dir, temp_dir, valid_pack_data
    ):
        """A wrap over a real built-in (scripts/bash/setup-plan.sh) must
        resolve without a fabricated .specify/templates/scripts core."""
        pack_dir = _create_pack(
            temp_dir, valid_pack_data, "real-wrap", "echo a\n$CORE_SCRIPT\n",
            strategy="wrap", template_type="script", template_name="setup-plan",
        )
        PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")
        chain = PresetResolver(project_dir).resolve_script_chain("setup-plan")
        assert len(chain) == 2
        assert chain[1].name == "setup-plan.sh"
        assert chain[1].parent.name == "bash"
