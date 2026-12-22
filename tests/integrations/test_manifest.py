"""Tests for IntegrationManifest — record, hash, save, load, uninstall, modified detection."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from specify_cli.integrations.manifest import IntegrationManifest, _prune_empty_parents, _sha256


class TestPruneEmptyParents:
    @pytest.mark.parametrize("relative,stop_at_child", [(False, False), (True, False), (False, True)])
    def test_prunes_empty_directories(self, tmp_path, monkeypatch, relative, stop_at_child):
        root = tmp_path / "project"
        leaf = root / "a" / "b"
        leaf.mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        used_root = Path("project") if relative else root
        used_leaf = used_root / "a" / "b"
        stop = {used_root / "a"} if stop_at_child else set()

        _prune_empty_parents(used_root, used_leaf, stop)

        assert root.is_dir()
        assert not leaf.exists()
        assert (root / "a").exists() == stop_at_child

    def test_prunes_under_linked_parent(self, tmp_path):
        project = tmp_path / "real" / "project"
        leaf = project / "a" / "b"
        leaf.mkdir(parents=True)
        alias = tmp_path / "alias"
        try:
            alias.symlink_to(project.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("Directory links are unavailable")
        root = alias / "project"
        _prune_empty_parents(root, root / "a" / "b", set())
        assert project.is_dir()
        assert not (project / "a").exists()
        assert alias.is_symlink()

    def test_stops_at_nonempty_directory(self, tmp_path):
        leaf = tmp_path / "a" / "b"
        leaf.mkdir(parents=True)
        (tmp_path / "a" / "keep").write_text("keep")
        _prune_empty_parents(tmp_path, leaf, set())
        assert not leaf.exists()
        assert (tmp_path / "a" / "keep").read_text() == "keep"

    def test_uninstall_checks_only_first_remaining_sibling(self, tmp_path, monkeypatch):
        import os

        directory = tmp_path / "files"
        directory.mkdir()
        manifest = IntegrationManifest("test", tmp_path)
        for number in range(25):
            path = directory / f"{number}.txt"
            path.write_text("content", encoding="utf-8")
            manifest.record_existing(path.relative_to(tmp_path))

        original_scandir = os.scandir
        visited = []

        class CountingScandir:
            def __init__(self, iterator):
                self.iterator = iterator

            def __enter__(self):
                self.iterator.__enter__()
                return self

            def __exit__(self, *args):
                return self.iterator.__exit__(*args)

            def __iter__(self):
                return self

            def __next__(self):
                entry = next(self.iterator)
                visited.append(entry.name)
                return entry

        def counted_scandir(path):
            iterator = original_scandir(path)
            if isinstance(path, (str, os.PathLike)) and Path(path) == directory.resolve():
                return CountingScandir(iterator)
            return iterator

        monkeypatch.setattr(os, "scandir", counted_scandir)
        removed, skipped = manifest.uninstall(force=True, remove_manifest=False)

        assert len(removed) == 25
        assert skipped == []
        assert not directory.exists()
        assert len(visited) == 24

    def test_does_not_remove_file(self, tmp_path):
        file = tmp_path / "keep"
        file.write_text("keep")
        _prune_empty_parents(tmp_path, file, set())
        assert file.read_text() == "keep"

    @pytest.mark.parametrize("kind", ["leaf", "intermediate", "root"])
    def test_does_not_follow_links(self, tmp_path, kind):
        outside = tmp_path / "outside"
        (outside / "child").mkdir(parents=True)
        project = tmp_path / "project"
        link = project if kind == "root" else project / "link"
        if kind != "root":
            project.mkdir()
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("Directory links are unavailable")
        parent = link if kind == "leaf" else link / "child"
        _prune_empty_parents(project, parent, set())
        assert link.is_symlink()
        assert (outside / "child").is_dir()

    def test_outside_and_missing_paths_are_ignored(self, tmp_path):
        root = tmp_path / "project"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        _prune_empty_parents(root, outside, set())
        _prune_empty_parents(root, root / "missing", set())
        _prune_empty_parents(root / "missing", root / "missing" / "child", set())
        _prune_empty_parents(root, root / ".." / "outside", set())
        assert outside.is_dir()
        assert root.is_dir()

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows pins directories against rename")
    @pytest.mark.parametrize("replacement", ["symlink", "directory"])
    def test_preserves_replaced_root_during_helper_creation(self, tmp_path, monkeypatch, replacement):
        from specify_cli.file_helper import FileHelper

        root = tmp_path / "project"
        (root / "a" / "b").mkdir(parents=True)
        outside = tmp_path / "outside"
        (outside / "a" / "b").mkdir(parents=True)
        retained = tmp_path / "retained"
        original_init = FileHelper.__post_init__
        swapped = False

        def swap_root(self):
            nonlocal swapped
            if Path(self.root) == root and not swapped:
                root.rename(retained)
                if replacement == "symlink":
                    root.symlink_to(outside, target_is_directory=True)
                else:
                    root.mkdir()
                    (root / "a" / "b").mkdir(parents=True)
                swapped = True
            original_init(self)

        monkeypatch.setattr(FileHelper, "__post_init__", swap_root)
        _prune_empty_parents(root, root / "a" / "b", set())

        assert swapped
        assert (retained / "a" / "b").is_dir()
        assert (outside / "a" / "b").is_dir()
        if replacement == "directory":
            assert (root / "a" / "b").is_dir()

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows pins directories against rename")
    @pytest.mark.parametrize("replacement", ["symlink", "directory"])
    def test_preserves_replaced_root_during_pruning(self, tmp_path, monkeypatch, replacement):
        from specify_cli.file_helper import FileHelper

        root = tmp_path / "project"
        (root / "a" / "b").mkdir(parents=True)
        outside = tmp_path / "outside"
        (outside / "a" / "b").mkdir(parents=True)
        retained = tmp_path / "retained"
        original_check = FileHelper.is_empty_dir
        swapped = False

        def swap_after_check(self, path):
            nonlocal swapped
            empty = original_check(self, path)
            if not swapped:
                root.rename(retained)
                if replacement == "symlink":
                    root.symlink_to(outside, target_is_directory=True)
                else:
                    root.mkdir()
                    (root / "a" / "b").mkdir(parents=True)
                swapped = True
            return empty

        monkeypatch.setattr(FileHelper, "is_empty_dir", swap_after_check)
        _prune_empty_parents(root, root / "a" / "b", set())

        assert swapped
        assert (retained / "a" / "b").is_dir()
        assert (outside / "a" / "b").is_dir()
        if replacement == "directory":
            assert (root / "a" / "b").is_dir()

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows pins directories against rename")
    def test_root_swap_after_removal_anchor_does_not_redirect_pruning(self, tmp_path, monkeypatch):
        from specify_cli.file_helper import FileHelper

        root = tmp_path / "project"
        (root / "a" / "b").mkdir(parents=True)
        outside = tmp_path / "outside"
        (outside / "a" / "b").mkdir(parents=True)
        retained = tmp_path / "retained"
        original_path = FileHelper._path
        swapped = False

        def swap_after_anchor(self, path, *args, **kwargs):
            nonlocal swapped
            result = original_path(self, path, *args, **kwargs)
            if kwargs.get("root_handle") is not None and result.name == "b" and not swapped:
                root.rename(retained)
                root.symlink_to(outside, target_is_directory=True)
                swapped = True
            return result

        monkeypatch.setattr(FileHelper, "_path", swap_after_anchor)
        _prune_empty_parents(root, root / "a" / "b", set())

        assert swapped
        assert not (retained / "a" / "b").exists()
        assert (retained / "a").is_dir()
        assert (outside / "a" / "b").is_dir()

    def test_unavailable_helper_preserves_directories(self, tmp_path, monkeypatch):
        import specify_cli.integrations.manifest as manifest

        leaf = tmp_path / "a"
        leaf.mkdir()

        def fail(root):
            raise RuntimeError("unavailable")

        monkeypatch.setattr(manifest, "FileHelper", fail)
        _prune_empty_parents(tmp_path, leaf, set())
        assert leaf.is_dir()

    @pytest.mark.parametrize("replacement", ["file", "symlink"])
    def test_preserves_directory_replaced_before_removal(self, tmp_path, monkeypatch, replacement):
        from specify_cli.file_helper import FileHelper

        root = tmp_path / "project"
        outer = root / "outer"
        leaf = outer / "leaf"
        leaf.mkdir(parents=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        if replacement == "symlink":
            probe = tmp_path / "probe-link"
            try:
                probe.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                pytest.skip("Directory links are unavailable")
            probe.unlink()

        original_path = FileHelper._path
        swapped = False

        def swap_before_mutation(self, path, *args, **kwargs):
            nonlocal swapped
            resolved = original_path(self, path, *args, **kwargs)
            if not swapped and kwargs.get("root_handle") is not None and resolved.name == "leaf":
                swapped = True
                resolved.rmdir()
                if replacement == "file":
                    resolved.write_text("user content", encoding="utf-8")
                else:
                    resolved.symlink_to(outside, target_is_directory=True)
            return resolved

        monkeypatch.setattr(FileHelper, "_path", swap_before_mutation)

        _prune_empty_parents(root, leaf, set())

        assert swapped
        if replacement == "file":
            assert leaf.is_file()
            assert leaf.read_text(encoding="utf-8") == "user content"
        else:
            assert leaf.is_symlink()
            assert outside.is_dir()
        assert outer.is_dir()

    def test_propagates_integration_install_error_from_journal_observer(self, tmp_path):
        from specify_cli.integrations._file_changes import file_change_observer
        from specify_cli.integrations.installer import IntegrationInstallError

        root = tmp_path / "project"
        empty = root / "empty"
        empty.mkdir(parents=True)
        nonempty = root / "nonempty"
        nonempty.mkdir()
        (nonempty / "keep.txt").write_text("keep", encoding="utf-8")

        def fail_on_change(path, before, removal):
            raise IntegrationInstallError(f"conflict on {path}")

        token = file_change_observer.set(fail_on_change)
        try:
            # Non-empty directories do not trigger before_file_change at all.
            _prune_empty_parents(root, nonempty, set())
            assert (nonempty / "keep.txt").read_text(encoding="utf-8") == "keep"

            # Empty directories invoke before_file_change outside ValueError-swallowing catch.
            with pytest.raises(IntegrationInstallError, match="conflict on"):
                _prune_empty_parents(root, empty, set())
            assert empty.is_dir()
        finally:
            file_change_observer.reset(token)


class TestManifestRecordFile:
    def test_record_file_writes_and_hashes(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        content = "hello world"
        abs_path = m.record_file("a/b.txt", content)
        assert abs_path == tmp_path / "a" / "b.txt"
        assert abs_path.read_text(encoding="utf-8") == content
        expected_hash = hashlib.sha256(content.encode()).hexdigest()
        assert m.files["a/b.txt"] == expected_hash

    def test_record_file_bytes(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        data = b"\x00\x01\x02"
        abs_path = m.record_file("bin.dat", data)
        assert abs_path.read_bytes() == data
        assert m.files["bin.dat"] == hashlib.sha256(data).hexdigest()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_record_file_mode_is_set_at_creation(self, tmp_path, monkeypatch):
        """The content is never on disk under a wider mode than requested."""
        import os

        seen = []
        original = os.replace

        def spy(src, dst):
            seen.append(os.stat(src).st_mode & 0o777)
            return original(src, dst)

        monkeypatch.setattr(os, "replace", spy)
        previous = os.umask(0)  # a umask that would otherwise give 0666
        try:
            path = IntegrationManifest("test", tmp_path).record_file(
                "a/private.txt", b"secret", mode=0o600
            )
        finally:
            os.umask(previous)
        assert seen == [0o600]
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.read_bytes() == b"secret"
        assert [p.name for p in path.parent.iterdir()] == ["private.txt"]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_record_file_mode_is_narrowed_by_umask_and_replaces_existing(self, tmp_path):
        import os

        existing = tmp_path / "x.sh"
        existing.write_text("old")
        existing.chmod(0o600)
        previous = os.umask(0o022)
        try:
            IntegrationManifest("test", tmp_path).record_file("x.sh", b"new", mode=0o775)
        finally:
            os.umask(previous)
        assert existing.read_bytes() == b"new"
        assert existing.stat().st_mode & 0o777 == 0o755

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
    def test_record_file_without_mode_keeps_default_mode(self, tmp_path):
        import os

        previous = os.umask(0o022)
        try:
            path = IntegrationManifest("test", tmp_path).record_file("d.txt", b"x")
        finally:
            os.umask(previous)
        assert path.stat().st_mode & 0o777 == 0o644

    def test_record_file_mode_supports_long_file_names(self, tmp_path):
        name = "a" * 240  # valid, but too long for the name plus a derived temp suffix
        path = IntegrationManifest("test", tmp_path).record_file(name, b"x", mode=0o644)
        assert path.read_bytes() == b"x"
        assert [p.name for p in tmp_path.iterdir() if p.is_file()] == [name]

    def test_record_file_mode_failure_leaves_no_temp_file(self, tmp_path, monkeypatch):
        import os

        def fail(src, dst):
            raise OSError("replace failed")

        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="replace failed"):
            IntegrationManifest("test", tmp_path).record_file("f.txt", b"x", mode=0o644)
        assert not [p for p in tmp_path.rglob("*") if p.is_file()]

    def test_record_existing(self, tmp_path):
        f = tmp_path / "existing.txt"
        f.write_text("content", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("existing.txt")
        assert m.files["existing.txt"] == _sha256(f)

    @pytest.mark.parametrize("link_kind", ["leaf", "ancestor", "dangling-leaf", "dangling-ancestor"])
    @pytest.mark.parametrize("content", ["replacement", b"replacement"])
    def test_record_file_rejects_lexical_symlinks(self, tmp_path, link_kind, content):
        target_dir = tmp_path / "user"
        target_dir.mkdir()
        target = target_dir / "target.txt"
        if not link_kind.startswith("dangling"):
            target.write_text("user content")
        if link_kind.endswith("leaf"):
            link = tmp_path / "link.txt"
            relative = "link.txt"
            link.symlink_to(target)
        else:
            link = tmp_path / "linked-dir"
            relative = "linked-dir/target.txt"
            link.symlink_to(target_dir if link_kind == "ancestor" else tmp_path / "missing-dir", target_is_directory=True)
        before = target.read_bytes() if target.exists() else None
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="symlinked"):
            m.record_file(relative, content)
        assert m.files == {}
        assert link.is_symlink()
        assert (target.read_bytes() if target.exists() else None) == before
        assert not (tmp_path / "missing-dir").exists()

    def test_record_file_rejects_noncanonical_parent_segments(self, tmp_path):
        (tmp_path / "nested").mkdir()
        target = tmp_path / "safe.txt"
        target.write_text("user content")
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="canonical"):
            m.record_file("nested/../safe.txt", "replacement")
        assert target.read_text() == "user content"
        assert m.files == {}

    @pytest.mark.parametrize("content", ["replacement", b"replacement"])
    def test_record_file_can_replace_a_regular_existing_file(self, tmp_path, content):
        target = tmp_path / "target.txt"
        target.write_text("original")
        m = IntegrationManifest("test", tmp_path)
        assert m.record_file("target.txt", content) == target
        assert target.read_bytes() == b"replacement"
        assert m.files == {"target.txt": hashlib.sha256(b"replacement").hexdigest()}

    @pytest.mark.parametrize("ownership", ["whole", "partial", "shared"])
    def test_ownership_round_trip_and_forced_uninstall(self, tmp_path, ownership):
        m = IntegrationManifest("test", tmp_path)
        path = m.record_file("generated.txt", "content", ownership=ownership)
        m.record_existing("generated.txt")
        m.save()
        loaded = IntegrationManifest.load("test", tmp_path)
        assert loaded.ownership_modes == {"generated.txt": ownership}
        removed, skipped = loaded.uninstall(force=True)
        assert path.exists() == (ownership != "whole")
        assert removed == ([path] if ownership == "whole" else [])
        assert skipped == ([] if ownership == "whole" else [path])

    @pytest.mark.parametrize("ownership", ["unknown", False, [], None])
    def test_invalid_record_ownership_fails_before_writing(self, tmp_path, ownership):
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="ownership"):
            m.record_file("generated.txt", "content", ownership=ownership)
        assert not (tmp_path / "generated.txt").exists()

    @pytest.mark.parametrize("ownership", [
        {"generated.txt": "unknown"}, {"untracked.txt": "whole"}, [],
    ])
    def test_invalid_persisted_ownership_is_rejected(self, tmp_path, ownership):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("generated.txt", "content")
        path = m.save()
        data = json.loads(path.read_text())
        data["ownership_modes"] = ownership
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match="ownership"):
            IntegrationManifest.load("test", tmp_path)


class TestManifestRecordExistingErrors:
    """Error-case coverage for ``record_existing`` symlink + non-file guards.

    Added in #2483 — Copilot review flagged these as un-tested regressions
    after the ``is_symlink``/``is_file`` guards were introduced.
    """

    def test_rejects_symlink_target(self, tmp_path):
        target = tmp_path / "target.txt"
        target.write_text("target content", encoding="utf-8")
        link = tmp_path / "link.txt"
        link.symlink_to(target)
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="symlinked"):
            m.record_existing("link.txt")

    def test_rejects_dangling_symlink(self, tmp_path):
        # A symlink pointing nowhere should still be rejected before the
        # ``is_file()`` check (which would itself be False on a dangler).
        link = tmp_path / "dangler.txt"
        link.symlink_to(tmp_path / "no-such-target.txt")
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="symlinked"):
            m.record_existing("dangler.txt")

    def test_rejects_directory_path(self, tmp_path):
        (tmp_path / "a_dir").mkdir()
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="not a regular file"):
            m.record_existing("a_dir")

    def test_rejects_missing_path(self, tmp_path):
        # ``is_file()`` is False for non-existent paths too; the same error
        # surface keeps callers from having to distinguish "missing" from
        # "wrong kind" — both mean "cannot hash this".
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="not a regular file"):
            m.record_existing("never-existed.txt")

    def test_lexical_prevalidation_for_absolute_path(self, tmp_path):
        # ``record_existing`` must reject absolute paths via the lexical
        # pre-check, NOT via the filesystem-touching ``is_symlink()`` call.
        # Verified by passing an absolute path that points to a directory
        # outside the project root — the canonical "Absolute paths" error
        # must surface before any stat on the absolute path.
        m = IntegrationManifest("test", tmp_path)
        abs_path = "C:\\tmp\\escape.txt" if sys.platform == "win32" else "/tmp/escape.txt"
        with pytest.raises(ValueError, match="Absolute paths"):
            m.record_existing(abs_path)


class TestManifestPathTraversal:
    def test_record_file_rejects_parent_traversal(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="outside"):
            m.record_file("../escape.txt", "bad")

    def test_record_file_rejects_absolute_path(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        abs_path = "C:\\tmp\\escape.txt" if sys.platform == "win32" else "/tmp/escape.txt"
        with pytest.raises(ValueError, match="Absolute paths"):
            m.record_file(abs_path, "bad")

    def test_record_existing_rejects_parent_traversal(self, tmp_path):
        escape = tmp_path.parent / "escape.txt"
        escape.write_text("evil", encoding="utf-8")
        try:
            m = IntegrationManifest("test", tmp_path)
            with pytest.raises(ValueError, match="outside"):
                m.record_existing("../escape.txt")
        finally:
            escape.unlink(missing_ok=True)

    def test_uninstall_skips_traversal_paths(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("safe.txt", "good")
        m._files["../outside.txt"] = "fakehash"
        m.save()
        removed, skipped = m.uninstall()
        assert len(removed) == 1
        assert removed[0].name == "safe.txt"

    def test_remove_drops_entry_and_is_noop_second_time(self, tmp_path):
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt")
        assert "f.txt" in m.files
        assert m.remove("f.txt") is True
        assert "f.txt" not in m.files
        assert m.remove("f.txt") is False  # already gone → no-op

    def test_remove_rejects_absolute_path(self, tmp_path):
        # Matches record_existing/is_recovered: an absolute key can never be a
        # canonical manifest key, so remove() rejects it lexically and leaves
        # the tracked entry untouched.
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt")
        import sys
        abs_input = "C:\\tmp\\f.txt" if sys.platform == "win32" else "/tmp/f.txt"
        assert m.remove(abs_input) is False
        assert "f.txt" in m.files

    def test_remove_rejects_parent_traversal(self, tmp_path):
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt")
        assert m.remove("../f.txt") is False
        assert "f.txt" in m.files


class TestManifestCheckModified:
    def test_unmodified_file(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        assert m.check_modified() == []

    def test_modified_file(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        (tmp_path / "f.txt").write_text("changed", encoding="utf-8")
        assert m.check_modified() == ["f.txt"]

    def test_deleted_file_not_reported(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        (tmp_path / "f.txt").unlink()
        assert m.check_modified() == []

    def test_symlink_treated_as_modified(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        target = tmp_path / "target.txt"
        target.write_text("target", encoding="utf-8")
        (tmp_path / "f.txt").unlink()
        (tmp_path / "f.txt").symlink_to(target)
        assert m.check_modified() == ["f.txt"]


class TestManifestUninstall:
    @pytest.mark.parametrize("force", [False, True])
    @pytest.mark.parametrize("outside", [False, True])
    def test_uninstall_preserves_files_under_symlinked_ancestors(self, tmp_path, force, outside):
        root = tmp_path / "project"
        root.mkdir()
        m = IntegrationManifest("test", root)
        m.record_file("owned/file.txt", "matching content")
        m.save()
        (root / "owned/file.txt").unlink()
        (root / "owned").rmdir()
        target = (tmp_path if outside else root) / "user"
        target.mkdir()
        victim = target / "file.txt"
        victim.write_text("matching content")
        (root / "owned").symlink_to(target, target_is_directory=True)
        removed, skipped = m.uninstall(force=force)
        assert victim.read_text() == "matching content"
        assert removed == []
        assert skipped == [root / "owned/file.txt"]
        assert (root / "owned").is_symlink()

    @pytest.mark.parametrize("force", [False, True])
    def test_uninstall_rechecks_parent_after_observer(self, tmp_path, force):
        from specify_cli.integrations._file_changes import file_change_observer

        root = tmp_path / "project"
        root.mkdir()
        m = IntegrationManifest("test", root)
        m.record_file("owned/file.txt", "matching content")
        victim_dir = tmp_path / "user"
        victim_dir.mkdir()
        victim = victim_dir / "file.txt"
        victim.write_text("matching content")

        def swap_parent(path, before, removal):
            if path == root / "owned/file.txt" and before:
                (root / "owned").rename(root / "original")
                (root / "owned").symlink_to(victim_dir, target_is_directory=True)

        token = file_change_observer.set(swap_parent)
        try:
            removed, skipped = m.uninstall(force=force)
        finally:
            file_change_observer.reset(token)
        assert victim.read_text() == "matching content"
        assert removed == []
        assert skipped == [root / "owned/file.txt"]

    @pytest.mark.parametrize("force", [False, True])
    def test_uninstall_preserves_manifest_under_symlinked_parent(self, tmp_path, force):
        root = tmp_path / "project"
        root.mkdir()
        m = IntegrationManifest("test", root)
        m.save()
        integrations = root / ".specify/integrations"
        integrations.rename(tmp_path / "user-manifests")
        integrations.symlink_to(tmp_path / "user-manifests", target_is_directory=True)
        victim = tmp_path / "user-manifests/test.manifest.json"
        before = victim.read_bytes()
        removed, skipped = m.uninstall(force=force)
        assert victim.read_bytes() == before
        assert removed == []
        assert skipped == [m.manifest_path]

    def test_removes_unmodified(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("d/f.txt", "content")
        m.save()
        removed, skipped = m.uninstall()
        assert len(removed) == 1
        assert not (tmp_path / "d" / "f.txt").exists()
        assert not (tmp_path / "d").exists()
        assert skipped == []

    def test_skips_modified(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        m.save()
        (tmp_path / "f.txt").write_text("modified", encoding="utf-8")
        removed, skipped = m.uninstall()
        assert removed == []
        assert len(skipped) == 1
        assert (tmp_path / "f.txt").exists()

    def test_force_removes_modified(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        m.save()
        (tmp_path / "f.txt").write_text("modified", encoding="utf-8")
        removed, skipped = m.uninstall(force=True)
        assert len(removed) == 1
        assert skipped == []

    def test_already_deleted_file(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "content")
        m.save()
        (tmp_path / "f.txt").unlink()
        removed, skipped = m.uninstall()
        assert removed == []
        assert skipped == []

    def test_removes_manifest_file(self, tmp_path):
        m = IntegrationManifest("test", tmp_path, version="1.0")
        m.record_file("f.txt", "content")
        m.save()
        assert m.manifest_path.exists()
        m.uninstall()
        assert not m.manifest_path.exists()

    def test_remove_manifest_false_preserves_manifest_file(self, tmp_path):
        """Regression (review #3415, 4724160183): a partial cleanup must not
        delete ``{key}.manifest.json``.

        The upgrade stale-file pass builds a throwaway manifest sharing the
        integration's key over a subset of files and uninstalls it.  With
        ``remove_manifest=False`` the tracked files are still removed but the
        real, freshly-saved manifest for that key survives — otherwise a
        layout-shrinking upgrade (e.g. Bob migrating legacy commands → skills)
        would leave the integration untracked and un-upgradeable.
        """
        m = IntegrationManifest("test", tmp_path, version="1.0")
        m.record_file("f.txt", "content")
        m.save()
        assert m.manifest_path.exists()
        removed, skipped = m.uninstall(remove_manifest=False)
        assert len(removed) == 1
        assert not (tmp_path / "f.txt").exists()
        assert m.manifest_path.exists(), (
            "remove_manifest=False must keep the manifest file on disk"
        )

    def test_undeletable_manifest_is_skipped_not_raised(self, tmp_path):
        """An undeletable manifest must not abort the whole uninstall.

        The tracked files are removed *before* the manifest, so raising here
        loses the ``(removed, skipped)`` result the caller needs: the CLI's
        post-uninstall bookkeeping (reassigning the default integration,
        rewriting/removing ``integration.json``, clearing init options) never
        runs, leaving a removed integration still recorded as installed.

        Leaving a directory at the manifest path is a portable way to make
        ``unlink()`` fail with no chmod and no monkeypatch: it raises
        ``IsADirectoryError`` on Linux and ``PermissionError`` on
        Windows/macOS, both ``OSError`` subclasses.
        """
        m = IntegrationManifest("test", tmp_path, version="1.0")
        m.record_file("f.txt", "content")
        m.save()
        m.manifest_path.unlink()
        m.manifest_path.mkdir()

        removed, skipped = m.uninstall()

        assert removed == [tmp_path / "f.txt"]
        assert not (tmp_path / "f.txt").exists()
        assert m.manifest_path in skipped, (
            "an undeletable manifest must be reported in skipped"
        )

    def test_cleans_empty_parent_dirs(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("a/b/c/f.txt", "content")
        m.save()
        m.uninstall()
        assert not (tmp_path / "a").exists()

    def test_preserves_nonempty_parent_dirs(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("a/b/tracked.txt", "content")
        (tmp_path / "a" / "b" / "other.txt").write_text("keep", encoding="utf-8")
        m.save()
        m.uninstall()
        assert not (tmp_path / "a" / "b" / "tracked.txt").exists()
        assert (tmp_path / "a" / "b" / "other.txt").exists()

    def test_symlink_skipped_without_force(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        m.save()
        target = tmp_path / "target.txt"
        target.write_text("target", encoding="utf-8")
        (tmp_path / "f.txt").unlink()
        (tmp_path / "f.txt").symlink_to(target)
        removed, skipped = m.uninstall()
        assert removed == []
        assert len(skipped) == 1

    def test_symlink_removed_with_force(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "original")
        m.save()
        target = tmp_path / "target.txt"
        target.write_text("target", encoding="utf-8")
        (tmp_path / "f.txt").unlink()
        (tmp_path / "f.txt").symlink_to(target)
        removed, skipped = m.uninstall(force=True)
        assert len(removed) == 1
        assert target.exists()


class TestManifestPersistence:
    def test_save_and_load_roundtrip(self, tmp_path):
        m = IntegrationManifest("myagent", tmp_path, version="2.0.1")
        m.record_file("dir/file.md", "# Hello")
        m.save()
        loaded = IntegrationManifest.load("myagent", tmp_path)
        assert loaded.key == "myagent"
        assert loaded.version == "2.0.1"
        assert loaded.files == m.files

    def test_manifest_path(self, tmp_path):
        m = IntegrationManifest("copilot", tmp_path)
        assert m.manifest_path == tmp_path / ".specify" / "integrations" / "copilot.manifest.json"

    def test_load_missing_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            IntegrationManifest.load("nonexistent", tmp_path)

    def test_save_creates_directories(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "content")
        path = m.save()
        assert path.exists()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["integration"] == "test"

    def test_save_preserves_installed_at(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "content")
        m.save()
        first_ts = m._installed_at
        m.save()
        assert m._installed_at == first_ts


class TestManifestLoadValidation:
    def test_load_non_dict_raises(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text('"just a string"', encoding="utf-8")
        with pytest.raises(ValueError, match="JSON object"):
            IntegrationManifest.load("bad", tmp_path)

    def test_load_bad_files_type_raises(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"files": ["not", "a", "dict"]}), encoding="utf-8")
        with pytest.raises(ValueError, match="mapping"):
            IntegrationManifest.load("bad", tmp_path)

    def test_load_bad_files_values_raises(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"files": {"a.txt": 123}}), encoding="utf-8")
        with pytest.raises(ValueError, match="mapping"):
            IntegrationManifest.load("bad", tmp_path)

    def test_load_invalid_json_raises(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(ValueError, match="invalid JSON"):
            IntegrationManifest.load("bad", tmp_path)

    def test_load_non_utf8_json_raises_value_error(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xff\xfe")

        with pytest.raises(ValueError, match="valid UTF-8"):
            IntegrationManifest.load("bad", tmp_path)

    def test_load_filters_recovered_files_not_in_files(self, tmp_path):
        # Finding B (Round-9): a recovered_files entry referencing a path
        # not present in files indicates an internally-inconsistent manifest
        # (e.g. external edit). load() filters those entries silently so the
        # manifest self-heals on next save(); is_recovered then returns the
        # truthful False for the orphan.
        path = tmp_path / ".specify" / "integrations" / "test.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "integration": "test",
            "files": {"kept.txt": "abc123"},
            "recovered_files": ["kept.txt", "orphan.txt"],
        }), encoding="utf-8")
        m = IntegrationManifest.load("test", tmp_path)
        assert m.recovered_files == {"kept.txt"}
        assert m.is_recovered("kept.txt") is True
        assert m.is_recovered("orphan.txt") is False


class TestManifestRecoveredFiles:
    """Coverage for the ``recovered_files`` channel added in #2483.

    When ``shared_infra`` skips an existing file (because the user already has
    it on disk) it now records the file with ``recovered=True``. The path
    appears in ``manifest.recovered_files`` and ``is_recovered(path)`` returns
    True. ``refresh_managed`` (out of scope for this PR) consults this list
    before treating the recorded hash as a managed baseline, defending against
    silent overwrite of user customizations after manifest loss.
    """

    def test_record_existing_default_is_not_recovered(self, tmp_path):
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt")
        assert m.is_recovered("f.txt") is False
        assert m.recovered_files == set()

    def test_record_existing_with_recovered_flag(self, tmp_path):
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt", recovered=True)
        assert m.is_recovered("f.txt") is True
        assert m.recovered_files == {"f.txt"}
        # File still hashed normally so check_modified/uninstall keep working
        assert m.files["f.txt"] == _sha256(tmp_path / "f.txt")

    def test_recovered_files_round_trips_through_save_load(self, tmp_path):
        (tmp_path / "a.txt").write_text("aaa", encoding="utf-8")
        (tmp_path / "b.txt").write_text("bbb", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path, version="9.9")
        m.record_existing("a.txt", recovered=True)
        m.record_existing("b.txt")  # not recovered
        m.save()
        loaded = IntegrationManifest.load("test", tmp_path)
        assert loaded.is_recovered("a.txt") is True
        assert loaded.is_recovered("b.txt") is False
        assert loaded.recovered_files == {"a.txt"}

    def test_save_omits_empty_recovered_files(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("f.txt", "x")
        path = m.save()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "recovered_files" not in data

    def test_load_rejects_non_list_recovered_files(self, tmp_path):
        path = tmp_path / ".specify" / "integrations" / "bad.manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"files": {}, "recovered_files": "not-a-list"}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="recovered_files"):
            IntegrationManifest.load("bad", tmp_path)

    def test_is_recovered_absolute_path_returns_false(self, tmp_path):
        # Copilot round-5 finding: passing an absolute path silently returned
        # False because the stored keys are relative POSIX strings. Round-7
        # made this explicit: ``is_recovered`` now rejects absolute paths
        # up front via a lexical ``rel.is_absolute()`` guard and returns
        # False without calling ``_validate_rel_path`` at all — matching
        # ``record_existing``'s canonical-key guard so the two methods
        # agree on which inputs can ever be stored keys.
        (tmp_path / "f.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("f.txt", recovered=True)
        import sys
        abs_input = "C:\\tmp\\f.txt" if sys.platform == "win32" else "/tmp/f.txt"
        assert m.is_recovered(abs_input) is False

    def test_is_recovered_escaping_path_returns_false(self, tmp_path):
        # A relative path containing ``..`` segments cannot be a stored key:
        # Round-7 added the same lexical ``".." in rel.parts`` guard to
        # ``is_recovered`` that ``record_existing`` already enforces, so the
        # method returns False immediately without reaching
        # ``_validate_rel_path``. The try/except around ``_validate_rel_path``
        # remains as defense-in-depth for paths that pass the lexical guard
        # but still resolve outside the project root via a symlinked
        # ancestor.
        m = IntegrationManifest("test", tmp_path)
        # Don't record anything — the path is impossible to record anyway.
        assert m.is_recovered("../escape.txt") is False

    def test_record_existing_clears_recovered_when_false(self, tmp_path):
        # Finding A: re-recording the same path with recovered=False must
        # drop the prior recovered marker (transition to managed baseline).
        f = tmp_path / "x.txt"
        f.write_text("v1", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("x.txt", recovered=True)
        assert m.is_recovered("x.txt") is True
        m.record_existing("x.txt", recovered=False)
        assert m.is_recovered("x.txt") is False

    def test_record_file_clears_recovered(self, tmp_path):
        # Finding A: record_file writes produced content; the path can no
        # longer be considered "merely observed" once we wrote bytes.
        (tmp_path / "y.txt").write_text("observed", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("y.txt", recovered=True)
        assert m.is_recovered("y.txt") is True
        m.record_file("y.txt", "produced")
        assert m.is_recovered("y.txt") is False

    def test_is_recovered_rejects_dotdot_segment(self, tmp_path):
        # Finding B: record_existing rejects ``..`` segments via the lexical
        # pre-check; is_recovered must match that behavior and return False
        # without raising, mirroring the canonicalization guard.
        (tmp_path / "z.txt").write_text("v1", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        m.record_existing("z.txt", recovered=True)
        # Same file via dotdot-normalizing path — must be False, not raise.
        assert m.is_recovered("subdir/../z.txt") is False


class TestRecordExistingNewGuards:
    """Coverage for the two new guards added by Copilot's 2026-05-18 review."""

    def test_rejects_symlinked_ancestor(self, tmp_path):
        real_dir = tmp_path / "real_dir"
        real_dir.mkdir()
        (real_dir / "file.txt").write_text("payload", encoding="utf-8")
        (tmp_path / "linked_dir").symlink_to(real_dir, target_is_directory=True)
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match="symlinked"):
            m.record_existing("linked_dir/file.txt")

    def test_rejects_inside_root_dotdot_with_explicit_message(self, tmp_path):
        # ``dir/../file.txt`` normalizes inside root, so the old "escapes
        # project root" message was misleading. The new message names the
        # actual reason: canonicalization.
        (tmp_path / "dir").mkdir()
        (tmp_path / "file.txt").write_text("x", encoding="utf-8")
        m = IntegrationManifest("test", tmp_path)
        with pytest.raises(ValueError, match=r"canonical|'\.\.' segments"):
            m.record_existing("dir/../file.txt")


class TestManifestUnreadableFile:
    """A managed file that is unreadable (e.g. PermissionError) must not crash
    check_modified()/uninstall() — the CLI handlers surfaced a raw traceback."""

    def _mk(self, tmp_path):
        m = IntegrationManifest("test", tmp_path)
        m.record_file("sub/f.md", "content")
        return m

    def test_check_modified_treats_unreadable_as_modified(self, tmp_path, monkeypatch):
        m = self._mk(tmp_path)

        def raise_perm(_path):
            raise PermissionError("unreadable")

        monkeypatch.setattr(
            "specify_cli.integrations.manifest._sha256", raise_perm
        )
        # Before the fix this raised PermissionError.
        assert m.check_modified() == ["sub/f.md"]

    def test_uninstall_preserves_unreadable_file(self, tmp_path, monkeypatch):
        m = self._mk(tmp_path)

        def raise_perm(_path):
            raise PermissionError("unreadable")

        monkeypatch.setattr(
            "specify_cli.integrations.manifest._sha256", raise_perm
        )
        removed, skipped = m.uninstall(force=False)
        # Can't verify ownership => preserve, don't crash and don't delete.
        assert removed == []
        assert (tmp_path / "sub" / "f.md") in skipped
        assert (tmp_path / "sub" / "f.md").exists()
