"""Tests for the registered-output record in ``integrations/_outputs.py``."""

import contextlib
import contextvars
import json
import multiprocessing
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from specify_cli.file_helper import FileHelper, SymlinkDeniedError
from specify_cli.integrations._file_changes import (
    changing_file, directory_creation_observer, make_directories, unlink, write_bytes, write_text,
)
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


@pytest.mark.parametrize("error", [OSError, SymlinkDeniedError])
def test_failed_save_only_warns(project, monkeypatch, capsys, error):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "old")
    before = (project / REGISTERED_OUTPUTS_FILE).read_bytes()

    def refuse(*args, **kwargs):
        raise error("no space left")

    monkeypatch.setattr(FileHelper, "write_text", refuse)
    with recording_outputs(project):
        write_text(output, "new")
    assert output.read_text(encoding="utf-8") == "new"
    assert "Failed to record generated outputs: no space left" in " ".join(capsys.readouterr().out.split())
    assert (project / REGISTERED_OUTPUTS_FILE).read_bytes() == before

    # The warning must not replace the error of the operation itself.
    with pytest.raises(RuntimeError, match="later failure"), recording_outputs(project):
        write_text(output, "newer")
        raise RuntimeError("later failure")
    # The stale record is no proof, so refresh keeps the file and reports it.
    with track_refresh("generic") as result, FileHelper(project) as files, refresh_files(files):
        assert preserves_edit(output, "newest")
    assert result.failed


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


@pytest.mark.parametrize("proof", ["record", "trusted"])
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
        if proof == "trusted":
            trust_generated({".agent/a.md": digest(b"generated")})
        write_text(output, "first")
        write_text(output, "second")
    assert not result.failed


@pytest.mark.parametrize("first", ["verified", "adopted", "written", "created", "trusted"])
def test_edit_after_an_earlier_phase_is_preserved(project, first):
    output = project / ".agent/a.md"
    if first != "created":
        output.write_bytes(b"generated")
    with (
        track_refresh("claude") as result, recording_outputs(project),
        FileHelper(project) as files, refresh_files(files),
    ):
        if first != "adopted":
            trust_generated({".agent/a.md": digest(b"generated")})
        if first == "adopted":
            assert not preserves_edit(output, "generated")
        elif first == "verified":
            assert not preserves_edit(output, "new")
        elif first in ("written", "created"):
            write_text(output, "first phase")
        assert not result.failed
        output.write_bytes(b"local edits")
        for change in (lambda: write_text(output, "later phase"), lambda: unlink(output)):
            with pytest.raises(OSError, match="Preserving local edits"):
                change()
        assert preserves_edit(output, "later phase")
    assert result.failed
    assert output.read_bytes() == b"local edits"


@pytest.mark.parametrize("previous", [None, b"previous"])
def test_failed_write_is_undone_during_refresh(project, monkeypatch, previous):
    output = project / ".agent/a.md"
    if previous is not None:
        output.write_bytes(previous)

    def truncated(path, content, **_kwargs):
        path.write_bytes(content[:2].encode())
        raise OSError("disk full")

    with track_refresh() as result, FileHelper(project) as files, refresh_files(files):
        trust_generated({".agent/a.md": digest(b"previous")})
        with pytest.raises(OSError, match="disk full"), undo_failed_write(project, output):
            with monkeypatch.context() as patch:
                patch.setattr(Path, "write_text", truncated)
                write_text(output, "new")
    assert not result.failed
    assert (output.read_bytes() if output.exists() else None) == previous


def test_undo_keeps_an_edit_that_caused_a_refused_write(project):
    output = project / ".agent/a.md"
    output.write_bytes(b"previous")
    with track_refresh(), FileHelper(project) as files, refresh_files(files):
        trust_generated({".agent/a.md": digest(b"previous")})
        with pytest.raises(OSError, match="Preserving"), undo_failed_write(project, output):
            output.write_bytes(b"local edits")
            write_text(output, "new")
    assert output.read_bytes() == b"local edits"


def _dev_link(project):
    cache = project / ".specify/extensions/x/.specify-dev/a.md"
    cache.parent.mkdir(parents=True)
    output = project / ".agent/a.md"
    _symlink_or_skip(output, cache)
    with recording_outputs(project):
        write_text(cache, "cached")
    return cache, output


@pytest.mark.parametrize("cache_written", [False, True])
def test_undo_keeps_an_edit_behind_a_link(project, cache_written):
    cache, output = _dev_link(project)
    with (
        track_refresh() as result, recording_outputs(project),
        FileHelper(project) as files, refresh_files(files),
        pytest.raises(OSError, match="Preserving"), undo_failed_write(project, output),
    ):
        if cache_written:
            write_text(cache, "new")
        cache.write_bytes(b"local edits")
        unlink(output)
    assert result.failed
    assert output.is_symlink()
    assert cache.read_bytes() == b"local edits"


@pytest.mark.parametrize("completed", [False, True])
def test_failed_write_behind_a_link_is_undone_during_refresh(project, completed):
    cache, output = _dev_link(project)
    before = load_output_hashes(project)
    with (
        track_refresh() as result, recording_outputs(project),
        FileHelper(project) as files, refresh_files(files),
        pytest.raises(OSError, match="disk full"), undo_failed_write(project, output),
    ):
        unlink(output)
        with changing_file(cache, content=b"truncated"):
            cache.write_bytes(b"trunc")
            if not completed:
                raise OSError("disk full")
        raise OSError("disk full")
    assert not result.failed
    assert output.is_symlink() and cache.read_bytes() == b"cached"
    assert load_output_hashes(project) == before


@pytest.mark.parametrize("previous", [None, b"previous"])
def test_failed_write_is_undone(project, previous):
    output = project / ".agent/new/nested/a.md"
    if previous is not None:
        output.parent.mkdir(parents=True)
        output.write_bytes(previous)
    with pytest.raises(OSError, match="disk full"), undo_failed_write(project, output):
        make_directories(output.parent)
        with changing_file(output, content=b"truncated"):
            output.write_bytes(b"trunc")
            raise OSError("disk full")
    if previous is None:
        assert list((project / ".agent").iterdir()) == []
    else:
        assert output.read_bytes() == previous


@pytest.mark.parametrize("other", ["file", "directory"])
def test_failed_write_keeps_what_another_process_created_at_a_parent(project, other):
    output = project / ".agent/new/a.md"
    parent = output.parent
    with pytest.raises(OSError), undo_failed_write(project, output):
        if other == "file":
            parent.write_bytes(b"keep")
        else:
            parent.mkdir()
        make_directories(output.parent)
        raise OSError("disk full")
    if other == "file":
        assert parent.read_bytes() == b"keep"
    else:
        assert list(parent.iterdir()) == []


def test_failed_write_still_reports_created_directories_to_the_journal(project):
    output = project / ".agent/new/a.md"
    seen = []
    token = directory_creation_observer.set(seen.append)
    try:
        with undo_failed_write(project, output):
            make_directories(output.parent)
    finally:
        directory_creation_observer.reset(token)
    assert seen == [output.parent]
    assert output.parent.is_dir()


def test_failed_write_keeps_unrelated_files_in_a_new_directory(project):
    output = project / ".agent/new/a.md"
    with pytest.raises(OSError), undo_failed_write(project, output):
        make_directories(output.parent)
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
            unlink(output)
            write_text(output, "trunc")
        raise OSError("disk full")
    assert output.is_symlink()
    assert output.read_bytes() == b"cached"


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("change", ["none", "link", "file"])
def test_undo_keeps_edits_to_files_the_operation_did_not_change(project, refresh, change):
    # Neither recorded nor tracked, so only the undo itself can protect it.
    target = project / ".specify/templates/custom-local.md"
    target.parent.mkdir()
    target.write_bytes(b"previous")
    output = project / ".agent/a.md"
    if change == "file":
        output.write_bytes(b"previous")
    else:
        _symlink_or_skip(output, target)
    edited = output if change == "file" else target
    with (
        track_refresh() if refresh else contextlib.nullcontext(),
        FileHelper(project) as files, refresh_files(files),
        pytest.raises(OSError, match="disk full"), undo_failed_write(project, output),
    ):
        if change == "link":
            unlink(output)
        edited.write_bytes(b"local edits")
        raise OSError("disk full")
    assert edited.read_bytes() == b"local edits"
    assert output.is_symlink() is (change != "file")


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("before", ["absent", "file", "link", "behind-link"])
def test_undo_keeps_a_save_made_after_the_failing_write(project, refresh, completed, before):
    output = project / ".agent/a.md"
    changed = output
    if before in ("link", "behind-link"):
        cache, output = _dev_link(project)
        if before == "behind-link":
            changed = cache
    elif before == "file":
        with recording_outputs(project):
            write_text(output, "previous")
    with (
        track_refresh() if refresh else contextlib.nullcontext(), recording_outputs(project),
        FileHelper(project) as files, refresh_files(files),
        pytest.raises(OSError, match="disk full"), undo_failed_write(project, output),
    ):
        if before == "link":
            unlink(output)
        with changing_file(changed, content=b"generated"):
            changed.write_bytes(b"generated" if completed else b"gen")
            if not completed:
                changed.write_bytes(b"local edits")
                raise OSError("disk full")
        changed.write_bytes(b"local edits")
        raise OSError("disk full")
    assert changed.read_bytes() == b"local edits"
    assert output.is_symlink() is (before == "behind-link")
    assert digest(b"local edits") not in load_output_hashes(project).values()


def test_nested_undo_reports_its_changes_to_the_outer_one(project):
    cache, output = _dev_link(project)
    with pytest.raises(OSError, match="disk full"), undo_failed_write(project, output):
        with undo_failed_write(project, cache):
            write_text(cache, "new")
        raise OSError("disk full")
    assert output.is_symlink() and cache.read_bytes() == b"cached"


@pytest.mark.parametrize("write", [
    lambda path: write_text(path, "one\ntwo\n"),
    lambda path: write_bytes(path, b"one\ntwo\n"),
])
def test_save_right_after_a_write_is_an_edit(project, monkeypatch, write):
    output = project / ".agent/a.md"

    def saved_again(original):
        def replacement(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            with path.open("wb") as file:
                file.write(b"local edits")
            return result

        return replacement

    with (
        track_refresh() as result, recording_outputs(project),
        FileHelper(project) as files, refresh_files(files),
    ):
        with monkeypatch.context() as patch:
            for name in ("write_text", "write_bytes"):
                patch.setattr(Path, name, saved_again(getattr(Path, name)))
            write(output)
        assert not result.failed
        assert preserves_edit(output, "later phase")
    assert output.read_bytes() == b"local edits"
    assert load_output_hashes(project)[".agent/a.md"] != digest(b"local edits")


def test_recorded_text_hash_matches_the_written_file(project):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "one\ntwo \u00e9\n")
    assert load_output_hashes(project) == {".agent/a.md": digest(output.read_bytes())}


def test_file_recreated_right_after_its_removal_is_not_recorded(project, monkeypatch):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "generated")
    remove = Path.unlink

    def recreated(path, *args, **kwargs):
        remove(path, *args, **kwargs)
        path.write_bytes(b"mine")

    with recording_outputs(project), monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", recreated)
        unlink(output)
    assert output.read_bytes() == b"mine"
    assert load_output_hashes(project) == {}


@pytest.mark.parametrize("target", ["cache.md", "missing/cache.md"])
def test_failed_write_restores_a_dangling_link(project, target):
    output = project / ".agent/a.md"
    _symlink_or_skip(output, Path("../.specify") / target)
    text = os.readlink(output)
    with (
        track_refresh() as result, FileHelper(project) as files, refresh_files(files),
        pytest.raises(OSError, match="disk full"), undo_failed_write(project, output),
    ):
        unlink(output)
        with changing_file(output, content=b"truncated"):
            output.write_bytes(b"trunc")
            raise OSError("disk full")
    assert os.readlink(output) == text
    assert not output.exists()
    assert not result.failed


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


@pytest.mark.parametrize("change", ["write", "remove", "failed-write"])
def test_saving_last_does_not_supersede_a_later_write(project, change):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "previous")

    def other():
        with recording_outputs(project):
            write_text(output, "latest")

    with recording_outputs(project):
        if change == "write":
            write_text(output, "earlier")
        elif change == "remove":
            unlink(output)
        else:
            with pytest.raises(OSError), undo_failed_write(project, output):
                write_text(output, "trunc")
                raise OSError("disk full")
        contextvars.Context().run(other)
    assert load_output_hashes(project) == {".agent/a.md": digest(b"latest")}


def test_edit_after_a_registration_keeps_the_generated_hash(project):
    output = project / ".agent/a.md"
    with recording_outputs(project):
        write_text(output, "previous")
    with recording_outputs(project):
        write_text(output, "generated")
        output.write_bytes(b"edited")
    assert load_output_hashes(project) == {".agent/a.md": digest(b"generated")}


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


@pytest.mark.parametrize("later", ["user", "registration", "same operation"])
def test_removed_directory_revokes_records_saved_by_an_overlapping_registration(project, later):
    skill = project / ".agent/skills/a/SKILL.md"
    kept = project / ".agent/skills/ab/SKILL.md"

    def register(path, content):
        def write():
            with recording_outputs(project):
                path.parent.mkdir(parents=True, exist_ok=True)
                write_text(path, content)

        contextvars.Context().run(write)

    with recording_outputs(project):
        # Saved after this operation loaded the record, so it is unknown here.
        register(skill, "generated")
        register(kept, "kept")
        with changing_file(skill.parent, removal=True):
            shutil.rmtree(skill.parent)
        if later == "user":
            skill.parent.mkdir()
        elif later == "registration":
            register(skill, "newer")
        else:
            skill.parent.mkdir()
            write_text(skill, "newer")
    expected = {".agent/skills/ab/SKILL.md": digest(b"kept")}
    if later != "user":
        expected[".agent/skills/a/SKILL.md"] = digest(b"newer")
    assert load_output_hashes(project) == expected


def test_change_to_an_existing_directory_keeps_the_records_below_it(project):
    skill = project / ".agent/skills/a/SKILL.md"
    skill.parent.mkdir(parents=True)
    with recording_outputs(project):
        write_text(skill, "generated")
    before = load_output_hashes(project)
    skill.unlink()
    with recording_outputs(project), changing_file(skill.parent):
        pass
    # The directory was not removed, so refresh may still recreate the skill.
    assert load_output_hashes(project) == before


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
