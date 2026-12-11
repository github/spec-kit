"""Transport parsing, durable scope validation and real hostile worker peers."""

from copy import deepcopy
import json
import os
from pathlib import Path
import struct
import sys

import pytest

from specify_cli.workflows._subprocess import (
    Channel,
    ProtocolError,
    decode,
    encode,
    envelope,
)
from specify_cli.workflows._execution import check_sequence, validate_execution
from tests.workflows.test_composition_execution import definition, install
from tests.workflows.subprocess_support import isolated, symlink_or_skip, lifecycle_gate
from specify_cli.workflows.engine import WorkflowEngine, RunState

IDENTITY = {"run_id": "parent-run", "position": [1, 0, 2], "nonce": "attempt"}


@pytest.mark.parametrize("mutation", ["missing", "extra", None, 0, "true", []])
def test_child_continuation_frame_validated_before_plugins(projects, monkeypatch, mutation):
    from specify_cli.workflows import _subprocess
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = projects
    install(source, definition("child", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]))
    marker = target / "plugin-imported"
    package = source / ".specify/workflows/steps/probe/__init__.py"
    package.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + package.read_text())
    send = _subprocess.Channel.send

    def corrupt(channel, message, *args, **kwargs):
        if message["kind"] == "start":
            message = deepcopy(message)
            payload = message["payload"]
            if mutation == "missing":
                payload.pop("continuing", None)
            elif mutation == "extra":
                payload["unexpected"] = True
            else:
                payload["continuing"] = mutation
        return send(channel, message, *args, **kwargs)

    monkeypatch.setattr(_subprocess.Channel, "send", corrupt)
    with pytest.raises(RemoteWorkflowError, match="Invalid start payload"):
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert not marker.exists()
    assert not (target / "forbidden").exists()


def test_bootstrap_adjacent_helper_has_private_relative_imports(tmp_path, monkeypatch):
    from specify_cli.workflows import _subprocess_bootstrap as bootstrap

    package = tmp_path / "selected"
    (package / "workflows").mkdir(parents=True)
    (package / "_file_handles.py").write_text("from ._windows_abi import VALUE\n")
    (package / "_windows_abi.py").write_text("VALUE = 'adjacent ABI'\n")
    (package / "__init__.py").write_text("raise AssertionError('application initialized')\n")
    monkeypatch.setattr(bootstrap, "__file__", str(package / "workflows/bootstrap.py"))
    before = set(sys.modules)
    module = bootstrap._load_handles()
    assert module.VALUE == "adjacent ABI"
    assert module.__package__.startswith("_specify_workflow_native_")
    owned = {n for n in sys.modules if n == module.__package__ or n.startswith(module.__package__ + ".")}
    assert len(owned) == 3
    for name in owned:
        sys.modules.pop(name)
    (package / "_file_handles.py").write_text("from . import _windows_abi\nraise OSError('partial helper')\n")
    with pytest.raises(OSError, match="partial helper"):
        bootstrap._load_handles()
    assert not {n for n in set(sys.modules) - before if n.startswith("_specify_workflow_native_")}


@pytest.mark.skipif(os.name != "nt", reason="Native Windows forced legacy64 standalone handoff")
def test_windows_bootstrap_legacy64_standalone_handoff(tmp_path):
    import subprocess
    from specify_cli import _file_handles as handles
    from specify_cli.workflows import _subprocess_bootstrap as bootstrap

    root = tmp_path.resolve()
    with handles._OwnedDirectory(root) as owner:
        legacy = handles._windows_file_id(owner.handle, kind="legacy64")
        identity = {"platform": "windows", "scheme": "legacy64",
                    "volume": legacy.volume, "file_id": legacy.file_id.hex()}
        handoff = {role: owner.handle for role in ("source", "project")}
        handoff.update({role + "_identity": identity for role in ("source", "project")})
        script = (
            "import runpy,sys; "
            "ns=runpy.run_path(sys.argv[1]); "
            "ns['main'].__globals__['verify_packages']=lambda *a: (_ for _ in ()).throw(RuntimeError('legacy handoff verified')); "
            "sys.argv=sys.argv[1:]; ns['main']()"
        )
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": [owner.handle]}
        os.set_handle_inheritable(owner.handle, True)
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", script,
                 bootstrap.__file__, str(root), "[]", json.dumps(handoff)],
                cwd=root, input=b"", capture_output=True, timeout=10,
                startupinfo=startup,
            )
        finally:
            os.set_handle_inheritable(owner.handle, False)
        assert result.returncode != 0 and b"legacy handoff verified" in result.stderr


def test_large_unicode_lossless_frame():
    message = envelope(
        "start", IDENTITY, value=["中文 ü" * 100000, False, None, 12, {"number": 1.25}]
    )
    framed = encode(message)
    assert struct.unpack("!I", framed[:4])[0] == len(framed) - 4
    assert decode(framed[4:]) == message


@pytest.mark.parametrize(
    "raw",
    [
        b"{}",
        b"[]",
        b"null",
        b"\xff",
        b'{"version":1,"version":1}',
        b'{"a":NaN}',
        b'{"a":Infinity}',
        b'{"a":1e999}',
        b"{} {}",
    ],
)
def test_bad_json_and_envelopes(raw):
    with pytest.raises(ProtocolError):
        decode(raw)


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", True),
        ("version", 2),
        ("kind", "unknown"),
        ("kind", []),
        ("revision", True),
        ("revision", -1),
        ("payload", []),
        ("identity", {}),
        ("identity", {**IDENTITY, "position": [True]}),
    ],
)
def test_strict_envelope_types(field, value):
    message = envelope("ready", IDENTITY)
    message[field] = value
    with pytest.raises(ProtocolError):
        decode(json.dumps(message).encode())


@pytest.mark.parametrize(
    "data",
    [
        struct.pack("!I", 0),
        struct.pack("!I", 16 * 1024 * 1024 + 1),
        b"\x00\x00",
        struct.pack("!I", 10) + b"{}",
    ],
)
def test_pipe_truncation_and_lengths(data):
    read_fd, write_fd = os.pipe()
    unused_read, outgoing_fd = os.pipe()
    with os.fdopen(write_fd, "wb", buffering=0) as writer:
        writer.write(data)
    channel = Channel(
        os.fdopen(read_fd, "rb", buffering=0), os.fdopen(outgoing_fd, "wb", buffering=0)
    )
    try:
        with pytest.raises(ProtocolError):
            channel.receive()
    finally:
        assert channel.close()
        os.close(unused_read)


def test_encode_refuses_loss_and_oversize():
    for value in (object(), (1, 2), float("nan")):
        with pytest.raises(ValueError):
            encode(envelope("start", IDENTITY, value=value))
    with pytest.raises(ProtocolError, match="length"):
        encode(envelope("start", IDENTITY, value="x" * (16 * 1024 * 1024)))


@pytest.mark.parametrize(
    "mode",
    [
        "escape",
        "outer-finish",
        "stale",
        "nonce",
        "unknown-envelope",
        "invalid-fields",
        "forged-progress",
        "final-only",
        "early-outputs",
    ],
)
def test_real_controller_rejects_invalid_peer_without_child_effect(
    projects, monkeypatch, mode
):
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "effect", "type": "boundary-probe", "effect": "effect"}]
        ),
    )
    script = Path(__file__).parent / "fixtures/subprocess/adversary.py"
    monkeypatch.setattr(
        _subprocess,
        "startup_args",
        lambda: [sys.executable, "-I", "-S", "-B", str(script), mode],
    )
    with pytest.raises((ProtocolError, ValueError)):
        WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    run_id = next((source / ".specify/workflows/runs").iterdir()).name
    saved = RunState.load(run_id, source)
    assert saved.execution["sequence"]["nodes"][0]["children"][0]["nodes"] == [
        {"phase": "ready"}
    ]
    assert not (target / "effect").exists()


def test_strict_shared_shapes():
    for value in (
        {"nodes": [], "extra": 1},
        {"nodes": [], "source": ""},
        {"nodes": [], "binding": {}},
    ):
        with pytest.raises(ValueError):
            check_sequence(value, [], shared=True)


def test_persisted_metadata_rejected_before_launch(projects, monkeypatch):
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(
        source,
        definition("child", [{"id": "wait", "type": "gate", "message": "Review"}]),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    tree = deepcopy(state.execution)
    metadata = tree["sequence"]["nodes"][0]["binding"]["execution"]
    for field, value in [
        ("mode", "in-process"),
        ("project_root", "relative"),
        ("timeout", True),
        ("extra", 1),
    ]:
        bad = deepcopy(tree)
        bad["sequence"]["nodes"][0]["binding"]["execution"][field] = value
        with pytest.raises(ValueError):
            validate_execution(bad)
    assert metadata["project_root"] == str(target)
    omitted = deepcopy(tree)
    del omitted["sequence"]["nodes"][0]["binding"]["execution"]
    with pytest.raises(ValueError, match="execution"):
        validate_execution(omitted)
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("must not launch")
    )
    # A frozen root that disappears must fail rather than silently use cwd.
    moved = target.with_name("moved")
    target.rename(moved)
    with pytest.raises(ValueError, match="bound execution root"):
        WorkflowEngine(source).resume(state.run_id)


def test_cancellation_registration_covers_launch(monkeypatch, tmp_path):
    from specify_cli.workflows._subprocess import Supervisor, cancel_workers

    scope = object()
    supervisor = Supervisor(scope)
    with cancel_workers(scope):
        pass
    monkeypatch.setattr(
        "subprocess.Popen",
        lambda *a, **k: pytest.fail("cancelled launch must not spawn"),
    )
    try:
        with pytest.raises(KeyboardInterrupt):
            supervisor.launch([], str(tmp_path), {})
    finally:
        assert supervisor.close()


def test_remote_iteration_cannot_replace_completed_nodes():
    from specify_cli.workflows._execution import Occurrence
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows._subprocess import validate_remote_transition

    child = {
        "nodes": [{"phase": "done", "result": {"status": "completed", "output": {}}}],
        "source": "- id: old",
    }
    node = {"phase": "children", "children": [child]}
    local = Occurrence(
        {"id": "loop", "type": "while"},
        node,
        StepContext(),
        ("root",),
        (),
        False,
        "loop",
    )
    rewritten = deepcopy(child)
    rewritten["nodes"][0]["result"]["output"] = {"changed": True}
    with pytest.raises(ProtocolError, match="rewrites"):
        validate_remote_transition(
            local, "iterate", {"children": [rewritten, {"nodes": [{"phase": "ready"}]}]}
        )


def test_cancellation_during_actual_launch_is_rechecked(monkeypatch, tmp_path):
    from specify_cli.workflows._subprocess import Supervisor
    import subprocess

    supervisor = Supervisor(object())
    original = subprocess.Popen

    def spawn(*args, **kwargs):
        process = original(*args, **kwargs)
        supervisor.cancel()  # Registration exists, but proc assignment has not happened.
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    try:
        with pytest.raises(KeyboardInterrupt):
            supervisor.launch(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    "import sys; sys.stdin.read()",
                ],
                str(tmp_path),
                os.environ.copy(),
            )
    finally:
        assert supervisor.close(cancel=True)
    assert supervisor.proc.poll() is not None


def test_package_identity_uses_directories_even_with_shared_initializer(
    tmp_path, monkeypatch
):
    import importlib.machinery
    from types import ModuleType
    from specify_cli.workflows._subprocess_bootstrap import verify_packages
    import specify_cli

    package = Path(specify_cli.__file__).parent
    other = tmp_path / "other-package"
    other.mkdir()
    initializer = other / "__init__.py"
    symlink_or_skip(initializer, package / "__init__.py")
    module = ModuleType("specify_cli.forged")
    module.__file__ = str(initializer)
    module.__path__ = [str(other)]
    module.__spec__ = importlib.machinery.ModuleSpec(
        "specify_cli.forged", loader=None, origin=str(initializer), is_package=True
    )
    module.__spec__.has_location = True
    module.__spec__.submodule_search_locations = [str(other)]
    monkeypatch.setitem(sys.modules, "specify_cli.forged", module)
    with pytest.raises((RuntimeError, OSError)):
        verify_packages(package)


@pytest.mark.parametrize("failure", [False, True])
def test_real_bootstrap_isolates_noisy_package_import_before_application(
    tmp_path, failure
):
    import subprocess
    import specify_cli

    bootstrap = Path(specify_cli.__file__).parent / "workflows/_subprocess_bootstrap.py"
    source = tmp_path / "source"
    package = source / "specify_cli"
    workflows = package / "workflows"
    workflows.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "import os, sys\n"
        "assert sys.stdin.read() == ''\n"
        "assert 'specify_cli._file_handles' not in sys.modules\n"
        "print('python-startup-noise')\n"
        "os.write(1, b'native-startup-noise\\n')\n"
        + ("raise RuntimeError('startup sentinel')\n" if failure else "")
    )
    (workflows / "__init__.py").write_text("")
    (workflows / "_subprocess.py").write_text("")
    (workflows / "_subprocess_worker.py").write_text(
        "import os, sys\n"
        "def run(incoming, outgoing, verify, *, handoff=None):\n"
        "    verify()\n"
        "    assert incoming.read() == b'controller'\n"
        "    assert sys.stdin.read() == ''\n"
        "    assert not os.get_inheritable(incoming.fileno())\n"
        "    assert not os.get_inheritable(outgoing.fileno())\n"
        "    outgoing.write(b'CONTROL')\n"
    )
    # Neither the supplied application tree nor cwd may supply the native helper.
    for parent in (package, tmp_path):
        (parent / "_file_handles.py").write_text(
            "raise AssertionError('untrusted helper')\n"
        )
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(bootstrap), str(source), "[]"],
        cwd=tmp_path,
        env=env,
        input=b"controller",
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == (1 if failure else 0), result.stderr.decode(
        errors="replace"
    )
    assert result.stdout == (b"" if failure else b"CONTROL")
    assert (
        b"python-startup-noise" in result.stderr
        and b"native-startup-noise" in result.stderr
    )
    assert b"untrusted helper" not in result.stderr
    if failure:
        assert b"startup sentinel" in result.stderr


def test_bootstrap_adjacent_helper_requires_absolute_location_and_cleans_failed_import(
    tmp_path, monkeypatch
):
    from specify_cli.workflows import _subprocess_bootstrap as bootstrap

    monkeypatch.setattr(bootstrap, "__file__", "relative.py")
    with pytest.raises(RuntimeError, match="absolute"):
        bootstrap._load_handles()
    selected = tmp_path / "selected"
    (selected / "workflows").mkdir(parents=True)
    (selected / "_file_handles.py").write_text(
        "raise RuntimeError('helper setup failure')\n"
    )
    monkeypatch.setattr(
        bootstrap, "__file__", str(selected / "workflows/_subprocess_bootstrap.py")
    )
    with pytest.raises(RuntimeError, match="helper setup failure"):
        bootstrap._load_handles()
    assert "_specify_workflow_file_handles" not in sys.modules


def test_package_identity_accepts_os_directory_alias_and_preserves_errors(
    tmp_path, monkeypatch
):
    from specify_cli.workflows._subprocess_bootstrap import verify_packages
    from specify_cli import _file_handles
    import specify_cli

    alias = tmp_path / "package-alias"
    symlink_or_skip(
        alias, Path(specify_cli.__file__).parent, directory=True
    )
    verify_packages(alias)

    def denied(*args):
        raise PermissionError("identity probe denied")

    monkeypatch.setattr(_file_handles, "same_installation_directory", denied)
    with pytest.raises(PermissionError, match="identity probe denied"):
        verify_packages(alias)


def test_review_bootstrap_stdlib_precedes_dependencies(tmp_path):
    import subprocess
    import specify_cli

    bootstrap = Path(specify_cli.__file__).parent / "workflows/_subprocess_bootstrap.py"
    source = tmp_path / "selected"
    dependency = tmp_path / "dependencies"
    package = source / "specify_cli"
    workflows = package / "workflows"
    workflows.mkdir(parents=True)
    dependency.mkdir()
    (package / "__init__.py").write_text("")
    (workflows / "__init__.py").write_text("")
    (workflows / "_subprocess.py").write_text("")
    (dependency / "fractions.py").write_text(
        "raise RuntimeError('dependency backport selected')\n"
    )
    alternate = dependency / "specify_cli"
    alternate.mkdir()
    (alternate / "__init__.py").write_text(
        "raise RuntimeError('alternate Specify selected')\n"
    )
    (dependency / "legitimate.py").write_text("VALUE = 42\n")
    (workflows / "_subprocess_worker.py").write_text(
        "import sys\n"
        "assert 'fractions' not in sys.modules, 'lazy-import control'\n"
        "import fractions, legitimate\n"
        "assert fractions.Fraction(1, 2).denominator == 2 and legitimate.VALUE == 42\n"
        "def run(incoming, outgoing, verify, *, handoff=None):\n"
        "    verify()\n"
        "    outgoing.write(b'STDLIB-OK')\n"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(bootstrap),
            str(source),
            json.dumps([str(dependency)]),
        ],
        input=b"",
        capture_output=True,
        timeout=15,
    )
    assert b"lazy-import control" not in result.stderr
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout == b"STDLIB-OK"


@pytest.mark.parametrize(
    "mutation", ["node-extra", "binding-extra", "relative-workflow-dir"]
)
def test_review_checkpoint_guard_mutations(projects, monkeypatch, mutation):
    from specify_cli.workflows import _subprocess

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
    parent = definition(
        "parent",
        [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status.value == "paused"
    validate_execution(deepcopy(state.execution))
    assert RunState.load(state.run_id, source).execution == state.execution
    bad = deepcopy(state.execution)
    node = bad["sequence"]["nodes"][0]
    if mutation == "node-extra":
        node["extra"] = 1
    elif mutation == "binding-extra":
        node["binding"]["extra"] = 1
    else:
        node["binding"]["workflow_dir"] = "relative"
    with pytest.raises(ValueError):
        validate_execution(bad)
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"] = bad
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    monkeypatch.setattr(
        _subprocess.Supervisor,
        "launch",
        lambda *a: pytest.fail("must reject before launch"),
    )
    with pytest.raises(ValueError):
        RunState.load(state.run_id, source)
    with pytest.raises(ValueError):
        WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "mode", ["boundary-inputs", "child-inputs", "rebind-definition", "rebind-root"]
)
def test_review_private_inputs_and_rebind_guard(projects, monkeypatch, tmp_path, mode):
    from specify_cli.workflows import _subprocess
    from specify_cli.workflows._execution import Occurrence
    from specify_cli.workflows.base import StepContext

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
                },
                {"id": "after", "type": "boundary-probe", "effect": "forbidden"},
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    install(
        source,
        definition(
            "child",
            [isolated(target, "leaf", input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )
    parent = definition(
        "parent",
        [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status.value == "paused"
    before = deepcopy(state.execution["sequence"]["nodes"][0])
    local = Occurrence(
        parent.steps[0], before, StepContext(), ("parent",), (0,), False, "call"
    )
    assert _subprocess.checked_input_update(local, [], None) is None
    owner, inputs = _subprocess.checked_input_update(local, [0, 0], {"verdict": ""})
    assert owner is before["binding"] and inputs == {"verdict": ""}
    nested = dict(_subprocess.structural_occurrences(local))[(0, 0)]
    _subprocess.validate_remote_transition(
        nested,
        "rebind",
        {"binding": {**nested.node["binding"], "inputs": {"verdict": "approve"}}},
    )
    if mode == "boundary-inputs":
        with pytest.raises(ProtocolError, match="outside"):
            _subprocess.checked_input_update(local, [], {})
    elif mode == "child-inputs":
        with pytest.raises(ProtocolError, match="private"):
            _subprocess.checked_input_update(local, [0, 0], [])
    else:
        proposed = deepcopy(nested.node["binding"])
        if mode == "rebind-definition":
            proposed["definition"] += "\n# altered\n"
        else:
            proposed["execution"]["project_root"] += "-altered"
        with pytest.raises(ProtocolError, match="frozen"):
            _subprocess.validate_remote_transition(
                nested, "rebind", {"binding": proposed}
            )
    ack = tmp_path / "invalid-ack"
    script = Path(__file__).parent / "fixtures/subprocess/adversary.py"
    monkeypatch.setattr(
        _subprocess,
        "startup_args",
        lambda: [sys.executable, "-I", "-S", "-B", str(script), mode, str(ack)],
    )
    with pytest.raises((ProtocolError, ValueError)):
        WorkflowEngine(source).resume(state.run_id)
    saved = RunState.load(state.run_id, source).execution["sequence"]["nodes"][0]
    assert saved["binding"] == before["binding"]
    assert saved["children"] == before["children"]
    assert not ack.exists() and not (target / "forbidden").exists()


def test_review_frozen_validation_keeps_available_config_and_metadata_checks():
    from specify_cli.workflows.engine import validate_workflow

    missing = definition("saved", [{"id": "removed", "type": "removed-implementation"}])
    assert validate_workflow(missing)
    assert validate_workflow(missing, _allow_missing_steps=True) == []
    for steps in [
        [
            {
                "id": "removed",
                "type": "removed-implementation",
                "continue_on_error": "true",
            }
        ],
        [{"id": "available", "type": "gate", "message": "Review", "options": []}],
        [{"id": "nonstring", "type": []}],
    ]:
        assert validate_workflow(definition("saved", steps), _allow_missing_steps=True)
    bad_header = definition(
        "Invalid ID", [{"id": "removed", "type": "removed-implementation"}]
    )
    assert validate_workflow(bad_header, _allow_missing_steps=True)


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX descriptor exchange; native Windows uses independent CRT handles",
)
def test_lifecycle_a2_cancellation_cannot_reuse_writer_fd(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from specify_cli.workflows._subprocess import Supervisor

    read_in, write_in = os.pipe()
    read_out, write_out = os.pipe()
    incoming = os.fdopen(read_in, "rb", buffering=0)
    outgoing = os.fdopen(write_out, "wb", buffering=0)
    acquired, release = threading.Event(), threading.Event()
    saved_write = os.write
    held = []
    errors = []

    def write(fd, data):
        if threading.current_thread().name == "lifecycle-send":
            return saved_write(fd, data)
        if not acquired.is_set():
            held.append(fd)
            acquired.set()
            assert release.wait(10)
        return saved_write(fd, data)

    monkeypatch.setattr(os, "write", write)
    supervisor = Supervisor(object())
    channel = Channel(incoming, outgoing)
    supervisor.channel = channel
    supervisor.proc = SimpleNamespace(stdin=outgoing)

    def send():
        try:
            channel.send(envelope("ready", IDENTITY))
        except (EOFError, ProtocolError) as exc:
            errors.append(exc)

    sender = threading.Thread(target=send, name="lifecycle-send")
    sender.start()
    sentinel = None
    try:
        assert acquired.wait(10)
        supervisor.cancel()
        # Reuse the old numeric fd only if cancellation actually released it.
        try:
            os.fstat(held[0])
        except OSError:
            sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
            if sentinel != held[0]:
                os.dup2(sentinel, held[0])
        release.set()
        sender.join(5)
        channel.close()
        if sentinel is not None:
            assert (tmp_path / "sentinel").read_bytes() == b"", (
                "control frame reached an unrelated file"
            )
        assert not sender.is_alive()
    finally:
        release.set()
        sender.join(5)
        channel.close()
        supervisor.proc = None
        supervisor.close()
        os.close(write_in)
        os.close(read_out)
        if sentinel is not None:
            if sentinel != held[0]:
                os.close(held[0])
            os.close(sentinel)


@pytest.mark.parametrize(
    "operation,children,mutation",
    [
        (operation, children, mutation)
        for operation in ("bind", "expand")
        for children in ("omitted", "empty", "replacement")
        for mutation in (
            ("definition", "root", "identity") if operation == "bind" else ("template",)
        )
    ],
)
def test_lifecycle_a4_hostile_reattachment(
    projects, monkeypatch, tmp_path, children, operation, mutation
):
    from specify_cli.workflows import _subprocess

    source, target = projects
    if operation == "bind":
        install(
            source,
            definition(
                "leaf",
                [lifecycle_gate()],
                inputs={"verdict": {"type": "string", "default": ""}},
            ),
        )
        steps = [isolated(target, "leaf", input={"verdict": "{{ inputs.verdict }}"})]
    else:
        steps = [
            {
                "id": "batch",
                "type": "fan-out",
                "items": [1],
                "step": {"id": "item", "type": "boundary-probe", "status": "paused"},
            }
        ]
    install(
        source,
        definition(
            "child", steps, inputs={"verdict": {"type": "string", "default": ""}}
        ),
    )
    parent = definition(
        "parent",
        [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status.value == "paused", state.error
    before = deepcopy(state.execution["sequence"]["nodes"][0])
    ack = tmp_path / "invalid-ack"
    script = Path(__file__).parent / "fixtures/subprocess/adversary.py"
    monkeypatch.setattr(
        _subprocess,
        "startup_args",
        lambda: [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(script),
            f"reattach-{operation}-{children}-{mutation}",
            str(ack),
        ],
    )
    with pytest.raises((ProtocolError, ValueError)):
        WorkflowEngine(source).resume(state.run_id)
    saved = RunState.load(state.run_id, source).execution["sequence"]["nodes"][0]
    assert not ack.exists(), "hostile transition was acknowledged"
    assert saved["binding"] == before["binding"]
    if operation == "bind":
        assert saved["children"] == before["children"]
    else:
        old = before["children"][0]["nodes"][0]
        new = saved["children"][0]["nodes"][0]
        assert new["template"] == old["template"]
        assert new["children"] == old["children"]


@pytest.mark.parametrize("after_start", [False, True])
@pytest.mark.parametrize("which", [1, 2])
def test_lifecycle_a2_partial_thread_start_has_one_closer(
    tmp_path, monkeypatch, after_start, which
):
    import threading
    import time
    from specify_cli import _file_handles

    read_in, write_in = os.pipe()
    read_out, write_out = os.pipe()
    incoming, outgoing = (
        os.fdopen(read_in, "rb", buffering=0),
        os.fdopen(write_out, "wb", buffering=0),
    )
    duplicate = _file_handles._duplicate_pipe
    start = threading.Thread.start
    streams, threads = [], []

    def copy(stream, mode):
        result = duplicate(stream, mode)
        streams.append(result)
        return result

    def fail(thread):
        threads.append(thread)
        if len(threads) == which:
            if after_start:
                start(thread)
            raise RuntimeError("fixture thread construction")
        start(thread)

    monkeypatch.setattr(_file_handles, "_duplicate_pipe", copy)
    monkeypatch.setattr(threading.Thread, "start", fail)
    try:
        with pytest.raises(RuntimeError, match="fixture thread construction"):
            Channel(incoming, outgoing)
        for thread in threads:
            if thread.ident is not None:
                thread.join(2)
                assert not thread.is_alive()
        assert incoming.closed and outgoing.closed
        assert all(stream.closed for stream in streams)
        sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            time.sleep(0.05)
            os.write(sentinel, b"safe")
            assert (tmp_path / "sentinel").read_bytes() == b"safe"
        finally:
            os.close(sentinel)
    finally:
        os.close(write_in)
        os.close(read_out)


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX nonblocking pipe fill; native Windows backpressure remains separate",
)
def test_lifecycle_a2_full_pipe_cancel_unwinds_owned_writer(tmp_path, monkeypatch):
    import threading
    import time
    from specify_cli.workflows._subprocess import Supervisor

    supervisor = Supervisor(object())
    entered = threading.Event()
    errors = []
    try:
        supervisor.launch(
            [sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(30)"],
            str(tmp_path),
            os.environ.copy(),
        )

        fd = supervisor.channel.outgoing.fileno()
        write = os.write
        os.set_blocking(fd, False)
        try:
            while True:
                write(fd, b"x" * 65536)
        except BlockingIOError:
            pass
        finally:
            os.set_blocking(fd, True)

        def blocked_write(number, data):
            if number == fd:
                entered.set()
            return write(number, data)

        monkeypatch.setattr(os, "write", blocked_write)

        def send():
            try:
                supervisor.channel.send(
                    envelope("start", IDENTITY, value="x" * 1_000_000)
                )
            except (ProtocolError, EOFError) as exc:
                errors.append(exc)

        thread = threading.Thread(target=send)
        thread.start()
        assert entered.wait(2)
        started = time.monotonic()
        supervisor.cancel()
        os.fstat(fd)  # The blocked writer still owns a valid descriptor.
        supervisor.close(cancel=True)
        thread.join(2)
        assert not thread.is_alive()
        assert not supervisor.channel.write_thread.is_alive()
        assert time.monotonic() - started < 8
    finally:
        if not supervisor.closed:
            supervisor.close(cancel=True)


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX waitid identity; Windows retains native process/job handles",
)
def test_lifecycle_a3_signals_end_before_reap(tmp_path, monkeypatch):
    import time
    from specify_cli.workflows._subprocess import Supervisor

    supervisor = Supervisor(object())
    original = os.killpg
    signals = []

    def signal_group(pid, sig):
        assert supervisor.proc.returncode is None, "group signal after leader reap"
        signals.append((pid, sig))
        return original(pid, sig)

    monkeypatch.setattr(os, "killpg", signal_group)
    try:
        supervisor.launch(
            [sys.executable, "-I", "-S", "-B", "-c", "pass"],
            str(tmp_path),
            os.environ.copy(),
        )
        assert supervisor.wait_exit(time.monotonic() + 5) == 0
        assert supervisor.proc.returncode is None
        supervisor.kill()
        supervisor.close()
        assert supervisor.proc.returncode == 0
        before = list(signals)
        supervisor.kill()
        assert signals == before
    finally:
        if not supervisor.closed:
            supervisor.close(cancel=True)


@pytest.mark.parametrize("size", [0, 3])
def test_lifecycle_a2_short_and_no_progress_writes(tmp_path, monkeypatch, size):
    read_in, write_in = os.pipe()
    read_out, write_out = os.pipe()
    channel = Channel(
        os.fdopen(read_in, "rb", buffering=0), os.fdopen(write_out, "wb", buffering=0)
    )
    write = os.write
    data = bytearray()

    def short(fd, value):
        if fd == channel.outgoing.fileno():
            if not size:
                return 0
            chunk = value[:size]
            data.extend(chunk)
            return write(fd, chunk)
        return write(fd, value)

    monkeypatch.setattr(os, "write", short)
    try:
        message = envelope("ready", IDENTITY)
        if size:
            channel.send(message)
            assert bytes(data) == encode(message)
        else:
            with pytest.raises(ProtocolError, match="no progress"):
                channel.send(message)
    finally:
        channel.close()
        os.close(write_in)
        os.close(read_out)


@pytest.mark.parametrize("which", [1, 2, 3])
def test_lifecycle_partial_pipe_acquisition_terminates_process(
    tmp_path, monkeypatch, which
):
    from specify_cli import _file_handles
    from specify_cli.workflows._subprocess import Supervisor

    supervisor = Supervisor(object())
    original = _file_handles._duplicate_pipe
    streams = []
    calls = []

    def duplicate(stream, mode):
        calls.append(mode)
        if len(calls) == which:
            raise OSError("fixture pipe acquisition")
        result = original(stream, mode)
        streams.append(result)
        return result

    monkeypatch.setattr(_file_handles, "_duplicate_pipe", duplicate)
    try:
        with pytest.raises(OSError, match="fixture pipe acquisition"):
            supervisor.launch(
                [sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(30)"],
                str(tmp_path),
                os.environ.copy(),
            )
    finally:
        supervisor.close(cancel=True)
    assert supervisor.proc.returncode is not None
    assert all(stream.closed for stream in streams)
    assert all(
        pipe.closed
        for pipe in (
            supervisor.proc.stdin,
            supervisor.proc.stdout,
            supervisor.proc.stderr,
        )
    )


@pytest.mark.parametrize("role", ["source", "project", "omitted"])
def test_lifecycle_remote_first_bind_parent_checks_identity(
    projects, monkeypatch, tmp_path, role
):
    import yaml
    from specify_cli.workflows import _subprocess

    source, target = projects
    leaf = definition(
        "leaf", [{"id": "forbidden", "type": "boundary-probe", "effect": "forbidden"}]
    )
    install(source, leaf)
    install(
        source,
        definition(
            "child",
            [lifecycle_gate(), isolated(target, "leaf")],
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
    assert state.status.value == "paused"
    before = deepcopy(state.execution["sequence"]["nodes"][0])
    metadata = deepcopy(before["binding"]["execution"])
    if role != "omitted":
        identity = metadata[role + "_identity"]
        if identity["platform"] == "posix":
            identity["inode"] += 1
        else:
            identity["file_id"] = "01" * (16 if identity["scheme"] == "fileid128" else 8)
    changes = {
        "binding": {
            "workflow": "leaf",
            "definition": yaml.safe_dump(leaf.data),
            "inputs": {},
            "workflow_dir": None,
            "execution": metadata,
        },
        "children": [{"nodes": [{"phase": "ready"}]}],
    }
    if role == "omitted":
        changes["binding"].pop("execution")
    ack = tmp_path / "invalid-ack"
    script = Path(__file__).parent / "fixtures/subprocess/adversary.py"
    monkeypatch.setattr(
        _subprocess,
        "startup_args",
        lambda: [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(script),
            "first-bind-forged",
            str(ack),
            json.dumps(changes),
        ],
    )
    with pytest.raises((ValueError, ProtocolError), match="identity|root|execution"):
        WorkflowEngine(source).resume(state.run_id)
    saved = RunState.load(state.run_id, source).execution["sequence"]["nodes"][0]
    assert not ack.exists() and not (target / "forbidden").exists()
    assert (
        saved["binding"] == before["binding"]
        and saved["children"] == before["children"]
    )


@pytest.mark.parametrize('status', ['failed', 'paused'])
@pytest.mark.parametrize('continue_on_error', [False, True])
def test_review9_terminal_result_requires_durable_frontier(projects, monkeypatch, status, continue_on_error):
    from specify_cli.workflows import _subprocess
    source, target = projects
    install(source, definition('child', [{'id': 'effect', 'type': 'boundary-probe', 'effect': 'must-run'}]))
    script = Path(__file__).parent / 'fixtures/subprocess/adversary.py'
    monkeypatch.setattr(_subprocess, 'startup_args', lambda: [sys.executable, '-I', '-S', '-B', str(script), 'forged-' + status])
    with pytest.raises(ProtocolError, match='durable progress'):
        WorkflowEngine(source).execute(definition('parent', [isolated(target, continue_on_error=continue_on_error)]))
    assert not (target / 'must-run').exists()


@pytest.mark.skipif(os.name == 'nt', reason='POSIX control-writer inheritance via fork')
@pytest.mark.parametrize('mode', ['finalize-no-result', 'result-no-eof'])
def test_review9_no_timeout_finalization_is_bounded(projects, monkeypatch, mode):
    import time
    from specify_cli.workflows import _subprocess
    source, target = projects
    install(source, definition('child', [{'id': 'effect', 'type': 'boundary-probe'}]))
    script = Path(__file__).parent / 'fixtures/subprocess/adversary.py'
    monkeypatch.setattr(_subprocess, 'startup_args', lambda: [sys.executable, '-I', '-S', '-B', str(script), mode])
    started = time.monotonic()
    with pytest.raises(ProtocolError, match='finalization deadline'):
        WorkflowEngine(source).execute(definition('parent', [isolated(target)]))
    assert time.monotonic() - started < 8


@pytest.mark.parametrize("observation", [True, False, OSError("unobservable"), ValueError("malformed")])
@pytest.mark.parametrize("drained", [False, True])
def test_round2_supervisor_observation_controls_cleanup(monkeypatch, observation, drained):
    from types import SimpleNamespace
    from specify_cli.workflows import _subprocess as worker
    from specify_cli.workflows import _subprocess_processes as processes

    supervisor = worker.Supervisor(object())
    events = []
    supervisor.job = 42
    supervisor.drained = drained
    supervisor.launch_roots.callback(lambda: events.append("roots-closed"))
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: 0))

    def terminate(job, code):
        assert not supervisor.closed
        assert job == 42
        events.append("kill")

    def wait(timeout):
        assert supervisor.closed
        assert 0 <= timeout <= 5
        events.append("reap")

    def observe(group, job, deadline):
        assert (group, job, deadline) == (321, 42, 4)
        if isinstance(observation, Exception):
            raise observation
        return observation

    def close_channel(*, deadline):
        assert 0 <= deadline <= 5
        events.append("channel-closed")
        return True

    def join(timeout):
        assert 0 <= timeout <= 1
        events.append("drain")

    supervisor.proc = SimpleNamespace(pid=321, wait=wait, stdin=None, stdout=None, stderr=None)
    supervisor.channel = SimpleNamespace(close=close_channel)
    supervisor.reader = SimpleNamespace(join=join, is_alive=lambda: False)
    monkeypatch.setattr(supervisor, "wait_exit", lambda deadline: 0)
    monkeypatch.setattr(processes, "quiescent", observe)
    monkeypatch.setattr(worker._capture, "_windows", lambda: SimpleNamespace(
        TerminateJobObject=terminate, CloseHandle=lambda job: events.append("job-closed"),
    ))
    assert supervisor.close() is (observation is True and drained)
    assert supervisor.closed and supervisor.job is None and supervisor.reader_stop.is_set()
    assert supervisor.scope not in worker._active
    assert events.count("channel-closed") == 2
    assert events[-2:] == ["job-closed", "roots-closed"]
    assert events.index("kill") < events.index("reap")
    before = list(events)
    supervisor.kill()
    assert events == before
