"""Record generated agent outputs so an explicit refresh can recognize edits.

Extension and preset registration writes agent files that integration manifests
do not track. While a registration runs, ``_file_changes`` reports every file it
writes here, and the SHA-256 of each one is kept in a project-local record.
Refresh replaces an existing output only if it still matches that proof.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath

from ..file_helper import FileHelper, FileHelperError

REGISTERED_OUTPUTS_FILE = ".specify/integrations/registered-outputs.json"
# Rendered files that development installs link agent outputs to.
DEV_CACHE_DIR = ".specify-dev"


@dataclass
class OutputRecord:
    root: Path
    hashes: dict[str, str] = field(default_factory=dict)
    # What this operation recorded or, for None, removed.
    changes: dict[str, str | None] = field(default_factory=dict)
    # Keys that no longer exist, even as a directory. Another process may have
    # recorded files below one of them.
    removed: set[str] = field(default_factory=set)

    def below_removed(self, key: str) -> bool:
        return any(str(parent) in self.removed for parent in PurePosixPath(key).parents)

    def set(self, key: str, value: str | None) -> None:
        if value is not None:
            self.hashes[key] = value
        else:
            # Kept even if unknown here: another process may have recorded it.
            self.hashes.pop(key, None)
        self.changes[key] = value


_current: ContextVar[OutputRecord | None] = ContextVar("registered_outputs", default=None)


# Paths that the enclosing ``undo_failed_write`` scope has started to change,
# with the contents that it was about to write to them, if known.
_started: ContextVar[dict[Path, list[bytes]] | None] = ContextVar(
    "started_output_changes", default=None
)


def change_started(path: Path, content: bytes | None) -> None:
    """Note a permitted change for the enclosing ``undo_failed_write`` scope."""
    started = _started.get()
    if started is not None:
        contents = started.setdefault(Path(os.path.abspath(path)), [])
        if content is not None:
            contents.append(content)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _project_roots(root: Path) -> tuple[Path, ...]:
    """Return the spellings under which a path may be inside the project."""
    absolute = Path(os.path.abspath(root))
    try:
        with FileHelper(absolute) as files:
            return absolute, files.canonical_root
    except OSError:
        return (absolute,)


def output_key(root: Path, path: Path) -> str | None:
    """Return the record key of an agent output, or None if *path* is not one.

    Keys are project-relative, or start with ``~/`` for home-scoped agents.
    Spec Kit's own state below ``.specify`` is not an agent output.
    """
    absolute = Path(os.path.abspath(path))
    for base in _project_roots(root):
        if absolute.is_relative_to(base):
            relative = absolute.relative_to(base)
            if not relative.parts or os.path.normcase(relative.parts[0]) == ".specify":
                return None
            return relative.as_posix()
    home = Path(os.path.abspath(Path.home()))
    if absolute.is_relative_to(home) and absolute != home:
        return f"~/{absolute.relative_to(home).as_posix()}"
    return None


def record_key(root: Path, path: Path) -> str | None:
    """Return the record key of an agent output or of a development cache file.

    Outputs of several agents can link to one cache file, so writing it for one
    of them must also update what is known about the others.
    """
    key = output_key(root, path)
    if key is not None:
        return key
    absolute = Path(os.path.abspath(path))
    for base in _project_roots(root):
        if absolute.is_relative_to(base):
            relative = absolute.relative_to(base)
            return relative.as_posix() if DEV_CACHE_DIR in relative.parts else None
    return None


def _base(root: Path, path: Path) -> Path:
    """Return the trusted tree that contains *path*: the project or the home."""
    absolute = Path(os.path.abspath(path))
    if any(absolute.is_relative_to(base) for base in _project_roots(root)):
        return root
    return Path.home()


def read_output(root: Path, path: Path) -> bytes | None:
    """Read a contained regular file, or return None if it is absent or unreadable."""
    try:
        with FileHelper(_base(root, path), allow_symlinks=True) as files:
            return files.read_bytes(Path(os.path.abspath(path)))
    except FileHelperError:
        target = dev_link_target(root, path)
    except OSError:
        return None
    if target is None:
        return None
    # A home-scoped development link to a project outside the home directory.
    try:
        with FileHelper(root) as files:
            return files.read_bytes(target)
    except (OSError, FileHelperError):
        return None


def _valid_hashes(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item for key, item in value.items() if isinstance(key, str) and isinstance(item, str)
    }


def load_output_hashes(root: Path) -> dict[str, str]:
    """Load the valid records. A missing or malformed file proves nothing."""
    try:
        with FileHelper(root) as files:
            data = json.loads(files.read_text(REGISTERED_OUTPUTS_FILE))
    except (OSError, ValueError, RecursionError):
        return {}
    return _valid_hashes(data.get("outputs")) if isinstance(data, dict) else {}


def _record_path(root: Path, key: str) -> Path:
    return Path.home() / key[2:] if key.startswith("~/") else root / key


def output_directory_exists(root: Path, path: Path, *, allow_symlinks: bool = False) -> bool:
    """Whether a directory exists below the project or home, by default without links."""
    try:
        with FileHelper(_base(root, path), allow_symlinks=allow_symlinks) as files:
            return files.directory_exists(path)
    except (OSError, FileHelperError):
        return False


def _keeps_record(root: Path, key: str) -> bool:
    """Whether a record is still useful: its file exists, or its skill directory does.

    Spec Kit owned the directory of a deleted ``SKILL.md``, so refresh may
    recreate the file there although other files remain.
    """
    path = _record_path(root, key)
    if read_output(root, path) is not None:
        return True
    return path.name == "SKILL.md" and output_directory_exists(root, path.parent)


@contextmanager
def _record_lock(root: Path) -> Iterator[None]:
    """Serialize updates of a project's record across this user's processes.

    Without a usable lock directory the update still runs: losing every record
    would be worse than a possible race.
    """
    from .._file_policy import user_lock_root
    from ..shared_infra import _exclusive_project_lock

    with ExitStack() as stack:
        with suppress(OSError):
            with FileHelper(root) as files:
                project = os.path.normcase(str(files.canonical_root))
            name = f".registered-outputs-{digest(project.encode('utf-8', 'surrogatepass'))}.lock"
            stack.enter_context(
                _exclusive_project_lock(user_lock_root(), name, context="registered outputs")
            )
        yield


def _save(root: Path, update: Callable[[dict[str, str]], dict[str, str | None]]) -> None:
    """Merge the changes that *update* derives from the current record.

    Loading and saving happen under one inter-process lock, so concurrent
    registrations keep each other's records.
    """
    from ._file_changes import changing_file

    with _record_lock(root):
        current = load_output_hashes(root)
        merged = {**current, **update(current)}
        outputs = {
            key: value for key, value in sorted(merged.items())
            if value is not None and _keeps_record(root, key)
        }
        if outputs == current:
            return
        with changing_file(root / REGISTERED_OUTPUTS_FILE), FileHelper(root) as files:
            files.mkdir(Path(REGISTERED_OUTPUTS_FILE).parent, parents=True, exist_ok=True)
            files.write_text(
                REGISTERED_OUTPUTS_FILE,
                json.dumps({"version": 1, "outputs": outputs}, indent=2) + "\n",
            )


def _latest_changes(
    root: Path, record: OutputRecord, current: dict[str, str],
) -> dict[str, str | None]:
    """Reconcile this operation's changes with what overlapping ones have saved.

    Removing a directory also revokes records below it that were saved in the
    meantime. Several operations may have written or removed one file. The last
    to save need not be the last that changed it, so a saved record that matches
    the file stays.
    """
    changes = {
        **{key: None for key in current if record.below_removed(key)}, **record.changes,
    }
    latest: dict[str, str | None] = {}
    for key, value in changes.items():
        saved = current.get(key)
        if saved is not None and saved != value:
            content = read_output(root, _record_path(root, key))
            if content is not None and digest(content) == saved:
                continue
        latest[key] = value
    return latest


def restore_output_hashes(root: Path, hashes: dict[str, str]) -> None:
    """Put back the records that match files restored by a rolled-back operation."""
    root = Path(os.path.abspath(root))

    def restored(current: dict[str, str]) -> dict[str, str | None]:
        changes: dict[str, str | None] = {}
        for key, value in hashes.items():
            if current.get(key) != value:
                content = read_output(root, _record_path(root, key))
                # A file edited before the operation keeps its old record too,
                # so only a record that matches neither state is left alone.
                if content is not None and digest(content) != current.get(key):
                    changes[key] = value
        return changes

    try:
        _save(root, restored)
    except (OSError, ValueError) as exc:
        from .. import _print_cli_warning

        _print_cli_warning("restore records of", "generated outputs", None, exc)


@contextmanager
def recording_outputs(root: Path) -> Iterator[None]:
    """Record every agent output written in this scope, saving once at the end.

    Completed writes are saved even if the operation fails, because they stay
    on disk unless an enclosing transaction rolls both back.
    """
    root = Path(os.path.abspath(root))
    current = _current.get()
    if current is not None and current.root == root:
        yield
        return
    record = OutputRecord(root, load_output_hashes(root))
    token = _current.set(record)
    try:
        yield
    finally:
        _current.reset(token)
        if record.changes:
            try:
                _save(root, partial(_latest_changes, root, record))
            except (OSError, ValueError) as exc:
                from .. import _print_cli_warning

                _print_cli_warning("record", "generated outputs", None, exc)


def recording_root() -> Path | None:
    """Return the project whose outputs are being recorded, if any."""
    record = _current.get()
    return None if record is None else record.root


def output_changed(path: Path, content_hash: str | None) -> None:
    """Record the hash of a file that registration wrote or, for None, removed."""
    record = _current.get()
    if record is None:
        return
    key = record_key(record.root, path)
    if key is None:
        return
    record.set(key, content_hash)
    if content_hash is None and not output_directory_exists(record.root, path, allow_symlinks=True):
        # A whole skill directory may have been removed at once.
        record.removed.add(key)
        for nested in [item for item in record.hashes if item.startswith(f"{key}/")]:
            if read_output(record.root, _record_path(record.root, nested)) is None:
                record.set(nested, None)


def recorded_hash(root: Path, key: str | None) -> str | None:
    if key is None:
        return None
    record = _current.get()
    hashes = record.hashes if record is not None else load_output_hashes(root)
    return hashes.get(key)


def recorded_keys(root: Path) -> set[str]:
    record = _current.get()
    return set(record.hashes if record is not None else load_output_hashes(root))


def _link_target(files: FileHelper, path: Path) -> Path | None:
    """Return what *path* resolves to if its last component is a contained link."""
    lexical = files.change_destination(path, removal=True)
    target, _ = files.resolved_file(path)
    return target if target != lexical else None


def resolved_path(root: Path, path: Path) -> Path:
    """Follow contained links in *path*, or return it as it is if they are unsafe."""
    try:
        with FileHelper(_base(root, path), allow_symlinks=True) as files:
            return files.resolved_file(path)[0]
    except (OSError, FileHelperError):
        return path


def linked_file(root: Path, path: Path) -> Path | None:
    """Return what the link at *path* resolves to inside its own tree or the project."""
    from .._file_policy import resolve_link

    path = Path(os.path.abspath(path))
    try:
        with FileHelper(_base(root, path), allow_symlinks=True) as files:
            return _link_target(files, path)
    except FileHelperError:
        # A home-scoped output may link into a project outside the home directory.
        target = resolve_link(path)
    except OSError:
        return None
    if target is None:
        return None
    return target if any(target.is_relative_to(base) for base in _project_roots(root)) else None


def dev_link_target(root: Path, path: Path) -> Path | None:
    """Return the development cache file that *path* links to, if it is such a link."""
    target = linked_file(root, path)
    return target if target is not None and DEV_CACHE_DIR in target.parts else None


def link_output(path: Path, target: Path, content: bytes | None = None) -> None:
    """Link a generated output to *target*, below their nearest common directory.

    *content* is what the caller has written to *target*, if known.
    """
    from ._file_changes import changing_file

    path, target = Path(os.path.abspath(path)), Path(os.path.abspath(target))
    relative = os.path.relpath(target, path.parent)
    root = Path(os.path.commonpath([path, target]))
    with (
        changing_file(path, content=content),
        FileHelper(root, allow_symlinks=True) as files,
    ):
        files.symlink(relative, path)


@contextmanager
def undo_failed_write(root: Path, path: Path) -> Iterator[None]:
    """Restore *path* if writing it fails, and remove directories made for it.

    A failed output is not recorded, so a truncated file or an empty directory
    left here would look user-owned to the next attempt. If *path* is a link,
    it is restored as it was, even if dangling, and so is the file behind it.
    Only files that this operation started to change are restored, and only if
    they are missing or hold all or the beginning of what it was writing. Any
    other content was saved by someone else meanwhile and stays. Likewise, only
    empty directories that this operation made with ``make_directories`` go.
    """
    from .._file_policy import is_absent, link_text, remove_empty_directory, restore_link
    from ._file_changes import changing_file, directory_creation_observer, unlink, write_bytes
    from ._refresh import trust_generated

    path = Path(os.path.abspath(path))

    def is_own(item: Path, contents: list[bytes]) -> bool:
        actual = read_output(root, item)
        if actual is None:
            return is_absent(item)
        if not any(content.startswith(actual) for content in contents):
            return False
        key = record_key(root, item)
        if key is not None:
            # A partial write matches no other proof, but refresh may replace it.
            trust_generated({key: digest(actual)})
        return True

    def restore(item: Path, content: bytes) -> None:
        if read_output(root, item) != content:
            write_bytes(item, content)

    base = _base(root, path)
    previous: bytes | None = None
    linked_content: bytes | None = None
    absent = False
    created: list[Path] = []
    link = link_text(path)
    linked = linked_file(root, path) if link is not None else None
    if linked is not None:
        linked_content = read_output(root, linked)
    with suppress(OSError, FileHelperError), FileHelper(base, allow_symlinks=True) as files:
        if link is None:
            try:
                previous = files.read_bytes(path)
            except FileNotFoundError:
                absent = True
    written = [item for item in (path, linked) if item is not None]
    record = _current.get()
    recorded = {
        key: record.hashes.get(key)
        for key in (record_key(root, item) for item in written)
        if key is not None
    } if record is not None else {}
    observer = directory_creation_observer.get()

    def directory_created(directory: Path) -> None:
        created.append(directory)
        if observer is not None:
            observer(directory)

    outer = _started.get()
    started: dict[Path, list[bytes]] = {}
    token = _started.set(started)
    observer_token = directory_creation_observer.set(directory_created)
    try:
        yield
    except Exception:
        # Best effort: report the original failure, not a cleanup error.
        with suppress(Exception):
            # Nothing writes through *path*, so only its own name counts for it.
            changed = path in started and is_own(path, started[path])
            behind = [
                contents for item, contents in started.items()
                if linked is not None and item != path and resolved_path(root, item) == linked
            ]
            if changed and previous is not None:
                restore(path, previous)
            elif changed and absent:
                unlink(path, missing_ok=True)
            elif changed and link is not None and link_text(path) != link:
                unlink(path, missing_ok=True)
                with changing_file(path):
                    restore_link(path, link)
            if behind and linked_content is not None and is_own(linked, sum(behind, [])):
                restore(linked, linked_content)
        for directory in reversed(created):
            with suppress(OSError):
                remove_empty_directory(directory)
        if record is not None:
            # Restoring a file does not prove that its content was generated.
            for key, value in recorded.items():
                record.set(key, value)
        raise
    finally:
        directory_creation_observer.reset(observer_token)
        _started.reset(token)
        if outer is not None:
            for item, contents in started.items():
                outer.setdefault(item, []).extend(contents)
