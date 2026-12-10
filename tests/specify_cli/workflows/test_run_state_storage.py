from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from specify_cli.file_helper import FileHelper
from tests.specify_cli.workflows.helpers import skip_unless_symlinks_supported


@pytest.fixture
def require_symlinks(tmp_path):
    skip_unless_symlinks_supported(tmp_path)


def _run_dir(project_dir, run_id="run-1"):
    path = project_dir / ".specify" / "workflows" / "runs" / run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _state(project_dir, run_id="run-1"):
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import RunState

    state = RunState(run_id=run_id, workflow_id="workflow", project_root=project_dir)
    state.status = RunStatus.PAUSED
    return state


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("operation", ["state", "listing", "definition", "log", "snapshot"])
@pytest.mark.parametrize("case", ["preflight", "swap_no_peer", "swap_with_peer"])
def test_fifo_artifact_is_rejected_without_blocking(tmp_path, portable, operation, case):
    """Exercise the actual persisted artifact in a bounded subprocess."""
    script = r'''
import errno
import os
import sys
from pathlib import Path
from specify_cli.file_helper import FileHelper, UnsupportedPathError
from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine

root = Path(sys.argv[1])
portable, operation, case = sys.argv[2:]
if portable == "True":
    FileHelper._supports_scoped_descriptors = staticmethod(lambda: False)
run = root / ".specify/workflows/runs/run-1"
run.mkdir(parents=True)
name = {"state": "state.json", "listing": "state.json", "definition": "workflow.yml",
        "log": "log.jsonl", "snapshot": "workflow.yml"}[operation]
path = run / name
original_open = os.open
reader = None
swapped = False
if case != "preflight":
    path.write_text("original", encoding="utf-8")
    def replace(name_arg, flags, *args, **kwargs):
        global reader, swapped
        if str(name_arg) in (name, str(path)) and not swapped:
            path.rename(run / "original")
            os.mkfifo(path)
            swapped = True
            if case == "swap_with_peer":
                reader = original_open(path, os.O_RDWR | os.O_NONBLOCK)
        return original_open(name_arg, flags, *args, **kwargs)
    os.open = replace
else:
    os.mkfifo(path)

state = RunState(run_id="run-1", workflow_id="workflow", project_root=root)
try:
    if operation == "state":
        RunState.load("run-1", root)
    elif operation == "listing":
        WorkflowEngine(root).list_runs()
    elif operation == "definition":
        state.load_definition()
    elif operation == "log":
        state.append_log({"event": "test"})
    else:
        definition = WorkflowDefinition({"workflow": {"id": "workflow", "name": "Workflow"}, "steps": []})
        state._persist_startup(definition)
except UnsupportedPathError as exc:
    assert "regular file" in str(exc) and str(path) in str(exc), str(exc)
    assert case != "swap_no_peer" or operation not in ("log", "snapshot"), str(exc)
except OSError as exc:
    assert case == "swap_no_peer" and operation in ("log", "snapshot"), repr(exc)
    assert exc.errno == errno.ENXIO, repr(exc)
else:
    raise AssertionError("FIFO artifact was accepted")
if case != "preflight":
    assert swapped, "did not exercise replacement at open"
    if reader is not None:
        try:
            try:
                data = os.read(reader, 100)
            except BlockingIOError:
                data = b""
            assert data == b"", data
        finally:
            os.close(reader)
    assert (run / "original").read_text(encoding="utf-8") == "original"
assert path.exists()
'''
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(portable), operation, case],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("single", [False, True])
@pytest.mark.parametrize("json_output", [False, True])
def test_status_rejects_fifo_artifact_promptly(tmp_path, portable, single, json_output):
    script = r'''
import os
import sys
from pathlib import Path
from unittest.mock import patch
from typer.testing import CliRunner
from specify_cli import app
from specify_cli.file_helper import FileHelper

root = Path(sys.argv[1])
portable, single, json_output = sys.argv[2:]
if portable == "True":
    FileHelper._supports_scoped_descriptors = staticmethod(lambda: False)
run = root / ".specify/workflows/runs/run-1"
run.mkdir(parents=True)
path = run / "state.json"
os.mkfifo(path)
args = ["workflow", "status"]
if single == "True":
    args.append("run-1")
if json_output == "True":
    args.append("--json")
with patch.object(Path, "cwd", return_value=root):
    result = CliRunner().invoke(app, args, catch_exceptions=False)
assert result.exit_code == 1, (result.exit_code, result.stdout, result.stderr)
if json_output == "True":
    assert result.stdout == "", result.stdout
    error = result.stderr
else:
    assert result.stderr == "", result.stderr
    error = result.stdout
assert "regular file" in error and str(path) in error.replace("\n", ""), error
'''
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(portable), str(single), str(json_output)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("artifact", ["state.json", "inputs.json"])
def test_startup_rejects_fifo_checkpoint_before_writing_snapshot(
    project_dir, monkeypatch, portable, artifact
):
    from specify_cli.file_helper import UnsupportedPathError
    from specify_cli.workflows.engine import WorkflowDefinition

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    run = _run_dir(project_dir)
    snapshot = run / "workflow.yml"
    snapshot.write_text("original", encoding="utf-8")
    os.mkfifo(run / artifact)
    definition = WorkflowDefinition({"workflow": {"id": "workflow", "name": "Workflow"}, "steps": []})

    with pytest.raises(UnsupportedPathError, match="regular file"):
        _state(project_dir)._persist_startup(definition)

    assert snapshot.read_text(encoding="utf-8") == "original"
    assert stat.S_ISFIFO((run / artifact).lstat().st_mode)


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("artifact", ["state.json", "inputs.json"])
def test_save_rejects_fifo_checkpoint_without_replacing_it(project_dir, monkeypatch, portable, artifact):
    from specify_cli.workflows._execution import CheckpointError

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    run = _run_dir(project_dir)
    os.mkfifo(run / artifact)
    with pytest.raises(CheckpointError, match="regular file"):
        _state(project_dir).save()
    assert stat.S_ISFIFO((run / artifact).lstat().st_mode)


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
@pytest.mark.parametrize("portable", [False, True])
def test_save_late_fifo_respects_atomic_replacement_policy(project_dir, monkeypatch, portable):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState

    if not portable and not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    state = _state(project_dir)
    state.save()
    artifact = state.runs_dir / "state.json"
    write = RunState._atomic_write_json
    swapped = False

    def swap(path, data, **kwargs):
        nonlocal swapped
        if path.name == "state.json" and not swapped:
            path.unlink()
            os.mkfifo(path)
            swapped = True
        return write(path, data, **kwargs)

    monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(swap))
    if portable:
        with pytest.raises(CheckpointError, match="regular file"):
            state.save()
        assert stat.S_ISFIFO(artifact.lstat().st_mode)
    else:
        state.save()
        assert stat.S_ISREG(artifact.lstat().st_mode)
        assert json.loads(artifact.read_text(encoding="utf-8"))["run_id"] == "run-1"
    assert swapped


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are required")
@pytest.mark.parametrize("portable", [False, True])
def test_state_and_input_writes_are_owner_only(project_dir, monkeypatch, portable):

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    original_dump = json.dump
    temporary_modes = []

    def check_temporary_permissions(data, file, **kwargs):
        mode = stat.S_IMODE(os.fstat(file.fileno()).st_mode)
        temporary_modes.append(mode)
        assert mode == 0o600
        return original_dump(data, file, **kwargs)

    monkeypatch.setattr(json, "dump", check_temporary_permissions)
    state = _state(project_dir)
    state.inputs = {"value": "private"}
    previous_umask = os.umask(0)
    try:
        state.save()
        for name in ("state.json", "inputs.json"):
            artifact = state.runs_dir / name
            assert stat.S_IMODE(artifact.stat().st_mode) == 0o600
            artifact.chmod(0o666)

        state.save()
        for name in ("state.json", "inputs.json"):
            artifact = state.runs_dir / name
            assert stat.S_IMODE(artifact.stat().st_mode) == 0o600
            assert json.loads(artifact.read_text(encoding="utf-8"))["inputs"] == state.inputs
        assert temporary_modes == [0o600] * 4
    finally:
        os.umask(previous_umask)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are required")
@pytest.mark.parametrize("portable", [False, True])
def test_checkpoint_creation_respects_restrictive_umask(project_dir, monkeypatch, portable):

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    run_dir = _run_dir(project_dir)
    previous_umask = os.umask(0o400)
    try:
        _state(project_dir).save()
    finally:
        os.umask(previous_umask)

    for name in ("state.json", "inputs.json"):
        assert stat.S_IMODE((run_dir / name).stat().st_mode) == 0o200


@pytest.mark.parametrize("portable", [False, True])
def test_missing_project_root_reads_do_not_create_it(project_dir, monkeypatch, portable):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    root = project_dir / "missing" / "project"
    state = _state(root)
    assert state.runs_dir == root / ".specify/workflows/runs/run-1"
    assert state.definition_path == root / ".specify/workflows/runs/run-1/workflow.yml"
    assert WorkflowEngine(root).list_runs() == []
    with pytest.raises(FileNotFoundError, match="Run state not found"):
        RunState.load("run-1", root)
    assert not root.exists()

    state.save()
    assert RunState.load("run-1", root).run_id == "run-1"


@pytest.mark.usefixtures("require_symlinks")
def test_project_root_alias_remains_trusted(project_dir, tmp_path):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    alias = tmp_path / "project-alias"
    alias.symlink_to(project_dir, target_is_directory=True)
    state = _state(alias)
    state.save()
    state.append_log({"event": "test"})
    assert RunState.load("run-1", alias).run_id == "run-1"
    assert [run["run_id"] for run in WorkflowEngine(alias).list_runs()] == ["run-1"]

    run = alias / ".specify/workflows/runs/run-1"
    run.rename(tmp_path / "detached-run")
    run.symlink_to(tmp_path / "detached-run", target_is_directory=True)
    with pytest.raises(ValueError, match="symlinked workflow run path"):
        RunState.load("run-1", alias)


@pytest.mark.parametrize("retarget", [False, True])
@pytest.mark.parametrize(
    "alias_kind",
    ["symlink", pytest.param("junction", marks=pytest.mark.skipif(
        os.name != "nt", reason="Native Windows junction creation required"
    ))],
)
def test_windows_read_uses_scoped_project_after_alias_change(
    tmp_path, monkeypatch, retarget, alias_kind
):
    from types import SimpleNamespace

    from specify_cli.workflows import engine
    from specify_cli.workflows.engine import RunState

    if alias_kind == "symlink":
        skip_unless_symlinks_supported(tmp_path)
    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()
    _state(original).save()
    other = _state(replacement)
    other.workflow_id = "replacement"
    other.save()
    alias = tmp_path / "alias"

    def create_alias(target):
        if alias_kind == "symlink":
            alias.symlink_to(target, target_is_directory=True)
        else:
            import _winapi

            _winapi.CreateJunction(str(target), str(alias))

    try:
        create_alias(original)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"{alias_kind} creation unavailable: {exc}")

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    if os.name != "nt":
        # Exercise the Windows handoff without changing os.name globally.
        monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt", strerror=os.strerror))

    open_artifact = RunState._open_artifact
    accessed = []

    def swap_before_read(path, mode, **kwargs):
        accessed.append(path.name)
        if retarget:
            if alias_kind == "junction":
                os.rmdir(alias)
            else:
                alias.unlink()
            create_alias(replacement)
        return open_artifact(path, mode, **kwargs)

    monkeypatch.setattr(RunState, "_open_artifact", staticmethod(swap_before_read))
    loaded = RunState.load("run-1", alias)

    assert accessed == ["state.json"]
    assert loaded.workflow_id == "workflow"


@pytest.mark.usefixtures("require_symlinks")
def test_windows_read_reports_scoped_directory_artifact_after_alias_change(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from specify_cli.workflows import engine
    from specify_cli.workflows.engine import RunState

    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()
    _state(original).save()
    _state(replacement).save()
    original_state = original / ".specify/workflows/runs/run-1/state.json"
    original_state.unlink()
    original_state.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    if os.name != "nt":
        monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt", strerror=os.strerror))

    open_artifact = RunState._open_artifact

    def swap_before_read(path, mode, **kwargs):
        alias.unlink()
        alias.symlink_to(replacement, target_is_directory=True)
        return open_artifact(path, mode, **kwargs)

    monkeypatch.setattr(RunState, "_open_artifact", staticmethod(swap_before_read))
    with pytest.raises(IsADirectoryError) as exc_info:
        RunState.load("run-1", alias)
    assert exc_info.value.filename == str(alias / ".specify/workflows/runs/run-1/state.json")


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("linked_project", ["original", "replacement", "replacement-ancestor"])
def test_windows_read_validates_scoped_project_after_alias_change(
    tmp_path, monkeypatch, linked_project
):
    from types import SimpleNamespace

    from specify_cli.file_helper import SymlinkDeniedError
    from specify_cli.workflows import engine
    from specify_cli.workflows.engine import RunState

    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()
    _state(original).save()
    _state(replacement).save()
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    if os.name != "nt":
        monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt", strerror=os.strerror))

    open_artifact = RunState._open_artifact

    def swap_before_read(path, mode, **kwargs):
        target = (replacement if linked_project == "replacement" else original) / (
            ".specify/workflows/runs/run-1/state.json"
        )
        target.unlink()
        target.symlink_to(outside)
        if linked_project == "replacement-ancestor":
            ancestor = replacement / ".specify"
            saved = tmp_path / "saved-specify"
            ancestor.rename(saved)
            ancestor.symlink_to(saved, target_is_directory=True)
        alias.unlink()
        alias.symlink_to(replacement, target_is_directory=True)
        return open_artifact(path, mode, **kwargs)

    monkeypatch.setattr(RunState, "_open_artifact", staticmethod(swap_before_read))
    if linked_project != "replacement":
        with pytest.raises(SymlinkDeniedError) as exc_info:
            RunState.load("run-1", alias)
        assert str(alias / ".specify/workflows/runs/run-1/state.json") in str(exc_info.value)
    else:
        assert RunState.load("run-1", alias).workflow_id == "workflow"


@pytest.mark.usefixtures("require_symlinks")
def test_windows_scoped_preflight_error_preserves_logical_path(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace

    from specify_cli.workflows import engine
    from specify_cli.workflows.engine import RunState

    original = tmp_path / "original"
    original.mkdir()
    _state(original).save()
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    logical_state = alias / ".specify/workflows/runs/run-1/state.json"
    canonical_state = original.resolve() / ".specify/workflows/runs/run-1/state.json"
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    if os.name != "nt":
        monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt", strerror=os.strerror))
    open_artifact = RunState._open_artifact
    entry_mode = FileHelper._entry_mode

    def fail_before_read(path, mode, **kwargs):
        def fail_entry(entry, *, dir_fd=None):
            if entry == canonical_state:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(entry))
            return entry_mode(entry, dir_fd=dir_fd)

        monkeypatch.setattr(FileHelper, "_entry_mode", staticmethod(fail_entry))
        return open_artifact(path, mode, **kwargs)

    monkeypatch.setattr(RunState, "_open_artifact", staticmethod(fail_before_read))
    with pytest.raises(PermissionError) as exc_info:
        RunState.load("run-1", alias)
    assert exc_info.value.filename == str(logical_state)


def test_windows_read_rejects_closed_scoped_directory(project_dir, monkeypatch):
    from types import SimpleNamespace

    from specify_cli.file_helper import FileHelperError
    from specify_cli.workflows import engine
    from specify_cli.workflows.engine import RunState

    _state(project_dir).save()
    artifact = project_dir / ".specify/workflows/runs/run-1/state.json"
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    if os.name != "nt":
        monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt", strerror=os.strerror))
    with RunState._open_run_directory(project_dir, "run-1") as directory:
        pass

    with pytest.raises(FileHelperError, match="closed"):
        RunState._open_artifact(artifact, "r", dir_fd=directory, encoding="utf-8")


@pytest.mark.parametrize("portable", [False, True])
def test_relative_project_root_preserves_logical_artifact_path(tmp_path, monkeypatch, portable):
    from specify_cli.workflows.engine import RunState

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    monkeypatch.chdir(tmp_path)
    root = Path("relative-project")
    state = _state(root)
    state.save()
    log_path = root / ".specify/workflows/runs/run-1/log.jsonl"
    log_path.mkdir()

    expected_error = PermissionError if os.name == "nt" else IsADirectoryError
    with pytest.raises(expected_error) as error:
        state.append_log({"event": "test"})
    assert error.value.filename == str(log_path)
    assert RunState.load("run-1", root).run_id == "run-1"


def test_workflow_operations_use_portable_storage_fallback(
    project_dir, monkeypatch
):
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import (
        WorkflowDefinition,
        WorkflowEngine,
    )

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    definition = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: portable-storage
  name: Portable Storage
inputs:
  verdict:
    type: string
    default: ""
steps:
  - id: review
    type: gate
    message: Review
    verdict_input: verdict
"""
    )
    engine = WorkflowEngine(project_dir)

    state = engine.execute(definition, run_id="portable")

    assert state.status == RunStatus.PAUSED
    resumed = engine.resume("portable", {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED
    assert engine.list_runs()[0]["run_id"] == "portable"


@pytest.mark.usefixtures("require_symlinks")
def test_portable_listing_classifies_late_runs_symlink(project_dir, tmp_path, monkeypatch):
    from specify_cli.file_helper import _ScopedDirectory
    from specify_cli.workflows.engine import WorkflowEngine

    _state(project_dir).save()
    runs = project_dir / ".specify/workflows/runs"
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    list_names = _ScopedDirectory.list_names

    def swap_before_listing(directory):
        runs.rename(tmp_path / "saved-runs")
        runs.symlink_to(outside, target_is_directory=True)
        return list_names(directory)

    monkeypatch.setattr(_ScopedDirectory, "list_names", swap_before_listing)
    with pytest.raises(ValueError, match="symlinked workflow storage 'runs' path") as exc_info:
        WorkflowEngine(project_dir).list_runs()
    assert str(runs) in str(exc_info.value)


@pytest.mark.usefixtures("require_symlinks")
def test_portable_startup_classifies_late_run_symlink(project_dir, tmp_path, monkeypatch):
    from specify_cli.workflows.engine import RunState, WorkflowDefinition

    state = _state(project_dir)
    state.save()
    run = project_dir / ".specify/workflows/runs/run-1"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "workflow.yml").symlink_to(tmp_path / "missing")
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    reject = RunState._reject_symlink
    checked = 0

    def swap_before_snapshot_check(path, label, **kwargs):
        nonlocal checked
        if path.name == "workflow.yml":
            checked += 1
            if checked == 2:
                run.rename(tmp_path / "saved-run")
                run.symlink_to(outside, target_is_directory=True)
        return reject(path, label, **kwargs)

    monkeypatch.setattr(RunState, "_reject_symlink", staticmethod(swap_before_snapshot_check))
    definition = WorkflowDefinition({"workflow": {"id": "workflow", "name": "Workflow"}, "steps": []})
    with pytest.raises(ValueError, match="symlinked workflow run path") as exc_info:
        state._persist_startup(definition)
    assert str(run) in str(exc_info.value)


@pytest.mark.skipif(
    os.name != "posix" or not getattr(os, "O_NOFOLLOW", 0),
    reason="POSIX no-follow opens required",
)
@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("operation", ["listing", "state", "definition", "log", "snapshot"])
def test_late_artifact_symlink_at_open_reports_policy_error(
    project_dir, tmp_path, monkeypatch, portable, operation
):
    from specify_cli.file_helper import SymlinkDeniedError
    from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine

    if not portable and not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    state = _state(project_dir)
    state.save()
    run = state.runs_dir
    (run / "workflow.yml").write_text("workflow: {id: test, name: Test}\n", encoding="utf-8")
    (run / "log.jsonl").write_text("original log\n", encoding="utf-8")
    artifact = run / {
        "listing": "state.json", "state": "state.json", "definition": "workflow.yml",
        "log": "log.jsonl", "snapshot": "workflow.yml",
    }[operation]
    outside = tmp_path / "outside"
    outside.write_text("external content", encoding="utf-8")
    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    original_open = os.open
    swapped = False

    def swap_at_open(name, flags, *args, **kwargs):
        nonlocal swapped
        if not swapped and (
            str(name) == str(artifact)
            or (str(name) == artifact.name and kwargs.get("dir_fd") is not None)
        ):
            swapped = True
            artifact.unlink()
            artifact.symlink_to(outside)
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_at_open)
    with pytest.raises(SymlinkDeniedError, match="symlinked workflow run artifact") as exc_info:
        if operation == "listing":
            WorkflowEngine(project_dir).list_runs()
        elif operation == "state":
            RunState.load("run-1", project_dir)
        elif operation == "definition":
            state.load_definition()
        elif operation == "log":
            state.append_log({"event": "blocked"})
        else:
            definition = WorkflowDefinition({"workflow": {"id": "test", "name": "Test"}, "steps": []})
            state._persist_startup(definition)

    assert swapped
    assert exc_info.value.__cause__.errno in (errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP))
    assert outside.read_text(encoding="utf-8") == "external content"


@pytest.mark.skipif(
    os.name != "posix" or not getattr(os, "O_NOFOLLOW", 0),
    reason="POSIX no-follow opens required",
)
@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("component", ["runs", "run"])
def test_portable_open_error_rechecks_replaced_ancestor(
    project_dir, tmp_path, monkeypatch, component
):
    from specify_cli.file_helper import SymlinkDeniedError
    from specify_cli.workflows.engine import WorkflowEngine

    _state(project_dir).save()
    runs = project_dir / ".specify/workflows/runs"
    artifact = runs / "run-1/state.json"
    replaced = runs if component == "runs" else runs / "run-1"
    outside = tmp_path / "outside"
    outside.write_text("external content", encoding="utf-8")
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    original_open = os.open
    swapped = False

    def swap_at_open(name, flags, *args, **kwargs):
        nonlocal swapped
        if str(name) == str(artifact) and not swapped:
            swapped = True
            replaced.rename(tmp_path / "saved-directory")
            replaced.symlink_to(outside)
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", swap_at_open)
    label = "workflow storage 'runs'" if component == "runs" else "workflow run path"
    with pytest.raises(SymlinkDeniedError, match=label):
        WorkflowEngine(project_dir).list_runs()
    assert swapped
    assert outside.read_text(encoding="utf-8") == "external content"


@pytest.mark.skipif(
    os.name != "posix" or not getattr(os, "O_NOFOLLOW", 0),
    reason="POSIX no-follow opens required",
)
@pytest.mark.parametrize("error_number", [errno.ELOOP, errno.ENOTDIR, errno.EACCES])
def test_portable_open_errors_without_symlinks_remain_os_errors(
    project_dir, monkeypatch, error_number
):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    _state(project_dir, "run-1").save()
    _state(project_dir, "run-2").save()
    artifact = project_dir / ".specify/workflows/runs/run-1/state.json"
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    original_open = os.open
    original_error = OSError(error_number, "simulated open failure", str(artifact))

    def fail_open(name, flags, *args, **kwargs):
        if str(name) == str(artifact):
            raise original_error
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", fail_open)
    with pytest.raises(OSError) as exc_info:
        RunState.load("run-1", project_dir)
    assert exc_info.value.errno == error_number
    if error_number == errno.ENOTDIR:
        assert exc_info.value.__cause__ is original_error
    else:
        assert exc_info.value is original_error
    assert [run["run_id"] for run in WorkflowEngine(project_dir).list_runs()] == ["run-2"]


@pytest.mark.skipif(
    os.name != "posix" or not getattr(os, "O_NOFOLLOW", 0),
    reason="POSIX no-follow opens required",
)
def test_portable_open_preserves_original_error_when_recheck_fails(project_dir, monkeypatch):
    from specify_cli.workflows.engine import RunState

    _state(project_dir).save()
    artifact = project_dir / ".specify/workflows/runs/run-1/state.json"
    original_validate = RunState._validate_fallback_path
    checks = 0
    original_error = OSError(errno.ELOOP, "original open failure", str(artifact))
    original_open = os.open

    def validate(path, **kwargs):
        nonlocal checks
        checks += 1
        if checks == 2:
            raise PermissionError("cannot recheck")
        return original_validate(path, **kwargs)

    def fail_open(name, flags, *args, **kwargs):
        if str(name) == str(artifact):
            raise original_error
        return original_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(RunState, "_validate_fallback_path", validate)
    monkeypatch.setattr(os, "open", fail_open)
    with pytest.raises(OSError) as exc_info:
        RunState._open_artifact(artifact, "r", encoding="utf-8")
    assert checks == 2
    assert exc_info.value is original_error


@pytest.mark.usefixtures("require_symlinks")
def test_portable_storage_fallback_rechecks_artifact_symlinks(
    project_dir, tmp_path, monkeypatch
):
    from specify_cli.workflows.engine import RunState

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    artifact = RunState._run_artifact(project_dir, "run-1", "state.json")
    external = tmp_path / "state.json"
    external.write_text("external state", encoding="utf-8")

    with RunState._open_run_directory(project_dir, "run-1") as run_fd:
        artifact.unlink()
        artifact.symlink_to(external)
        with pytest.raises(ValueError, match="symlinked workflow run artifact"):
            with RunState._open_artifact(
                artifact, "r", dir_fd=run_fd, encoding="utf-8"
            ):
                pass

    assert external.read_text(encoding="utf-8") == "external state"


@pytest.mark.usefixtures("require_symlinks")
def test_portable_late_artifact_symlink_keeps_workflow_error_label(
    project_dir, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    log_path = state.runs_dir / "log.jsonl"
    outside = tmp_path / "outside-log"
    outside.write_text("unchanged", encoding="utf-8")
    original_path = FileHelper._path
    swapped = False

    def swap_before_helper_check(files, path, **kwargs):
        nonlocal swapped
        if Path(path).name == "log.jsonl" and not swapped:
            swapped = True
            log_path.symlink_to(outside)
        return original_path(files, path, **kwargs)

    monkeypatch.setattr(FileHelper, "_path", swap_before_helper_check)
    with pytest.raises(ValueError, match="symlinked workflow run artifact 'log.jsonl' path"):
        state.append_log({"event": "blocked"})
    assert swapped
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("target", ["runs", "run-directory", "created-run"])
def test_portable_late_directory_symlink_keeps_workflow_error_label(
    project_dir, tmp_path, monkeypatch, target
):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    _state(project_dir).save()
    runs = project_dir / ".specify/workflows/runs"
    run = runs / ("run-2" if target == "created-run" else "run-1")
    outside = tmp_path / "outside-directory"
    outside.mkdir()
    original_path = FileHelper._path
    swapped = False

    def swap_before_helper_check(files, path, **kwargs):
        nonlocal swapped
        inspected = Path(path)
        wanted = inspected == Path(".specify/workflows/runs") if target == "runs" else inspected == run
        if wanted and not swapped:
            swapped = True
            replaced = runs if target == "runs" else run
            if target != "created-run":
                replaced.rename(tmp_path / "detached-directory")
            replaced.symlink_to(outside, target_is_directory=True)
        return original_path(files, path, **kwargs)

    monkeypatch.setattr(FileHelper, "_path", swap_before_helper_check)
    expected = "symlinked workflow storage 'runs'" if target == "runs" else (
        "symlinked workflow run path"
    )
    with pytest.raises(ValueError, match=expected):
        if target == "runs":
            WorkflowEngine(project_dir).list_runs()
        elif target == "run-directory":
            RunState.load("run-1", project_dir)
        else:
            _state(project_dir, "run-2").append_log({"event": "blocked"})
    assert swapped
    assert list(outside.iterdir()) == []


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("artifact", ["state.json", "inputs.json"])
def test_portable_late_checkpoint_symlink_keeps_workflow_error_label(
    project_dir, tmp_path, monkeypatch, artifact
):
    from specify_cli.workflows._execution import CheckpointError

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    artifact_path = state.runs_dir / artifact
    outside = tmp_path / "outside-checkpoint"
    outside.write_text("unchanged", encoding="utf-8")
    original_path = FileHelper._path
    swapped = False

    def swap_before_helper_check(files, path, **kwargs):
        nonlocal swapped
        if Path(path).name == artifact and not swapped:
            swapped = True
            artifact_path.unlink()
            artifact_path.symlink_to(outside)
        return original_path(files, path, **kwargs)

    monkeypatch.setattr(FileHelper, "_path", swap_before_helper_check)
    with pytest.raises(
        CheckpointError, match=f"symlinked workflow run artifact '{artifact}' path"
    ):
        state.save()
    assert swapped
    assert state._checkpoint_failed
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.usefixtures("require_symlinks")
def test_portable_late_checkpoint_temp_symlink_keeps_workflow_error_label(
    project_dir, tmp_path, monkeypatch
):
    from specify_cli.workflows._execution import CheckpointError

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    run_dir = state.runs_dir
    outside = tmp_path / "outside-temp"
    outside.write_text("unchanged", encoding="utf-8")
    original_path = FileHelper._path
    swapped = []

    def swap_before_helper_check(files, path, **kwargs):
        inspected = Path(path)
        if inspected.name.startswith(".state.json.") and inspected.name.endswith(".tmp") and not swapped:
            swapped.append(inspected.name)
            staged = run_dir / inspected.name
            staged.unlink()
            staged.symlink_to(outside)
        return original_path(files, path, **kwargs)

    monkeypatch.setattr(FileHelper, "_path", swap_before_helper_check)
    with pytest.raises(CheckpointError, match="symlinked workflow run artifact") as error:
        state.save()
    assert swapped
    assert swapped[0] in str(error.value)
    assert state._checkpoint_failed
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.usefixtures("require_symlinks")
def test_load_rejects_symlinked_run_directory(project_dir, tmp_path):
    from specify_cli.workflows.engine import RunState

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state.json").write_text(
        json.dumps({"run_id": "run-1", "workflow_id": "workflow", "status": "paused"}),
        encoding="utf-8",
    )
    runs = project_dir / ".specify" / "workflows" / "runs"
    runs.mkdir(parents=True)
    (runs / "run-1").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symlinked workflow run path"):
        RunState.load("run-1", project_dir)


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
def test_load_keeps_open_run_directory_when_path_is_replaced(
    project_dir, tmp_path, monkeypatch, portable
):
    from specify_cli.workflows.engine import RunState

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    descriptor_access = FileHelper._supports_scoped_descriptors()
    state = _state(project_dir)
    state.save()
    run_dir = project_dir / ".specify" / "workflows" / "runs" / "run-1"
    detached_dir = tmp_path / "detached-run"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_state = outside / "state.json"
    outside_state.write_text(
        json.dumps({
            "run_id": "run-1",
            "workflow_id": "external",
            "status": "paused",
        }),
        encoding="utf-8",
    )
    original_open = RunState._open_artifact
    swapped = False

    def _replace_run_directory(path, mode, *, dir_fd, **kwargs):
        nonlocal swapped
        if path.name == "state.json" and not swapped:
            swapped = True
            os.rename(run_dir, detached_dir)
            run_dir.symlink_to(outside, target_is_directory=True)
        return original_open(path, mode, dir_fd=dir_fd, **kwargs)

    monkeypatch.setattr(
        RunState, "_open_artifact", staticmethod(_replace_run_directory)
    )

    if descriptor_access:
        loaded = RunState.load("run-1", project_dir)
        assert loaded.workflow_id == "workflow"
    else:
        with pytest.raises(ValueError, match="symlinked workflow run path"):
            RunState.load("run-1", project_dir)

    assert swapped
    assert json.loads(outside_state.read_text(encoding="utf-8"))["workflow_id"] == "external"


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
def test_save_keeps_open_run_directory_when_path_is_replaced(
    project_dir, tmp_path, monkeypatch, portable
):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    descriptor_access = FileHelper._supports_scoped_descriptors()
    state = _state(project_dir)
    state.save()
    run_dir = project_dir / ".specify" / "workflows" / "runs" / "run-1"
    detached_dir = tmp_path / "detached-run"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_state = outside / "state.json"
    outside_state.write_text("external state", encoding="utf-8")
    original_write = RunState._atomic_write_json
    swapped = False

    def _replace_run_directory(path, data, *, dir_fd):
        nonlocal swapped
        if path.name == "state.json" and not swapped:
            swapped = True
            os.rename(run_dir, detached_dir)
            run_dir.symlink_to(outside, target_is_directory=True)
        return original_write(path, data, dir_fd=dir_fd)

    monkeypatch.setattr(
        RunState, "_atomic_write_json", staticmethod(_replace_run_directory)
    )

    state.inputs = {"changed": True}
    if descriptor_access:
        state.save()
    else:
        with pytest.raises(CheckpointError, match="symlinked workflow run path"):
            state.save()

    assert swapped
    assert outside_state.read_text(encoding="utf-8") == "external state"
    assert not (outside / "inputs.json").exists()
    assert json.loads((detached_dir / "state.json").read_text(encoding="utf-8"))[
        "run_id"
    ] == "run-1"
    expected_inputs = {"changed": True} if descriptor_access else {}
    assert json.loads((detached_dir / "state.json").read_text(encoding="utf-8"))[
        "inputs"
    ] == expected_inputs
    assert json.loads((detached_dir / "inputs.json").read_text(encoding="utf-8"))[
        "inputs"
    ] == expected_inputs


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("artifact", ["state.json", "inputs.json"])
def test_run_state_rejects_symlinked_persisted_artifacts(
    project_dir, tmp_path, artifact
):
    state = _state(project_dir)
    run_dir = _run_dir(project_dir)
    target = tmp_path / artifact
    target.write_text("{}", encoding="utf-8")
    (run_dir / artifact).symlink_to(target)

    if artifact == "state.json":
        with pytest.raises(ValueError, match="symlinked workflow run artifact"):
            type(state).load("run-1", project_dir)
    else:
        state_data = {
            "run_id": "run-1",
            "workflow_id": "workflow",
            "status": "paused",
        }
        (run_dir / "state.json").write_text(json.dumps(state_data), encoding="utf-8")
        with pytest.raises(ValueError, match="symlinked workflow run artifact"):
            type(state).load("run-1", project_dir)


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("artifact, operation", [
    ("state.json", "save"),
    ("inputs.json", "save"),
    ("log.jsonl", "log"),
])
def test_run_state_rejects_symlinked_artifact_writes(
    project_dir, tmp_path, artifact, operation
):
    from specify_cli.workflows._execution import CheckpointError

    state = _state(project_dir)
    run_dir = _run_dir(project_dir)
    target = tmp_path / artifact
    target.write_text("", encoding="utf-8")
    (run_dir / artifact).symlink_to(target)

    expected = CheckpointError if operation == "save" else ValueError
    with pytest.raises(expected, match="symlinked workflow run artifact"):
        if operation == "save":
            state.save()
        else:
            state.append_log({"event": "test"})


def test_append_log_reports_full_path_when_artifact_is_directory(project_dir):
    import errno

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")

    log_path = _run_dir(project_dir) / "log.jsonl"
    log_path.mkdir()

    with pytest.raises(IsADirectoryError) as exc_info:
        _state(project_dir).append_log({"event": "test"})

    assert exc_info.value.errno == errno.EISDIR
    assert exc_info.value.filename == str(log_path)


@pytest.mark.usefixtures("require_symlinks")
def test_workflow_snapshot_artifact_is_checked(project_dir, tmp_path):
    from specify_cli.workflows.engine import RunState

    run_dir = _run_dir(project_dir)
    target = tmp_path / "workflow.yml"
    target.write_text("workflow: {}", encoding="utf-8")
    (run_dir / "workflow.yml").symlink_to(target)

    with pytest.raises(ValueError, match="symlinked workflow run artifact"):
        RunState._run_artifact(project_dir, "run-1", "workflow.yml")


@pytest.mark.usefixtures("require_symlinks")
def test_execute_rejects_symlinked_workflow_snapshot(project_dir, tmp_path):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    run_dir = _run_dir(project_dir)
    target = tmp_path / "workflow.yml"
    target.write_text("external workflow", encoding="utf-8")
    (run_dir / "workflow.yml").symlink_to(target)

    definition = WorkflowDefinition({
        "workflow": {"id": "workflow", "name": "Workflow"},
        "steps": [],
    })
    with pytest.raises(ValueError, match="symlinked workflow run artifact"):
        WorkflowEngine(project_dir).execute(definition, run_id="run-1")

    assert target.read_text(encoding="utf-8") == "external workflow"


@pytest.mark.usefixtures("require_symlinks")
def test_resume_rejects_symlinked_workflow_snapshot(project_dir, tmp_path):
    from specify_cli.workflows.engine import WorkflowEngine

    state = _state(project_dir)
    state.save()
    run_dir = _run_dir(project_dir)
    target = tmp_path / "workflow.yml"
    target.write_text(
        "workflow: {id: workflow, name: Workflow}\n"
        "steps:\n  - {id: review, type: gate, message: Review}\n",
        encoding="utf-8",
    )
    (run_dir / "workflow.yml").symlink_to(target)

    with pytest.raises(ValueError, match="symlinked workflow run artifact"):
        WorkflowEngine(project_dir).resume("run-1")

    assert target.read_text(encoding="utf-8").startswith("workflow:")


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("aliased_root", [False, True])
@pytest.mark.parametrize("ancestor", [".specify", "workflows"])
@pytest.mark.parametrize("operation", ["load", "save", "list"])
def test_ancestor_replacement_never_accesses_external_storage(
    project_dir, tmp_path, monkeypatch, aliased_root, ancestor, operation
):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")

    if aliased_root:
        alias_parent = tmp_path / "var"
        alias_parent.symlink_to(project_dir.parent, target_is_directory=True)
        project_root = alias_parent / project_dir.name
    else:
        project_root = project_dir

    state = _state(project_root)
    state.save()
    runs_root = project_root / ".specify" / "workflows" / "runs"
    ancestor_path = (
        project_root / ".specify" if ancestor == ".specify" else runs_root.parent
    )
    outside = tmp_path / "outside"
    outside_run = (
        outside / "workflows" / "runs" / "run-1"
        if ancestor == ".specify"
        else outside / "runs" / "run-1"
    )
    outside_run.mkdir(parents=True)
    external_state = outside_run / "state.json"
    external_state.write_text(
        json.dumps({
            "run_id": "run-1",
            "workflow_id": "external",
            "status": "paused",
            "inputs": {},
        }),
        encoding="utf-8",
    )
    original_content = external_state.read_bytes()
    original_open = os.open
    original_artifact_open = RunState._open_artifact
    artifact_attempts = []
    swapped = False

    trigger_paths = {
        project_root,
        project_root.resolve(),
        runs_root,
        runs_root.resolve(),
    }

    def replace_ancestor(path, flags, *args, **kwargs):
        nonlocal swapped
        if not swapped and Path(os.fsdecode(path)) in trigger_paths:
            swapped = True
            ancestor_path.rename(tmp_path / "detached")
            ancestor_path.symlink_to(outside, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)

    def track_artifact_open(*args, **kwargs):
        artifact_attempts.append(args[0])
        return original_artifact_open(*args, **kwargs)

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: True)
    )
    monkeypatch.setattr(os, "open", replace_ancestor)
    monkeypatch.setattr(
        RunState, "_open_artifact", staticmethod(track_artifact_open)
    )
    expected = CheckpointError if operation == "save" else ValueError
    with pytest.raises(expected, match="symlinked workflow storage"):
        if operation == "load":
            RunState.load("run-1", project_root)
        elif operation == "save":
            state.save()
        else:
            WorkflowEngine(project_root).list_runs()

    if operation == "save":
        assert state._checkpoint_failed

    assert swapped
    assert not artifact_attempts
    assert external_state.read_bytes() == original_content
    assert sorted(path.name for path in outside_run.iterdir()) == ["state.json"]


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
def test_list_rejects_dangling_runs_root(project_dir, tmp_path, monkeypatch, portable):
    from specify_cli.workflows.engine import WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    runs_root.parent.mkdir(parents=True, exist_ok=True)
    runs_root.symlink_to(tmp_path / "missing", target_is_directory=True)

    with pytest.raises(ValueError, match="symlinked"):
        WorkflowEngine(project_dir).list_runs()


@pytest.mark.skipif(os.name != "posix", reason="POSIX error semantics are required")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("operation", ["list", "load", "save"])
def test_non_directory_project_root_preserves_os_error(tmp_path, monkeypatch, portable, operation):
    import errno
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    root = tmp_path / "project-file"
    root.write_text("not a directory", encoding="utf-8")
    runs = root / ".specify/workflows/runs"
    if operation == "save":
        with pytest.raises(CheckpointError) as error:
            _state(root).save()
        cause = error.value.__cause__
        assert cause.errno == (errno.ENOTDIR if portable else errno.EEXIST)
        assert cause.filename == str(runs if portable else root)
    else:
        with pytest.raises(NotADirectoryError) as error:
            if operation == "list":
                WorkflowEngine(root).list_runs()
            else:
                RunState.load("run-1", root)
        expected = runs / "run-1/state.json" if portable and operation == "load" else (
            runs if portable else root
        )
        assert error.value.errno == errno.ENOTDIR
        assert error.value.filename == str(expected)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are unavailable")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("operation", ["list", "load", "save"])
def test_fifo_runs_root_preserves_os_error(project_dir, monkeypatch, portable, operation):
    import errno
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    runs = project_dir / ".specify/workflows/runs"
    runs.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(runs)
    if operation == "save":
        with pytest.raises(CheckpointError) as error:
            _state(project_dir).save()
        cause = error.value.__cause__
        assert cause.errno == (errno.EEXIST if portable else errno.ENOTDIR)
        assert cause.filename == str(runs)
    else:
        with pytest.raises(NotADirectoryError) as error:
            if operation == "list":
                WorkflowEngine(project_dir).list_runs()
            else:
                RunState.load("run-1", project_dir)
        expected = runs / "run-1/state.json" if portable and operation == "load" else runs
        assert error.value.errno == errno.ENOTDIR
        assert error.value.filename == str(expected)


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are unavailable")
@pytest.mark.parametrize("portable", [False, True])
def test_aliased_project_root_fifo_runs_preserves_logical_path(
    tmp_path, monkeypatch, portable
):
    import errno
    from specify_cli.workflows._execution import CheckpointError

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    real_project = tmp_path / "real" / "project"
    real_project.mkdir(parents=True)
    (tmp_path / "var").symlink_to(tmp_path / "real", target_is_directory=True)
    aliased_project = tmp_path / "var" / "project"

    runs = aliased_project / ".specify/workflows/runs"
    runs.parent.mkdir(parents=True)
    os.mkfifo(runs)

    with pytest.raises(CheckpointError) as error:
        _state(aliased_project).save()
    cause = error.value.__cause__
    assert cause.errno == (errno.EEXIST if portable else errno.ENOTDIR)
    assert cause.filename == str(runs)


@pytest.mark.skipif(os.name != "posix", reason="POSIX error semantics are required")
@pytest.mark.parametrize("ancestor", [".specify", ".specify/workflows"])
@pytest.mark.parametrize("kind", ["file", "fifo"])
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("operation", ["list", "load", "save"])
def test_non_directory_storage_ancestor_preserves_os_error(
    tmp_path, monkeypatch, ancestor, kind, portable, operation
):
    import errno
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    if kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are unavailable")
    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    path = project_dir / ancestor
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_text("not a directory", encoding="utf-8")
    runs = project_dir / ".specify/workflows/runs"
    expected = (
        runs / "run-1/state.json" if portable and operation == "load"
        else runs if portable else path
    )
    if operation == "save":
        with pytest.raises(CheckpointError) as error:
            _state(project_dir).save()
        cause = error.value.__cause__
    else:
        with pytest.raises(NotADirectoryError) as error:
            if operation == "list":
                WorkflowEngine(project_dir).list_runs()
            else:
                RunState.load("run-1", project_dir)
        cause = error.value
    assert isinstance(cause, NotADirectoryError)
    assert cause.errno == errno.ENOTDIR
    assert cause.filename == str(expected)


@pytest.mark.parametrize("portable", [False, True])
def test_file_in_place_of_run_directory(project_dir, monkeypatch, portable):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    _state(project_dir, "good-run").save()
    runs = project_dir / ".specify" / "workflows" / "runs"
    (runs / "run-1").write_text("not a directory", encoding="utf-8")
    state = _state(project_dir)

    with pytest.raises(OSError, match="Workflow run path is not a directory"):
        RunState.load("run-1", project_dir)
    with pytest.raises(CheckpointError, match="Workflow run path is not a directory"):
        state.save()
    assert state._checkpoint_failed
    assert [run["run_id"] for run in WorkflowEngine(project_dir).list_runs()] == ["good-run"]


@pytest.mark.usefixtures("require_symlinks")
def test_list_keeps_open_runs_directory_after_ancestor_swap(
    project_dir, tmp_path, monkeypatch
):
    from specify_cli.workflows.engine import WorkflowEngine

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    _state(project_dir).save()
    runs = project_dir / ".specify" / "workflows" / "runs"
    detached = tmp_path / "detached-runs"
    outside = tmp_path / "outside"
    outside.mkdir()
    original_listdir = os.listdir
    swapped = False

    def list_then_swap(path):
        nonlocal swapped
        names = original_listdir(path)
        if isinstance(path, int) and not swapped:
            swapped = True
            runs.rename(detached)
            runs.symlink_to(outside, target_is_directory=True)
        return names

    monkeypatch.setattr(FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: True))
    monkeypatch.setattr(os, "listdir", list_then_swap)

    assert [run["run_id"] for run in WorkflowEngine(project_dir).list_runs()] == ["run-1"]
    assert swapped
    assert list(outside.iterdir()) == []


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("target", ["run-directory", "state.json"])
def test_list_rejects_late_symlinks_inside_open_runs_directory(
    project_dir, tmp_path, monkeypatch, target
):
    from specify_cli.workflows.engine import WorkflowEngine

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    _state(project_dir).save()
    runs = project_dir / ".specify" / "workflows" / "runs"
    run_dir = runs / "run-1"
    outside = tmp_path / "outside"
    outside.mkdir()
    original_listdir = os.listdir
    swapped = False

    def list_then_swap(path):
        nonlocal swapped
        names = original_listdir(path)
        if isinstance(path, int) and not swapped:
            swapped = True
            if target == "run-directory":
                run_dir.rename(tmp_path / "detached-run")
                run_dir.symlink_to(outside, target_is_directory=True)
            else:
                (run_dir / "state.json").rename(tmp_path / "detached-state")
                (run_dir / "state.json").symlink_to(outside / "state.json")
        return names

    monkeypatch.setattr(FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: True))
    monkeypatch.setattr(os, "listdir", list_then_swap)

    with pytest.raises(ValueError, match="symlinked workflow run"):
        WorkflowEngine(project_dir).list_runs()
    assert swapped
    assert list(outside.iterdir()) == []


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
def test_list_ignores_entries_that_cannot_be_runs(
    project_dir, tmp_path, monkeypatch, portable
):
    from specify_cli.workflows.engine import WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    _state(project_dir).save()
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    (runs_root / ".backup").mkdir()
    (runs_root / "not a run").mkdir()
    (runs_root / ".linked").symlink_to(tmp_path, target_is_directory=True)

    runs = WorkflowEngine(project_dir).list_runs()

    assert [run["run_id"] for run in runs] == ["run-1"]


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("replaced", ["run-directory", "state.json"])
def test_descriptor_open_reports_policy_for_late_symlink(
    project_dir, tmp_path, monkeypatch, replaced
):
    from specify_cli.file_helper import _ScopedDirectory
    from specify_cli.workflows.engine import RunState

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")
    state = _state(project_dir)
    state.save()
    run_dir = project_dir / ".specify" / "workflows" / "runs" / "run-1"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state.json").write_text(
        (run_dir / "state.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    original_open = _ScopedDirectory._open
    swapped = False

    def swap_before_open(directory, name, flags, **kwargs):
        nonlocal swapped
        target = "run-1" if replaced == "run-directory" else "state.json"
        if not swapped and name == target:
            swapped = True
            if replaced == "run-directory":
                os.rename(run_dir, tmp_path / "detached")
                run_dir.symlink_to(outside, target_is_directory=True)
            else:
                (run_dir / "state.json").unlink()
                (run_dir / "state.json").symlink_to(outside / "state.json")
        return original_open(directory, name, flags, **kwargs)

    monkeypatch.setattr(_ScopedDirectory, "_open", swap_before_open)
    label = "workflow run path" if replaced == "run-directory" else (
        "workflow run artifact 'state.json' path"
    )

    with pytest.raises(ValueError, match=f"symlinked {label}"):
        RunState.load("run-1", project_dir)

    assert swapped


@pytest.mark.parametrize("portable", [False, True])
def test_atomic_json_writes_request_binary_descriptors(
    project_dir, monkeypatch, portable
):

    supports_descriptors = FileHelper._supports_scoped_descriptors()
    if not portable and not supports_descriptors:
        pytest.skip("directory descriptors are unavailable")
    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: not portable)
    )
    binary_flag = 1 << 30
    monkeypatch.setattr(os, "O_BINARY", binary_flag, raising=False)
    original_open = os.open
    temporary_opens = []

    def record_flags(path, flags, *args, **kwargs):
        if str(path).endswith(".tmp"):
            temporary_opens.append((flags, kwargs.get("dir_fd")))
        return original_open(path, flags & ~binary_flag, *args, **kwargs)

    monkeypatch.setattr(os, "open", record_flags)

    _state(project_dir).save()

    assert len(temporary_opens) == 2
    assert all(flags & binary_flag for flags, _ in temporary_opens)
    assert all((dir_fd is None) == portable for _, dir_fd in temporary_opens)


@pytest.mark.parametrize(
    ("winerror", "blocked", "attempts"),
    [(5, 1, 2), (32, 1, 2), (5, 5, 5), (None, 5, 1)],
)
def test_checkpoint_retries_only_windows_replace_contention(
    project_dir, monkeypatch, winerror, blocked, attempts
):
    import errno
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    state_path = state.runs_dir / "state.json"
    previous = state_path.read_bytes()
    state.inputs = {"value": "updated"}
    failure = PermissionError(errno.EACCES, "replace blocked")
    failure.winerror = winerror
    real_replace = os.replace
    real_validate = RunState._validate_fallback_path
    replacements = []
    validated = []

    def validate(path, **kwargs):
        real_validate(path, **kwargs)
        validated.append(path)

    def replace(src, dst):
        if dst == state_path:
            if replacements:
                assert set(validated) == {src, dst}
            validated.clear()
            replacements.append(src)
            if len(replacements) <= blocked:
                raise failure
        return real_replace(src, dst)

    monkeypatch.setattr(RunState, "_validate_fallback_path", staticmethod(validate))
    monkeypatch.setattr(os, "replace", replace)
    # Windows reads pass the scoped owner as a keyword argument to this spy.
    with FileHelper(project_dir) as files:
        RunState._validate_fallback_path(state_path, files=files)
    validated.clear()
    if attempts > blocked:
        state.save()
        assert RunState.load(state.run_id, project_dir).inputs == state.inputs
        assert not state._checkpoint_failed
    else:
        with pytest.raises(CheckpointError, match="replace blocked") as exc_info:
            state.save()
        assert exc_info.value.__cause__ is failure
        assert state._checkpoint_failed
        assert state_path.read_bytes() == previous
    assert len(replacements) == attempts
    assert not list(state.runs_dir.glob(".state.json.*.tmp"))


@pytest.mark.skipif(os.name != "nt", reason="Windows file-sharing semantics are required")
def test_windows_checkpoint_replaces_state_after_reader_closes(project_dir, monkeypatch):
    from contextlib import ExitStack
    from specify_cli._file_handles import _windows_handle
    from specify_cli.workflows.engine import RunState

    state = _state(project_dir)
    state.save()
    state_path = state.runs_dir / "state.json"
    state.inputs = {"value": "updated"}
    real_replace = os.replace
    blocked = []
    with ExitStack() as reader:
        reader.enter_context(_windows_handle(state_path, directory=False))

        def replace(src, dst):
            try:
                return real_replace(src, dst)
            except PermissionError as exc:
                if dst == state_path:
                    blocked.append(exc.winerror)
                    reader.close()
                raise

        monkeypatch.setattr(os, "replace", replace)
        state.save()

    assert len(blocked) == 1 and blocked[0] in (5, 32)
    assert RunState.load(state.run_id, project_dir).inputs == state.inputs


@pytest.mark.parametrize("component", ["ancestor", "run-directory"])
def test_portable_storage_rejects_windows_reparse_points(
    project_dir, monkeypatch, component
):
    from pathlib import Path
    from types import SimpleNamespace
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    monkeypatch.setattr(
        FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
    )
    state = _state(project_dir)
    state.save()
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    reparse_target = runs_root if component == "ancestor" else runs_root / "run-1"
    original_lstat = Path.lstat

    def reparse_lstat(path, *args, **kwargs):
        result = original_lstat(path, *args, **kwargs)
        if path == reparse_target:
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return result

    monkeypatch.setattr(Path, "lstat", reparse_lstat)

    with pytest.raises(ValueError, match="Windows reparse point"):
        RunState.load("run-1", project_dir)
    with pytest.raises(ValueError, match="Windows reparse point"):
        WorkflowEngine(project_dir).list_runs()
    with pytest.raises(ValueError, match="Windows reparse point"):
        state.append_log({"event": "blocked"})
    with pytest.raises(CheckpointError, match="Windows reparse point"):
        state.save()
    assert state._checkpoint_failed


@pytest.mark.usefixtures("require_symlinks")
def test_windows_symlink_reparse_attributes_still_report_symlink_policy(
    project_dir, tmp_path, monkeypatch
):
    from pathlib import Path
    from types import SimpleNamespace
    from specify_cli.workflows.engine import RunState

    outside = tmp_path / "outside"
    outside.mkdir()
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    runs_root.mkdir(parents=True)
    linked_run = runs_root / "run-1"
    linked_run.symlink_to(outside, target_is_directory=True)
    original_lstat = Path.lstat

    def symlink_with_reparse_attr(path, *args, **kwargs):
        result = original_lstat(path, *args, **kwargs)
        if path == linked_run:
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return result

    monkeypatch.setattr(Path, "lstat", symlink_with_reparse_attr)

    with pytest.raises(ValueError, match="Refusing to use symlinked workflow run path"):
        RunState.load("run-1", project_dir)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows junction creation required")
@pytest.mark.parametrize("component", ["ancestor", "run-directory"])
def test_native_windows_junctions_rejected_in_storage(
    project_dir, tmp_path, component
):
    import subprocess
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    outside = tmp_path / "outside"
    outside_run = outside / "run-1" if component == "ancestor" else outside
    outside_run.mkdir(parents=True)
    external_state = outside_run / "state.json"
    external_state.write_text(
        json.dumps({
            "run_id": "run-1",
            "workflow_id": "external",
            "status": "paused",
        }),
        encoding="utf-8",
    )
    original_bytes = external_state.read_bytes()

    runs_root = project_dir / ".specify" / "workflows" / "runs"
    if component == "ancestor":
        runs_root.parent.mkdir(parents=True, exist_ok=True)
        junction_path = runs_root
    else:
        runs_root.mkdir(parents=True, exist_ok=True)
        junction_path = runs_root / "run-1"

    created = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junction_path), str(outside)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if created.returncode:
        pytest.skip(
            f"Windows junction creation unavailable: {created.stderr or created.stdout}"
        )
    assert not junction_path.is_symlink()

    state = _state(project_dir)
    with pytest.raises(ValueError, match="Windows reparse point"):
        RunState.load("run-1", project_dir)
    with pytest.raises(ValueError, match="Windows reparse point"):
        WorkflowEngine(project_dir).list_runs()
    with pytest.raises(ValueError, match="Windows reparse point"):
        state.append_log({"event": "blocked"})
    with pytest.raises(CheckpointError, match="Windows reparse point"):
        state.save()
    assert state._checkpoint_failed

    assert external_state.read_bytes() == original_bytes
    assert not (outside_run / "inputs.json").exists()
    assert not (outside_run / "log.jsonl").exists()


def test_open_artifact_closes_descriptor_when_fdopen_fails(
    project_dir, monkeypatch
):
    import errno
    from specify_cli.file_helper import _ScopedDirectory
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")

    state_path = _run_dir(project_dir) / "state.json"
    state_path.mkdir()
    original_open = _ScopedDirectory._open
    opened_fds = []

    def record_artifact_fd(directory, name, flags, **kwargs):
        fd = original_open(directory, name, flags, **kwargs)
        if name == "state.json":
            opened_fds.append(fd)
        return fd

    monkeypatch.setattr(_ScopedDirectory, "_open", record_artifact_fd)

    with pytest.raises(IsADirectoryError) as artifact_error:
        RunState.load("run-1", project_dir)
    assert artifact_error.value.errno == errno.EISDIR
    assert artifact_error.value.filename == str(state_path)
    assert len(opened_fds) == 1
    with pytest.raises(OSError) as exc_info:
        os.fstat(opened_fds[-1])
    assert exc_info.value.errno == errno.EBADF

    assert WorkflowEngine(project_dir).list_runs() == []
    assert len(opened_fds) == 2
    with pytest.raises(OSError) as exc_info:
        os.fstat(opened_fds[-1])
    assert exc_info.value.errno == errno.EBADF


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("target", ["runs-ancestor", "run-directory"])
def test_save_wraps_symlinked_storage_in_checkpoint_error(
    project_dir, tmp_path, target
):
    from specify_cli.workflows._execution import CheckpointError

    outside = tmp_path / "outside"
    outside.mkdir()
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    if target == "runs-ancestor":
        runs_root.parent.mkdir(parents=True, exist_ok=True)
        runs_root.symlink_to(outside, target_is_directory=True)
    else:
        runs_root.mkdir(parents=True, exist_ok=True)
        (runs_root / "run-1").symlink_to(outside, target_is_directory=True)

    state = _state(project_dir)
    with pytest.raises(CheckpointError, match="Refusing to use symlinked"):
        state.save()

    assert state._checkpoint_failed is True
    with pytest.raises(CheckpointError, match="previous checkpoint failed"):
        state.save()


def test_load_legacy_inputs_sidecar_rejects_null_and_allows_missing(project_dir):
    from specify_cli.workflows.engine import RunState

    run_dir = _run_dir(project_dir)
    (run_dir / "state.json").write_text(
        json.dumps({
            "run_id": "run-1",
            "workflow_id": "workflow",
            "status": "paused",
        }),
        encoding="utf-8",
    )

    loaded = RunState.load("run-1", project_dir)
    assert loaded.inputs == {}

    (run_dir / "inputs.json").write_text("null", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid run inputs: expected a JSON object"):
        RunState.load("run-1", project_dir)


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
def test_dangling_run_directory_symlink_reports_policy_error(
    project_dir, tmp_path, monkeypatch, portable
):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import (
        WorkflowDefinition,
        WorkflowEngine,
    )

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    runs_root = project_dir / ".specify" / "workflows" / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    (runs_root / "run-1").symlink_to(tmp_path / "missing", target_is_directory=True)

    definition = WorkflowDefinition({
        "workflow": {"id": "workflow", "name": "Workflow"},
        "steps": [],
    })
    with pytest.raises(ValueError, match="Refusing to use symlinked workflow run path"):
        WorkflowEngine(project_dir).execute(definition, run_id="run-1")

    state = _state(project_dir)
    with pytest.raises(ValueError, match="Refusing to use symlinked workflow run path"):
        state.append_log({"event": "blocked"})
    with pytest.raises(
        CheckpointError, match="Refusing to use symlinked workflow run path"
    ):
        state.save()


@pytest.mark.usefixtures("require_symlinks")
def test_read_with_file_helper_enforces_deny_policy_and_directory_errors(
    project_dir, tmp_path, monkeypatch
):
    import errno
    from specify_cli.file_helper import (
        SymlinkDeniedError,
        UnsupportedPathError,
    )
    from specify_cli.workflows.engine import RunState

    state = _state(project_dir)
    state.save()
    state_path = project_dir / ".specify" / "workflows" / "runs" / "run-1" / "state.json"

    with RunState._read_with_file_helper(state_path, encoding="utf-8") as stream:
        assert json.load(stream)["run_id"] == "run-1"

    state_path.unlink()
    state_path.mkdir()
    with pytest.raises(IsADirectoryError):
        RunState._read_with_file_helper(state_path, encoding="utf-8")
    state_path.rmdir()

    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    state_path.symlink_to(outside)
    with pytest.raises(
        SymlinkDeniedError,
        match="Refusing to use symlinked workflow run artifact 'state.json' path",
    ):
        RunState._read_with_file_helper(state_path, encoding="utf-8")
    state_path.unlink()
    state.save()

    monkeypatch.setattr(
        FileHelper,
        "read_bytes",
        lambda self, path: (_ for _ in ()).throw(
            OSError(errno.ELOOP, "Refusing a reparse-point filesystem path")
        ),
    )
    with pytest.raises(UnsupportedPathError, match="Windows reparse point"):
        RunState._read_with_file_helper(state_path, encoding="utf-8")


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: -1)() == 0,
    reason="POSIX non-root directory permission enforcement is required",
)
def test_search_only_storage_directories_allow_run_access_and_listing(project_dir):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    state = _state(project_dir)
    state.save()
    runs_dir = project_dir / ".specify" / "workflows" / "runs"
    run_dir = runs_dir / "run-1"
    search_only = [
        project_dir / ".specify",
        project_dir / ".specify" / "workflows",
        runs_dir,
        run_dir,
    ]
    try:
        for directory in search_only:
            directory.chmod(0o111)

        loaded = RunState.load("run-1", project_dir)
        assert loaded.run_id == "run-1"

        runs_dir.chmod(0o511)
        assert [run["run_id"] for run in WorkflowEngine(project_dir).list_runs()] == [
            "run-1"
        ]
    finally:
        for directory in reversed(search_only):
            directory.chmod(0o755)


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: -1)() == 0,
    reason="POSIX non-root directory permission enforcement is required",
)
@pytest.mark.parametrize("portable", [False, True])
def test_list_runs_skips_unsearchable_run_directory(
    project_dir, monkeypatch, portable
):
    from specify_cli.workflows.engine import WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
    _state(project_dir, "run-1").save()
    _state(project_dir, "run-2").save()
    blocked_dir = project_dir / ".specify" / "workflows" / "runs" / "run-1"
    try:
        blocked_dir.chmod(0o000)
        runs = WorkflowEngine(project_dir).list_runs()
        assert [run["run_id"] for run in runs] == ["run-2"]
    finally:
        blocked_dir.chmod(0o755)


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("artifact", ["state.json", "inputs.json"])
@pytest.mark.parametrize("portable", [False, True])
def test_execute_rejects_symlinked_startup_artifact_without_clobbering_workflow_snapshot(
    project_dir, tmp_path, monkeypatch, artifact, portable
):
    from specify_cli.file_helper import SymlinkDeniedError
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import (
        RunState,
        WorkflowDefinition,
        WorkflowEngine,
    )

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    original = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: original-workflow
  name: Original Workflow
inputs:
  verdict:
    type: string
    default: ""
steps:
  - id: review
    type: gate
    message: Review original
    verdict_input: verdict
  - id: finish
    type: shell
    run: "echo original-done"
"""
    )
    replacement = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: replacement-workflow
  name: Replacement Workflow
steps:
  - id: only-step
    type: shell
    run: "echo replacement"
"""
    )

    engine = WorkflowEngine(project_dir)
    paused = engine.execute(original, run_id="paused-run")
    assert paused.status == RunStatus.PAUSED

    run_dir = paused.runs_dir
    for name in ("workflow.yml", "state.json", "inputs.json", "log.jsonl"):
        assert (run_dir / name).is_file()

    original_workflow_bytes = (run_dir / "workflow.yml").read_bytes()
    saved_artifact_bytes = (run_dir / artifact).read_bytes()

    external = tmp_path / f"external-{artifact}"
    external.write_text("external-sentinel", encoding="utf-8")
    (run_dir / artifact).unlink()
    (run_dir / artifact).symlink_to(external)

    with pytest.raises(
        SymlinkDeniedError,
        match=f"symlinked workflow run artifact '{artifact}' path",
    ) as exc_info:
        engine.execute(replacement, run_id="paused-run")
    assert isinstance(exc_info.value, ValueError)

    assert (run_dir / "workflow.yml").read_bytes() == original_workflow_bytes
    assert external.read_text(encoding="utf-8") == "external-sentinel"
    assert not [p for p in run_dir.iterdir() if p.name.endswith(".tmp")]

    (run_dir / artifact).unlink()
    if artifact == "state.json":
        (run_dir / "state.json").write_bytes(saved_artifact_bytes)

    loaded = RunState.load("paused-run", project_dir)
    assert loaded.load_definition().id == "original-workflow"
    resumed = engine.resume("paused-run", {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED
    assert resumed.workflow_id == "original-workflow"
    assert "finish" in resumed.step_results


@pytest.mark.parametrize("portable", [False, True])
def test_execute_reusing_paused_run_updates_startup_artifacts(
    project_dir, monkeypatch, portable
):
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import (
        RunState,
        WorkflowDefinition,
        WorkflowEngine,
    )

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    original = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: original-workflow
  name: Original Workflow
inputs:
  verdict:
    type: string
    default: ""
steps:
  - id: review
    type: gate
    message: Review original
    verdict_input: verdict
"""
    )
    replacement = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: replacement-workflow
  name: Replacement Workflow
inputs:
  label:
    type: string
    default: "updated"
steps:
  - id: review
    type: gate
    message: Review replacement
"""
    )

    engine = WorkflowEngine(project_dir)

    open_calls_in_startup = 0
    in_startup = False
    original_persist_startup = RunState._persist_startup
    original_open_run_dir = RunState._open_run_directory

    def tracked_persist_startup(self, definition):
        nonlocal in_startup
        in_startup = True
        try:
            return original_persist_startup(self, definition)
        finally:
            in_startup = False

    def tracked_open_run_dir(cls, project_root, run_id, *, create=False):
        nonlocal open_calls_in_startup
        if in_startup:
            open_calls_in_startup += 1
        return original_open_run_dir(project_root, run_id, create=create)

    monkeypatch.setattr(RunState, "_persist_startup", tracked_persist_startup)
    monkeypatch.setattr(
        RunState, "_open_run_directory", classmethod(tracked_open_run_dir)
    )

    previous_umask = os.umask(0o022) if os.name == "posix" else None
    try:
        first = engine.execute(original, run_id="reused-run")
        assert first.status == RunStatus.PAUSED
        open_calls_in_startup = 0

        second = engine.execute(
            replacement, inputs={"label": "fresh"}, run_id="reused-run"
        )
    finally:
        if previous_umask is not None:
            os.umask(previous_umask)

    assert second.status == RunStatus.PAUSED
    assert open_calls_in_startup == 1

    run_dir = second.runs_dir
    assert not [p for p in run_dir.iterdir() if p.name.endswith(".tmp")]
    loaded = RunState.load("reused-run", project_dir)
    assert loaded.workflow_id == "replacement-workflow"
    assert loaded.inputs == {"label": "fresh"}
    assert loaded.load_definition().id == "replacement-workflow"
    assert json.loads((run_dir / "inputs.json").read_text(encoding="utf-8")) == {
        "inputs": {"label": "fresh"}
    }
    if os.name == "posix":
        assert stat.S_IMODE((run_dir / "workflow.yml").stat().st_mode) == 0o644
        assert stat.S_IMODE((run_dir / "state.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((run_dir / "inputs.json").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
@pytest.mark.parametrize("portable", [False, True])
def test_execute_reusing_run_preserves_existing_workflow_snapshot_mode(
    project_dir, monkeypatch, portable
):
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import (
        RunState,
        WorkflowDefinition,
        WorkflowEngine,
    )

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    original = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: original-workflow
  name: Original Workflow
inputs:
  verdict:
    type: string
    default: ""
steps:
  - id: review
    type: gate
    message: Review original
    verdict_input: verdict
"""
    )
    replacement = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: replacement-workflow
  name: Replacement Workflow
inputs:
  label:
    type: string
    default: "updated"
steps:
  - id: review
    type: gate
    message: Review replacement
"""
    )

    engine = WorkflowEngine(project_dir)
    previous_umask = os.umask(0o022)
    try:
        first = engine.execute(original, run_id="mode-run")
        assert first.status == RunStatus.PAUSED

        run_dir = first.runs_dir
        os.chmod(run_dir / "workflow.yml", 0o600)

        second = engine.execute(
            replacement, inputs={"label": "fresh"}, run_id="mode-run"
        )
        assert second.status == RunStatus.PAUSED
    finally:
        os.umask(previous_umask)

    assert stat.S_IMODE((run_dir / "workflow.yml").stat().st_mode) == 0o600
    assert RunState.load("mode-run", project_dir).load_definition().id == "replacement-workflow"
    assert not [p for p in run_dir.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("portable", [False, True])
def test_execute_yaml_serialization_failure_preserves_existing_workflow_snapshot(
    project_dir, monkeypatch, portable
):
    import yaml

    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import (
        WorkflowDefinition,
        WorkflowEngine,
    )

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    original = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: original-workflow
  name: Original Workflow
steps:
  - id: review
    type: gate
    message: Review original
"""
    )
    replacement = WorkflowDefinition.from_string(
        """
schema_version: "1.0"
workflow:
  id: replacement-workflow
  name: Replacement Workflow
steps:
  - id: review
    type: gate
    message: Review replacement
"""
    )

    engine = WorkflowEngine(project_dir)
    paused = engine.execute(original, run_id="yaml-fail-run")
    assert paused.status == RunStatus.PAUSED

    run_dir = paused.runs_dir
    original_workflow = (run_dir / "workflow.yml").read_bytes()
    original_state = (run_dir / "state.json").read_bytes()
    original_inputs = (run_dir / "inputs.json").read_bytes()

    def failing_safe_dump(data, stream=None, **kwargs):
        if stream is not None:
            stream.write("workflow:\n  id: partial")
        raise yaml.YAMLError("simulated yaml dump failure")

    monkeypatch.setattr(yaml, "safe_dump", failing_safe_dump)

    with pytest.raises(yaml.YAMLError, match="simulated yaml dump failure"):
        engine.execute(replacement, run_id="yaml-fail-run")

    assert (run_dir / "workflow.yml").read_bytes() == original_workflow
    assert (run_dir / "state.json").read_bytes() == original_state
    assert (run_dir / "inputs.json").read_bytes() == original_inputs
    assert not [p for p in run_dir.iterdir() if p.name.endswith(".tmp")]


def test_skip_unless_symlinks_supported_skips_on_unprivileged_oserror(
    tmp_path, monkeypatch
):
    if not hasattr(os, "symlink"):
        monkeypatch.setattr(os, "symlink", lambda *args, **kwargs: None, raising=False)
    assert hasattr(os, "symlink")

    def fail_symlink(*args, **kwargs):
        raise OSError(13, "A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", fail_symlink)
    with pytest.raises(pytest.skip.Exception, match="Symlink creation unavailable"):
        skip_unless_symlinks_supported(tmp_path)


def test_wrapped_os_open_preserves_descriptor_backed_run_storage(
    project_dir, monkeypatch
):
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if not FileHelper._supports_scoped_descriptors():
        pytest.skip("directory descriptors are unavailable")

    original_open = os.open
    recorded_opens = []

    def recording_open(*args, **kwargs):
        recorded_opens.append((args, kwargs.get("dir_fd")))
        return original_open(*args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    assert FileHelper._supports_scoped_descriptors() is True

    state = _state(project_dir)
    state.save()
    state.append_log({"event": "wrapped"})
    loaded = RunState.load("run-1", project_dir)
    runs = WorkflowEngine(project_dir).list_runs()

    assert loaded.run_id == "run-1"
    assert [r["run_id"] for r in runs] == ["run-1"]
    assert any(dir_fd is not None for _, dir_fd in recorded_opens)


def test_save_and_append_log_preflights_avoid_redundant_directory_creation(
    project_dir, monkeypatch
):
    from specify_cli.workflows.engine import RunState

    original = RunState._run_artifact
    recorded = []

    def spy_run_artifact(cls, project_root, run_id, name, *, create=False):
        recorded.append((name, create))
        return original(project_root, run_id, name, create=create)

    monkeypatch.setattr(RunState, "_run_artifact", classmethod(spy_run_artifact))
    state = _state(project_dir, "fresh-run")
    state.save()
    state.append_log({"event": "logged"})

    assert recorded == [
        ("state.json", False),
        ("inputs.json", False),
        ("log.jsonl", False),
    ]
    assert RunState.load("fresh-run", project_dir).run_id == "fresh-run"
    assert (state.runs_dir / "log.jsonl").is_file()


@pytest.mark.parametrize("portable", [False, True])
def test_list_runs_skips_entry_mode_os_error_and_propagates_policy_errors(
    project_dir, monkeypatch, portable
):
    import errno

    from specify_cli.file_helper import (
        SymlinkDeniedError,
        UnsupportedPathError,
    )
    from specify_cli.workflows.engine import WorkflowEngine

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    _state(project_dir, "run-1").save()
    _state(project_dir, "run-2").save()

    original = FileHelper._entry_mode

    def raise_permission_error(path, *, dir_fd=None):
        if path.name == "run-1":
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return original(path, dir_fd=dir_fd)

    monkeypatch.setattr(FileHelper, "_entry_mode", staticmethod(raise_permission_error))
    assert [r["run_id"] for r in WorkflowEngine(project_dir).list_runs()] == ["run-2"]

    def return_symlink_mode(path, *, dir_fd=None):
        if path.name == "run-1":
            return stat.S_IFLNK | 0o777
        return original(path, dir_fd=dir_fd)

    monkeypatch.setattr(FileHelper, "_entry_mode", staticmethod(return_symlink_mode))
    with pytest.raises(SymlinkDeniedError, match="symlinked workflow run path"):
        WorkflowEngine(project_dir).list_runs()

    def raise_reparse_error(path, *, dir_fd=None):
        if path.name == "run-1":
            raise UnsupportedPathError("reparse")
        return original(path, dir_fd=dir_fd)

    monkeypatch.setattr(FileHelper, "_entry_mode", staticmethod(raise_reparse_error))
    with pytest.raises(UnsupportedPathError, match="Windows reparse point"):
        WorkflowEngine(project_dir).list_runs()


@pytest.mark.parametrize("portable", [False, True])
def test_append_log_creates_storage_once_per_entry(project_dir, monkeypatch, portable):
    from specify_cli.workflows.engine import RunState

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    original_run_dir = RunState._run_directory
    original_open_runs = RunState._open_runs_directory
    run_dir_create_calls = []
    open_runs_create_calls = []

    def spy_run_directory(cls, project_root, run_id, *, create=False):
        if create:
            run_dir_create_calls.append(create)
        return original_run_dir(project_root, run_id, create=create)

    def spy_open_runs_directory(cls, project_root, *, create=False, readable=False):
        if create:
            open_runs_create_calls.append(create)
        return original_open_runs(project_root, create=create, readable=readable)

    monkeypatch.setattr(RunState, "_run_directory", classmethod(spy_run_directory))
    monkeypatch.setattr(
        RunState, "_open_runs_directory", classmethod(spy_open_runs_directory)
    )

    state = _state(project_dir, "log-once-run")
    state.append_log({"event": "first"})

    assert run_dir_create_calls == [True]
    assert open_runs_create_calls == [True]
    assert len(state.log_entries) == 1
    assert state.log_entries[0]["event"] == "first"
    log_path = project_dir / ".specify" / "workflows" / "runs" / "log-once-run" / "log.jsonl"
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    written = json.loads(lines[0])
    assert written["event"] == "first"
    assert "timestamp" in written


def test_append_log_after_checkpoint_failure_does_not_touch_storage(
    tmp_path, monkeypatch
):
    from specify_cli.workflows._execution import CheckpointError
    from specify_cli.workflows.engine import RunState

    original_run_dir = RunState._run_directory
    original_open_runs = RunState._open_runs_directory
    run_dir_calls = []
    open_runs_calls = []

    def spy_run_directory(cls, project_root, run_id, *, create=False):
        run_dir_calls.append(create)
        return original_run_dir(project_root, run_id, create=create)

    def spy_open_runs_directory(cls, project_root, *, create=False, readable=False):
        open_runs_calls.append(create)
        return original_open_runs(project_root, create=create, readable=readable)

    monkeypatch.setattr(RunState, "_run_directory", classmethod(spy_run_directory))
    monkeypatch.setattr(
        RunState, "_open_runs_directory", classmethod(spy_open_runs_directory)
    )

    project_root = tmp_path / "fresh-project"
    state = _state(project_root, "failed-checkpoint-run")
    state._checkpoint_failed = True

    with pytest.raises(CheckpointError, match="previous checkpoint failed"):
        state.append_log({"event": "blocked"})

    assert run_dir_calls == []
    assert open_runs_calls == []
    assert not project_root.exists()
    assert state.log_entries == []


@pytest.mark.usefixtures("require_symlinks")
@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("target", ["log.jsonl", "runs"])
def test_append_log_policy_error_does_not_mutate_log_entries(
    project_dir, tmp_path, monkeypatch, portable, target
):
    from specify_cli.file_helper import SymlinkDeniedError

    if portable:
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )

    if target == "log.jsonl":
        run_dir = _run_dir(project_dir, "bad-log")
        outside = tmp_path / "outside.jsonl"
        outside.write_text("", encoding="utf-8")
        (run_dir / "log.jsonl").symlink_to(outside)
    else:
        workflows_dir = project_dir / ".specify" / "workflows"
        workflows_dir.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "outside-runs"
        outside.mkdir()
        (workflows_dir / "runs").symlink_to(outside, target_is_directory=True)

    state = _state(project_dir, "bad-log")
    with pytest.raises(SymlinkDeniedError):
        state.append_log({"event": "rejected"})

    assert state.log_entries == []
