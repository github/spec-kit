"""Tests for extension skill provenance and registry output hashes."""

import json

import pytest

from specify_cli.extensions._skill_outputs import registry_output_hashes, skill_replaced_by_preset


@pytest.mark.parametrize(("content", "expected"), [
    (b"---\nmetadata:\n  source: preset:demo\n---\nBody\n", True),
    (b"---\nmetadata:\n  source: override:speckit.plan\n---\nBody\n", True),
    (b"---\nmetadata:\n  source: extension:demo\n---\nBody\n", False),
    (b"---\nmetadata: text\n---\nBody\n", False),
    (b"---\nmetadata:\n  source: 1\n---\nBody\n", False),
    (b"preset:demo", False),
    (b"\xff\xfe", False),
    (None, False),
])
def test_skill_replaced_by_preset(tmp_path, content, expected):
    skill = tmp_path / "SKILL.md"
    if content is not None:
        skill.write_bytes(content)
    assert skill_replaced_by_preset(tmp_path, skill) is expected


def test_registry_output_hashes_ignore_malformed_records(tmp_path):
    registry = tmp_path / ".specify/extensions/.registry"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"schema_version": "1.0", "extensions": {
        "good": {
            "generic_artifact_hashes": {"commands/a.md": "a", "commands/bad.md": 1},
            "skill_resource_hashes": {
                "project": {".agents/skills/x/r.md": "b"},
                "home": {".hermes/skills/x/r.md": "c"},
            },
        },
        "bad": {"generic_artifact_hashes": [], "skill_resource_hashes": "text"},
    }}), encoding="utf-8")
    assert registry_output_hashes(tmp_path) == {
        "commands/a.md": "a",
        ".agents/skills/x/r.md": "b",
        "~/.hermes/skills/x/r.md": "c",
    }


def test_registry_output_hashes_without_a_registry(tmp_path):
    assert registry_output_hashes(tmp_path) == {}
