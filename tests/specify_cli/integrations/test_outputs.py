"""Tests for the registered-output record in ``integrations/_outputs.py``."""

import contextvars
import json
import multiprocessing
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from specify_cli.file_helper import FileHelper
from specify_cli.integrations._file_changes import changing_file, unlink, write_text
from specify_cli.integrations._outputs import (
    REGISTERED_OUTPUTS_FILE,
    digest,
    link_output,
    load_output_hashes,
    output_key,
    recording_outputs,
    restore_output_hashes,
    undo_failed_write,
)
from specify_cli.integrations._refresh import (
    preserves_edit,
    refresh_files,
    track_refresh,
    trust_generated,
)
from tests.specify_cli.integrations._helpers import _symlink_or_skip


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = tmp_path / "project"
    home.mkdir()
    (root / ".agent").mkdir(parents=True)
    (root / ".specify").mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    return root


def test_output_keys(project):
    assert output_key(project, project / ".agent/a.md") == ".agent/a.md"
    assert output_key(project, Path.home() / ".hermes/a.md") == "~/.hermes/a.md"
    for path in (project, project / ".specify/state.json", project.parent / "a.md"):
        assert output_key(project, path) is None


def test_only_registration_writes_are_recorded_and_removals_are_dropped(project):
    output = project / ".agent/a.md"
    write_text(output, "outside a registration")
    assert load_output_hashes(project) == {}
    with recording_outputs(project):
        with recording_outputs(project):
            write_text(output, "generated")
        write_text(project / ".agent/b.md", "generated")
    assert load_output_hashes(project) == {
        ".agent/a.md": digest(b"generated"), ".agent/b.md": digest(b"generated"),
    }
    with recording_outputs(project):
        unlink(output)
    assert list(load_output_hashes(project)) == [".agent/b.md"]


def test_completed_writes_are_recorded_when_the_operation_fails(project):
    with pytest.raises(RuntimeError), recording_outputs(project):
        write_text(project / ".agent/a.md", "generated")
        raise RuntimeError("later failure")
    assert load_output_hashes(project) == {".agent/a.md": digest(b"generated")}


@pytest.mark.parametrize("content", [
    "not json", "[]", "{}", '{"outputs": []}', '{"outputs": {".agent/a.md": 1}}',
])
def test_malformed_records_prove_nothing(project, content):
    record = project / REGISTERED_OUTPUTS_FILE
    record.parent.mkdir(parents=True)
    record.write_text(content, encoding="utf-8")
    assert load_output_hashes(project) == {}
    output = project / ".agent/a.md"
    output.write_text("unknown", encoding="utf-8")
    with track_refresh("claude") as result, FileHelper(project) as files, refresh_files(files):
        assert preserves_edit(output, "generated")
    assert result.failed


@pytest.mark.parametrize(("current", "kept"), [
    (b"line\nline\n", False), (b"line\r\nline\r\n", False), (b"line\nedited\n", True),
])
def test_unrecorded_output_is_adopted_only_if_it_matches(project, capsys, current, kept):
    output = project / ".agent/a.md"
    output.write_bytes(current)
    assert not preserves_edit(output, "line\nline\n"), "Only a refresh preserves edits"
    with track_refresh("claude") as result, FileHelper(project) as files, refresh_files(files):
        assert preserves_edit(output, "line\nline\n") is kept
        assert preserves_edit(output, "line\nline\n") is kept
        assert result.failed is kept
        if kept:
            with pytest.raises(OSError, match="Preserving local edits"):
                write_text(output, "replacement")
            with pytest.raises(OSError, match="Preserving local edits"):
                unlink(output)
        else:
            write_text(output, "replacement")
    output_text = " ".join(capsys.readouterr().out.split())
    assert output_text.count("Preserving local edits") == int(kept)


@pytest.mark.parametrize("proof", ["record", "manifest", "registry"])
def test_proven_output_can_be_replaced(project, proof):
    output = project / ".agent/a.md"
    output.write_bytes(b"generated")
    if proof == "record":
        record = project / REGISTERED_OUTPUTS_FILE
        record.parent.mkdir(parents=True)
        record.write_text(
            json.dumps({"outputs": {".agent/a.md": digest(b"generated")}}), encoding="utf-8"
        )
    with track_refresh() as result, FileHelper(project) as files, refresh_files(files):
        trust_generated(
            {".agent/a.md"} if proof == "manifest" else set(),
            {".agent/a.md": digest(b"generated")} if proof == "registry" else {},
        )
        write_text(output, "first")
        write_text(output, "second")
    assert not result.failed


@pytest.mark.parametrize("previous", [None, b"previous"])
def test_failed_write_is_undone(project, previous):
    output = project / ".agent/new/nested/a.md"
    if previous is not None:
        output.parent.mkdir(parents=True)
        output.write_bytes(previous)
    with pytest.raises(OSError, match="disk full"), undo_failed_write(project, output):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"trunc")
        raise OSError("disk full")
    if previous is None:
        assert list((project / ".agent").iterdir()) == []
    else:
        assert output.read_bytes() == previous


def test_failed_write_keeps_unrelated_files_in_a_new_directory(project):
    output = project / ".agent/new/a.md"
    with pytest.raises(OSError), undo_failed_write(project, output):
        output.parent.mkdir()
        (output.parent / "user.md").write_bytes(b"keep")
        raise OSError("disk full")
    assert [path.name for path in output.parent.iterdir()] == ["user.md"]


@pytest.mark.parametrize("replaced", [False, True])
def test_failed_write_restores_a_link(project, replaced):
    cache = project / ".specify/cache.md"
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b"cached")
    output = project / ".agent/a.md"
    _symlink_or_skip(output, cache)
    with pytest.raises(OSError), undo_failed_write(project, output):
        if replaced:
            output.unlink()
            output.write_bytes(b"trunc")
        raise OSError("disk full")
    assert output.is_symlink()
    assert output.read_bytes() == b"cached"


def test_link_output_is_relative(project):
    cache = project / ".specify/cache.md"
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b"cached")
    output = project / ".agent/a.md"
    _symlink_or_skip(project / "probe", cache)
    link_output(output, cache)
    assert output.is_symlink() and not output.readlink().is_absolute()
    assert output.read_bytes() == b"cached"


@pytest.mark.parametrize("replaced", [False, True])
def test_failed_write_restores_the_content_behind_a_link(project, replaced):
    cache = project / ".specify/extensions/x/.specify-dev/a.md"
    cache.parent.mkdir(parents=True)
    output = project / ".agent/a.md"
    _symlink_or_skip(output, cache)
    with recording_outputs(project):
        write_text(cache, "cached")
        link_output(project / ".agent/b.md", cache)
    before = load_output_hashes(project)
    with recording_outputs(project), pytest.raises(OSError), undo_failed_write(project, output):
        write_text(cache, "trunc")
        if replaced:
            unlink(output)
            write_text(output, "trunc")
        raise OSError("disk full")
    assert output.is_symlink()
    assert output.read_bytes() == cache.read_bytes() == b"cached"
    assert load_output_hashes(project) == before


def test_undoing_a_write_does_not_record_edited_content(project):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "generated")
    output.write_bytes(b"edited")
    with recording_outputs(project), pytest.raises(OSError), undo_failed_write(project, output):
        write_text(output, "trunc")
        raise OSError("disk full")
    assert output.read_bytes() == b"edited"
    assert load_output_hashes(project) == {".agent/a.md": digest(b"generated")}


@pytest.mark.parametrize("edited", [False, True])
def test_shared_development_cache_updated_for_another_agent(project, edited):
    cache = project / ".specify/extensions/x/.specify-dev/a.md"
    cache.parent.mkdir(parents=True)
    output = project / ".agent/a.md"
    _symlink_or_skip(project / "probe", cache)
    with recording_outputs(project):
        write_text(cache, "first")
        link_output(output, cache)
    with recording_outputs(project):
        write_text(cache, "second")
    if edited:
        output.write_bytes(b"edited")
    with track_refresh() as result, FileHelper(project) as files, refresh_files(files):
        assert preserves_edit(output, "third") is edited
    assert result.failed is edited


def test_overlapping_registrations_keep_each_others_records(project):
    def other():
        with recording_outputs(project):
            write_text(project / ".agent/b.md", "b")
            unlink(project / ".agent/old.md")

    with recording_outputs(project):
        write_text(project / ".agent/old.md", "old")
    with recording_outputs(project):
        write_text(project / ".agent/a.md", "a")
        contextvars.Context().run(other)
    assert load_output_hashes(project) == {
        ".agent/a.md": digest(b"a"), ".agent/b.md": digest(b"b"),
    }


def _register_in_process(root: Path, name: str, barrier) -> None:
    with recording_outputs(root):
        write_text(root / f".agent/{name}.md", name)
        barrier.wait(30)


def test_concurrent_processes_keep_each_others_records(project):
    context = multiprocessing.get_context("spawn")
    names = ["a", "b", "c", "d"]
    barrier = context.Barrier(len(names))
    workers = [
        context.Process(target=_register_in_process, args=(project, name, barrier)) for name in names
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert [worker.exitcode for worker in workers] == [0] * len(names)
    assert load_output_hashes(project) == {
        f".agent/{name}.md": digest(name.encode()) for name in names
    }


def test_restoring_records_keeps_those_of_other_operations(project):
    with recording_outputs(project):
        write_text(project / ".agent/a.md", "a")
        write_text(project / ".agent/b.md", "b")
    before = load_output_hashes(project)
    with recording_outputs(project):
        write_text(project / ".agent/a.md", "new")
        write_text(project / ".agent/b.md", "other operation")
        write_text(project / ".agent/c.md", "other operation")
    (project / ".agent/a.md").write_bytes(b"a")
    restore_output_hashes(project, before)
    other = digest(b"other operation")
    assert load_output_hashes(project) == {
        ".agent/a.md": digest(b"a"), ".agent/b.md": other, ".agent/c.md": other,
    }


def test_saving_leaves_no_lock_in_the_project(project):
    with recording_outputs(project):
        write_text(project / ".agent/a.md", "a")
    files = {path.relative_to(project).as_posix() for path in project.rglob("*") if path.is_file()}
    assert files == {".agent/a.md", REGISTERED_OUTPUTS_FILE}


def test_records_are_saved_without_a_usable_lock_directory(project, monkeypatch):
    from specify_cli import _file_policy

    def refuse():
        raise OSError("no private directory")

    monkeypatch.setattr(_file_policy, "user_lock_root", refuse)
    with recording_outputs(project):
        write_text(project / ".agent/a.md", "a")
    assert list(load_output_hashes(project)) == [".agent/a.md"]


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX permissions")
def test_lock_directory_must_be_private(tmp_path, monkeypatch):
    from specify_cli._file_policy import user_lock_root

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    root = user_lock_root()
    assert user_lock_root() == root
    assert root.stat().st_mode & 0o777 == 0o700
    root.chmod(0o777)
    with pytest.raises(OSError, match="not private"):
        user_lock_root()


def test_removal_revokes_a_record_saved_by_an_overlapping_registration(project):
    skill = project / ".agent/skills/a/SKILL.md"
    skill.parent.mkdir(parents=True)
    (skill.parent / "notes.md").write_bytes(b"mine")

    def other():
        with recording_outputs(project):
            write_text(skill, "generated")

    with recording_outputs(project):
        contextvars.Context().run(other)
        assert list(load_output_hashes(project)) == [".agent/skills/a/SKILL.md"]
        unlink(skill)
    assert load_output_hashes(project) == {}


def test_removing_a_directory_revokes_the_records_below_it(project):
    skill = project / ".agent/skills/a/SKILL.md"
    skill.parent.mkdir(parents=True)
    with recording_outputs(project):
        write_text(skill, "generated")
    with recording_outputs(project), changing_file(skill.parent, removal=True):
        shutil.rmtree(skill.parent)
    skill.parent.mkdir()
    with recording_outputs(project):
        write_text(project / ".agent/b.md", "b")
    assert list(load_output_hashes(project)) == [".agent/b.md"]
