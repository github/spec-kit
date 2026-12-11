"""Atomic checkpoint ownership, including failures before a wrapper exists."""

import gc
import io
import json
import os
import stat

import pytest

from specify_cli.workflows import engine
from specify_cli.workflows.engine import RunState


@pytest.fixture
def invocation_artifacts(monkeypatch):
    """Observe owners before invocation context tokens are restored."""
    from specify_cli._file_handles import RunArtifacts

    owners = []
    enter = RunArtifacts.__enter__

    def entered(owner):
        result = enter(owner)
        owners.append(owner)
        return result

    monkeypatch.setattr(RunArtifacts, "__enter__", entered)
    return owners


@pytest.mark.parametrize("serialization_failure", [False, True])
def test_engine_serializes_before_explicit_snapshot_operation(tmp_path, monkeypatch, serialization_failure, invocation_artifacts):
    from specify_cli import _file_handles as handles
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    workflow = WorkflowEngine(tmp_path)
    definition = WorkflowDefinition({"workflow": {"id": "snapshot", "name": "审阅"}, "steps": []})
    if serialization_failure:
        definition.data["unserializable"] = object()
    snapshots, checkpoints = [], []
    original = handles.RunArtifacts.write_text

    def snapshot(owner, content):
        assert owner.handle is not None
        assert engine.yaml.safe_load(content) == definition.data
        assert not list(owner.path.iterdir())
        snapshots.append(owner)
        # Use real I/O for the portable dispatch test; native coverage below
        # exercises the Windows-specific operation separately.
        original(owner, "workflow.yml", content, mode=0o666, preserve_posix_mode=True)

    def checkpoint(owner, name, content, **kwargs):
        assert name != "workflow.yml", "snapshot used the generic replacement operation"
        assert snapshots == [owner]
        checkpoints.append(name)
        return original(owner, name, content, **kwargs)

    monkeypatch.setattr(handles.RunArtifacts, "write_snapshot", snapshot, raising=False)
    monkeypatch.setattr(handles.RunArtifacts, "write_text", checkpoint)
    if serialization_failure:
        with pytest.raises(engine.yaml.representer.RepresenterError):
            workflow.execute(definition, run_id="snapshot")
        assert snapshots == checkpoints == []
    else:
        state = workflow.execute(definition, run_id="snapshot")
        assert state.load_definition().name == "审阅"
        assert checkpoints and set(checkpoints) == {"state.json", "inputs.json"}
    owner = invocation_artifacts[-1]
    assert workflow._execution_state.get() is None
    assert owner.handle is None
    assert not list(owner.path.glob(".*.tmp"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX snapshot permission and umask contract")
@pytest.mark.parametrize("mask", [0o022, 0o077])
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o620])
def test_reused_snapshot_preserves_access_mode(tmp_path, mask, mode):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    previous_mask = os.umask(mask)
    try:
        workflow = WorkflowEngine(tmp_path)
        first = workflow.execute(WorkflowDefinition({
            "workflow": {"id": "mode", "name": "Before"}, "steps": [],
        }), run_id="reused")
        first.definition_path.chmod(mode)
        before = first.definition_path.read_bytes()
        second = workflow.execute(WorkflowDefinition({
            "workflow": {"id": "mode", "name": "After 审阅"}, "steps": [],
        }), run_id="reused")
        assert second.definition_path.read_bytes() != before
        assert second.load_definition().name == "After 审阅"
        for leaf in ("state.json", "inputs.json"):
            assert stat.S_IMODE((second.runs_dir / leaf).stat().st_mode) == 0o600
        assert stat.S_IMODE(second.definition_path.stat().st_mode) == mode
        assert not list(second.runs_dir.glob(".*.tmp"))
    finally:
        os.umask(previous_mask)


@pytest.mark.skipif(os.name == "nt", reason="POSIX snapshot permission and umask contract")
@pytest.mark.parametrize("mask", [0o022, 0o027, 0o077])
def test_fresh_snapshot_retains_umask_semantics(tmp_path, mask):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    previous_mask = os.umask(mask)
    try:
        state = WorkflowEngine(tmp_path).execute(WorkflowDefinition({
            "workflow": {"id": "mode", "name": "Fresh"}, "steps": [],
        }))
        assert stat.S_IMODE(state.definition_path.stat().st_mode) == 0o666 & ~mask
        for leaf in ("state.json", "inputs.json"):
            assert stat.S_IMODE((state.runs_dir / leaf).stat().st_mode) == 0o600
        assert not list(state.runs_dir.glob(".*.tmp"))
    finally:
        os.umask(previous_mask)


@pytest.mark.parametrize("mode", [0o600, 0o640])
@pytest.mark.skipif(os.name == "nt", reason="POSIX snapshot access-mode failure contract")
@pytest.mark.parametrize("failure", ["serialize", "write", "mode", "replace"])
def test_reused_snapshot_failure_preserves_bytes_and_mode(tmp_path, monkeypatch, mode, failure, invocation_artifacts):
    from contextlib import contextmanager
    from specify_cli import _file_handles as handles
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    workflow = WorkflowEngine(tmp_path)
    state = workflow.execute(WorkflowDefinition({
        "workflow": {"id": "mode", "name": "Original"}, "steps": [],
    }), run_id="reused")
    state.definition_path.chmod(mode)
    before = {p.name: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in state.runs_dir.iterdir()}
    replacement = WorkflowDefinition({
        "workflow": {"id": "mode", "name": "Replacement"}, "steps": [],
    })
    expected = OSError

    def fail(*args, **kwargs):
        raise OSError("fixture snapshot failure")

    if failure == "serialize":
        replacement.data["unserializable"] = object()
        expected = engine.yaml.representer.RepresenterError
    elif failure == "write":
        original = handles.borrowed_text_writer

        @contextmanager
        def broken(*args, **kwargs):
            with original(*args, **kwargs) as stream:
                class PartialWriter:
                    def write(self, content):
                        assert not stat.S_IMODE(os.fstat(stream.fileno()).st_mode) & 0o077
                        stream.write(content[:8])
                        raise OSError("fixture snapshot failure")
                yield PartialWriter()

        monkeypatch.setattr(handles, "borrowed_text_writer", broken)
    else:
        monkeypatch.setattr(handles.os, "fchmod" if failure == "mode" else "replace", fail)
    with pytest.raises(expected):
        workflow.execute(replacement, run_id="reused")
    assert {p.name: (p.read_bytes(), stat.S_IMODE(p.stat().st_mode)) for p in state.runs_dir.iterdir()} == before
    assert invocation_artifacts[-1].handle is None
    assert workflow._execution_state.get() is None
    assert not list(state.runs_dir.glob(".*.tmp"))


@pytest.mark.parametrize("leaf", ["state.json", "inputs.json"])
@pytest.mark.parametrize("action", ["success", "before", "after", "interrupt-before", "interrupt-after"])
def test_owned_json_seam_controls_actual_writes(tmp_path, monkeypatch, leaf, action):
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows._execution import CheckpointError

    state = RunState(run_id="seam", project_root=tmp_path)
    with RunArtifacts(tmp_path, state.run_id, create=True) as owner:
        state._artifacts = owner
        state.save()
        owner.append_text("log.jsonl", "original\n")
        before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
        state.inputs = {"value": "审阅\udcff"}
        original, write_text = RunState._atomic_write_json, RunArtifacts.write_text
        hooks, writes = [], []

        def writing(captured, name, content, **kwargs):
            assert captured is owner
            writes.append(name)
            return write_text(captured, name, content, **kwargs)

        def hook(target, data):
            assert isinstance(target, engine._OwnedJSONWriteTarget)
            assert target.owner is owner
            hooks.append(target.name)
            if target.name == leaf and action != "success":
                if action in {"after", "interrupt-after"}:
                    original(target, data)
                if action.startswith("interrupt"):
                    raise KeyboardInterrupt("fixture seam interrupt")
                raise OSError("fixture seam failure")
            return original(target, data)

        with monkeypatch.context() as patch:
            patch.setattr(RunArtifacts, "write_text", writing)
            patch.setattr(RunState, "_atomic_write_json", staticmethod(hook))
            if action == "success":
                state.save()
            else:
                with pytest.raises(KeyboardInterrupt if action.startswith("interrupt") else CheckpointError):
                    state.save()
            expected_hooks = ["state.json", "inputs.json"] if leaf == "inputs.json" or action == "success" else ["state.json"]
            assert hooks == expected_hooks
            expected_writes = expected_hooks if action in {"success", "after", "interrupt-after"} else expected_hooks[:-1]
            assert writes == expected_writes
            for name in ("state.json", "inputs.json"):
                if name in expected_writes:
                    assert json.loads((state.runs_dir / name).read_text(encoding="utf-8"))["inputs"] == state.inputs
                else:
                    assert (state.runs_dir / name).read_bytes() == before[name]
            assert (state.runs_dir / "log.jsonl").read_bytes() == before["log.jsonl"]
            assert state._checkpoint_failed == (action in {"before", "after"})
            if state._checkpoint_failed:
                with pytest.raises(CheckpointError, match="previous checkpoint"):
                    state.save()
                with pytest.raises(CheckpointError, match="previous checkpoint"):
                    state.append_log({"event": "forbidden"})
                assert hooks == expected_hooks and writes == expected_writes
        if not state._checkpoint_failed:
            # Interruptions leave the real writer usable by the pause path.
            state.save()
            assert json.loads(owner.read_text("inputs.json"))["inputs"] == state.inputs


@pytest.mark.parametrize("leaf", ["state.json", "inputs.json"])
@pytest.mark.parametrize("exchange", ["project", "run"])
def test_owned_json_seam_exchange_keeps_selected_storage(tmp_path, monkeypatch, leaf, exchange):
    from specify_cli._file_handles import RunArtifacts

    project = tmp_path / "project"
    project.mkdir()
    state = RunState(run_id="selected", project_root=project)
    selected = project if exchange == "project" else state.runs_dir
    moved = tmp_path / "selected"
    original = RunState._atomic_write_json
    calls = []
    with RunArtifacts(project, state.run_id, create=True) as owner:
        state._artifacts = owner
        state.save()
        state.inputs = {"selected": True}

        def hook(target, data):
            calls.append(target.name)
            if target.name == leaf:
                if os.name == "nt":
                    with pytest.raises(OSError):
                        selected.rename(moved)
                else:
                    selected.rename(moved)
                    state.runs_dir.mkdir(parents=True)
                    for name in ("state.json", "inputs.json"):
                        (state.runs_dir / name).write_bytes(b"replacement")
            return original(target, data)

        monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(hook))
        state.save()
        assert calls == ["state.json", "inputs.json"]
        for name in calls:
            assert json.loads(owner.read_text(name))["inputs"] == state.inputs
            if os.name != "nt":
                assert (state.runs_dir / name).read_bytes() == b"replacement"
    if os.name == "nt":
        selected.rename(moved)


@pytest.mark.parametrize("fail_one", [False, True])
def test_owned_json_seam_independent_concurrent_states(tmp_path, monkeypatch, fail_one):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from threading import Barrier
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows._execution import CheckpointError

    barrier = Barrier(2)
    original = RunState._atomic_write_json
    states, seen = [], []
    with ExitStack() as resources:
        for name in ("one", "two"):
            state = RunState(run_id=name, project_root=tmp_path)
            state._artifacts = resources.enter_context(RunArtifacts(tmp_path, name, create=True))
            state.inputs = {"owner": name}
            states.append(state)
        owners = {state._artifacts: state.run_id for state in states}

        def hook(target, data):
            assert data["inputs"]["owner"] == owners[target.owner]
            seen.append((target.owner, target.name))
            barrier.wait(timeout=10)
            if fail_one and owners[target.owner] == "one" and target.name == "inputs.json":
                raise OSError("fixture independent failure")
            return original(target, data)

        monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(hook))
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(state.save) for state in states]
            for state, future in zip(states, futures):
                if fail_one and state.run_id == "one":
                    with pytest.raises(CheckpointError):
                        future.result(timeout=15)
                else:
                    future.result(timeout=15)
        assert len(seen) == 4
        for state in states:
            assert json.loads(state._artifacts.read_text("state.json"))["run_id"] == state.run_id
            assert state._checkpoint_failed == (fail_one and state.run_id == "one")
            if not state._checkpoint_failed:
                assert json.loads(state._artifacts.read_text("inputs.json"))["inputs"] == state.inputs


def test_owned_json_seam_fan_out_workers_share_invocation_owner(tmp_path, monkeypatch):
    from threading import Barrier, get_ident
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepBase, StepResult
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    barrier = Barrier(2)
    original = RunState._atomic_write_json
    seen = []

    class Probe(StepBase):
        type_key = "seam-probe"

        def execute(self, config, context):
            barrier.wait(timeout=10)
            return StepResult()

    def hook(target, data):
        seen.append((target.owner, target.name, get_ident()))
        return original(target, data)

    monkeypatch.setitem(STEP_REGISTRY, "seam-probe", Probe())
    monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(hook))
    state = WorkflowEngine(tmp_path).execute(WorkflowDefinition({
        "workflow": {"id": "fan", "name": "Fan"},
        "steps": [{"id": "fan", "type": "fan-out", "items": [1, 2, 3, 4],
                   "max_concurrency": 2, "step": {"type": "seam-probe"}}],
    }))
    assert state.status.value == "completed"
    assert {owner for owner, _, _ in seen} == {state._artifacts}
    assert len({thread for _, _, thread in seen}) >= 3
    assert [name for _, name, _ in seen] == ["state.json", "inputs.json"] * (len(seen) // 2)
    assert state._artifacts.handle is None


@pytest.mark.parametrize("spelling", ["nested", "relative", "default", "alias"])
def test_default_execute_bootstraps_project(tmp_path, monkeypatch, spelling):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
    from tests.workflows.subprocess_support import symlink_or_skip

    monkeypatch.chdir(tmp_path)
    expected = tmp_path / "missing/nested/project"
    if spelling == "default":
        root, expected = None, tmp_path
    elif spelling == "relative":
        root = type(tmp_path)("missing/nested/project")
    elif spelling == "alias":
        expected.mkdir(parents=True)
        root = tmp_path / "alias"
        symlink_or_skip(root, expected, directory=True)
    else:
        root = expected
    workflow = WorkflowEngine(root)
    assert not (expected / ".specify").exists()
    state = workflow.execute(WorkflowDefinition({
        "workflow": {"id": "ordinary", "name": "Ordinary"}, "steps": [],
    }))
    assert state.status.value == "completed"
    assert (expected / ".specify/workflows/runs" / state.run_id / "state.json").is_file()
    assert state.load_definition().id == "ordinary"


@pytest.mark.parametrize("project_exists", [False, True])
def test_resume_missing_storage_never_bootstraps_project(tmp_path, project_exists):
    from specify_cli.workflows.engine import WorkflowEngine

    project = tmp_path / "missing/nested/project"
    if project_exists:
        project.mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        WorkflowEngine(project).resume("absent")
    assert project.exists() is project_exists
    assert not (project / ".specify").exists()


def test_owned_json_serialization_failure_keeps_selected_files(tmp_path):
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows._execution import CheckpointError

    state = RunState(run_id="serialization", project_root=tmp_path)
    with RunArtifacts(tmp_path, state.run_id, create=True) as owner:
        state._artifacts = owner
        state.save()
        before = {p.name: p.read_bytes() for p in owner.path.iterdir()}
        state.inputs = {"invalid": object()}
        with pytest.raises(CheckpointError) as error:
            state.save()
        assert isinstance(error.value.__cause__, TypeError)
        assert state._checkpoint_failed
        assert {p.name: p.read_bytes() for p in owner.path.iterdir()} == before
    assert owner.handle is None


@pytest.mark.parametrize("invalid", ["run-id", "input", "default"])
def test_default_execute_validates_before_project_bootstrap(tmp_path, invalid):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    project = tmp_path / "missing/nested/project"
    workflow = WorkflowEngine(project)
    data = {"workflow": {"id": "ordinary", "name": "Ordinary"}, "steps": []}
    if invalid == "input":
        data["inputs"] = {"required": {"type": "string", "required": True}}
    elif invalid == "default":
        data["workflow"]["options"] = []
    with pytest.raises(ValueError):
        workflow.execute(WorkflowDefinition(data), run_id="../bad" if invalid == "run-id" else None)
    assert not (tmp_path / "missing").exists()


@pytest.fixture
def snapshot_run(tmp_path, monkeypatch):
    """Exercise the real invocation lifetime with deterministic gate outcomes."""
    from specify_cli.workflows.base import StepResult, StepStatus
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
    from specify_cli.workflows.step.gate import GateStep

    def start(outcome="paused"):
        project = tmp_path / "project"
        project.mkdir()
        definition = WorkflowDefinition({
            "workflow": {"id": "snapshot", "name": "Review 审阅"},
            "steps": [{"id": "review", "type": "gate", "message": "Review"}],
        })
        workflow = WorkflowEngine(project)
        observed = []

        def step(*args):
            active = workflow._execution_state.get()
            observed.append(active)
            assert active._artifacts.handle is not None
            assert active.load_definition().data == definition.data
            if outcome == "interrupted":
                raise KeyboardInterrupt("fixture interrupted")
            if outcome == "failed":
                raise RuntimeError("fixture failed")
            return StepResult(status=StepStatus(outcome))

        monkeypatch.setattr(GateStep, "execute", step)
        if outcome == "failed":
            with pytest.raises(RuntimeError, match="fixture failed"):
                workflow.execute(definition)
            state = observed[-1]
        else:
            state = workflow.execute(definition)
        assert state.status.value == ("paused" if outcome == "interrupted" else outcome)
        assert state._artifacts.handle is None
        assert workflow._execution_state.get() is None
        return state, definition

    return start


@pytest.mark.parametrize("outcome", ["paused", "completed", "interrupted", "failed"])
@pytest.mark.parametrize("snapshot", ["valid", "missing", "corrupt", "nonmapping"])
def test_post_invocation_snapshot_inspection(snapshot_run, outcome, snapshot):
    state, expected = snapshot_run(outcome)
    path = state.definition_path
    if snapshot == "missing":
        path.unlink()
    elif snapshot != "valid":
        path.write_text(": : :\n  - [" if snapshot == "corrupt" else "- a\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    for _ in range(2):
        if snapshot == "valid":
            actual = state.load_definition()
            assert actual.data == expected.data
            assert actual.source_path == path
        else:
            with pytest.raises(FileNotFoundError if snapshot == "missing" else ValueError):
                state.load_definition()
        assert state._artifacts.handle is None
        assert {p.name: p.read_bytes() for p in path.parent.iterdir()} == before


@pytest.mark.parametrize("replacement", ["project", "run"])
def test_post_invocation_snapshot_refuses_replacement(snapshot_run, tmp_path, replacement):
    state, _ = snapshot_run()
    selected = state.project_root if replacement == "project" else state.runs_dir
    selected.rename(tmp_path / "original")
    state.runs_dir.mkdir(parents=True)
    # Even plausible identical contents cannot establish the original object.
    state.definition_path.write_text("workflow: {id: snapshot, name: Replacement}\nsteps: []\n")
    before = state.definition_path.read_bytes()
    with pytest.raises(ValueError, match="identity changed"):
        state.load_definition()
    assert state.definition_path.read_bytes() == before
    assert state._artifacts.handle is None


@pytest.mark.parametrize("missing", ["project", "run"])
def test_post_invocation_snapshot_missing_selection_is_not_repaired(
    snapshot_run, tmp_path, missing,
):
    state, _ = snapshot_run()
    selected = state.project_root if missing == "project" else state.runs_dir
    original = state.definition_path.read_bytes()
    moved = tmp_path / "moved"
    selected.rename(moved)
    with pytest.raises(FileNotFoundError):
        state.load_definition()
    assert not selected.exists()
    snapshot = moved / (
        ".specify/workflows/runs/" + state.run_id + "/workflow.yml"
        if missing == "project" else "workflow.yml"
    )
    assert snapshot.read_bytes() == original
    assert state._artifacts.handle is None


def test_post_invocation_snapshot_does_not_revive_writes(snapshot_run):
    from specify_cli.workflows._execution import CheckpointError

    state, expected = snapshot_run()
    before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
    owner = state._artifacts
    assert state.load_definition().data == expected.data
    with pytest.raises(ValueError, match="closed"):
        state.append_log({"event": "closed"})
    for action in (
        lambda: owner.read_text("workflow.yml"),
        lambda: owner.write_text("state.json", "closed"),
        lambda: owner.append_text("log.jsonl", "closed"),
    ):
        with pytest.raises(ValueError, match="closed"):
            action()
    with pytest.raises(CheckpointError, match="closed"):
        state.save()
    assert state._artifacts is owner
    assert state.load_definition().data == expected.data
    assert {p.name: p.read_bytes() for p in state.runs_dir.iterdir()} == before


def test_post_invocation_snapshot_uses_captured_selection(snapshot_run, tmp_path):
    state, expected = snapshot_run()
    selected_path = state.definition_path
    state.project_root = tmp_path / "different"
    state.run_id = "different"
    assert state.load_definition().data == expected.data
    assert state.load_definition().source_path == selected_path
    assert not state.project_root.exists()


@pytest.mark.parametrize("exchange", ["project", "run"])
def test_post_invocation_snapshot_exchange_after_verification(
    snapshot_run, monkeypatch, tmp_path, exchange,
):
    from specify_cli import _file_handles as handles

    state, expected = snapshot_run()
    original_read = handles.source_bytes
    selected = state.project_root if exchange == "project" else state.runs_dir
    moved = tmp_path / "selected"
    reads = []

    def read(handle, name):
        reads.append((handle, name))
        if os.name == "nt":
            # Native inspection pins the selected ancestry without delete sharing.
            with pytest.raises(OSError):
                selected.rename(moved)
        else:
            selected.rename(moved)
            state.runs_dir.mkdir(parents=True)
            state.definition_path.write_text("workflow: {id: replacement}\nsteps: []\n")
        return original_read(handle, name)

    monkeypatch.setattr(handles, "source_bytes", read)
    assert state.load_definition().data == expected.data
    assert len(reads) == 1
    assert reads[0][1] == "workflow.yml"
    assert state._artifacts.handle is None
    # After inspection no pin remains, including on native Windows.
    if os.name == "nt":
        selected.rename(moved)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permits renaming open directories")
@pytest.mark.parametrize("barrier", ["startup", "log", "terminal"])
def test_invocation_artifacts_survive_source_exchange(tmp_path, monkeypatch, barrier):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    source = tmp_path / "source"
    source.mkdir()
    moved = tmp_path / "selected"
    save, append = RunState.save, RunState.append_log
    exchanged = False

    def exchange():
        nonlocal exchanged
        if not exchanged:
            source.rename(moved)
            source.mkdir()
            exchanged = True

    def saving(state):
        if barrier == "startup" or (
            barrier == "terminal" and state.status.value == "completed"
        ):
            exchange()
        return save(state)

    def logging(state, entry):
        if barrier == "log":
            exchange()
        return append(state, entry)

    monkeypatch.setattr(RunState, "save", saving)
    monkeypatch.setattr(RunState, "append_log", logging)
    definition = WorkflowDefinition({
        "workflow": {"id": "parent", "name": "Parent"},
        "steps": [{"id": "wait", "type": "gate", "message": "Review"}],
    })
    # A gate pauses without an interactive stdin; terminal saving still occurs.
    if barrier == "terminal":
        from specify_cli.workflows.base import StepResult, StepStatus
        from specify_cli.workflows.step.gate import GateStep

        monkeypatch.setattr(GateStep, "execute", lambda *a: StepResult(status=StepStatus.COMPLETED))
    state = WorkflowEngine(source).execute(definition)
    assert exchanged
    run = moved / ".specify/workflows/runs" / state.run_id
    assert {p.name for p in run.iterdir()} == {
        "workflow.yml", "state.json", "inputs.json", "log.jsonl"
    }
    saved = json.loads((run / "state.json").read_text(encoding="utf-8"))
    assert saved["status"] == state.status.value
    assert not list(source.rglob("*"))
    # A returned invocation capability cannot reopen the replaced pathname.
    from specify_cli.workflows._execution import CheckpointError

    with pytest.raises(CheckpointError, match="closed"):
        state.save()


@pytest.fixture
def owned_temp(monkeypatch):
    """Observe only the descriptor/name created by this production call."""
    original_create = engine.tempfile.mkstemp
    original_close = os.close
    record = {"closes": [], "wrappers": []}

    def create(**kwargs):
        fd, name = original_create(**kwargs)
        record.update(fd=fd, name=name, options=kwargs, identity=os.fstat(fd))
        return fd, name

    def close(fd):
        if fd == record.get("fd"):
            record["closes"].append(os.fstat(fd))
        return original_close(fd)

    monkeypatch.setattr(engine.tempfile, "mkstemp", create)
    monkeypatch.setattr(os, "close", close)
    yield record
    # A red run may leak this test-created fd. Measure first, then clean only
    # that same object; never close an integer that has been reused elsewhere.
    if "fd" in record:
        try:
            current = os.fstat(record["fd"])
        except OSError:
            pass
        else:
            if os.path.samestat(current, record["identity"]):
                original_close(record["fd"])


def assert_closed(record):
    with pytest.raises(OSError):
        os.fstat(record["fd"])


def assert_cleanup(path, record):
    assert_closed(record)
    assert len(record["closes"]) == 1
    assert os.path.samestat(record["closes"][0], record["identity"])
    assert not os.path.exists(record["name"])
    assert path.read_bytes() == b"original target\n"


@pytest.mark.parametrize(
    "partial", [False, True], ids=["before-return", "partial-io-open"]
)
def test_fdopen_failure_closes_owned_descriptor(
    tmp_path, monkeypatch, owned_temp, partial
):
    """This oracle imports only preexisting API, including on the red snapshot."""
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")

    def fail(fd, *args, **kwargs):
        if partial:
            # io.open creates FileIO before the text codec lookup fails.
            return io.open(
                fd,
                "w",
                encoding="spec-kit-missing-codec",
                closefd=kwargs.get("closefd", True),
            )
        raise OSError("wrapper construction failed")

    monkeypatch.setattr(os, "fdopen", fail)
    with pytest.raises((OSError, LookupError)):
        RunState._atomic_write_json(path, {"value": "new"})
    assert_cleanup(path, owned_temp)


def test_atomic_success_closes_before_replace(tmp_path, monkeypatch, owned_temp):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_open, original_replace = os.fdopen, os.replace
    data = {"value": "你好", "surrogate": "\udcff"}

    def wrap(*args, **kwargs):
        assert kwargs == {
            "encoding": "utf-8",
            "errors": "backslashreplace",
            "closefd": False,
        }
        stream = original_open(*args, **kwargs)
        owned_temp["wrappers"].append(stream)
        return stream

    def replace(source, destination):
        assert_closed(owned_temp)
        assert len(owned_temp["closes"]) == 1
        assert all(stream.closed for stream in owned_temp["wrappers"])
        with io.open(source, encoding="utf-8") as stream:
            assert json.load(stream) == data
        return original_replace(source, destination)

    monkeypatch.setattr(os, "fdopen", wrap)
    monkeypatch.setattr(os, "replace", replace)
    RunState._atomic_write_json(path, data)
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert "你好" in path.read_text(encoding="utf-8")
    assert b"\\udcff" in path.read_bytes()
    assert b'\n  "value"' in path.read_bytes().replace(b"\r\n", b"\n")
    assert owned_temp["options"] == {
        "dir": str(tmp_path),
        "prefix": ".state.json.",
        "suffix": ".tmp",
    }
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not os.path.exists(owned_temp["name"])
    assert_closed(owned_temp)


@pytest.mark.parametrize(
    "failure", ["serialize", "interrupt", "flush", "wrapper-close", "replace"]
)
def test_atomic_failure_keeps_target_and_releases_resources(
    tmp_path, monkeypatch, owned_temp, failure
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_open = os.fdopen
    replacements = []

    class Writer:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def write(self, text):
            return self.stream.write(text)

        def __exit__(self, *exc):
            try:
                if failure == "flush":
                    self.stream.flush()
                    raise OSError("injected flush failure")
            finally:
                self.stream.close()
            if failure == "wrapper-close":
                raise OSError("injected wrapper-close failure")

    def wrap(*args, **kwargs):
        stream = original_open(*args, **kwargs)
        owned_temp["wrappers"].append(stream)
        return Writer(stream)

    def dump(data, stream, **kwargs):
        stream.write('{"partial":')
        raise KeyboardInterrupt("interrupted")

    def replace(*args):
        replacements.append(args)
        assert_closed(owned_temp)
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "fdopen", wrap)
    monkeypatch.setattr(os, "replace", replace)
    if failure == "interrupt":
        monkeypatch.setattr(engine.json, "dump", dump)
    data = {"partial": object()} if failure == "serialize" else {"value": "new"}
    expected = KeyboardInterrupt if failure == "interrupt" else (OSError, TypeError)
    with pytest.raises(expected):
        RunState._atomic_write_json(path, data)
    assert_cleanup(path, owned_temp)
    assert all(stream.closed for stream in owned_temp["wrappers"])
    assert len(replacements) == (failure == "replace")
    # Keep wrappers alive across reuse of the old integer. Their finalizers
    # must not damage the sentinel, even after a writer failure.
    sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if sentinel != owned_temp["fd"]:
            os.dup2(sentinel, owned_temp["fd"])
        identity = os.fstat(owned_temp["fd"])
        owned_temp["wrappers"].clear()
        gc.collect()
        assert os.path.samestat(os.fstat(owned_temp["fd"]), identity)
    finally:
        if sentinel != owned_temp["fd"]:
            os.close(owned_temp["fd"])
        os.close(sentinel)


@pytest.mark.parametrize("serialization_failure", [False, True])
def test_raw_close_error_is_not_retried(
    tmp_path, monkeypatch, owned_temp, serialization_failure
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_close = os.close
    calls, sentinels = [], []

    def fail(fd):
        calls.append(fd)
        original_close(fd)
        sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
        sentinels.append(sentinel)
        if sentinel != fd:
            os.dup2(sentinel, fd)
        raise OSError("close reported failure after release")

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", fail)
        with pytest.raises(OSError, match="close reported failure") as error:
            RunState._atomic_write_json(
                path, {"value": object() if serialization_failure else "new"}
            )
    try:
        if serialization_failure:
            assert isinstance(error.value.__context__, TypeError)
        else:
            assert error.value.__context__ is None
        assert calls == [owned_temp["fd"]]
        assert os.path.samestat(os.fstat(owned_temp["fd"]), os.fstat(sentinels[0]))
        assert path.read_bytes() == b"original target\n"
        assert not os.path.exists(owned_temp["name"])
    finally:
        if sentinels[0] != owned_temp["fd"]:
            original_close(owned_temp["fd"])
        original_close(sentinels[0])


def test_mkstemp_failure_owns_nothing(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")

    def denied(**kwargs):
        raise OSError("creation denied")

    def unexpected(*args):
        pytest.fail("no descriptor or name was returned to clean up")

    with monkeypatch.context() as patch:
        patch.setattr(engine.tempfile, "mkstemp", denied)
        patch.setattr(os, "close", unexpected)
        patch.setattr(os, "unlink", unexpected)
        patch.setattr(os, "replace", unexpected)
        with pytest.raises(OSError, match="creation denied"):
            RunState._atomic_write_json(path, {})
    assert path.read_bytes() == b"original target\n"
    assert list(tmp_path.iterdir()) == [path]


def test_raw_close_denial_does_not_claim_descriptor_cleanup(
    tmp_path, monkeypatch, owned_temp
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_close = os.close
    original_unlink = os.unlink
    calls, unlinks = [], []

    def denied(fd):
        calls.append(fd)
        raise OSError("close denied before release")

    def unlink(name):
        unlinks.append(name)
        return original_unlink(name)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "close", denied)
            patch.setattr(os, "unlink", unlink)
            with pytest.raises(OSError, match="close denied before release"):
                RunState._atomic_write_json(path, {})
        assert calls == [owned_temp["fd"]]
        assert os.path.samestat(os.fstat(owned_temp["fd"]), owned_temp["identity"])
        assert path.read_bytes() == b"original target\n"
        assert unlinks == [owned_temp["name"]]
    finally:
        original_close(owned_temp["fd"])
        # An OS may deny unlink while that descriptor is still live.
        if os.path.exists(owned_temp["name"]):
            original_unlink(owned_temp["name"])


def test_unlink_denial_preserves_initiating_error(tmp_path, monkeypatch, owned_temp):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_unlink = os.unlink

    def denied(*args):
        raise PermissionError("cleanup denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", denied)
        with pytest.raises(TypeError):
            RunState._atomic_write_json(path, {"partial": object()})
    assert_closed(owned_temp)
    assert path.read_bytes() == b"original target\n"
    assert os.path.exists(owned_temp["name"])
    original_unlink(owned_temp["name"])


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("malformed", [False, True])
def test_round2_snapshot_metadata_uses_immutable_selection(tmp_path, monkeypatch, closed, malformed):
    from pathlib import Path
    from specify_cli._file_handles import RunArtifacts

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    owner = RunArtifacts(Path("project"), "selected", create=True)
    state = RunState(run_id="selected", project_root=Path("project"))
    state._artifacts = owner
    selected_path = project / ".specify/workflows/runs/selected/workflow.yml"
    try:
        owner.write_snapshot("workflow: [" if malformed else "workflow: {id: selected}\nsteps: []\n")
        if closed:
            owner.close()
        state.project_root = tmp_path / "wrong"
        state.run_id = "wrong"
        owner.path = tmp_path / "wrong-owner"
        monkeypatch.chdir(project)
        if malformed:
            with pytest.raises(ValueError) as caught:
                state.load_definition()
            assert str(selected_path) in str(caught.value)
        else:
            loaded = state.load_definition()
            assert loaded.id == "selected"
            assert loaded.source_path == selected_path
    finally:
        owner.close()


@pytest.mark.parametrize("entry", ["execute", "resume", "snapshot"])
def test_round8_run_id_link_refusal(tmp_path, entry):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
    from tests.workflows.subprocess_support import symlink_or_skip

    definition = WorkflowDefinition({"workflow": {"id": "ordinary"}, "steps": [
        {"id": "pause", "type": "gate", "message": "Review"},
    ]})
    workflow = WorkflowEngine(tmp_path)
    state = workflow.execute(definition, run_id="owned")
    run = state.runs_dir
    sibling = run.with_name("sibling")
    run.rename(sibling)
    symlink_or_skip(run, sibling, directory=True)
    before = {p.name: p.read_bytes() for p in sibling.iterdir()}
    with pytest.raises(OSError):
        if entry == "execute":
            workflow.execute(definition, run_id="owned")
        elif entry == "resume":
            workflow.resume("owned")
        else:
            state.load_definition()
    assert {p.name: p.read_bytes() for p in sibling.iterdir()} == before
