"""Scoped in-memory init-option overrides must never leak past their scope."""

from __future__ import annotations

from pathlib import Path

import pytest

from specify_cli._init_options import (
    MISSING_INIT_OPTIONS_FILE,
    load_init_options,
    resolve_active_agent_for_registration,
    save_init_options,
    scoped_active_integration_options,
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    save_init_options(root, {"ai": "claude", "integration": "claude", "ai_skills": True, "script": "sh"})
    return root


@pytest.fixture
def other_project(tmp_path: Path) -> Path:
    root = tmp_path / "other"
    root.mkdir()
    save_init_options(root, {"ai": "gemini", "integration": "gemini"})
    return root


def _assert_persisted_defaults(project: Path) -> None:
    assert resolve_active_agent_for_registration(project) == "claude"
    assert load_init_options(project) == {
        "ai": "claude",
        "integration": "claude",
        "ai_skills": True,
        "script": "sh",
    }


def test_scope_applies_inside_and_restores_after_normal_exit(project: Path) -> None:
    with scoped_active_integration_options(project, "copilot", ai_skills=False, script_type="ps"):
        assert resolve_active_agent_for_registration(project) == "copilot"
        opts = load_init_options(project)
        assert opts["ai"] == opts["integration"] == "copilot"
        assert "ai_skills" not in opts
        assert opts["script"] == "ps"
    _assert_persisted_defaults(project)


def test_scope_restores_after_exception(project: Path) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with scoped_active_integration_options(project, "copilot", ai_skills=False):
            assert resolve_active_agent_for_registration(project) == "copilot"
            raise RuntimeError("boom")
    _assert_persisted_defaults(project)


def test_nested_scopes_restore_the_enclosing_scope(project: Path) -> None:
    with scoped_active_integration_options(project, "copilot", ai_skills=False):
        with scoped_active_integration_options(project, "cursor-agent", ai_skills=True):
            assert resolve_active_agent_for_registration(project) == "cursor-agent"
            assert load_init_options(project)["ai_skills"] is True
        assert resolve_active_agent_for_registration(project) == "copilot"
        assert "ai_skills" not in load_init_options(project)
    _assert_persisted_defaults(project)


def test_nested_scope_exception_restores_the_enclosing_scope(project: Path) -> None:
    with scoped_active_integration_options(project, "copilot", ai_skills=False):
        with pytest.raises(ValueError):
            with scoped_active_integration_options(project, "cursor-agent", ai_skills=True):
                raise ValueError
        assert resolve_active_agent_for_registration(project) == "copilot"
    _assert_persisted_defaults(project)


def test_scope_leaves_other_projects_unchanged(project: Path, other_project: Path) -> None:
    with scoped_active_integration_options(project, "copilot", ai_skills=False):
        assert resolve_active_agent_for_registration(other_project) == "gemini"
        assert load_init_options(other_project) == {"ai": "gemini", "integration": "gemini"}


def test_scope_never_writes_to_disk(project: Path) -> None:
    path = project / ".specify" / "init-options.json"
    before = path.read_bytes()
    with scoped_active_integration_options(project, "copilot", ai_skills=False):
        load_init_options(project)
    assert path.read_bytes() == before


def test_scope_on_project_without_init_options_restores_missing_marker(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    with scoped_active_integration_options(bare, "copilot", ai_skills=False):
        assert resolve_active_agent_for_registration(bare) == "copilot"
    assert resolve_active_agent_for_registration(bare) is MISSING_INIT_OPTIONS_FILE
    assert load_init_options(bare) == {}
