"""Real workers, installed fixture packages, and durable parent execution trees."""

from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from specify_cli.workflows import load_custom_steps, _unload_custom_steps
from specify_cli.workflows.base import RunStatus
from specify_cli.workflows.engine import WorkflowEngine, RunState
from specify_cli.workflows.function import load_workflow_functions
from specify_cli.workflows.function.loader import _unload_custom_functions
from tests.workflows.test_composition_execution import definition, install, call

FIXTURES = Path(__file__).parent / "fixtures/subprocess"


@pytest.fixture
def projects(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "project ü space"
    source.mkdir()
    target.mkdir()
    for kind, fixture, name in (
        ("steps", "probe", "probe"),
        ("functions", "functions", "boundary-functions"),
    ):
        shutil.copytree(FIXTURES / fixture, source / ".specify/workflows" / kind / name)
    load_custom_steps(source)
    load_workflow_functions(source)
    yield source, target
    _unload_custom_steps()
    _unload_custom_functions()


def isolated(root, target="child", **fields):
    return call(
        target, execution={"mode": "subprocess", "project_root": str(root)}, **fields
    )


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except NotImplementedError as exc:
        pytest.skip(f"Host cannot create symlinks: {exc}")
    except OSError as exc:
        if exc.errno in {
            errno.EPERM,
            errno.ENOSYS,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
        } or getattr(exc, "winerror", None) in {50, 1314}:
            pytest.skip(f"Host cannot create symlinks: {exc}")
        raise


def test_real_private_context_and_source_assets(projects, monkeypatch):
    source, target = projects
    child = definition(
        "child",
        [
            {
                "id": "inspect",
                "type": "boundary-probe",
                "asset": True,
                "read_stdin": True,
                "value": "{{ inputs.value | boundary_suffix }}",
            }
        ],
        inputs={"value": {"type": "string", "default": "default"}},
        outputs={"inspected": {"value": "{{ steps.inspect.output }}"}},
    )
    child.data["workflow"]["model"] = "child-model"
    directory = install(source, child)
    (directory / "asset.txt").write_text("companion")
    # Lookup remains at the source even if the execution project has a conflict.
    install(target, definition("child", [{"id": "bad", "type": "no-such-step"}]))
    before = (os.getcwd(), sys.stdin, sys.stdout, sys.stderr, dict(os.environ))
    parent = definition(
        "parent",
        [
            {"id": "private", "type": "boundary-probe"},
            isolated(target, input={"value": "typed"}),
        ],
        inputs={"secret": {"type": "string", "default": "caller-secret"}},
    )
    parent.data["workflow"]["model"] = "parent-model"
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.COMPLETED
    inspected = state.step_results["call"]["output"]["inspected"]
    assert inspected["pid"] != os.getpid()
    assert inspected["root"] == inspected["cwd"] == str(target)
    assert inspected["value"] == "typed-fresh"
    assert inspected["model"] == "child-model"
    assert inspected["inputs"] == {"value": "typed"}
    assert (
        inspected["steps"] == []
        and inspected["item"] is None
        and inspected["stdin"] == ""
    )
    assert inspected["asset"] == "companion"
    assert before == (os.getcwd(), sys.stdin, sys.stdout, sys.stderr, dict(os.environ))
    assert len(list((source / ".specify/workflows/runs").iterdir())) == 1
    assert not (target / ".specify/workflows/runs").exists()


def test_real_init_fan_out(projects, tmp_path):
    source, _ = projects
    roots = [tmp_path / name for name in ("alpha", "beta")]
    rendezvous = tmp_path / "rendezvous"
    rendezvous.mkdir()
    for root in roots:
        root.mkdir()
    child = definition(
        "child",
        [
            {
                "id": "rendezvous",
                "type": "boundary-probe",
                "rendezvous": str(rendezvous),
            },
            {
                "id": "init",
                "type": "init",
                "here": True,
                "integration": "copilot",
                "script": "py",
                "no_git": True,
            },
            {
                "id": "inspect",
                "type": "boundary-probe",
                "scaffold": True,
                "effect": "initialized",
            },
        ],
        outputs={
            "pid": {"value": "{{ steps.inspect.output.pid }}"},
            "root": {"value": "{{ steps.inspect.output.root }}"},
        },
    )
    install(source, child)
    step = isolated("{{ item }}")
    parent = definition(
        "parent",
        [
            {
                "id": "projects",
                "type": "fan-out",
                "items": [str(r) for r in roots],
                "max_concurrency": 2,
                "step": step,
            }
        ],
    )
    before = (os.getcwd(), sys.stdin, sys.stdout, sys.stderr, dict(os.environ))
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.COMPLETED, state.error
    results = state.step_results["projects"]["output"]["results"]
    assert [r["root"] for r in results] == [str(r) for r in roots]
    assert len({r["pid"] for r in results}) == 2
    for root in roots:
        assert (root / "initialized").read_text() == "effect\n"
        assert (root / ".specify/memory/constitution.md").is_file()
    assert before == (os.getcwd(), sys.stdin, sys.stdout, sys.stderr, dict(os.environ))


def test_real_init_pause_resume_frozen_binding(projects):
    source, target = projects
    child = definition(
        "child",
        [
            {
                "id": "init",
                "type": "init",
                "here": True,
                "integration": "copilot",
                "script": "py",
                "no_git": True,
            },
            {"id": "effect", "type": "boundary-probe", "effect": "before"},
            {
                "id": "gate",
                "type": "gate",
                "message": "Review",
                "verdict_input": "verdict",
            },
            {"id": "after", "type": "boundary-probe", "effect": "after"},
        ],
        inputs={"verdict": {"type": "string", "default": ""}},
        outputs={"pid": {"value": "{{ steps.after.output.pid }}"}},
    )
    directory = install(source, child)
    parent = definition(
        "parent",
        [isolated("{{ inputs.root }}", input={"verdict": "{{ inputs.verdict }}"})],
        inputs={
            "root": {"type": "string", "default": str(target)},
            "verdict": {"type": "string", "default": ""},
        },
    )
    paused = WorkflowEngine(source).execute(parent)
    assert paused.status == RunStatus.PAUSED, paused.error
    scaffold = target / ".specify/init-options.json"
    before = (scaffold.read_bytes(), scaffold.stat().st_mtime_ns)
    frozen = deepcopy(paused.execution["sequence"]["nodes"][0]["binding"])
    (directory / "workflow.yml").write_text("changed source no longer valid")
    resumed = WorkflowEngine(source).resume(
        paused.run_id, {"verdict": "approve", "root": "missing"}
    )
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    assert before == (scaffold.read_bytes(), scaffold.stat().st_mtime_ns)
    assert (target / "before").read_text() == "effect\n"
    assert (target / "after").read_text() == "effect\n"
    binding = resumed.execution["sequence"]["nodes"][0]["binding"]
    assert (
        binding["execution"] == frozen["execution"]
        and binding["definition"] == frozen["definition"]
    )
    assert RunState.load(resumed.run_id, source).execution == resumed.execution


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        [],
        {},
        {"mode": "bogus"},
        {"mode": "{{ inputs.mode }}"},
        {"mode": "in-process", "timeout": 1},
        {"mode": "subprocess"},
        {"mode": "subprocess", "project_root": "x", "timeout": True},
        {"mode": "subprocess", "project_root": "x", "extra": 1},
    ],
)
def test_invalid_execution_shape_rejected_before_launch(projects, monkeypatch, value):
    from specify_cli.workflows import _subprocess

    source, _ = projects
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    parent = definition("parent", [call(execution=value)])
    assert WorkflowEngine(source).validate(parent)
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.FAILED


@pytest.mark.parametrize("mode", [None, {"mode": "in-process"}])
def test_default_process_identity(projects, mode):
    source, _ = projects
    install(
        source,
        definition(
            "child",
            [{"id": "inspect", "type": "boundary-probe"}],
            outputs={"pid": {"value": "{{ steps.inspect.output.pid }}"}},
        ),
    )
    config = call() if mode is None else call(execution=mode)
    # The installed fixture reads stdin; make this particular same-process call use DEVNULL.
    import unittest.mock

    with open(os.devnull) as stream, unittest.mock.patch("sys.stdin", stream):
        state = WorkflowEngine(source).execute(definition("parent", [config]))
    assert state.step_results["call"]["output"]["pid"] == os.getpid()


@pytest.mark.parametrize("root", [False, 12, [], "", "missing", "bad\x00root"])
def test_resolved_roots_rejected_before_launch(projects, monkeypatch, root):
    from specify_cli.workflows import _subprocess

    source, _ = projects
    install(source, definition("child", []))
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    parent = definition(
        "parent", [isolated("{{ inputs.root }}")], inputs={"root": {"type": "string"}}
    )
    # Direct context binding covers typed expression results without input coercion.
    from specify_cli.workflows.composition import bind_execution, CallError
    from specify_cli.workflows.base import StepContext

    with pytest.raises(CallError):
        bind_execution(
            parent.steps[0],
            StepContext(project_root=str(source), inputs={"root": root}),
            source,
        )


def test_relative_root_uses_caller_project(projects, tmp_path, monkeypatch):
    from specify_cli.workflows.composition import checked_root

    source, target = projects
    launch = tmp_path / "unrelated"
    launch.mkdir()
    monkeypatch.chdir(launch)
    assert checked_root("../" + target.name, str(source)) == str(target)


def test_symlink_root_rejected(projects):
    from specify_cli.workflows.composition import checked_root, CallError

    source, target = projects
    link = source / "link"
    symlink_or_skip(link, target, directory=True)
    with pytest.raises(CallError, match="symlink"):
        checked_root("link/..", str(source))


@pytest.mark.parametrize("home_kind", ["relative", "absolute", "fallback"])
def test_home_origin_survives_fresh_nested_workers(
    projects, tmp_path, monkeypatch, home_kind
):
    source, target = projects
    launch = tmp_path / "launch"
    home = launch / "home"
    home.mkdir(parents=True)
    nested = target / "nested"
    nested.mkdir()
    monkeypatch.chdir(launch)
    home_key = "USERPROFILE" if os.name == "nt" else "HOME"
    if home_kind == "fallback":
        monkeypatch.delenv(home_key, raising=False)
        if os.name == "nt":
            monkeypatch.setenv("HOMEDRIVE", home.drive)
            monkeypatch.setenv("HOMEPATH", str(home)[len(home.drive) :])
        else:
            import pwd
            from types import SimpleNamespace

            # Only the parent uses this fallback. The fresh worker must receive
            # the pinned origin rather than consulting its own user database.
            monkeypatch.setattr(
                pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home))
            )
    else:
        monkeypatch.setenv(home_key, "home" if home_kind == "relative" else str(home))
    monkeypatch.setenv("BOUNDARY_ENV_SENTINEL", "ordinary inherited value")
    before = dict(os.environ)
    probe = {"id": "probe", "type": "boundary-probe", "home_origin": True}
    install(
        source,
        definition(
            "inner",
            [probe],
            outputs={"observed": {"value": "{{ steps.probe.output }}"}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [probe, isolated(nested, target="inner")],
            outputs={
                "outer": {"value": "{{ steps.probe.output }}"},
                "inner": {"value": "{{ steps.call.output.observed }}"},
            },
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED, state.error
    observed = state.step_results["call"]["output"]
    assert len({os.getpid(), observed["outer"]["pid"], observed["inner"]["pid"]}) == 3
    for result in (observed["outer"], observed["inner"]):
        assert result["home"] == str(home)
        assert result["trust"] == str(home / ".specify/integration-trust.json")
        assert result["inherited"] == "ordinary inherited value"
        assert not Path(result["trust"]).exists()
    assert dict(os.environ) == before


@pytest.mark.parametrize(
    "mode,attributes,blocked",
    [
        ("directory", 0x400, True),
        ("file", 0x420, True),
        ("symlink", 0, True),
        ("directory", 0x10, False),
        ("directory", 0, False),
    ],
)
def test_root_nofollow_metadata_without_junction_api(
    monkeypatch, mode, attributes, blocked
):
    import stat
    from types import SimpleNamespace
    from specify_cli import _file_policy as policy

    class LegacyPath:
        """Bounded Python 3.11 API model, not native Windows validation."""

        followed = False

        def __init__(self, value):
            self.value = str(value)

        anchor = "/"
        parts = ("/", "entry", "project")
        drive = "C:" if os.name == "nt" else ""
        root = "/"

        def __truediv__(self, part):
            return type(self)(self.value.rstrip("/") + "/" + part)

        def is_absolute(self):
            return True

        def is_symlink(self):
            return mode == "symlink"

        def lstat(self):
            return SimpleNamespace(
                st_mode={
                    "symlink": stat.S_IFLNK,
                    "directory": stat.S_IFDIR,
                    "file": stat.S_IFREG,
                }[mode],
                st_file_attributes=attributes,
            )

        def resolve(self, strict=False):
            type(self).followed = True
            return self

        def is_dir(self):
            return True

        def __str__(self):
            return self.value

    assert not hasattr(LegacyPath, "is_junction")
    monkeypatch.setattr(policy, "Path", LegacyPath)
    if blocked:
        with pytest.raises(policy.ProjectPolicyError, match="symlink or reparse"):
            policy.resolve_nofollow_directory(LegacyPath("/entry/project"))
        assert not LegacyPath.followed
    else:
        assert (
            str(policy.resolve_nofollow_directory(LegacyPath("/entry/project")))
            == "/entry/project"
        )
        assert LegacyPath.followed


@pytest.mark.parametrize(
    "environment,expected",
    [
        (
            {
                "USERPROFILE": r"C:\safe\home",
                "HOMEDRIVE": "Z:",
                "HOMEPATH": r"\ignored",
            },
            r"C:\safe\home",
        ),
        ({"HOMEDRIVE": "C:", "HOMEPATH": r"\safe\home"}, r"C:\safe\home"),
        ({"USERPROFILE": r"\\server\share\home"}, r"\\server\share\home"),
        ({"USERPROFILE": "C:relative"}, None),
        ({"USERPROFILE": r"\relative"}, None),
        ({"HOMEDRIVE": "C:", "HOMEPATH": "relative"}, None),
    ],
)
def test_windows_home_selection_model(monkeypatch, environment, expected):
    """Use the Windows stdlib selection rules; not native Windows evidence."""
    import ntpath
    from specify_cli.workflows._subprocess import _home_origin, ProtocolError

    for key in ("USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    selected = ntpath.expanduser("~")
    if expected is None:
        with pytest.raises(ProtocolError, match="Ambiguous"):
            _home_origin(selected, windows=True)
    else:
        assert _home_origin(selected, windows=True) == expected


@pytest.mark.parametrize(
    "windows,value,cwd,expected",
    [
        (False, "/owned/link/../home", "/controller", "/owned/link/../home"),
        (False, "link/../home", "/controller", "/controller/link/../home"),
        (True, r"C:\owned\link\..\home", r"C:\controller", r"C:\owned\link\..\home"),
        (True, r"link\..\home", r"C:\controller", r"C:\controller\link\..\home"),
    ],
)
def test_home_origin_preserves_lexical_parents(
    monkeypatch, windows, value, cwd, expected
):
    """Path models only; no filesystem or native Windows claim."""
    from specify_cli.workflows import _subprocess

    with monkeypatch.context() as patch:
        patch.setattr(os, "getcwd", lambda: cwd)
        actual = _subprocess._home_origin(value, windows=windows)
    assert actual == expected


def test_unknown_home_rejected_before_launch(projects, monkeypatch):
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(source, definition("child", [{"id": "probe", "type": "boundary-probe"}]))
    if os.name == "nt":
        for key in ("USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
            monkeypatch.delenv(key, raising=False)
    else:
        import pwd

        monkeypatch.delenv("HOME", raising=False)

        def unavailable(uid):
            raise KeyError(uid)

        monkeypatch.setattr(pwd, "getpwuid", unavailable)
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    with pytest.raises(RuntimeError, match="home"):
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))


@pytest.mark.parametrize(
    "kind,skip",
    [
        ("privilege", True),
        ("unsupported", True),
        ("not-implemented", True),
        ("exists", False),
        ("io", False),
    ],
)
def test_symlink_capability_guard_is_precise(tmp_path, monkeypatch, kind, skip):
    errors = {
        "privilege": OSError("privilege unavailable"),
        "unsupported": OSError(errno.ENOTSUP, "unsupported"),
        "not-implemented": NotImplementedError("unavailable"),
        "exists": FileExistsError(errno.EEXIST, "already exists"),
        "io": OSError(errno.EIO, "unrelated IO failure"),
    }
    error = errors[kind]
    if kind == "privilege":
        error.winerror = 1314

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(Path, "symlink_to", fail)
    with pytest.raises(pytest.skip.Exception if skip else type(error)):
        symlink_or_skip(tmp_path / "link", tmp_path / "target")


@pytest.mark.parametrize(
    "case",
    [
        "failed",
        "paused",
        "abort",
        "timeout",
        "exception",
        "exit",
        "interrupt",
        "object",
    ],
)
def test_result_and_exception_semantics(projects, case):
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = projects
    first = {"id": "probe", "type": "boundary-probe"}
    if case in {"failed", "paused"}:
        first["status"] = case
    if case in {"exception", "exit", "interrupt"}:
        first["exception"] = case
    if case == "timeout":
        first["sleep"] = 10
    if case == "object":
        first["value_object"] = True
    if case == "abort":
        first = {
            "id": "gate",
            "type": "gate",
            "message": "Reject",
            "verdict_input": "verdict",
        }
    install(
        source,
        definition(
            "child",
            [first],
            inputs={"verdict": {"type": "string", "default": "reject"}},
        ),
    )
    config = isolated(target, continue_on_error=True)
    if case == "timeout":
        config["execution"]["timeout"] = 0.8
    parent = definition(
        "parent", [config, {"id": "after", "type": "boundary-probe", "effect": "after"}]
    )
    if case in {"exception", "object"}:
        with pytest.raises(RemoteWorkflowError):
            WorkflowEngine(source).execute(parent)
    elif case == "exit":
        with pytest.raises(SystemExit) as caught:
            WorkflowEngine(source).execute(parent)
        assert caught.value.code == 7
    else:
        state = WorkflowEngine(source).execute(parent)
        expected = (
            RunStatus.ABORTED
            if case == "abort"
            else RunStatus.PAUSED
            if case in {"paused", "interrupt"}
            else RunStatus.COMPLETED
        )
        assert state.status == expected
        assert (source / "after").exists() == (expected == RunStatus.COMPLETED)
    assert not (target / "after").exists()


def test_nested_isolated_and_inprocess_source_ownership(projects, tmp_path):
    source, target = projects
    inner = tmp_path / "inner"
    inner.mkdir()
    install(
        source,
        definition(
            "leaf",
            [{"id": "inspect", "type": "boundary-probe", "read_subprocess": True}],
            outputs={
                "root": {"value": "{{ steps.inspect.output.root }}"},
                "pid": {"value": "{{ steps.inspect.output.pid }}"},
            },
        ),
    )
    install(
        source,
        definition(
            "middle",
            [call("leaf")],
            outputs={"root": {"value": "{{ steps.call.output.root }}"}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [call("middle"), {**isolated(inner, "leaf"), "id": "nested"}],
            outputs={
                "same": {"value": "{{ steps.call.output.root }}"},
                "nested": {"value": "{{ steps.nested.output.root }}"},
            },
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert state.step_results["call"]["output"] == {
        "workflow": "child",
        "status": "completed",
        "same": str(target),
        "nested": str(inner),
    }
    assert len(list((source / ".specify/workflows/runs").iterdir())) == 1


@pytest.mark.parametrize("failure", ["checkpoint", "borrowed-construction"])
def test_checkpoint_failure_withholds_ack_and_poison_stops_effects(
    projects, monkeypatch, failure
):
    from specify_cli import _file_handles as handles
    from specify_cli.workflows import _subprocess as transport
    from specify_cli.workflows._execution import CheckpointError

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {"id": "first", "type": "boundary-probe", "effect": "first"},
                {"id": "next", "type": "boundary-probe", "effect": "next"},
            ],
        ),
    )
    original = RunState._atomic_write_json
    failures = []
    failed_states, late_acks, late_saves, late_logs = [], [], [], []
    resources = []
    saved, logged, sent = RunState.save, RunState.append_log, transport.Channel.send

    def save(state):
        if failures:
            late_saves.append(state)
        try:
            return saved(state)
        except CheckpointError:
            failed_states.append(state)
            raise

    def log(state, entry):
        if failures:
            late_logs.append(entry)
        return logged(state, entry)

    def send(channel, message, *args):
        if failures and message["kind"] == "ack":
            late_acks.append(message)
        return sent(channel, message, *args)

    def fail(path, data):
        tree = data.get("execution", {})
        nodes = tree.get("sequence", {}).get("nodes", [])
        if (
            nodes
            and nodes[0].get("children")
            and nodes[0]["children"][0]["nodes"][0].get("phase") == "done"
        ):
            failures.append(path)
            if failure == "borrowed-construction":
                before = path.read_bytes()

                def fail_wrapper(fd, *args, **kwargs):
                    resources.append(fd)
                    raise OSError("fixture wrapper construction unavailable")

                with monkeypatch.context() as patch:
                    patch.setattr(handles.os, "fdopen", fail_wrapper)
                    try:
                        return original(path, data)
                    finally:
                        assert path.read_bytes() == before
                        assert not list(path.parent.glob(f".{path.name}.*.tmp"))
            raise OSError("fixture checkpoint unavailable")
        return original(path, data)

    monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(fail))
    monkeypatch.setattr(RunState, "save", save)
    monkeypatch.setattr(RunState, "append_log", log)
    monkeypatch.setattr(transport.Channel, "send", send)
    with pytest.raises(CheckpointError) as error:
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert isinstance(error.value.__cause__, OSError)
    assert len(failures) == 1
    assert len(failed_states) == 1 and failed_states[0]._checkpoint_failed
    assert not late_acks and not late_saves and not late_logs
    if failure == "borrowed-construction":
        assert len(resources) == 1
        with pytest.raises(OSError):
            os.fstat(resources[0])
    with transport._active_lock:
        assert not any(transport._active.values())
    assert (target / "first").read_text() == "effect\n"
    assert not (target / "next").exists()


def test_acknowledged_completion_survives_worker_loss(projects, monkeypatch, tmp_path):
    from specify_cli.workflows import _subprocess as transport

    source, target = projects
    release = tmp_path / "release"
    install(
        source,
        definition(
            "child",
            [
                {"id": "first", "type": "boundary-probe", "effect": "first"},
                {
                    "id": "next",
                    "type": "boundary-probe",
                    "wait_for": str(release),
                    "effect": "next",
                },
            ],
        ),
    )
    sent = transport.Channel.send
    saved = RunState.save
    first_done = False
    killed = False

    def observe(state):
        nonlocal first_done
        saved(state)
        node = (state.execution or {}).get("sequence", {}).get("nodes", [{}])[0]
        if (
            node.get("children")
            and node["children"][0]["nodes"][0].get("phase") == "done"
        ):
            first_done = True

    def send(channel, message, *args):
        nonlocal killed
        sent(channel, message, *args)
        if first_done and message["kind"] == "ack" and not killed:
            killed = True
            with transport._active_lock:
                workers = [w for group in transport._active.values() for w in group]
            for worker in workers:
                worker.kill()

    monkeypatch.setattr(RunState, "save", observe)
    monkeypatch.setattr(transport.Channel, "send", send)
    with pytest.raises(transport.ProtocolError):
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert killed and not (target / "next").exists()
    run_id = next((source / ".specify/workflows/runs").iterdir()).name
    release.touch()
    state = WorkflowEngine(source).resume(run_id)
    assert state.status == RunStatus.COMPLETED
    assert (target / "first").read_text() == "effect\n"
    assert (target / "next").read_text() == "effect\n"


def test_native_diagnostics_cannot_forge_control(projects, capfd):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "inspect", "type": "boundary-probe", "flood": True}],
            outputs={"value": {"value": "declared"}},
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert state.step_results["call"]["output"] == {
        "workflow": "child",
        "status": "completed",
        "value": "declared",
    }
    entries = [
        json.loads(line)
        for line in (state.runs_dir / "log.jsonl").read_text().splitlines()
    ]
    assert not any(entry["event"] == "workflow_worker_diagnostics" for entry in entries)
    output = capfd.readouterr()
    assert output.out == ""
    assert "native-out\n" + "x" * 100000 in output.err
    assert "native-err\n" + "y" * 100000 in output.err
    assert "python-print" in output.err


def test_hostile_startup_does_not_execute(projects, monkeypatch, tmp_path):
    source, target = projects
    sentinel = tmp_path / "startup-sentinel"
    code = f"from pathlib import Path; Path({str(sentinel)!r}).touch(); raise RuntimeError('hostile startup')"
    for name in ("sitecustomize.py", "usercustomize.py", "specify_cli.py", "json.py"):
        (target / name).write_text(code)
    misleading = tmp_path / "bin"
    misleading.mkdir()
    (misleading / "specify").write_text(code)
    (misleading / "python").write_text(code)
    monkeypatch.setenv("PATH", str(misleading) + os.pathsep + os.environ["PATH"])
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"):
        monkeypatch.setenv(key, str(target))
    install(
        source,
        definition(
            "child", [{"id": "probe", "type": "boundary-probe", "effect": "loaded"}]
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert (target / "loaded").exists() and not sentinel.exists()


def test_cli_run_resume_status_single_parent_run(projects, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "before",
                    "type": "boundary-probe",
                    "effect": "before",
                    "flood": True,
                },
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    "verdict_input": "verdict",
                },
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    directory = install(
        source,
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    monkeypatch.chdir(source)
    runner = CliRunner()
    result = runner.invoke(
        app, ["workflow", "run", str(directory / "workflow.yml"), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert "native-out" in result.stderr
    assert "native-err" in result.stderr
    paused = json.loads(result.stdout)
    assert paused["status"] == "paused"
    assert paused["workflow_scopes"] == [
        {"scope_path": ["call"], "workflow_id": "child", "status": "paused"}
    ]
    status = runner.invoke(app, ["workflow", "status", paused["run_id"], "--json"])
    assert status.exit_code == 0, status.output
    assert json.loads(status.stdout)["workflow_scopes"] == paused["workflow_scopes"]
    result = runner.invoke(
        app,
        [
            "workflow",
            "resume",
            paused["run_id"],
            "--input",
            "verdict=approve",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "completed"
    assert (target / "before").read_text() == "effect\n"
    assert len(list((source / ".specify/workflows/runs").iterdir())) == 1
    assert not (target / ".specify/workflows/runs").exists()


def test_execution_root_auto_input_and_untrusted_adapter(projects, tmp_path):
    import hashlib
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = projects
    (target / ".specify").mkdir()
    (target / ".specify/integration.json").write_text(
        '{"version":1,"default_integration":"copilot"}'
    )
    install(
        source,
        definition(
            "child",
            [{"id": "probe", "type": "boundary-probe"}],
            inputs={"integration": {"type": "string", "default": "auto"}},
            outputs={"integration-key": {"value": "{{ inputs.integration }}"}},
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.step_results["call"]["output"]["integration-key"] == "copilot"
    package = target / ".specify/integrations/packages/untrusted"
    package.mkdir(parents=True)
    sentinel = tmp_path / "adapter-sentinel"
    code = f"from pathlib import Path; Path({str(sentinel)!r}).touch()"
    (package / "__init__.py").write_text(code)
    descriptor = "schema_version: '1.0'\nintegration:\n  id: untrusted\n  name: Fixture\n  version: 1.0.0\n"
    (package / "integration.yml").write_text(descriptor)
    record = {
        "id": "untrusted",
        "name": "Untrusted",
        "description": "fixture",
        "version": "1.0.0",
        "catalog": "fixture",
        "download_url": "https://example.invalid/unused",
        "requires": {},
        "files": {
            "__init__.py": hashlib.sha256(code.encode()).hexdigest(),
            "integration.yml": hashlib.sha256(descriptor.encode()).hexdigest(),
        },
    }
    (target / ".specify/integrations/packages.json").write_text(
        json.dumps({"schema_version": "1.0", "packages": {"untrusted": record}})
    )
    with pytest.raises(RemoteWorkflowError, match="no local trust decision"):
        WorkflowEngine(source).execute(definition("other", [isolated(target)]))
    assert not sentinel.exists()
    logs = [
        p.read_text() for p in (source / ".specify/workflows/runs").glob("*/log.jsonl")
    ]
    assert any("no local trust decision" in log for log in logs)


@pytest.mark.parametrize(
    "case", ["unknown", "missing", "invalid-type", "reserved-output"]
)
def test_child_contract_failures_are_failed_calls(projects, case):
    source, target = projects
    child = definition(
        "child",
        [{"id": "probe", "type": "boundary-probe"}],
        inputs={"required": {"type": "boolean", "required": True}},
    )
    mapping = {"required": True}
    if case == "unknown":
        mapping["unknown"] = "private"
    elif case == "missing":
        mapping = {}
    elif case == "invalid-type":
        mapping["required"] = []
    else:
        child.data["outputs"] = {"workflow": {"value": "reserved"}}
    install(source, child)
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, input=mapping)])
    )
    assert state.status == RunStatus.FAILED
    expected = {
        "unknown": "Undeclared inputs",
        "missing": "Required input",
        "invalid-type": "boolean",
        "reserved-output": "reserved",
    }
    assert expected[case] in state.error
    assert not list(target.iterdir())


def test_mixed_depth_limit_and_cycle(projects):
    source, target = projects
    install(
        source,
        definition(
            "level16", [{"id": "probe", "type": "boundary-probe", "effect": "leaf"}]
        ),
    )
    for i in range(15, 0, -1):
        next_call = (
            isolated(target, f"level{i + 1}") if i in {1, 8} else call(f"level{i + 1}")
        )
        install(source, definition(f"level{i}", [next_call]))
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, "level1")])
    )
    assert state.status == RunStatus.COMPLETED
    assert (target / "leaf").read_text() == "effect\n"
    install(source, definition("level16", [call("level17")]))
    install(source, definition("level17", []))
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, "level1")])
    )
    assert state.status == RunStatus.FAILED and "maximum depth 16" in state.error
    install(source, definition("level16", [call("level1")]))
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, "level1")])
    )
    assert state.status == RunStatus.FAILED and "cycle" in state.error


def test_scoped_timeout_preserves_unrelated_invocation(projects, tmp_path):
    source, target = projects
    other = tmp_path / "other"
    other.mkdir()
    install(
        source,
        definition("slow", [{"id": "sleep", "type": "boundary-probe", "sleep": 10}]),
    )
    install(
        source,
        definition(
            "survivor",
            [
                {"id": "sleep", "type": "boundary-probe", "sleep": 2},
                {"id": "effect", "type": "boundary-probe", "effect": "survived"},
            ],
        ),
    )
    timed = isolated(target, "slow", continue_on_error=True)
    timed["execution"]["timeout"] = 1.5
    parent = definition(
        "parent",
        [
            {
                "id": "spread",
                "type": "fan-out",
                "items": [True, False],
                "max_concurrency": 2,
                "step": {
                    "id": "route",
                    "type": "if",
                    "condition": "{{ item }}",
                    "then": [timed],
                    "else": [isolated(other, "survivor")],
                },
            }
        ],
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.COMPLETED
    assert (other / "survived").read_text() == "effect\n"
    assert not (target / "survived").exists()


def test_boundary_changes_process_identity(projects):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "probe", "type": "boundary-probe"}],
            outputs={"pid": {"value": "{{ steps.probe.output.pid }}"}},
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert state.step_results["call"]["output"]["pid"] != os.getpid(), (
        "isolated call must use a different PID"
    )


def test_unfinished_effect_may_repeat_on_resume(projects):
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "effect",
                    "type": "boundary-probe",
                    "effect": "count",
                    "exception_input": "fail",
                }
            ],
            inputs={"fail": {"type": "boolean", "default": True}},
        ),
    )
    parent = definition(
        "parent",
        [isolated(target, input={"fail": "{{ inputs.fail }}"})],
        inputs={"fail": {"type": "boolean", "default": True}},
    )
    with pytest.raises(RemoteWorkflowError, match="unfinished effect"):
        WorkflowEngine(source).execute(parent)
    run_id = next((source / ".specify/workflows/runs").iterdir()).name
    state = WorkflowEngine(source).resume(run_id, {"fail": False})
    assert state.status == RunStatus.COMPLETED
    assert (target / "count").read_text() == "effect\neffect\n"


def test_timeout_cancels_known_nested_worker_and_capture(projects, tmp_path):
    import time

    source, target = projects
    inner = tmp_path / "inner-capture"
    inner.mkdir()
    install(
        source,
        definition(
            "leaf", [{"id": "capture", "type": "boundary-probe", "capture": True}]
        ),
    )
    install(source, definition("child", [isolated(inner, "leaf")]))
    config = isolated(target)
    config["execution"]["timeout"] = 20
    started = time.monotonic()
    state = WorkflowEngine(source).execute(definition("parent", [config]))
    elapsed = time.monotonic() - started
    assert state.status == RunStatus.FAILED and "timeout" in state.error
    assert elapsed < 27
    heartbeat = inner / "heartbeat"
    assert heartbeat.exists(), "Nested capture must actually run before timeout"
    value = heartbeat.read_bytes()
    time.sleep(0.3)
    assert heartbeat.read_bytes() == value


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX SIGINT injection; native Ctrl+C requires native validation",
)
def test_interrupt_cancels_known_nested_workers(projects, tmp_path, monkeypatch):
    import signal
    import threading
    import time

    source, target = projects
    inner = tmp_path / "inner-interrupt"
    inner.mkdir()
    heartbeat = inner / "heartbeat"
    install(
        source,
        definition(
            "leaf", [{"id": "capture", "type": "boundary-probe", "capture": True}]
        ),
    )
    install(source, definition("child", [isolated(inner, "leaf")]))
    sent = threading.Event()

    def interrupt():
        deadline = time.monotonic() + 30
        while not heartbeat.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if heartbeat.exists():
            sent.set()
            os.kill(os.getpid(), signal.SIGINT)

    thread = threading.Thread(target=interrupt, daemon=True)
    thread.start()
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    thread.join(timeout=1)
    assert sent.is_set() and state.status == RunStatus.PAUSED
    value = heartbeat.read_bytes()
    time.sleep(0.3)
    assert heartbeat.read_bytes() == value


def test_remote_base_exception_category(projects):
    from specify_cli.workflows._subprocess import RemoteWorkflowBaseError

    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "base", "type": "boundary-probe", "exception": "base"}]
        ),
    )
    with pytest.raises(RemoteWorkflowBaseError, match="fixture base exception"):
        WorkflowEngine(source).execute(
            definition("parent", [isolated(target, continue_on_error=True)])
        )


def test_site_only_dependency_fails_explicitly(projects, tmp_path, monkeypatch):
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = projects
    dependencies = tmp_path / "parent-only-dependencies"
    dependencies.mkdir()
    (dependencies / "boundary_parent_only.py").write_text("VALUE = 1")
    monkeypatch.syspath_prepend(str(dependencies))
    package = source / ".specify/workflows/steps/site-only"
    package.mkdir()
    (package / "step.yml").write_text("step:\n  type_key: site-only")
    (package / "__init__.py").write_text(
        "import boundary_parent_only\nfrom specify_cli.workflows.base import StepBase, StepResult\n"
        "class Only(StepBase):\n type_key = 'site-only'\n def execute(self, config, context): return StepResult()\n"
    )
    load_custom_steps(source)
    install(source, definition("child", [{"id": "only", "type": "site-only"}]))
    with pytest.raises(
        RemoteWorkflowError, match="Invalid frozen worker workflow.*site-only"
    ):
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))


def test_overlay_lookup_remains_source_owned(projects):
    import yaml
    from specify_cli.workflows.overlay import WorkflowResolver

    source, target = projects
    directory = install(
        source,
        definition(
            "child",
            [{"id": "probe", "type": "boundary-probe", "value": "original"}],
            outputs={"value": {"value": "{{ steps.probe.output.value }}"}},
        ),
    )
    # Use the actual resolver's installed source ownership. A target-root
    # overlay must not influence a source-root call.
    overlays = target / ".specify/workflows/overlays/child"
    overlays.mkdir(parents=True)
    (overlays / "bad.yml").write_text("invalid target overlay must not be read")
    source_overlays = source / ".specify/workflows/overlays/child"
    source_overlays.mkdir(parents=True)
    (source_overlays / "local.yml").write_text(
        yaml.safe_dump(
            {
                "id": "local",
                "extends": "child",
                "priority": 10,
                "edits": [
                    {
                        "operation": "replace",
                        "anchor": "probe",
                        "step": {
                            "id": "probe",
                            "type": "boundary-probe",
                            "value": "source-overlay",
                        },
                    }
                ],
            }
        )
    )
    assert (
        WorkflowResolver(source).resolve("child").source_path
        == directory / "workflow.yml"
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.step_results["call"]["output"]["value"] == "source-overlay"


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX escaped diagnostic holder; Windows job containment differs",
)
def test_inherited_diagnostic_pipe_does_not_hang_readers(projects):
    import signal
    import time

    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "helper", "type": "boundary-probe", "detached_diagnostics": True}],
        ),
    )
    started = time.monotonic()
    try:
        from specify_cli.workflows._subprocess import ProtocolError

        with pytest.raises(ProtocolError, match="teardown unfinished"):
            WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
        assert time.monotonic() - started < 12
    finally:
        pid_file = target / "helper.pid"
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("nested", [False, True])
def test_retry_gate_consumes_verdict_in_authoritative_binding(projects, nested):
    source, target = projects
    install(
        source,
        definition(
            "leaf",
            [
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    "verdict_input": "verdict",
                    "on_reject": "retry",
                }
            ],
            inputs={
                "verdict": {
                    "type": "string",
                    "default": "reject",
                    "enum": ["", "reject", "approve"],
                }
            },
        ),
    )
    if nested:
        install(
            source,
            definition(
                "child",
                [isolated(target, "leaf", input={"verdict": "{{ inputs.verdict }}"})],
                inputs={"verdict": {"type": "string", "default": "reject"}},
            ),
        )
    parent = definition(
        "parent",
        [
            isolated(
                target,
                "child" if nested else "leaf",
                input={"verdict": "{{ inputs.verdict }}"},
            )
        ],
        inputs={"verdict": {"type": "string", "default": "reject"}},
    )
    paused = WorkflowEngine(source).execute(parent)
    assert paused.status == RunStatus.PAUSED
    node = paused.execution["sequence"]["nodes"][0]
    if nested:
        node = node["children"][0]["nodes"][0]
    assert node["binding"]["inputs"]["verdict"] == ""
    paused = WorkflowEngine(source).resume(paused.run_id)
    assert paused.status == RunStatus.PAUSED
    state = WorkflowEngine(source).resume(paused.run_id, {"verdict": "approve"})
    assert state.status == RunStatus.COMPLETED


@pytest.mark.parametrize("code", [7, "exit-message", None, True])
def test_validated_system_exit_codes(projects, code):
    from specify_cli.workflows._subprocess import RemoteWorkflowBaseError

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "exit",
                    "type": "boundary-probe",
                    "exception": "exit",
                    "exit_code": code,
                }
            ],
        ),
    )
    if type(code) is bool:
        with pytest.raises(RemoteWorkflowBaseError, match="SystemExit code must"):
            WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    else:
        with pytest.raises(SystemExit) as caught:
            WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
        assert caught.value.code == code


def test_launch_failure_is_returned_with_call_metadata(projects, monkeypatch):
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(source, definition("child", [{"id": "probe", "type": "boundary-probe"}]))

    def denied(*args):
        raise OSError("fixture launch denied")

    monkeypatch.setattr(_subprocess.Supervisor, "launch", denied)
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, continue_on_error=True)])
    )
    assert state.status == RunStatus.COMPLETED
    output = state.step_results["call"]["output"]
    assert output == {
        "workflow": "child",
        "status": "failed",
        "error": "Isolated workflow launch: fixture launch denied",
    }


@pytest.mark.parametrize(
    "timeout", [None, False, 0, -1, "1", float("inf"), float("nan"), 10**400]
)
def test_invalid_timeout_rejected_at_validation_and_execution(
    projects, monkeypatch, timeout
):
    from specify_cli.workflows import _subprocess

    source, target = projects
    config = isolated(target)
    config["execution"]["timeout"] = timeout
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    parent = definition("parent", [config])
    assert WorkflowEngine(source).validate(parent)
    assert WorkflowEngine(source).execute(parent).status == RunStatus.FAILED


def test_root_expression_error_remains_exception(projects, monkeypatch):
    from specify_cli.workflows import _subprocess

    source, _ = projects
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    parent = definition(
        "parent",
        [isolated("{{ inputs.root | from_json }}")],
        inputs={"root": {"type": "string", "default": "not-json"}},
    )
    with pytest.raises(ValueError):
        WorkflowEngine(source).execute(parent)


def test_typed_inputs_round_trip(projects):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "inspect", "type": "boundary-probe"}],
            inputs={"flag": {"type": "boolean"}, "count": {"type": "number"}},
            outputs={"values": {"value": "{{ steps.inspect.output.inputs }}"}},
        ),
    )
    values = {"flag": False, "count": 2**60 + 1}
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target, input=values)])
    )
    assert state.step_results["call"]["output"]["values"] == values


@pytest.mark.parametrize("shape", ["initial", "nested", "dynamic", "frozen"])
def test_review_isolation_version_before_checkpoint(projects, monkeypatch, shape):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "effect", "type": "boundary-probe", "effect": "version-effect"}],
        ),
    )
    config = isolated(target)
    if shape == "frozen":
        install(source, definition("middle", [config]))
        config = call("middle")
    if shape == "nested":
        config = {"id": "choose", "type": "if", "condition": True, "then": [config]}
    elif shape == "dynamic":
        config = {"id": "expand", "type": "boundary-probe", "next_steps": [config]}
    snapshots = []
    original = RunState.save

    def save(state):
        original(state)
        snapshots.append(json.loads((state.runs_dir / "state.json").read_text()))

    monkeypatch.setattr(RunState, "save", save)
    state = WorkflowEngine(source).execute(definition("parent", [config]))
    assert state.status == RunStatus.COMPLETED, state.error
    assert (target / "version-effect").read_text() == "effect\n"
    import yaml

    if shape != "frozen":
        assert snapshots[0]["execution"]["version"] == 3
    isolated_snapshots = [
        s["execution"]
        for s in snapshots
        if "mode: subprocess" in yaml.safe_dump(s.get("execution"))
    ]
    assert isolated_snapshots and all(s["version"] == 3 for s in isolated_snapshots)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("legacy_resume", [False, True])
def test_review_initial_checkpoint_interrupt_resumes_in_bound_project(
    projects, monkeypatch, nested, legacy_resume
):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "effect", "type": "boundary-probe", "effect": "initial-effect"}],
        ),
    )
    config = isolated(target)
    if nested:
        config = {"id": "choose", "type": "if", "condition": True, "then": [config]}
    parent = definition("parent", [config])
    engine = WorkflowEngine(source)
    snapshots = []
    original = RunState.save

    def save(state):
        original(state)
        snapshots.append(json.loads((state.runs_dir / "state.json").read_text()))

    def interrupt_before_traversal(*args, **kwargs):
        raise KeyboardInterrupt("initial checkpoint window")

    if legacy_resume:
        # A pre-tree checkpoint is loadable without silently rewriting it.
        state = RunState("initial-window", "parent", source)
        state.runs_dir.mkdir(parents=True)
        import yaml

        state.definition_path.write_text(yaml.safe_dump(parent.data), encoding="utf-8")
        state.status = RunStatus.PAUSED
        state.save()
        before = (state.runs_dir / "state.json").read_bytes()
        assert RunState.load(state.run_id, source).execution is None
        assert (state.runs_dir / "state.json").read_bytes() == before

    with monkeypatch.context() as patch:
        patch.setattr(RunState, "save", save)
        patch.setattr(engine, "_execute_steps", interrupt_before_traversal)
        state = (
            engine.resume("initial-window")
            if legacy_resume
            else engine.execute(parent, run_id="initial-window")
        )
    assert state.status == RunStatus.PAUSED
    assert len(snapshots) == 2
    assert all(snapshot["execution"]["version"] == 3 for snapshot in snapshots)
    assert snapshots[0]["status"] == "running"
    assert snapshots[1]["status"] == "paused"
    assert snapshots[0]["execution"] == snapshots[1]["execution"]
    assert not (source / "initial-effect").exists()
    assert not (target / "initial-effect").exists()
    before = (state.runs_dir / "state.json").read_bytes()
    loaded = RunState.load(state.run_id, source)
    assert loaded.execution["version"] == 3
    assert (state.runs_dir / "state.json").read_bytes() == before
    resumed = WorkflowEngine(source).resume(state.run_id)
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    assert (target / "initial-effect").read_text() == "effect\n"
    assert not (source / "initial-effect").exists()


def test_review_workload_new_run_has_independent_identity(projects, monkeypatch):
    source, target = projects
    monkeypatch.setenv("SPECKIT_WORKFLOW_RUN_ID", "inherited-controller")
    install(
        source,
        definition(
            "child",
            [{"id": "new", "type": "boundary-probe", "new_run": str(source)}],
            outputs={
                "new-id": {"value": "{{ steps.new.output.new_id }}"},
                "intact": {"value": "{{ steps.new.output.parent_unchanged }}"},
            },
        ),
    )
    state = WorkflowEngine(source).execute(
        definition("parent", [isolated(target)]), run_id="parent-review"
    )
    assert state.status == RunStatus.COMPLETED, state.error
    new_id = state.step_results["call"]["output"]["new-id"]
    assert new_id not in {state.run_id, "inherited-controller"}
    assert state.step_results["call"]["output"]["intact"] is True
    assert RunState.load(state.run_id, source).workflow_id == "parent"
    assert (state.runs_dir / "workflow.yml").read_text().find("parent") >= 0
    assert RunState.load(new_id, source).workflow_id == "independent"


@pytest.mark.parametrize(
    "mapping,fanout", [(None, False), ("", False), ("{{ inputs.verdict }}", True)]
)
def test_review_unsupported_isolated_gates_fail_actionably(projects, mapping, fanout):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    **({"verdict_input": "verdict"} if mapping is not None else {}),
                }
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    config = isolated(target, input={} if mapping is None else {"verdict": mapping})
    if fanout:
        config = {"id": "batch", "type": "fan-out", "items": [1], "step": config}
    state = WorkflowEngine(source).execute(
        definition(
            "parent", [config], inputs={"verdict": {"type": "string", "default": ""}}
        )
    )
    assert state.status == RunStatus.FAILED
    assert "isolated gate" in state.error.lower() and "verdict" in state.error.lower()


def test_review_workload_environment_survives_nested_boundary(
    projects, tmp_path, monkeypatch
):
    source, target = projects
    dependency = tmp_path / "dependency"
    dependency.mkdir()
    (dependency / "review_dependency.py").write_text("VALUE = 'configured-workload'\n")
    monkeypatch.setenv("PYTHONPATH", str(dependency))
    monkeypatch.setenv("SPECKIT_WORKFLOW_CATALOG_URL", "fixture://catalog")
    install(
        source,
        definition(
            "leaf",
            [{"id": "helper", "type": "boundary-probe", "workload_env": True}],
            outputs={"env": {"value": "{{ steps.helper.output.workload_env }}"}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [isolated(target, "leaf")],
            outputs={"env": {"value": "{{ steps.call.output.env }}"}},
        ),
    )
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    try:
        state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    except RemoteWorkflowError as exc:
        state = exc
    assert isinstance(state, RunState), f"workload environment was lost: {state}"
    assert state.status == RunStatus.COMPLETED, state.error
    assert state.step_results["call"]["output"]["env"] == [
        "configured-workload",
        "fixture://catalog",
        None,
    ]
    assert os.environ["PYTHONPATH"] == str(dependency)


@pytest.mark.parametrize("timeout", [None, 30])
def test_review_controller_timeout_is_not_deadline(projects, timeout):
    source, target = projects
    install(source, definition("child", [{"id": "probe", "type": "boundary-probe"}]))
    config = isolated(target, continue_on_error=True)
    if timeout is not None:
        config["execution"]["timeout"] = timeout

    def callback(step_id, label):
        if step_id == "probe":
            raise TimeoutError("controller callback deadline")

    engine = WorkflowEngine(source)
    engine.on_step_start = callback
    with pytest.raises(TimeoutError, match="controller callback deadline"):
        engine.execute(
            definition(
                "parent",
                [config, {"id": "after", "type": "boundary-probe", "effect": "after"}],
            )
        )
    assert not (source / "after").exists()


@pytest.mark.parametrize("unfinished", [False, True])
def test_review_resume_without_installed_implementation(projects, unfinished):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                *(
                    []
                    if unfinished
                    else [{"id": "effect", "type": "boundary-probe", "effect": "once"}]
                ),
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    "verdict_input": "verdict",
                },
                *(
                    [{"id": "effect", "type": "boundary-probe", "effect": "once"}]
                    if unfinished
                    else []
                ),
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    parent = definition(
        "parent",
        [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    paused = WorkflowEngine(source).execute(parent)
    assert paused.status == RunStatus.PAUSED
    package = source / ".specify/workflows/steps/probe"
    moved = source / "removed-probe"
    package.rename(moved)
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    try:
        resumed = WorkflowEngine(source).resume(paused.run_id, {"verdict": "approve"})
    except RemoteWorkflowError as exc:
        resumed = exc
    assert isinstance(resumed, RunState), (
        f"frozen replay rejected before common runner: {resumed}"
    )
    assert resumed.status == (
        RunStatus.FAILED if unfinished else RunStatus.COMPLETED
    ), resumed.error
    if unfinished:
        assert "Unknown step type" in resumed.error
        assert not (target / "once").exists()
        moved.rename(package)
        resumed = WorkflowEngine(source).resume(paused.run_id)
        assert resumed.status == RunStatus.COMPLETED
    assert (target / "once").read_text() == "effect\n"


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX executable fixture; native Windows dispatch requires CI",
)
@pytest.mark.parametrize("kind", ["command", "prompt"])
@pytest.mark.parametrize("capture", [False, True])
def test_review_live_command_prompt_output(
    projects, tmp_path, monkeypatch, kind, capture
):
    import threading

    source, target = projects
    release = tmp_path / "release"
    binary = tmp_path / "bin"
    binary.mkdir()
    agent = binary / "claude"
    agent.write_text(
        f"#!{sys.executable}\n" + "import os, sys, time\nfrom pathlib import Path\n"
        "os.write(1, b'LIVE-review-sentinel\\n')\n"
        + (
            ""
            if capture
            else f"release = Path({str(release)!r})\ndeadline = time.monotonic() + 5\n"
            "while not release.exists():\n"
            "    if time.monotonic() > deadline: sys.exit(3)\n"
            "    time.sleep(.02)\n"
        )
        + "os.write(1, b'x' * 100000)\nos.write(2, b'END-review-sentinel\\n')\n"
    )
    agent.chmod(0o700)
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    received = bytearray()
    live = threading.Event()

    class Sink:
        @property
        def buffer(self):
            return self

        def write(self, data):
            received.extend(data)
            if b"LIVE-review-sentinel\n" in received:
                live.set()
                release.touch()
            return len(data)

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stderr", Sink())
    step = {
        "id": "agent",
        "type": kind,
        "integration": "claude",
        "capture": capture,
        **({"command": "speckit.plan"} if kind == "command" else {"prompt": "fixture"}),
    }
    install(
        source,
        definition(
            "leaf",
            [step],
            outputs={"text": {"value": "{{ steps.agent.output.stdout }}"}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [isolated(target, "leaf")],
            outputs={"text": {"value": "{{ steps.call.output.text }}"}},
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED, state.error
    if capture:
        assert not live.is_set()
        assert (
            state.step_results["call"]["output"]["text"]
            == "LIVE-review-sentinel\n" + "x" * 100000
        )
    else:
        assert live.is_set(), "marker must be relayed before releasing the workload"
        assert (
            bytes(received)
            == b"LIVE-review-sentinel\n" + b"x" * 100000 + b"END-review-sentinel\n"
        )
        assert state.step_results["call"]["output"]["text"] == ""
        assert "review-sentinel" not in (state.runs_dir / "log.jsonl").read_text()
        assert "review-sentinel" not in (state.runs_dir / "state.json").read_text()


@pytest.mark.parametrize("size", [16, 32, 64])
def test_review_transport_lookup_operation_bound(projects, monkeypatch, size):
    import inspect
    import yaml
    from specify_cli.workflows import _execution, _subprocess

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "batch",
                    "type": "fan-out",
                    "items": list(range(size)),
                    "max_concurrency": 2,
                    "step": {"id": "same", "type": "boundary-probe"},
                }
            ],
        ),
    )
    counts = {"visits": 0, "parses": 0}
    make_occurrence = _execution.Occurrence
    parse = yaml.safe_load

    def occurrence(*args, **kwargs):
        counts["visits"] += 1
        return make_occurrence(*args, **kwargs)

    def load(value):
        frame = inspect.currentframe().f_back
        if (
            frame.f_code.co_filename == _subprocess.__file__
            and frame.f_code.co_name == "parsed"
            or frame.f_code.co_name == "child_steps"
            and frame.f_back.f_code.co_filename == _subprocess.__file__
        ):
            counts["parses"] += 1
        return parse(value)

    monkeypatch.setattr(_execution, "Occurrence", occurrence)
    monkeypatch.setattr(yaml, "safe_load", load)
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED, state.error
    print(f"Transport operations N={size}: {counts}")
    assert counts["visits"] <= 80 * size
    assert counts["parses"] <= 2


@pytest.mark.parametrize("broken", [False, True])
def test_review_relay_failure_is_bounded_and_explicit(projects, monkeypatch, broken):
    import threading
    import time
    from specify_cli.workflows._subprocess import ProtocolError

    source, target = projects
    install(
        source,
        definition("child", [{"id": "flood", "type": "boundary-probe", "emit": True}]),
    )
    release = threading.Event()

    class Sink:
        def write(self, data):
            if broken:
                raise BrokenPipeError("fixture sink broke")
            release.wait(10)
            return len(data)

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stderr", Sink())
    config = isolated(target, continue_on_error=True)
    config["execution"]["timeout"] = 30
    started = time.monotonic()
    try:
        with pytest.raises(ProtocolError, match="relay failed|teardown unfinished"):
            WorkflowEngine(source).execute(
                definition(
                    "parent",
                    [
                        config,
                        {
                            "id": "after",
                            "type": "boundary-probe",
                            "effect": "forbidden",
                        },
                    ],
                )
            )
        assert time.monotonic() - started < 8
        assert not (source / "forbidden").exists()
    finally:
        release.set()


def test_review_legacy_isolated_load_promotes_without_writing(projects, monkeypatch):
    from specify_cli.workflows._execution import validate_execution

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    "verdict_input": "verdict",
                }
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    assert data["execution"]["version"] == 3
    data["execution"]["version"] = 2
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    loaded = RunState.load(state.run_id, source)
    assert loaded.execution["version"] == 3
    assert path.read_bytes() == before
    for version in [1, 4, True, "3"]:
        bad = deepcopy(loaded.execution)
        bad["version"] = version
        with pytest.raises(ValueError, match="version"):
            validate_execution(bad)
    resumed = WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED
    assert json.loads(path.read_text())["execution"]["version"] == 3


@pytest.mark.parametrize("mode", [None, {"mode": "in-process"}])
def test_review_default_persistence_stays_v2(projects, monkeypatch, mode):
    source, target = projects
    install(source, definition("child", [{"id": "effect", "type": "boundary-probe"}]))
    config = call("child", **({} if mode is None else {"execution": mode}))
    snapshots = []
    original = RunState.save

    def save(state):
        original(state)
        snapshots.append(json.loads((state.runs_dir / "state.json").read_text()))

    monkeypatch.setattr(RunState, "save", save)
    state = WorkflowEngine(source).execute(definition("parent", [config]))
    assert state.status == RunStatus.COMPLETED
    assert "execution" not in snapshots[0]
    assert all(s["execution"]["version"] == 2 for s in snapshots[1:])
    assert state.execution["version"] == 2
    assert RunState.load(state.run_id, source).execution["version"] == 2


@pytest.mark.parametrize(
    "verdict,rejection,outcome",
    [
        ("approve", "abort", RunStatus.COMPLETED),
        ("reject", "abort", RunStatus.ABORTED),
        ("reject", "skip", RunStatus.COMPLETED),
        ("invalid", "abort", RunStatus.FAILED),
    ],
)
def test_review_mapped_gate_decisions(projects, verdict, rejection, outcome):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "gate",
                    "type": "gate",
                    "message": "Review",
                    "verdict_input": "verdict",
                    "on_reject": rejection,
                },
                {"id": "after", "type": "boundary-probe", "effect": "after"},
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": verdict}},
        )
    )
    assert state.status == outcome, state.error
    assert (target / "after").exists() == (outcome == RunStatus.COMPLETED)


def test_review_dynamic_gate_without_mapping_fails(projects):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "expand",
                    "type": "boundary-probe",
                    "next_steps": [{"id": "gate", "type": "gate", "message": "Review"}],
                }
            ],
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.FAILED
    assert "isolated gate" in state.error and "verdict" in state.error


def test_review_worker_indexes_new_iterations_and_bindings(projects):
    from specify_cli.workflows._subprocess import (
        StructuralLookup,
        checked_input_update,
        ProtocolError,
    )
    from specify_cli.workflows._execution import Occurrence
    from specify_cli.workflows.base import StepContext

    source, target = projects
    install(
        source,
        definition(
            "leaf", [{"id": "same", "type": "boundary-probe", "effect": "iterate"}]
        ),
    )
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "batch",
                    "type": "fan-out",
                    "items": [0, 1],
                    "max_concurrency": 2,
                    "step": {
                        "id": "same",
                        "type": "while",
                        "condition": True,
                        "max_iterations": 3,
                        "steps": [call("leaf")],
                    },
                }
            ],
        ),
    )
    parent = definition("parent", [isolated(target)])
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.COMPLETED, state.error
    assert (target / "iterate").read_text() == "effect\n" * 6
    boundary = Occurrence(
        parent.steps[0],
        state.execution["sequence"]["nodes"][0],
        StepContext(),
        ("parent",),
        (0,),
        False,
        "call",
    )
    lookup = StructuralLookup(boundary)
    owners = []
    for item in [0, 1]:
        for iteration in [0, 2]:
            position = [0, 0, item, 0, iteration, 0, 0, 0]
            local, owner = lookup.resolve(position)
            assert local.config["id"] == "same"
            assert owner["workflow"] == "leaf"
            assert local.ancestry == ("parent", "child", "leaf")
            assert local.path == (
                0,
                "workflow",
                0,
                "item",
                item,
                0,
                iteration,
                0,
                "workflow",
                0,
            )
            assert checked_input_update(
                boundary, position, {"item": item}, resolved=(local, owner)
            ) == (owner, {"item": item})
            owners.append(owner)
    assert len({id(owner) for owner in owners}) == 4
    for position in [
        [0],
        [0, -1],
        [0, True],
        [1, 0],
        [0, 3],
        [0, 0, 2, 0],
        [0, 0, 0, 0, 3, 0],
    ]:
        with pytest.raises(ProtocolError):
            lookup.resolve(position)


def test_review_removed_expansion_replays_nested_saved_children(projects):
    source, target = projects
    install(
        source,
        definition(
            "leaf",
            [
                {
                    "id": "expand",
                    "type": "boundary-probe",
                    "effect": "once",
                    "next_steps": [
                        {
                            "id": "gate",
                            "type": "gate",
                            "message": "Review",
                            "verdict_input": "verdict",
                        },
                        {
                            "id": "after",
                            "type": "shell",
                            "run": "echo downstream > after",
                        },
                    ],
                }
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [call("leaf", input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    parent = definition(
        "parent",
        [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    paused = WorkflowEngine(source).execute(parent)
    assert paused.status == RunStatus.PAUSED
    (source / ".specify/workflows/steps/probe").rename(source / "removed-probe")
    resumed = WorkflowEngine(source).resume(paused.run_id, {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    assert (target / "once").read_text() == "effect\n"
    assert (target / "after").read_text().strip() == "downstream"


def test_review_default_opaque_configuration_is_not_execution_source(projects):
    source, target = projects
    opaque = {
        "id": "ok",
        "type": "boundary-probe",
        "source": "[not YAML",
        "definition": "[also not YAML",
        "input": {"type": "workflow", "execution": {"mode": "subprocess"}},
    }
    state = WorkflowEngine(source).execute(definition("parent", [opaque]))
    assert state.status == RunStatus.COMPLETED
    assert state.execution["version"] == 2
    assert RunState.load(state.run_id, source).execution["version"] == 2
