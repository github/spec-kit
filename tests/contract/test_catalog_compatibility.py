"""Checks for bounded Spec Kit catalog requirements and the 1.x migration."""

import json
from pathlib import Path
import subprocess
import sys
import tomllib
import zipfile

import pytest

from specify_cli._catalog_compatibility import (
    compatibility_warnings,
    matches_legacy_catalog_cap,
    validate_catalog_constraint,
    validate_catalog_submission,
)


ROOT = Path(__file__).resolve().parents[2]
FAMILIES = {
    "bundles/catalog": "bundles",
    "extensions/catalog": "extensions",
    "integrations/catalog": "integrations",
    "presets/catalog": "presets",
    "workflows/catalog": "workflows",
    "workflows/step-catalog": "steps",
}


@pytest.mark.parametrize("catalog", FAMILIES)
@pytest.mark.parametrize("suffix", (".json", ".community.json"))
def test_every_repository_entry_has_a_next_major_bound(catalog, suffix):
    entries = json.loads((ROOT / f"{catalog}{suffix}").read_text(encoding="utf-8"))[FAMILIES[catalog]]
    cli_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    for entry_id, entry in entries.items():
        try:
            validate_catalog_constraint(entry.get("requires", {}).get("speckit_version"), cli_version)
        except ValueError as error:
            pytest.fail(f"{catalog}{suffix}: {entry_id}: {error}")


@pytest.mark.parametrize("value", (">=1.0,<2.0.0", ">=1.0,<=1.9", "==1.*", "~=1.4", "<3, <2"))
def test_bounded_submissions_accept_equivalent_or_tighter_ceilings(value):
    validate_catalog_submission(value, value, "1.4.8.dev0")


@pytest.mark.parametrize("value", (None, "", ">=1.0", ">=1.0,!=2.*", "<3", "<=2.0.0", "==2.*", "broken"))
def test_unbounded_or_invalid_submissions_are_rejected(value):
    with pytest.raises(ValueError, match="requires.speckit_version"):
        validate_catalog_submission(value, value, "1.4.8")


def test_submission_requires_catalog_manifest_agreement():
    with pytest.raises(ValueError, match="must match the published manifest"):
        validate_catalog_submission(">=1,<2", ">=1", "1.4.8")
    validate_catalog_submission(">=2,<3", ">=2,<3", "2.0.0.dev0")


def test_integration_migration_only_accepts_an_exact_cap_on_the_legacy_requirement():
    manifest = {"speckit_version": ">=1.0", "other": "original"}
    migrated = {**manifest, "speckit_version": ">=1.0,<2.0.0"}
    assert matches_legacy_catalog_cap(migrated, manifest, "1.4.8")
    assert not matches_legacy_catalog_cap(migrated, manifest, "2.0.0")
    assert not matches_legacy_catalog_cap({**migrated, "other": "changed"}, manifest, "1.4.8")
    assert not matches_legacy_catalog_cap({**migrated, "speckit_version": ">=1.2,<2"}, manifest, "1.4.8")


def test_advisories_report_the_intersection_of_catalog_and_manifest():
    warnings = compatibility_warnings("1.2", ">=1.3,<2", manifest_requirement=">=1.0")
    assert [warning["code"] for warning in warnings] == [
        "catalog-excludes-installed-version",
        "manifest-has-no-upper-bound",
        "catalog-manifest-range-mismatch",
    ]
    assert "<2,>=1.0,>=1.3" in warnings[-1]["message"]
    assert not compatibility_warnings("1.4.8", ">=1,<2", manifest_requirement="<2,>=1")


@pytest.mark.parametrize(("family", "manifest_name"), [
    ("bundles", "bundle.yml"),
    ("extensions", "extension.yml"),
    ("integrations", "integration.yml"),
    ("presets", "preset.yml"),
    ("steps", "step.yml"),
    ("workflows", "workflow.yml"),
])
def test_submission_checker_reads_published_manifest_and_rejects_mismatch(tmp_path, family, manifest_name):
    catalog = tmp_path / "catalog.json"
    version_range = ">=1,<2"
    catalog.write_text(json.dumps({family: {"sample": {"requires": {"speckit_version": version_range}}}}))
    release = tmp_path / "release.zip"
    command = [
        sys.executable, str(ROOT / ".github/scripts/check_catalog_submission.py"),
        str(catalog), family, "sample", str(release),
    ]
    identity = "preset: {id: sample}\n" if family == "presets" else ""
    with zipfile.ZipFile(release, "w") as archive:
        archive.writestr(manifest_name, identity + f'requires: {{speckit_version: "{version_range}"}}')
    assert subprocess.run(command, capture_output=True, text=True, check=False).returncode == 0

    with zipfile.ZipFile(release, "w") as archive:
        archive.writestr(manifest_name, identity + 'requires: {speckit_version: ">=1"}')
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "must match the published manifest" in result.stderr


@pytest.mark.parametrize(("family", "manifest"), [("extensions", "extension.yml"), ("presets", "preset.yml")])
def test_submission_preflights_archive_before_reading_manifest(tmp_path, family, manifest):
    from specify_cli._download_security import MAX_ZIP_ENTRIES

    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({family: {"sample": {"requires": {"speckit_version": ">=1,<2"}}}}))
    release = tmp_path / "release.zip"
    with zipfile.ZipFile(release, "w") as archive:
        archive.writestr(manifest, 'preset: {id: sample}\nrequires: {speckit_version: ">=1,<2"}')
        for index in range(MAX_ZIP_ENTRIES):
            archive.writestr(f"file-{index}", "")
    result = subprocess.run(
        [sys.executable, str(ROOT / ".github/scripts/check_catalog_submission.py"),
         str(catalog), family, "sample", str(release)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert "too many entries" in result.stderr


@pytest.mark.parametrize(("family", "members", "accepted"), [
    ("extensions", {"extension.yml": ">=1", "fixtures/sample/extension.yml": ">=1,<2"}, False),
    ("extensions", {"extension.yml": ">=1,<2", "fixtures/sample/extension.yml": ">=1"}, True),
    ("extensions", {"release/extension.yml": ">=1,<2", "README.md": ""}, True),
    ("extensions", {r"release\extension.yml": ">=1,<2", "README.md": ""}, True),
    ("extensions", {r"release\extension.yml": ">=1,<2", "release/extension.yml": ">=1,<2"}, False),
    ("extensions", {"fixtures/sample/extension.yml": ">=1,<2"}, False),
    ("workflows", {"release/workflow.yml": ">=1,<2", "extra/file.txt": ""}, False),
    ("presets", {"other/preset.yml": ">=1", "renamed/preset.yml": ">=1,<2"}, True),
])
def test_submission_checks_the_manifest_selected_by_the_installer(tmp_path, family, members, accepted):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({family: {"sample": {"requires": {"speckit_version": ">=1,<2"}}}}))
    release = tmp_path / "release.zip"
    with zipfile.ZipFile(release, "w") as archive:
        for path, specifier in members.items():
            preset_id = "sample" if path == "renamed/preset.yml" else "other"
            archive.writestr(path, f'preset: {{id: {preset_id}}}\nrequires: {{speckit_version: "{specifier}"}}')
    result = subprocess.run(
        [sys.executable, str(ROOT / ".github/scripts/check_catalog_submission.py"),
         str(catalog), family, "sample", str(release)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == (0 if accepted else 1), result.stderr
