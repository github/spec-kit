from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from sdlc_orchestrator import registry
from sdlc_orchestrator.registry import (
    AgentSpec, RegistryError, SkillOffer, SkillSpec, check_health, parse_manifest, satisfies,
)


@pytest.mark.parametrize("version, constraint, ok", [
    ("1.2.0", None, True), ("1.2.0", ">=1.0", True), ("1.2.0", ">=1.0,<2", True),
    ("2.0.0", ">=1.0,<2", False), ("1.2", "==1.2.0", True), ("1.2.1", "1.2.0", False),
    ("0.9.0", ">0.9", False), ("0.9.1", "<=0.9.1", True),
])
def test_version_constraints(version, constraint, ok):
    assert satisfies(version, constraint) is ok


@pytest.mark.parametrize("bad", ["~1.0", ">=one", ">=1.0.0.0"])
def test_bad_constraints_raise(bad):
    with pytest.raises(ValueError):
        satisfies("1.0.0", bad)


def test_offer_parsing():
    assert SkillOffer.parse("implement.python@>=1.0,<2") == SkillOffer("implement.python", ">=1.0,<2")
    assert SkillOffer.parse("test.unit").render() == "test.unit"


def test_discovers_installed_speckit_integrations(project):
    (project / ".specify" / "integration.json").write_text(json.dumps(
        {"installed_integrations": ["claude", "copilot", "Bad Name", 7]}), encoding="utf-8")
    assert [(a.id, a.kind, a.integration) for a in registry.discover(project)] == [
        ("claude", "speckit", "claude"), ("copilot", "speckit", "copilot")]


@pytest.mark.parametrize("content", ["{", "[]", json.dumps({"installed_integrations": "claude"})])
def test_discovery_tolerates_bad_metadata(project, content):
    (project / ".specify" / "integration.json").write_text(content, encoding="utf-8")
    assert registry.discover(project) == []


def test_manifest_overrides_discovered_agents_and_adds_new_ones():
    base = [AgentSpec(id="claude", kind="speckit", integration="claude", source="discovered")]
    reg = parse_manifest({
        "skills": {"implement.python": {"version": "1.2.0", "validators": ["pytest -q"]}},
        "agents": {
            "claude": {"skills": ["implement.python@>=1.0"], "capacity": 2},
            "pytest-runner": {"kind": "command", "command": "pytest -q", "environments": ["test"]},
        },
    }, base)
    claude = reg.agents["claude"]
    assert claude.kind == "speckit" and claude.integration == "claude" and claude.capacity == 2
    assert claude.source == "discovered+manifest"
    assert claude.skills == (SkillOffer("implement.python", ">=1.0"),)
    assert reg.agents["pytest-runner"].environments == ("test",)
    assert reg.skills["implement.python"].validators == ("pytest -q",)


def test_manifest_problems_are_all_reported():
    with pytest.raises(RegistryError) as err:
        parse_manifest({
            "skills": {"Bad Key": {}, "ok": {"version": "one"}},
            "agents": {
                "a": {"kind": "robot"},
                "b": {"kind": "speckit"},
                "c": {"kind": "command"},
                "d": {"kind": "speckit", "integration": "x", "capacity": 0, "environments": ["moon"]},
                "e": {"kind": "speckit", "integration": "x", "skills": ["missing.skill"]},
                "f": {"kind": "speckit", "integration": "x", "skills": ["x@~1"]},
            },
        })
    text = " | ".join(err.value.problems)
    for expected in ("skills.Bad Key", "invalid version 'one'", "agents.a.kind", "needs 'integration'",
                     "needs 'command'", "capacity must be", "unknown moon", "unknown skill 'missing.skill'",
                     "invalid version constraint"):
        assert expected in text


def test_load_reads_toml_and_reports_syntax_errors(project):
    manifest = project / registry.MANIFEST
    manifest.parent.mkdir(parents=True)
    manifest.write_text('[agents.runner]\nkind = "command"\ncommand = "true"\n', encoding="utf-8")
    assert list(registry.load(project).agents) == ["runner"]
    manifest.write_text("[agents\n", encoding="utf-8")
    with pytest.raises(RegistryError):
        registry.load(project)


def test_load_without_manifest_is_discovery_only(project):
    assert registry.load(project).agents == {}


def test_health_checks_declared_tools():
    py = Path(sys.executable).name
    assert check_health(AgentSpec("a", "speckit", "x"), {}) == ("unknown", None)
    assert check_health(AgentSpec("a", "speckit", "x", requires_tools=(sys.executable,)), {})[0] == "healthy"
    skills = {"s": SkillSpec("s", requires_tools=("no-such-tool-xyz",))}
    status, reason = check_health(AgentSpec("a", "speckit", "x", skills=(SkillOffer("s"),)), skills)
    assert status == "unhealthy" and "no-such-tool-xyz" in reason
    status, _ = check_health(AgentSpec("r", "command", command="no-such-runner-xyz --go"), {})
    assert status == "unhealthy"
    assert py
