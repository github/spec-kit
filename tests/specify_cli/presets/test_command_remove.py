"""Tests for the ``specify preset remove`` command."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.presets import PresetManager
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project
from tests.specify_cli.presets._skill_cleanup_helpers import (
    PRESET_REMOVE,
    check_cleanup_preserves_swapped_link_target,
    check_cleanup_preserves_user_files,
    check_cleanup_rollback_preserves_directory_mode,
)


def test_remove_installed_preset(project_dir, pack_dir):
    PresetManager(project_dir).install_from_directory(pack_dir, "0.1.5")

    with patch.object(Path, "cwd", return_value=project_dir):
        result = CliRunner().invoke(app, ["preset", "remove", "test-pack"])

    assert result.exit_code == 0, result.output
    assert not PresetManager(project_dir).registry.is_installed("test-pack")


def test_remove_keeps_every_installed_integration_upgradable(tmp_path):
    """Removal restores core files for former defaults too, not only the active one."""
    project = _init_project(tmp_path, "claude")
    for args in (
        ["preset", "add", "lean"],
        ["integration", "install", "codex", "--script", "sh"],
        ["integration", "use", "codex"],
        ["preset", "remove", "lean"],
    ):
        result = _run_in_project(project, args)
        assert result.exit_code == 0, result.output

    for key in ("claude", "codex"):
        assert IntegrationManifest.load(key, project).check_modified() == []
        result = _run_in_project(
            project, ["integration", "upgrade", key, "--script", "sh"]
        )
        assert result.exit_code == 0, result.output


def test_remove_does_not_bless_earlier_user_edits(tmp_path):
    project = _init_project(tmp_path, "claude")
    result = _run_in_project(project, ["preset", "add", "lean"])
    assert result.exit_code == 0, result.output
    rel = ".claude/skills/speckit-analyze/SKILL.md"
    (project / rel).write_bytes(b"User-edited skill\n")

    result = _run_in_project(project, ["preset", "remove", "lean"])

    assert result.exit_code == 0, result.output
    assert (project / rel).read_bytes() == b"User-edited skill\n"
    assert IntegrationManifest.load("claude", project).check_modified() == [rel]


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("ancestor", [False, True])
def test_preset_skill_cleanup_preserves_swapped_link_target(tmp_path, monkeypatch, fallback, ancestor):
    check_cleanup_preserves_swapped_link_target(tmp_path, monkeypatch, PRESET_REMOVE, fallback, ancestor)


@pytest.mark.parametrize(
    "user_reference,layout",
    [(False, "project"), (True, "project"), (False, "linked-parent")],
    ids=["empty", "user-files", "linked-parent"],
)
@pytest.mark.parametrize("fallback", [False, True])
def test_preset_skill_cleanup_preserves_user_files(tmp_path, monkeypatch, user_reference, layout, fallback):
    check_cleanup_preserves_user_files(tmp_path, monkeypatch, PRESET_REMOVE, user_reference, layout, fallback)


@pytest.mark.parametrize("user_reference", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_preset_skill_cleanup_rollback_preserves_directory_mode(
    tmp_path, monkeypatch, capsys, user_reference, fallback,
):
    check_cleanup_rollback_preserves_directory_mode(
        tmp_path, monkeypatch, capsys, PRESET_REMOVE, user_reference, fallback
    )


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_remove_does_not_hang_on_a_fifo(tmp_path):
    """Hashing a generated file replaced by a FIFO must not block on open()."""
    project = _init_project(tmp_path, "gemini")
    result = _run_in_project(project, ["preset", "add", "lean"])
    assert result.exit_code == 0, result.output
    fifo = project / ".gemini/commands/speckit.plan.toml"
    fifo.unlink()
    os.mkfifo(fifo)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(_run_in_project(project, ["preset", "remove", "lean"])),
        daemon=True,
    )

    worker.start()
    worker.join(30)

    if worker.is_alive():  # Release the blocked reader before failing.
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(30)
        pytest.fail("preset remove blocked opening a FIFO")
    assert results[0].exit_code == 0, results[0].output
