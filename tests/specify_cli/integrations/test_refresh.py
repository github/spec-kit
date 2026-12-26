"""Tests for the private refresh helpers in ``integrations/_refresh.py``."""

from pathlib import Path

import pytest

from specify_cli.file_helper import FileHelper, SymlinkDeniedError, UnsupportedPathError
from specify_cli.integrations._file_changes import make_directories, write_text
from specify_cli.integrations._outputs import digest
from specify_cli.integrations._refresh import (
    protect_edits,
    refresh_files,
    report_registration_error,
    track_refresh,
    trust_generated,
    warn_or_report,
)
from tests.specify_cli.integrations._helpers import _symlink_or_skip


def test_refresh_protects_file_identity_after_rename(tmp_path):
    project = tmp_path.resolve()
    edited = project / "edited.md"
    edited.write_bytes(b"local edits")
    with track_refresh() as result, FileHelper(project) as files, refresh_files(files):
        protect_edits(project, {"edited.md"})
        renamed = edited.rename(project / "renamed.md")
        with pytest.raises(OSError, match="Preserving local edits"):
            write_text(renamed, "replacement")
        assert result.failed
        assert renamed.read_bytes() == b"local edits"


def test_protect_edits_tracks_resolved_target_identity_across_rename(tmp_path: Path) -> None:
    project = tmp_path.resolve()
    shared = project / "shared.md"
    shared.write_bytes(b"local shared edits")
    link = project / "tracked-link.md"
    _symlink_or_skip(link, shared)
    with (
        track_refresh() as result,
        FileHelper(project, allow_symlinks=True) as files,
        refresh_files(files),
    ):
        protect_edits(project, {"tracked-link.md"})
        renamed = shared.rename(project / "renamed-shared.md")
        with pytest.raises(OSError, match="Preserving local edits"):
            write_text(renamed, "replacement")
        assert result.failed
        assert renamed.read_bytes() == b"local shared edits"


def test_project_root_output_directory_is_not_compared_with_protected_files(tmp_path):
    project = tmp_path.resolve()
    (project / "edited.md").write_bytes(b"local edits")
    with track_refresh() as result, FileHelper(project) as files, refresh_files(files):
        protect_edits(project, {"edited.md"})
        make_directories(project)
        write_text(project / "other.md", "generated")
        assert not result.failed
        with pytest.raises(OSError, match="Preserving local edits"):
            write_text(project / "edited.md", "replacement")


@pytest.mark.parametrize("allow_symlinks", [False, True])
def test_home_output_refuses_links_and_hard_links(tmp_path, monkeypatch, allow_symlinks):
    project, home, outside = (tmp_path / name for name in ("project", "home", "outside"))
    skills = home / ".hermes/skills"
    for directory in (project, skills, outside):
        directory.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    _symlink_or_skip(skills / "linked", outside, directory=True)

    with (
        track_refresh() as result,
        FileHelper(project, allow_symlinks=allow_symlinks) as files,
        refresh_files(files),
    ):
        write_text(skills / "plain.md", "generated")
        assert not result.failed
        with pytest.raises(SymlinkDeniedError):
            write_text(skills / "linked/SKILL.md", "generated")
        assert result.failed
        original = outside / "original.md"
        original.write_bytes(b"keep")
        (skills / "hard.md").hardlink_to(original)
        with pytest.raises(UnsupportedPathError, match="hard-linked"):
            write_text(skills / "hard.md", "generated")
    assert original.read_bytes() == b"keep"
    assert not (outside / "SKILL.md").exists()


def test_policy_errors_are_reported_outside_refresh(capsys):
    report_registration_error("copilot", ValueError("ordinary skip"))
    assert capsys.readouterr().out == ""
    report_registration_error("copilot", SymlinkDeniedError("refused link"))
    assert "refused link" in capsys.readouterr().out


def test_warn_or_report_fails_only_an_active_refresh(capsys):
    with pytest.warns(UserWarning, match="skipped output"):
        warn_or_report("skipped output", "copilot")
    with track_refresh() as result:
        warn_or_report("skipped output", "copilot")
    assert result.failed
    assert "skipped output" in capsys.readouterr().out


@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("shared", [False, True])
def test_only_one_output_may_link_to_a_file(tmp_path, canonical, shared):
    real = (tmp_path / "real").resolve()
    (real / ".agent").mkdir(parents=True)
    (real / "shared.md").write_bytes(b"generated")
    project = tmp_path / "alias"
    _symlink_or_skip(project, real, directory=True)
    names = ["a.md", "b.md"] if shared else ["a.md"]
    for name in names:
        _symlink_or_skip(real / ".agent" / name, real / "shared.md")
    with (
        track_refresh("claude") as result,
        FileHelper(project, allow_symlinks=True) as files,
        refresh_files(files),
    ):
        trust_generated({f".agent/{name}": digest(b"generated") for name in names})
        output = (real if canonical else project) / ".agent/a.md"
        if shared:
            with pytest.raises(OSError, match="registered agent output"):
                write_text(output, "new")
        else:
            write_text(output, "new")
    assert result.failed is shared
    assert (real / "shared.md").read_bytes() == (b"generated" if shared else b"new")
