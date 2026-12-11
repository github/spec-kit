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
from tests.workflows.test_composition_execution import definition, install, call

from tests.workflows.subprocess_support import (
    isolated, symlink_or_skip, lifecycle_gate, lifecycle_child, run_artifacts,
)

FIXTURES = Path(__file__).parent / "fixtures/subprocess"


@pytest.mark.parametrize("invalid", ["none", "structure", "implementation"])
def test_coder44_worker_only_validation(tmp_path, invalid):
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = tmp_path / "source", tmp_path / "execution"
    source.mkdir()
    target.mkdir()
    package = source / ".specify/workflows/steps/worker-only"
    package.mkdir(parents=True)
    (package / "step.yml").write_text(
        "schema_version: '1.0'\nstep:\n  id: worker-only\n  name: Worker Only\n"
        "  version: 1.0.0\n  description: Worker validation fixture\n  type_key: worker-only\n"
        "requires:\n  speckit_version: '>=0.6.0'\n", encoding="utf-8"
    )
    (package / "__init__.py").write_text(f'''
from pathlib import Path
from specify_cli.workflows.base import StepBase, StepResult, StepStatus
assert Path.cwd() == Path({str(target)!r}), 'wrong implementation cwd'
Path('imported').write_text('worker')
class WorkerOnly(StepBase):
    type_key = 'worker-only'
    def validate(self, config):
        return ['worker-invalid'] if config.get('invalid') else []
    def execute(self, config, context):
        Path('effect').write_text('worker')
        return StepResult(StepStatus.COMPLETED)
''', encoding="utf-8")
    assert "worker-only" not in STEP_REGISTRY

    steps = [{"id": "effect", "type": "worker-only", "invalid": invalid == "implementation"}]
    if invalid == "structure":
        steps.append({"id": "gate", "type": "gate", "message": "review", "verdict_input": "missing"})
    install(source, definition("child", steps))
    engine = WorkflowEngine(source)
    try:
        result = engine.execute(definition("parent", [isolated(target)]))
    except RemoteWorkflowError as exc:
        assert invalid == "implementation" and "worker-invalid" in str(exc)
    else:
        assert result.status == (RunStatus.COMPLETED if invalid == "none" else RunStatus.FAILED), result.error
        if invalid == "implementation":
            assert "worker-invalid" in result.error
    assert (target / "effect").exists() == (invalid == "none")
    assert (target / "imported").exists() == (invalid != "structure")
    assert "worker-only" not in STEP_REGISTRY


def test_coder44_worker_structure_precedes_imports(tmp_path, monkeypatch):
    from specify_cli.workflows import _execution
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    source, target = tmp_path / "source", tmp_path / "execution"
    source.mkdir()
    target.mkdir()
    package = source / ".specify/workflows/steps/import-sentinel"
    package.mkdir(parents=True)
    (package / "step.yml").write_text("step: {type_key: import-sentinel}\n")
    (package / "__init__.py").write_text(
        "from pathlib import Path\nPath('forbidden-import').write_text('imported')\n"
        "raise RuntimeError('plugin imported before structure checked')\n"
    )
    install(source, definition("child", [lifecycle_gate()], inputs={"verdict": {"default": ""}}))
    resolve = _execution.resolve_target

    def malformed_handoff(*args, **kwargs):
        # Simulate a malformed frozen envelope after controller validation;
        # the production worker must defend its own pre-import boundary.
        child = resolve(*args, **kwargs)
        child.steps[0]["options"] = []
        return child

    monkeypatch.setattr(_execution, "resolve_target", malformed_handoff)
    with pytest.raises(RemoteWorkflowError, match="options.*non-empty list"):
        WorkflowEngine(source).execute(definition(
            "parent", [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"default": ""}},
        ))
    assert not (target / "forbidden-import").exists()


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("exchange", [False, True])
def test_coder44_ordinary_child_thread_authority(tmp_path, monkeypatch, concurrency, exchange):
    from specify_cli.integrations import installer
    from tests.specify_cli.integrations.test_installed_adapters import _attempt41_trusted_adapter, KEY

    if exchange and os.name == "nt":
        pytest.skip("POSIX selected-root exchange; Windows pins directory handles")
    source, target = tmp_path / "source", tmp_path / "unused-execution"
    source.mkdir()
    target.mkdir()
    home = tmp_path / "trust-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _attempt41_trusted_adapter(source, native_command=True)
    (source / ".specify/integration.json").write_text(json.dumps({"integration": KEY}))
    child = definition("child", [{"id": "ask", "type": "prompt", "prompt": "probe",
                                  "integration": "{{ inputs.integration }}", "capture": True}],
                       inputs={"integration": {"type": "string", "default": "auto"}},
                       outputs={"answer": {"value": "{{ steps.ask.output.stdout }}"}})
    install(source, child)
    parent = definition("parent", [
        {"id": "batch", "type": "fan-out", "items": [1, 2], "max_concurrency": concurrency,
         "step": call()},
        {"id": "unused", "type": "if", "condition": False, "then": [isolated(target)]},
    ])
    engine = WorkflowEngine(source)
    moved = tmp_path / "retained"

    def exchange_root(step_id, label):
        if exchange and step_id == "batch":
            source.rename(moved)
            shutil.copytree(moved, source)
            (source / ".specify/integration.json").write_text('{"integration": "claude"}')
            (source / installer._RECORD).write_text("{replacement corrupt")

    engine.on_step_start = exchange_root
    try:
        state = engine.execute(parent)
        assert state.status == RunStatus.COMPLETED, state.error
        results = state.step_results["batch"]["output"]["results"]
        assert len(results) == 2
        assert all(item["answer"] == "original:original\n" for item in results)
        assert engine._execution_state.get() is None
    finally:
        installer.unload_installed_integrations()


@pytest.mark.parametrize("position", ["completed", "unselected", "unfinished"])
def test_coder44_worker_continuation_validates_only_selected(tmp_path, position):
    from specify_cli.workflows import STEP_REGISTRY

    source, target = tmp_path / "source", tmp_path / "execution"
    source.mkdir()
    target.mkdir()
    package = source / ".specify/workflows/steps/continuation"
    package.mkdir(parents=True)
    (package / "step.yml").write_text("step: {type_key: continuation-probe}\n")
    module = package / "__init__.py"
    implementation = '''
from pathlib import Path
from specify_cli.workflows.base import StepBase, StepResult, StepStatus
class Continuation(StepBase):
    type_key = 'continuation-probe'
    def validate(self, config):
        return []
    def execute(self, config, context):
        with Path('effect').open('a') as f: f.write('once\\n')
        return StepResult(StepStatus.COMPLETED)
'''
    module.write_text(implementation, encoding="utf-8")
    effect = {"id": "effect", "type": "continuation-probe"}
    steps = [effect, lifecycle_gate()] if position == "completed" else [lifecycle_gate(), effect]
    if position == "unselected":
        steps = [{"id": "choice", "type": "if", "condition": False, "then": [effect]}, lifecycle_gate()]
    install(source, definition("child", steps, inputs={"verdict": {"default": ""}}))
    parent = definition("parent", [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
                        inputs={"verdict": {"default": ""}})
    assert "continuation-probe" not in STEP_REGISTRY
    engine = WorkflowEngine(source)
    paused = engine.execute(parent)
    assert paused.status == RunStatus.PAUSED, paused.error
    module.write_text(implementation.replace("return []", "return ['selected validation refused']"), encoding="utf-8")
    resumed = engine.resume(paused.run_id, {"verdict": "approve"})
    assert resumed.status == (RunStatus.FAILED if position == "unfinished" else RunStatus.COMPLETED), resumed.error
    if position == "unfinished":
        assert "selected validation refused" in resumed.error
    if position == "completed":
        assert (target / "effect").read_text() == "once\n"
    else:
        assert not (target / "effect").exists()
    assert "continuation-probe" not in STEP_REGISTRY


@pytest.mark.parametrize("entry", ["helper", "package"])
def test_coder44_runpy_real_worker_and_cli_resume(tmp_path, monkeypatch, entry):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows.function.loader import _unload_custom_functions

    source, target = tmp_path / "source", tmp_path / "execution"
    source.mkdir()
    target.mkdir()
    steps = source / ".specify/workflows/steps/runpy-probe"
    functions = source / ".specify/workflows/functions/runpy-functions"
    steps.mkdir(parents=True)
    functions.mkdir(parents=True)
    (steps / "step.yml").write_text("step: {type_key: runpy-probe}\n")
    (functions / "function.yml").write_text("id: runpy-functions\nfunctions:\n  - name: runpy_value\n    handler: value\n")
    suffix = ".helper" if entry == "helper" else ""
    (steps / "__init__.py").write_text(f'''
import runpy
from pathlib import Path
from specify_cli.workflows.base import StepBase, StepResult, StepStatus
from specify_cli.workflows.expressions import evaluate_expression
class Probe(StepBase):
    type_key = 'runpy-probe'
    def execute(self, config, context):
        result = runpy.run_module(__package__ + {suffix!r})['RESULT']
        value = evaluate_expression("{{{{ 'x' | runpy_value }}}}", context)
        Path(config['id']).write_text(result + ':' + value, encoding='utf-8')
        return StepResult(StepStatus.COMPLETED)
''', encoding="utf-8")
    (functions / "__init__.py").write_text(f'''
import runpy
def value(text):
    return runpy.run_module(__package__ + {suffix!r})['RESULT']
''', encoding="utf-8")
    for package in (steps, functions):
        (package / "value.py").write_text("VALUE = 'relative'\n")
        (package / "asset").write_text("resource")
        (package / ("helper.py" if entry == "helper" else "__main__.py")).write_bytes(
            b"# coding: latin-1\nfrom .value import VALUE\nfrom importlib.resources import files\n"
            b"RESULT = 'caf\xe9-' + VALUE + '-' + files(__package__).joinpath('asset').read_text()\n"
        )
    child = definition("child", [{"id": "before", "type": "runpy-probe"}, lifecycle_gate(),
                                  {"id": "after", "type": "runpy-probe"}],
                       inputs={"verdict": {"default": ""}})
    install(source, child)
    parent = definition("parent", [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
                        inputs={"verdict": {"default": ""}})
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED, state.error
    assert not (target / "after").exists()
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    try:
        result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--input", "verdict=approve", "--json"])
        assert result.exit_code == 0, result.output
        assert RunState.load(state.run_id, source).status == RunStatus.COMPLETED
        expected = "café-relative-resource:café-relative-resource"
        assert (target / "before").read_text(encoding="utf-8") == expected
        assert (target / "after").read_text(encoding="utf-8") == expected
        assert not list(source.rglob("*.pyc"))
    finally:
        _unload_custom_steps()
        _unload_custom_functions()


def test_ordinary_execute_still_bootstraps_project(tmp_path, monkeypatch):
    from specify_cli.workflows import _subprocess

    project = tmp_path / "new/project"
    monkeypatch.setattr(_subprocess.Supervisor, "launch", lambda *a: pytest.fail("ordinary execution launched a worker"))
    state = WorkflowEngine(project).execute(definition("parent", [lifecycle_gate()],
        inputs={"verdict": {"type": "string", "default": "approve"}}))
    assert state.status == RunStatus.COMPLETED
    assert state.execution["version"] == 2
    assert project.is_dir() and state.definition_path.is_file()


def test_authored_isolation_does_not_bootstrap_missing_source(tmp_path):
    source = tmp_path / "missing/nested/source"
    target = tmp_path / "target"
    target.mkdir()
    engine = WorkflowEngine(source)
    assert not source.exists()
    with pytest.raises(FileNotFoundError):
        engine.execute(definition("parent", [isolated(target)]))
    assert not (tmp_path / "missing").exists()
    assert not list(target.iterdir())


@pytest.mark.parametrize("role", ["source", "target"])
@pytest.mark.parametrize("invalid", ["missing", "symlink", "missing-prefix"])
def test_default_bootstrap_does_not_relax_isolation_selectors(tmp_path, role, invalid):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.composition import RootLeases, CallError

    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    selected = source if role == "source" else target
    if invalid == "symlink":
        bad = tmp_path / "alias"
        symlink_or_skip(bad, selected, directory=True)
    elif invalid == "missing-prefix":
        bad = tmp_path / "missing" / ".." / selected.name
    else:
        bad = tmp_path / "missing/nested/project"
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    with RootLeases() as owners, pytest.raises(CallError):
        owners.select({},
            isolated(bad if role == "target" else target),
            StepContext(project_root=str(source)),
            bad if role == "source" else source,
        )
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize("spelling", ["default", "relative", "parents"])
def test_retained_resolution_normalizes_selected_root(projects, monkeypatch, spelling):
    source, target = projects
    install(source, definition("child", [{"id": "probe", "type": "boundary-probe"}]))
    if spelling == "default":
        monkeypatch.chdir(source)
        engine = WorkflowEngine()
    elif spelling == "relative":
        monkeypatch.chdir(source.parent)
        engine = WorkflowEngine(Path(source.name))
    else:
        (source / "existing").mkdir()
        engine = WorkflowEngine(source / "existing" / "..")
    state = engine.execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert state.step_results["call"]["output"]["status"] == "completed"


@pytest.mark.skipif(os.name == "nt", reason="POSIX source exchange; Windows roots are pinned")
@pytest.mark.parametrize("nested", [False, True])
def test_acknowledged_progress_stays_in_selected_run(projects, monkeypatch, nested):
    source, target = projects
    steps = [{"id": "effect", "type": "boundary-probe", "effect": "effect"}]
    if nested:
        install(source, definition("leaf", steps))
        steps = [call("leaf")]
    install(source, definition("child", steps))
    selected = source.with_name("selected-source")
    append = RunState.append_log
    exchanged = False

    def log(state, entry):
        nonlocal exchanged
        if entry["event"] == "step_completed" and "execution_path" in entry and not exchanged:
            source.rename(selected)
            source.mkdir()
            exchanged = True
        return append(state, entry)

    monkeypatch.setattr(RunState, "append_log", log)
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED and exchanged
    run = selected / ".specify/workflows/runs" / state.run_id
    persisted = json.loads((run / "state.json").read_text())
    assert persisted["status"] == "completed"
    assert persisted["execution"]["sequence"]["nodes"][0]["phase"] == "done"
    assert {p.name for p in run.iterdir()} == {"workflow.yml", "state.json", "inputs.json", "log.jsonl"}
    assert not list(source.rglob("*"))
    assert (target / "effect").read_text() == "effect\n"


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


def test_real_init_pause_resume_frozen_binding(projects, capfd):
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
    captured = capfd.readouterr()
    assert "┌─ Gate" not in captured.out + captured.err
    assert "Choose" not in captured.out + captured.err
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
    from specify_cli.workflows.composition import RootLeases, CallError
    from specify_cli.workflows.base import StepContext

    with RootLeases() as owners, pytest.raises(CallError):
        owners.select({},
            parent.steps[0],
            StepContext(project_root=str(source), inputs={"root": root}),
            source,
        )


def test_relative_root_uses_caller_project(projects, tmp_path, monkeypatch):
    from specify_cli.workflows.composition import RootLeases

    source, target = projects
    launch = tmp_path / "unrelated"
    launch.mkdir()
    monkeypatch.chdir(launch)
    from specify_cli.workflows.base import StepContext

    with RootLeases() as owners:
        node = {}
        metadata = owners.select(node, isolated("../" + target.name), StepContext(project_root=str(source)), source)
        assert metadata["project_root"] == str(target)
        owners.release(node)
        assert not owners.entries and not owners.calls


def test_symlink_root_rejected(projects):
    from specify_cli.workflows.composition import RootLeases, CallError

    source, target = projects
    link = source / "link"
    symlink_or_skip(link, target, directory=True)
    from specify_cli.workflows.base import StepContext

    with RootLeases() as owners, pytest.raises(CallError, match="symlink"):
        owners.select({}, isolated("link/.."), StepContext(project_root=str(source)), source)
    assert not owners.calls and not owners.entries


@pytest.mark.parametrize("root", ["", "bad\x00root", "{{ inputs.root }}"])
def test_selected_root_failure_releases_retained_source(projects, root):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.composition import RootLeases, CallError
    from tests.workflows.subprocess_support import selected

    source, _ = projects
    with selected(source) as reader, RootLeases() as owners:
        shared = reader._shared
        before = shared.refs
        with pytest.raises(CallError):
            owners.select({}, isolated(root), StepContext(project_root=str(source), inputs={"root": []}), source,
                          source_reader=reader)
        assert shared.refs == before
        assert not owners.calls and not owners.entries
        assert reader.kind() == "directory"


def test_selected_root_retains_source_fork_and_identity(projects):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.composition import RootLeases
    from tests.workflows.subprocess_support import selected

    source, target = projects
    with selected(source) as reader, RootLeases() as owners:
        node = {}
        shared = reader._shared
        metadata = owners.select(node, isolated(target), StepContext(project_root=str(source)), source,
                                 source_reader=reader)
        assert metadata["source_identity"] == reader.identity
        assert metadata["project_root"] == str(target)
        assert shared.refs == 2
        reader.close()
        assert owners.calls[id(node)]["source"].kind() == "directory"
        owners.release(node)
        assert shared.refs == 0
        assert not owners.calls and not owners.entries


@pytest.mark.skipif(os.name != "nt", reason="Native Windows ambiguous-root and absolute-root controls")
@pytest.mark.parametrize("spelling", ["drive-relative", "root-relative", "absolute"])
def test_selected_windows_root_spellings(projects, spelling):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.composition import RootLeases, CallError

    source, target = projects
    root = target.drive + "relative" if spelling == "drive-relative" else "\\relative" if spelling == "root-relative" else str(target)
    with RootLeases() as owners:
        if spelling == "absolute":
            node = {}
            assert owners.select(node, isolated(root), StepContext(project_root=str(source)), source)["project_root"] == str(target)
            owners.release(node)
        else:
            with pytest.raises(CallError, match="drive-relative or root-relative"):
                owners.select({}, isolated(root), StepContext(project_root=str(source)), source)
        assert not owners.calls and not owners.entries


@pytest.mark.parametrize("case", ["json", "shape", "encoding", "denied", "disabled", "corrupt", "link", "dangling", "enabled", "missing"])
def test_selected_registry_gates_real_cli_continuation(projects, monkeypatch, case):
    from typer.testing import CliRunner
    from specify_cli import app, _file_handles as native
    from specify_cli.workflows import _commands

    source, _ = projects
    parent = definition("parent", [lifecycle_gate(),
        {"id": "effect", "type": "boundary-probe", "effect": "forbidden"}],
        inputs={"verdict": {"type": "string", "default": ""}})
    install(source, parent)
    state = WorkflowEngine(source).execute(parent, installed_workflow_id="parent")
    assert state.status == RunStatus.PAUSED
    registry = source / ".specify/workflows/workflow-registry.json"
    if case in {"link", "dangling", "missing"}:
        original = registry.with_name("original-registry.json")
        registry.rename(original)
        if case != "missing":
            symlink_or_skip(registry, original if case == "link" else source / "absent")
    elif case in {"json", "shape", "encoding"}:
        registry.write_bytes({"json": b"{", "shape": b"[]", "encoding": b"\xff"}[case])
    elif case in {"disabled", "corrupt"}:
        registry.write_text(json.dumps({"workflows": {"parent": {"enabled": False} if case == "disabled" else "corrupt"}}))
    before = run_artifacts(state)
    required = _commands._require_enabled_workflow
    authorized_sources = []

    def authorize(*args, **kwargs):
        reader = kwargs["_source"]
        assert reader is not None and reader.path == source
        authorized_sources.append(reader)
        return required(*args, **kwargs)

    monkeypatch.setattr(_commands, "_require_enabled_workflow", authorize)
    if case == "denied":
        read = native.source_bytes

        def denied(parent, name):
            if name == "workflow-registry.json":
                raise PermissionError("registry denied")
            return read(parent, name)

        monkeypatch.setattr(native, "source_bytes", denied)
    if case not in {"enabled", "missing"}:
        monkeypatch.setattr(WorkflowEngine, "_resume_prepared", lambda *a, **k: pytest.fail("unauthorized continuation"))
        monkeypatch.setattr(RunState, "save", lambda *a: pytest.fail("unauthorized persistence"))
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"])
    assert authorized_sources
    if case in {"enabled", "missing"}:
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == "completed"
        assert (source / "forbidden").read_text() == "effect\n"
    else:
        assert result.exit_code == 1, result.output
        assert run_artifacts(state) == before
        assert not (source / "forbidden").exists()
    assert all(reader._shared is None for reader in authorized_sources)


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
    from specify_cli import _file_handles as handles
    from specify_cli import _file_policy as policy

    class Owner:
        def __init__(self, target, expected=None):
            entry = SimpleNamespace(
                st_mode={
                    "symlink": stat.S_IFLNK,
                    "directory": stat.S_IFDIR,
                    "file": stat.S_IFREG,
                }[mode],
                st_file_attributes=attributes,
            )
            if (
                stat.S_ISLNK(entry.st_mode)
                or entry.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise OSError("symlink or reparse")
            if not stat.S_ISDIR(entry.st_mode):
                raise OSError("not directory")
            self.path = Path(target)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(handles, "_OwnedDirectory", Owner)
    if blocked:
        with pytest.raises(policy.ProjectPolicyError):
            policy.resolve_nofollow_directory(Path("/entry/project"))
    else:
        assert policy.resolve_nofollow_directory(Path("/entry/project")) == Path(
            "/entry/project"
        )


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


@pytest.mark.parametrize("failure", ["checkpoint", "borrowed-construction", "seam-state", "seam-inputs"])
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
    original = handles.RunArtifacts.write_text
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

    def fail(owner, name, content, **kwargs):
        data = json.loads(content) if name == "state.json" else {}
        path = owner.path / name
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
                        return original(owner, name, content, **kwargs)
                    finally:
                        assert path.read_bytes() == before
                        assert not list(path.parent.glob(f".{path.name}.*.tmp"))
            raise OSError("fixture checkpoint unavailable")
        return original(owner, name, content, **kwargs)

    if failure.startswith("seam-"):
        original_atomic = RunState._atomic_write_json
        pending_boundary = False

        def atomic(target, data):
            nonlocal pending_boundary
            if target.name == "state.json":
                nodes = data.get("execution", {}).get("sequence", {}).get("nodes", [])
                pending_boundary = bool(
                    nodes and nodes[0].get("children")
                    and nodes[0]["children"][0]["nodes"][0].get("phase") == "done"
                )
            leaf = "state.json" if failure == "seam-state" else "inputs.json"
            if pending_boundary and target.name == leaf:
                assert target.owner.handle is not None
                failures.append(target)
                raise OSError("fixture seam checkpoint unavailable")
            return original_atomic(target, data)

        monkeypatch.setattr(RunState, "_atomic_write_json", staticmethod(atomic))
    else:
        monkeypatch.setattr(handles.RunArtifacts, "write_text", fail)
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


@pytest.mark.parametrize("optional", [False, True])
def test_cli_run_resume_status_single_parent_run(projects, monkeypatch, optional):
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
            [
                isolated(
                    target,
                    input={
                        "verdict": "{{ inputs.verdict | default('') }}"
                        if optional
                        else "{{ inputs.verdict }}"
                    },
                )
            ],
            inputs={
                "verdict": {"type": "string", **({} if optional else {"default": ""})}
            },
        ),
    )
    monkeypatch.chdir(source)
    runner = CliRunner()
    result = runner.invoke(
        app, ["workflow", "run", str(directory / "workflow.yml"), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert "┌─ Gate" not in result.stdout + result.stderr
    assert "Choose" not in result.stdout + result.stderr
    assert "native-out" in result.stderr
    assert "native-err" in result.stderr
    assert "native-out" not in result.stdout and "native-err" not in result.stdout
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
    assert "┌─ Gate" not in result.stdout + result.stderr
    assert "Choose" not in result.stdout + result.stderr
    assert json.loads(result.stdout)["status"] == "completed"
    assert (target / "before").read_text() == "effect\n"
    assert len(list((source / ".specify/workflows/runs").iterdir())) == 1
    assert not (target / ".specify/workflows/runs").exists()


@pytest.mark.parametrize("tamper", [False, True])
def test_execution_root_auto_input_and_untrusted_adapter(projects, tmp_path, tamper):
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
    code_bytes = f"from pathlib import Path; Path({str(sentinel)!r}).touch()".encode(
        "utf-8"
    )
    descriptor_bytes = (
        "schema_version: '1.0'\nintegration:\n  id: untrusted\n  name: Fixture\n  version: 1.0.0\n"
    ).encode("utf-8")
    (package / "__init__.py").write_bytes(code_bytes)
    (package / "integration.yml").write_bytes(descriptor_bytes)
    record = {
        "id": "untrusted",
        "name": "Untrusted",
        "description": "fixture",
        "version": "1.0.0",
        "catalog": "fixture",
        "download_url": "https://example.invalid/unused",
        "requires": {},
        "files": {
            "__init__.py": hashlib.sha256(code_bytes).hexdigest(),
            "integration.yml": hashlib.sha256(descriptor_bytes).hexdigest(),
        },
    }
    for name, expected_bytes in (
        ("__init__.py", code_bytes),
        ("integration.yml", descriptor_bytes),
    ):
        actual_bytes = (package / name).read_bytes()
        assert actual_bytes == expected_bytes
        assert hashlib.sha256(actual_bytes).hexdigest() == record["files"][name]
    (target / ".specify/integrations/packages.json").write_text(
        json.dumps({"schema_version": "1.0", "packages": {"untrusted": record}})
    )
    expected_error = "no local trust decision"
    if tamper:
        changed_bytes = descriptor_bytes.replace(b"\n", b"\r\n")
        assert changed_bytes != descriptor_bytes
        (package / "integration.yml").write_bytes(changed_bytes)
        assert (package / "integration.yml").read_bytes() == changed_bytes
        assert hashlib.sha256(changed_bytes).hexdigest() != record["files"]["integration.yml"]
        expected_error = "installed package has been modified"
    with pytest.raises(RemoteWorkflowError, match=expected_error):
        WorkflowEngine(source).execute(definition("other", [isolated(target)]))
    assert not sentinel.exists()
    logs = [
        p.read_text() for p in (source / ".specify/workflows/runs").glob("*/log.jsonl")
    ]
    assert any(expected_error in log for log in logs)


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
def test_retry_gate_consumes_verdict_in_authoritative_binding(projects, nested, capfd):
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
    captured = capfd.readouterr()
    assert "┌─ Gate" not in captured.out + captured.err
    assert "Choose" not in captured.out + captured.err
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
    "failure,error_type",
    [
        (None, None),
        ("constructor", RuntimeError),
        ("constructor", KeyboardInterrupt),
        ("start", RuntimeError),
        ("started", RuntimeError),
        ("start", KeyboardInterrupt),
        ("started", KeyboardInterrupt),
    ],
)
def test_lifecycle_diagnostic_thread_setup_ownership(
    projects, monkeypatch, failure, error_type
):
    import io
    import threading
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "probe",
                    "type": "boundary-probe",
                    "effect": "child-effect",
                    "emit": True,
                }
            ],
        ),
    )
    parent = definition(
        "parent",
        [
            isolated(target),
            {"id": "after", "type": "boundary-probe", "effect": "parent-effect"},
        ],
    )
    sink = io.StringIO()
    owners, diagnostic_fds, retained = [], [], []
    original_init = _subprocess.Supervisor.__init__
    original_launch = _subprocess.Supervisor.launch
    original_thread, original_start = threading.Thread, threading.Thread.start
    error = error_type("fixture diagnostic setup") if error_type else None

    def remember(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        owners.append(self)

    def launch(self, *args, **kwargs):
        try:
            return original_launch(self, *args, **kwargs)
        except BaseException as exc:
            # Retain the actual launch exception even when the engine handles
            # KeyboardInterrupt by returning a paused run.
            retained.append(exc)
            raise

    def construct(*args, **kwargs):
        if getattr(kwargs.get("target"), "__name__", None) == "_drain":
            diagnostic_fds.append(owners[0].diagnostic.fileno())
            if failure == "constructor":
                raise error
        return original_thread(*args, **kwargs)

    def start(thread):
        if thread is owners[0].reader and failure in {"start", "started"}:
            if failure == "started":
                original_start(thread)
            raise error
        return original_start(thread)

    monkeypatch.setattr(sys, "stderr", sink)
    monkeypatch.setattr(_subprocess.Supervisor, "__init__", remember)
    monkeypatch.setattr(_subprocess.Supervisor, "launch", launch)
    monkeypatch.setattr(threading, "Thread", construct)
    monkeypatch.setattr(original_thread, "start", start)
    if error is not None:
        if error_type is KeyboardInterrupt:
            state = WorkflowEngine(source).execute(parent)
            assert state.status == RunStatus.PAUSED
        else:
            with pytest.raises(error_type) as caught:
                WorkflowEngine(source).execute(parent)
            assert caught.value is error
        # Keep the actual exception/traceback and supervisor alive through all
        # descriptor checks; garbage collection must not supply missing cleanup.
        assert len(retained) == 1 and retained[0] is error
        assert error.__traceback__ is not None
        assert not (target / "child-effect").exists()
        assert not (source / "parent-effect").exists()
    else:
        state = WorkflowEngine(source).execute(parent)
        assert state.status == RunStatus.COMPLETED, state.error
        assert (target / "child-effect").read_text() == "effect\n"
        assert (source / "parent-effect").read_text() == "effect\n"
        assert "relay-probe" in sink.getvalue()

    assert len(owners) == len(diagnostic_fds) == 1
    owner = owners[0]
    assert owner.closed and owner.proc.returncode is not None
    assert not owner.channel.read_thread.is_alive()
    assert not owner.channel.write_thread.is_alive()
    assert owner.reader is None or not owner.reader.is_alive()
    assert owner.diagnostic.closed
    with pytest.raises(OSError) as released:
        os.fstat(diagnostic_fds[0])
    assert released.value.errno == errno.EBADF
    assert all(
        pipe.closed for pipe in (owner.proc.stdin, owner.proc.stdout, owner.proc.stderr)
    )
    if failure is None:
        assert owner.diagnostic_claimed and owner.drained
    assert not sink.closed
    assert sink.write("borrowed sink remains usable") > 0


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
    effects = []
    original = RunState.save

    def save(state):
        original(state)
        snapshots.append(json.loads((state.runs_dir / "state.json").read_text()))
        effects.append((target / "version-effect").exists())

    monkeypatch.setattr(RunState, "save", save)
    state = WorkflowEngine(source).execute(definition("parent", [config]))
    assert state.status == RunStatus.COMPLETED, state.error
    assert (target / "version-effect").read_text() == "effect\n"
    import yaml

    if shape in {"initial", "nested"}:
        assert snapshots[0]["execution"]["version"] == 4
        assert all(s["execution"]["version"] == 4 for s in snapshots)
    else:
        if shape == "dynamic":
            assert "execution" not in snapshots[0]
            first_tree = next(s["execution"] for s in snapshots if "execution" in s)
            assert first_tree["version"] == 2
        attached = []
        for index, snapshot in enumerate(snapshots):
            if "execution" not in snapshot:
                continue
            node = snapshot["execution"]["sequence"]["nodes"][0]
            if shape == "dynamic":
                present = any(
                    yaml.safe_load(child["source"]) == [isolated(target)]
                    for child in node.get("children", [])
                )
            else:
                present = "binding" in node
            if present:
                attached.append(index)
        assert attached
        assert not effects[attached[0]]
        assert all(s["execution"]["version"] == 4 for s in snapshots[attached[0] :])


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
    assert all(snapshot["execution"]["version"] == 4 for snapshot in snapshots)
    assert snapshots[0]["status"] == "running"
    assert snapshots[1]["status"] == "paused"
    assert snapshots[0]["execution"] == snapshots[1]["execution"]
    assert not (source / "initial-effect").exists()
    assert not (target / "initial-effect").exists()
    before = (state.runs_dir / "state.json").read_bytes()
    loaded = RunState.load(state.run_id, source)
    assert loaded.execution["version"] == 4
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


@pytest.mark.parametrize("resumed", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_first_isolated_child_validates_before_effects(projects, monkeypatch, resumed, nested):
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepBase, StepResult, StepStatus
    from specify_cli.workflows._subprocess import RemoteWorkflowError

    class ControllerOnly(StepBase):
        type_key = "controller-only"

        def execute(self, config, context):
            return StepResult(StepStatus.COMPLETED)

    monkeypatch.setitem(STEP_REGISTRY, "controller-only", ControllerOnly())
    source, target = projects
    install(source, definition("child", [
        {"id": "earlier", "type": "boundary-probe", "effect": "forbidden"},
        {"id": "unavailable", "type": "controller-only"},
    ]))
    config = isolated(target)
    effect_root = target
    if nested:
        effect_root = target / "nested"
        effect_root.mkdir()
        # The intermediate worker can validate this implementation, while
        # the freshly launched nested worker cannot load it in its own cwd.
        package = source / ".specify/workflows/steps/probe/__init__.py"
        package.write_text(package.read_text() + f'''
if Path.cwd() == Path({str(target)!r}):
    class IntermediateOnly(StepBase):
        type_key = "controller-only"
        def execute(self, config, context):
            return StepResult(StepStatus.COMPLETED)
    from specify_cli.workflows import STEP_REGISTRY
    STEP_REGISTRY["controller-only"] = IntermediateOnly()
''')
        config = isolated(effect_root)
        install(source, definition("outer", [config]))
        config = isolated(target, "outer")
    inputs = {"verdict": {"type": "string", "default": ""}}
    parent = definition("parent", ([lifecycle_gate()] if resumed else []) + [config], inputs=inputs)
    engine = WorkflowEngine(source)
    if resumed:
        paused = engine.execute(parent)
        assert paused.status == RunStatus.PAUSED
        paused = RunState.load(paused.run_id, source)
        node = paused.execution["sequence"]["nodes"][1]
        assert "binding" not in node
    try:
        if resumed:
            result = engine.resume(paused.run_id, {"verdict": "approve"})
        else:
            result = engine.execute(parent)
    except RemoteWorkflowError as error:
        assert "Invalid frozen worker workflow" in str(error)
        assert "controller-only" in str(error)
    else:
        assert result.status == RunStatus.FAILED
        assert "controller-only" in result.error
    assert not (effect_root / "forbidden").exists()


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
    # The 930133f version of this test promised successful identity-less resume.
    # B1 explicitly supersedes that assertion; retain no-write inspection and
    # exercise genuine historical shapes in the separate versioned B1 cases.
    from specify_cli.workflows._execution import validate_execution

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    for version in [1, 5, True, "4"]:
        bad = deepcopy(state.execution)
        bad["version"] = version
        with pytest.raises(ValueError, match="version"):
            validate_execution(bad)
    path = state.runs_dir / "state.json"
    before = path.read_bytes()
    loaded = RunState.load(state.run_id, source)
    assert loaded.execution["version"] == 4
    assert path.read_bytes() == before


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


# Lifecycle review regressions A1-A8. These use baseline-existing engine paths.


@pytest.mark.parametrize(
    "verdict,outcome", [("approve", RunStatus.COMPLETED), ("reject", RunStatus.ABORTED)]
)
@pytest.mark.parametrize("nested", [False, True])
def test_lifecycle_a7_optional_declared_verdict(projects, verdict, outcome, nested, capfd):
    source, target = projects
    lifecycle_child(source)
    child = "child"
    if nested:
        install(
            source,
            definition(
                "middle",
                [
                    isolated(
                        target, input={"verdict": "{{ inputs.verdict | default('') }}"}
                    )
                ],
                inputs={"verdict": {"type": "string"}},
            ),
        )
        child = "middle"
    parent = definition(
        "parent",
        [
            isolated(
                target, child, input={"verdict": "{{ inputs.verdict | default('') }}"}
            )
        ],
        inputs={"verdict": {"type": "string"}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED, state.error
    captured = capfd.readouterr()
    assert "┌─ Gate" not in captured.out + captured.err
    assert "Choose" not in captured.out + captured.err
    assert state.inputs == {}
    state = WorkflowEngine(source).resume(state.run_id, {"verdict": verdict})
    assert state.status == outcome, state.error
    assert (target / "before").read_text() == "effect\n"
    assert (target / "after").exists() == (outcome == RunStatus.COMPLETED)


@pytest.mark.parametrize(
    "value,options",
    [
        ("approve", ["approve", "reject"]),
        ("APPROVE", ["Approve", "Reject"]),
        ("ship", ["ship", "abort"]),
    ],
)
def test_lifecycle_a8_fixed_approval_retry(projects, value, options):
    source, target = projects
    gate = {**lifecycle_gate(), "on_reject": "retry", "options": options}
    install(
        source,
        definition(
            "child",
            [gate, {"id": "after", "type": "boundary-probe", "effect": "after"}],
            inputs={"verdict": {"type": "string", "default": value}},
        ),
    )
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED, state.error
    assert (target / "after").read_text() == "effect\n"


@pytest.mark.parametrize("shared", [False, True])
def test_lifecycle_a6_alias_scan_and_default_resume(projects, shared):
    from specify_cli.workflows.engine import validate_workflow
    from specify_cli.workflows._execution import contains_isolation

    source, _ = projects
    data = []
    if shared:
        for _ in range(16):
            data = [data, data]
    else:
        data.append(data)
    parent = definition(
        "parent",
        [
            {"id": "noop", "type": "shell", "run": "echo ok", "unused": data},
            lifecycle_gate(),
        ],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    assert validate_workflow(parent) == []
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED
    assert not contains_isolation(parent.steps)
    assert contains_isolation(
        [{"type": "workflow", "execution": {"mode": "subprocess"}}]
    )
    state = WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert state.status == RunStatus.COMPLETED
    assert state.execution["version"] == 2


def test_lifecycle_a5_replaced_paused_project_is_readonly(projects):
    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    before = run_artifacts(state)
    moved = target.with_name("original-project")
    target.rename(moved)
    target.mkdir()
    try:
        with pytest.raises(ValueError, match="root|identity|changed"):
            WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
        assert run_artifacts(state) == before
        assert (moved / "before").read_text() == "effect\n"
        assert not (target / "after").exists() and not (moved / "after").exists()
    finally:
        # Both directories belong to this fixture. Keep replacement evidence.
        target.rename(target.with_name("replacement-project"))
        moved.rename(target)


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX lexical exchange; native Windows pinning checked separately",
)
def test_lifecycle_a1_selection_exchange(projects, monkeypatch):
    import threading
    from specify_cli.workflows import _subprocess

    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]
        ),
    )
    replacement = target.with_name("replacement")
    replacement.mkdir()
    moved = target.with_name("selected-object")
    selected, release = threading.Event(), threading.Event()
    original_stat, original_open = Path.lstat, os.open
    once = threading.Event()

    def barrier():
        if not once.is_set():
            once.set()
            selected.set()
            assert release.wait(10)

    def lstat(path, *args, **kwargs):
        entry = original_stat(path, *args, **kwargs)
        if path == target:
            barrier()
        return entry

    def opened(path, *args, **kwargs):
        fd = original_open(path, *args, **kwargs)
        if os.fspath(path) == target.name and kwargs.get("dir_fd") is not None:
            barrier()
        return fd

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(os, "open", opened)
    outcome = []

    def execute():
        try:
            outcome.append(
                WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
            )
        except (
            ValueError,
            OSError,
            _subprocess.ProtocolError,
            _subprocess.RemoteWorkflowError,
        ) as exc:
            outcome.append(exc)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert selected.wait(10), "root-selection barrier was not reached"
        target.rename(moved)
        target.symlink_to(replacement, target_is_directory=True)
        release.set()
        worker.join(20)
        assert not worker.is_alive()
        assert outcome
        assert not (replacement / "forbidden").exists(), (
            "replacement selected and executed"
        )
        assert not (moved / "forbidden").exists()
    finally:
        release.set()
        worker.join(20)


@pytest.mark.skipif(
    os.name == "nt", reason="Owned POSIX group; native Windows job evidence is separate"
)
def test_lifecycle_a3_normal_diagnostic_holder_terminated(projects):
    import signal
    import time
    from specify_cli.workflows._subprocess import ProtocolError

    source, target = projects
    install(
        source,
        definition(
            "child",
            [{"id": "helper", "type": "boundary-probe", "owned_diagnostics": True}],
        ),
    )
    started = time.monotonic()
    try:
        with pytest.raises(ProtocolError, match="teardown unfinished"):
            WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
        assert time.monotonic() - started < 8
        heartbeat = target / "owned-heartbeat"
        assert heartbeat.exists()
        first = heartbeat.read_bytes()
        time.sleep(0.15)
        assert heartbeat.read_bytes() == first, (
            "owned diagnostic helper still modifies project after return"
        )
    finally:
        pid_file = target / "owned-helper.pid"
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize("version", [2, 3])
def test_lifecycle_b1_genuine_legacy_refusal_before_mutation(
    projects, monkeypatch, version
):
    from specify_cli.workflows import _subprocess
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = version
    metadata = data["execution"]["sequence"]["nodes"][0]["binding"]["execution"]
    metadata.pop("source_identity")
    metadata.pop("project_identity")
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    loaded = RunState.load(state.run_id, source)
    assert loaded.execution["version"] == 3
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    status = CliRunner().invoke(app, ["workflow", "status", state.run_id, "--json"])
    assert status.exit_code == 0, status.output
    assert run_artifacts(state) == before
    monkeypatch.setattr(
        _subprocess.Supervisor,
        "launch",
        lambda *args: pytest.fail("legacy rejection launched worker"),
    )
    with pytest.raises(ValueError, match="historical.*identity|identity.*resume"):
        WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert run_artifacts(state) == before
    assert (target / "before").read_text() == "effect\n"
    assert not (target / "after").exists()


@pytest.mark.parametrize("handled_failure", [False, True])
def test_lifecycle_b1_completed_legacy_scope_replays_without_roots(
    projects, handled_failure
):
    source, target = projects
    install(
        source,
        definition(
            "child",
            [
                {
                    "id": "effect",
                    "type": "boundary-probe",
                    "effect": "once",
                    "status": "failed" if handled_failure else "completed",
                }
            ],
        ),
    )
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, continue_on_error=handled_failure), lifecycle_gate()],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = 3
    metadata = data["execution"]["sequence"]["nodes"][0]["binding"]["execution"]
    metadata.pop("source_identity")
    metadata.pop("project_identity")
    metadata["source_root"] = str(source / "historical-unavailable")
    path.write_text(json.dumps(data))
    target.rename(target.with_name("unavailable-old-project"))
    _unload_custom_steps()
    resumed = WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    assert resumed.execution["version"] == 4
    assert (
        target.with_name("unavailable-old-project") / "once"
    ).read_text() == "effect\n"
    assert not target.exists()


def test_lifecycle_b1_completed_nested_legacy_in_continuing_call(projects):
    source, target = projects
    install(
        source,
        definition(
            "leaf", [{"id": "once", "type": "boundary-probe", "effect": "once"}]
        ),
    )
    install(
        source,
        definition(
            "child",
            [isolated(target, "leaf"), lifecycle_gate()],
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
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = 3
    metadata = data["execution"]["sequence"]["nodes"][0]["children"][0]["nodes"][0][
        "binding"
    ]["execution"]
    metadata.pop("source_identity")
    metadata.pop("project_identity")
    metadata["source_root"] = str(source / "unavailable")
    path.write_text(json.dumps(data))
    resumed = WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    assert resumed.execution["version"] == 4
    assert (target / "once").read_text() == "effect\n"


def test_lifecycle_v4_older_reader_rejects(projects):
    import subprocess

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.execution["version"] == 4
    env = os.environ.copy()
    baseline_value = os.environ.get("SPECKIT_TEST_OLD_SOURCE")
    if not baseline_value:
        pytest.skip(
            "Exact 930133f source archive is supplied by lifecycle evidence harness"
        )
    baseline = Path(baseline_value)
    assert (baseline / "src/specify_cli/workflows/engine.py").is_file()
    env["PYTHONPATH"] = str(baseline / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "from pathlib import Path; import sys, specify_cli; assert Path(specify_cli.__file__).is_relative_to(Path(sys.argv[3]) / 'src'); from specify_cli.workflows.engine import RunState; RunState.load(sys.argv[1], Path(sys.argv[2]))",
            state.run_id,
            str(source),
            str(baseline),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert "Unsupported execution version" in result.stderr


@pytest.mark.parametrize("role", ["source", "project"])
@pytest.mark.parametrize("malformed", [False, True])
def test_lifecycle_v4_contextual_identity_rejection(projects, role, malformed):
    from specify_cli.workflows._execution import validate_execution

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    tree = deepcopy(state.execution)
    metadata = tree["sequence"]["nodes"][0]["binding"]["execution"]
    if malformed:
        metadata[role + "_identity"] = {
            "platform": "posix",
            "scheme": "devino",
            "device": True,
            "inode": 1,
        }
    else:
        # A complete absence is structurally legacy, but not in continuing v4.
        metadata.pop("source_identity")
        metadata.pop("project_identity")
    with pytest.raises(ValueError):
        validate_execution(tree)


def test_lifecycle_a6_shared_scan_visit_bound_and_opaque_values():
    from specify_cli.workflows._execution import contains_isolation

    visits = []

    class Counted(dict):
        def get(self, key, default=None):
            if key == "type":
                visits.append(id(self))
                assert len(visits) <= 30, "shared executable revisited"
            return super().get(key, default)

    data = Counted(type="command")
    for _ in range(24):
        data = Counted(type="if", then=[data], **{"else": [data]})
    data["else"].append(data)
    assert not contains_isolation([data])
    assert len(visits) == len(set(visits)) == 25
    isolated_data = {"type": "workflow", "execution": {"mode": "subprocess"}}
    for opaque in ("inputs", "input", "outputs", "output", "result", "initial", "fan_results", "unused-expansion"):
        assert not contains_isolation({opaque: isolated_data})


def test_lifecycle_a6_cyclic_snapshot_tamper_still_rejected(projects):
    import yaml

    source, _ = projects
    cycle = []
    cycle.append(cycle)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [
                {
                    "id": "before",
                    "type": "shell",
                    "run": "echo before",
                    "unused": cycle,
                },
                lifecycle_gate(),
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    steps = yaml.safe_load(data["execution"]["sequence"]["source"])
    steps[0]["run"] = "echo tampered"
    data["execution"]["sequence"]["source"] = yaml.safe_dump(steps)
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    with pytest.raises(ValueError, match="differs from workflow snapshot"):
        WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert run_artifacts(state) == before


@pytest.mark.parametrize("outputs_phase", [False, True])
def test_lifecycle_b1_global_preflight_no_partial_sibling_progress(
    projects, outputs_phase
):
    source, target = projects
    lifecycle_child(source)
    parent = definition(
        "parent",
        [
            {
                **isolated(target, input={"verdict": "{{ inputs.verdict }}"}),
                "id": "first",
            },
            {
                **isolated(target, input={"verdict": "{{ inputs.verdict }}"}),
                "id": "second",
            },
        ],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    tree = data["execution"]
    tree["version"] = 3
    second = deepcopy(tree["sequence"]["nodes"][0])
    second["binding"]["execution"].pop("source_identity")
    second["binding"]["execution"].pop("project_identity")
    if outputs_phase:
        # Output evaluation remains a continuation even with all effects done.
        second.update(phase="outputs", active=False)
        for key in ("result", "outcome", "error"):
            second.pop(key, None)
        for node in second["children"][0]["nodes"]:
            node.clear()
            node.update(phase="done", result={"status": "completed", "output": {}})
    tree["sequence"]["nodes"][1] = second
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    with pytest.raises(ValueError, match="historical.*identity"):
        WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert run_artifacts(state) == before
    assert (target / "before").read_text() == "effect\n"
    assert not (target / "after").exists()


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX launch-boundary exchange; Windows handles pin the namespace",
)
def test_lifecycle_a1_launch_exchange_before_popen(projects, monkeypatch):
    import subprocess
    from specify_cli.workflows._subprocess import RemoteWorkflowError, ProtocolError

    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]
        ),
    )
    original = subprocess.Popen
    moved = target.with_name("launch-original")
    exchanged = []

    def popen(*args, **kwargs):
        if kwargs.get("cwd") == str(target) and not exchanged:
            target.rename(moved)
            target.mkdir()
            exchanged.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    try:
        result = WorkflowEngine(source).execute(
            definition("parent", [isolated(target)])
        )
    except (ValueError, ProtocolError, RemoteWorkflowError):
        result = None
    assert exchanged
    assert not (target / "forbidden").exists(), "launch selected a replacement cwd"
    assert not (moved / "forbidden").exists()
    if result is not None:
        assert result.status == RunStatus.FAILED


def test_lifecycle_b1_unbound_legacy_call_gets_first_identity(projects, monkeypatch):
    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "effect", "type": "boundary-probe", "effect": "once"}]
        ),
    )
    engine = WorkflowEngine(source)
    with monkeypatch.context() as patch:
        patch.setattr(
            engine,
            "_execute_steps",
            lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
        )
        state = engine.execute(definition("parent", [isolated(target)]))
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = 3
    assert data["execution"]["sequence"]["nodes"] == [{"phase": "ready"}]
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    assert RunState.load(state.run_id, source).execution["version"] == 3
    assert run_artifacts(state) == before
    resumed = WorkflowEngine(source).resume(state.run_id)
    assert resumed.status == RunStatus.COMPLETED, resumed.error
    metadata = resumed.execution["sequence"]["nodes"][0]["binding"]["execution"]
    assert resumed.execution["version"] == 4
    assert metadata["source_identity"] and metadata["project_identity"]
    assert (target / "once").read_text() == "effect\n"


def test_lifecycle_a5_replaced_source_is_readonly(projects):
    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    moved = source.with_name("source-original")
    source.rename(moved)
    # Restoring the run artifacts at the same spelling supplies no historical
    # identity for the replacement source tree, even with identical contents.
    shutil.copytree(moved, source)
    before = run_artifacts(state)
    with pytest.raises(ValueError, match="root|identity|changed"):
        WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    assert run_artifacts(state) == before
    assert not (target / "after").exists()
    assert (target / "before").read_text() == "effect\n"


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("origin_tracked", [False, True])
def test_lifecycle_b1_cli_refusal_preserves_genuine_legacy_artifacts(
    projects, monkeypatch, version, origin_tracked
):
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = version
    metadata = data["execution"]["sequence"]["nodes"][0]["binding"]["execution"]
    metadata.pop("source_identity")
    metadata.pop("project_identity")
    if not origin_tracked:
        data.pop("installed_workflow_id")
        data.pop("installed_registry_root")
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    result = CliRunner().invoke(
        app,
        ["workflow", "resume", state.run_id, "--input", "verdict=approve", "--json"],
    )
    assert result.exit_code != 0, result.output
    assert "historical" in result.stderr and "identity" in result.stderr
    assert run_artifacts(state) == before, (
        "CLI bookkeeping rewrote a rejected historical run before engine preflight"
    )
    assert not (target / "after").exists()


def test_lifecycle_b1_cli_refusal_precedes_project_plugin_import(projects, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data["execution"]["version"] = 3
    metadata = data["execution"]["sequence"]["nodes"][0]["binding"]["execution"]
    metadata.pop("source_identity")
    metadata.pop("project_identity")
    path.write_text(json.dumps(data))
    sentinel = source / "plugin-imported-before-refusal"
    package = source / ".specify/workflows/steps/probe/__init__.py"
    with package.open("a") as stream:
        stream.write(
            "\nPath(" + repr(str(sentinel)) + ").write_text('import effect')\n"
        )
    _unload_custom_steps()
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    assert result.exit_code != 0, result.output
    assert "historical" in result.stderr and "identity" in result.stderr
    assert not sentinel.exists(), (
        "CLI imported a project plugin before historical refusal"
    )


@pytest.mark.parametrize("entrypoint", ["engine", "cli"])
@pytest.mark.parametrize("origin_tracked", [False, True])
def test_lifecycle_b1_entrypoint_refusal_has_no_effects(
    projects, monkeypatch, entrypoint, origin_tracked
):
    """Global preflight precedes imports, migration and even a valid sibling."""
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _subprocess
    from specify_cli.workflows import function as functions
    import specify_cli.workflows as workflows

    source, target = projects
    lifecycle_child(source)
    parent = definition(
        "parent",
        [
            {**isolated(target, input={"verdict": "{{ inputs.verdict }}"}), "id": sid}
            for sid in ("first", "second")
        ],
        inputs={"verdict": {"type": "string", "default": ""}},
    )
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    tree = data["execution"]
    tree["version"] = 3
    sibling = deepcopy(tree["sequence"]["nodes"][0])
    for field in ("source_identity", "project_identity"):
        sibling["binding"]["execution"].pop(field)
    tree["sequence"]["nodes"][1] = sibling
    if not origin_tracked:
        data.pop("installed_workflow_id")
        data.pop("installed_registry_root")
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    effects = {
        p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()
    }
    sentinel = source / "forbidden-resume-effect"

    def forbidden(*args, **kwargs):
        sentinel.write_text("unexpected executable or mutation path")
        pytest.fail("refused resume crossed its preparation boundary")

    monkeypatch.setattr(workflows, "load_custom_steps", forbidden)
    monkeypatch.setattr(functions, "load_workflow_functions", forbidden)
    monkeypatch.setattr(WorkflowEngine, "_load_integrations", forbidden)
    monkeypatch.setattr(WorkflowEngine, "_merge_inputs", forbidden)
    monkeypatch.setattr(RunState, "save", forbidden)
    monkeypatch.setattr(RunState, "append_log", forbidden)
    monkeypatch.setattr(_subprocess.Supervisor, "launch", forbidden)
    monkeypatch.setattr(_subprocess.Channel, "send", forbidden)
    if entrypoint == "engine":
        with pytest.raises(ValueError, match="historical.*identity"):
            WorkflowEngine(source).resume(state.run_id, {"verdict": "approve"})
    else:
        monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
        result = CliRunner().invoke(
            app,
            [
                "workflow",
                "resume",
                state.run_id,
                "--input",
                "verdict=approve",
                "--json",
            ],
        )
        assert result.exit_code == 1, result.output
        assert result.stdout == ""
        assert "historical" in result.stderr and "identity" in result.stderr
    assert not sentinel.exists()
    assert run_artifacts(state) == before
    assert {
        p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()
    } == effects


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "steps",
        "functions",
        "integrations",
        "enabled-click",
        "migration-checkpoint",
        "continue-checkpoint",
        "execute",
        "interrupt",
        "completion",
    ],
)
def test_lifecycle_b1_cli_preparation_snapshot_and_owner_lifetime(
    projects, monkeypatch, failure
):
    """Actual dispatch consumes one live snapshot; every exit releases owners."""
    from contextlib import contextmanager
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _execution, _commands, composition
    from specify_cli.workflows import function as functions
    import specify_cli.workflows as workflows

    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data.pop("installed_workflow_id")
    data.pop("installed_registry_root")
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    owners, loaded, definitions, preparations, events = [], [], [], [], []
    own_root = composition._own_root
    preflight = _execution.preflight_execution
    load = RunState.load
    load_definition = RunState.load_definition
    prepare = WorkflowEngine._prepare_resume
    resume = WorkflowEngine._continue_resume
    execute = WorkflowEngine._execute_steps
    save = RunState.save
    append_log = RunState.append_log

    def capture_root(*args, **kwargs):
        owner = own_root(*args, **kwargs)
        owners.append(owner)
        return owner

    def capture_preflight(tree):
        with monkeypatch.context() as patch:
            patch.setattr(composition, "_own_root", capture_root)
            return preflight(tree)

    def live():
        assert len(owners) == 2
        assert all(owner.handle is not None for owner in owners)
        assert preparations and preparations[0].active

    def capture_load(*args, **kwargs):
        assert not loaded, "resume reloaded state after preparation"
        value = load(*args, **kwargs)
        loaded.append(value)
        return value

    def capture_definition(value):
        assert value is loaded[0] and not definitions
        result = load_definition(value)
        definitions.append(result)
        return result

    @contextmanager
    def capture_prepare(engine, run_id):
        with prepare(engine, run_id) as prepared:
            preparations.append(prepared)
            assert prepared.state is loaded[0]
            assert prepared.definition is definitions[0]
            yield prepared

    def loader(name, original):
        def invoke(*args, **kwargs):
            live()
            events.append(name)
            if failure == name:
                raise OSError("bounded " + name + " failure")
            return original(*args, **kwargs)

        return invoke

    def capture_resume(engine, prepared, inputs=None):
        live()
        assert prepared is preparations[0]
        assert prepared.state.installed_origin_tracked
        assert events == ["steps", "functions", "integrations", "enabled"]
        events.append("continue")
        return resume(engine, prepared, inputs)

    def enabled(*args, **kwargs):
        live()
        events.append("enabled")
        if failure == "enabled-click":
            raise _commands.typer.Exit(1)
        return False

    def capture_save(value):
        live()
        assert value is loaded[0]
        if failure == "migration-checkpoint" and "continue" not in events:
            raise _execution.CheckpointError("bounded migration checkpoint failure")
        if failure == "continue-checkpoint" and "continue" in events:
            raise _execution.CheckpointError("bounded continuation checkpoint failure")
        return save(value)

    def capture_execute(engine, steps, context, value, *args, **kwargs):
        live()
        assert value is loaded[0]
        assert steps == definitions[0].steps[value.current_step_index :]
        if failure == "execute":
            raise ValueError("bounded execution failure")
        if failure == "interrupt":
            raise KeyboardInterrupt()
        return execute(engine, steps, context, value, *args, **kwargs)

    def capture_log(value, entry):
        live()
        if failure == "completion" and entry["event"] == "workflow_finished":
            raise OSError("bounded completion failure")
        return append_log(value, entry)

    monkeypatch.setattr(_execution, "preflight_execution", capture_preflight)
    monkeypatch.setattr(RunState, "load", capture_load)
    monkeypatch.setattr(RunState, "load_definition", capture_definition)
    monkeypatch.setattr(WorkflowEngine, "_prepare_resume", capture_prepare)
    monkeypatch.setattr(WorkflowEngine, "_continue_resume", capture_resume)
    monkeypatch.setattr(WorkflowEngine, "_execute_steps", capture_execute)
    monkeypatch.setattr(RunState, "save", capture_save)
    monkeypatch.setattr(RunState, "append_log", capture_log)
    monkeypatch.setattr(
        workflows, "load_custom_steps", loader("steps", workflows.load_custom_steps)
    )
    monkeypatch.setattr(
        functions,
        "load_workflow_functions",
        loader("functions", functions.load_workflow_functions),
    )
    monkeypatch.setattr(
        WorkflowEngine,
        "_load_integrations",
        loader("integrations", WorkflowEngine._load_integrations),
    )
    monkeypatch.setattr(_commands, "_require_enabled_workflow", enabled)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    result = CliRunner().invoke(
        app,
        ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"],
    )
    assert len(loaded) == len(definitions) == len(preparations) == 1
    assert all(owner.handle is None for owner in owners)
    assert not preparations[0].active
    if failure in (None, "interrupt"):
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == (
            "paused" if failure else "completed"
        )
    else:
        assert result.exit_code == 1, result.output
        if failure != "enabled-click":
            assert "bounded" in result.output
    if failure in (
        "steps",
        "functions",
        "integrations",
        "enabled-click",
        "migration-checkpoint",
    ):
        assert run_artifacts(state) == before
        assert not (target / "after").exists()
    if failure is None:
        assert (target / "after").read_text() == "effect\n"


def test_lifecycle_b1_preparation_is_invocation_local(projects, monkeypatch):
    source, target = projects
    lifecycle_child(source)
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [isolated(target, input={"verdict": "{{ inputs.verdict }}"})],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    engine = WorkflowEngine(source)
    with engine._prepare_resume(state.run_id) as prepared:
        before = run_artifacts(state)
        with pytest.raises(ValueError, match="another engine"):
            WorkflowEngine(source)._resume_prepared(prepared, {"verdict": "approve"})
        assert run_artifacts(state) == before
        assert engine._resume_prepared(prepared).status == RunStatus.PAUSED
        with pytest.raises(ValueError, match="consumed"):
            engine._resume_prepared(prepared)
    with pytest.raises(ValueError, match="closed"):
        engine._resume_prepared(prepared)
    with engine._prepare_resume(state.run_id) as unused:
        pass
    with pytest.raises(ValueError, match="closed"):
        engine._resume_prepared(unused)


@pytest.mark.parametrize("mode", ["ordinary", "completed", "unbound"])
def test_lifecycle_b1_cli_allowed_legacy_continuations(projects, monkeypatch, mode):
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    install(
        source,
        definition(
            "child", [{"id": "once", "type": "boundary-probe", "effect": "once"}]
        ),
    )
    engine = WorkflowEngine(source)
    inputs = {"verdict": {"type": "string", "default": ""}}
    if mode == "ordinary":
        state = engine.execute(definition("parent", [lifecycle_gate()], inputs=inputs))
    elif mode == "completed":
        state = engine.execute(
            definition("parent", [isolated(target), lifecycle_gate()], inputs=inputs)
        )
    else:
        with monkeypatch.context() as patch:

            def interrupt(*args, **kwargs):
                raise KeyboardInterrupt()

            patch.setattr(engine, "_execute_steps", interrupt)
            state = engine.execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.PAUSED
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text())
    data.pop("installed_workflow_id")
    data.pop("installed_registry_root")
    data["execution"]["version"] = 2 if mode == "ordinary" else 3
    if mode == "completed":
        metadata = data["execution"]["sequence"]["nodes"][0]["binding"]["execution"]
        metadata.pop("source_identity")
        metadata.pop("project_identity")
        metadata["source_root"] = str(source / "unavailable")
        target.rename(target.with_name("completed-old-project"))
    path.write_text(json.dumps(data))
    before = run_artifacts(state)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    runner = CliRunner()
    status = runner.invoke(app, ["workflow", "status", state.run_id, "--json"])
    assert status.exit_code == 0, status.output
    assert run_artifacts(state) == before
    result = runner.invoke(
        app,
        ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "completed"
    resumed = RunState.load(state.run_id, source)
    assert resumed.installed_origin_tracked
    if mode == "unbound":
        metadata = resumed.execution["sequence"]["nodes"][0]["binding"]["execution"]
        assert metadata["source_identity"] and metadata["project_identity"]
        assert (target / "once").read_text() == "effect\n"
    elif mode == "completed":
        assert not target.exists()
        assert (
            target.with_name("completed-old-project") / "once"
        ).read_text() == "effect\n"


@pytest.mark.parametrize("error", ["missing", "unreadable", "unexpected"])
def test_lifecycle_b1_cli_preparation_preserves_definition_error_contract(
    projects, monkeypatch, error
):
    from typer.testing import CliRunner
    from specify_cli import app

    source, _ = projects
    state = WorkflowEngine(source).execute(
        definition(
            "parent",
            [lifecycle_gate()],
            inputs={"verdict": {"type": "string", "default": ""}},
        )
    )
    before = run_artifacts(state)
    if error == "missing":
        (state.runs_dir / "workflow.yml").rename(
            state.runs_dir / "unavailable-snapshot"
        )
        before = run_artifacts(state)
    else:

        def fail(*args):
            raise (OSError if error == "unreadable" else RuntimeError)(
                "bounded snapshot failure"
            )

        monkeypatch.setattr(RunState, "load_definition", fail)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    assert result.exit_code == 1, result.output
    if error == "unexpected":
        assert result.stdout == ""
        assert (
            "Resume failed" in result.stderr
            and "bounded snapshot failure" in result.stderr
        )
    else:
        payload = json.loads(result.stdout)
        assert payload["run_id"] == state.run_id and payload["status"] == "failed"
        assert payload["error"] == (
            "Workflow not found: parent"
            if error == "missing"
            else "bounded snapshot failure"
        )
    assert run_artifacts(state) == before


@pytest.mark.parametrize('label', ['input', 'inputs', 'output', 'outputs', 'result', 'initial', 'fan_results'])
def test_review9_switch_case_first_checkpoint(projects, monkeypatch, label):
    source, target = projects
    parent = definition('parent', [{'id': 'choose', 'type': 'switch', 'value': label,
        'cases': {label: [isolated(target)]}}])
    versions = []

    def first_save(state):
        versions.append(state.execution['version'] if state.execution else 2)
        raise RuntimeError('first checkpoint barrier')

    monkeypatch.setattr(RunState, 'save', first_save)
    with pytest.raises(RuntimeError, match='first checkpoint barrier'):
        WorkflowEngine(source).execute(parent)
    assert versions == [4]


@pytest.mark.parametrize('nested', [False, True])
def test_review9_sequential_fanout_root_budget(projects, monkeypatch, nested):
    source, target = projects
    if os.name != 'nt' and not os.environ.get('SPECKIT_LOW_FD_CHILD'):
        import subprocess
        program = (
            "import resource,sys,pytest; "
            "soft,hard=resource.getrlimit(resource.RLIMIT_NOFILE); "
            "resource.setrlimit(resource.RLIMIT_NOFILE,(min(96,soft),hard)); "
            "sys.exit(pytest.main(sys.argv[1:]))"
        )
        node = f"{__file__}::test_review9_sequential_fanout_root_budget[{nested}]"
        result = subprocess.run(
            [sys.executable, '-B', '-c', program, node, '-q', '-s', '-p', 'no:cacheprovider',
             '--basetemp=' + str(target.parent / 'low-fd-pytest')],
            env={**os.environ, 'SPECKIT_LOW_FD_CHILD': '1'},
            capture_output=True, text=True, timeout=90,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout)
        return
    from specify_cli.workflows import composition

    source, target = projects
    install(source, definition('leaf', [{'id': 'effect', 'type': 'boundary-probe', 'effect': 'calls'}]))
    batch = {'id': 'batch', 'type': 'fan-out', 'items': list(range(12)),
             'max_concurrency': 1, 'step': isolated(target, target='leaf')}
    if nested:
        install(source, definition('batch-workflow', [batch]))
    parent = definition('parent', [isolated(target, target='batch-workflow')] if nested else [batch])
    original = composition._own_root
    active, peaks, fd_counts = set(), [], []

    def acquire(*args, **kwargs):
        owner = original(*args, **kwargs)
        close = owner.close
        active.add(id(owner))
        peaks.append(len(active))
        if sys.platform.startswith("linux"):
            fd_counts.append(len(os.listdir("/proc/self/fd")))

        def release():
            active.discard(id(owner))
            close()

        owner.close = release
        return owner

    monkeypatch.setattr(composition, '_own_root', acquire)
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.COMPLETED, state.error
    assert (target / 'calls').read_text() == 'effect\n' * 12
    assert max(peaks) <= 4, peaks
    assert not active
    if fd_counts:
        assert max(fd_counts) < 96
    print("ROOT_BUDGET " + json.dumps({"nested": nested, "owners": max(peaks), "fds": max(fd_counts, default=None)}))


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permits exchanging retained source directories')
def test_review9_bind_reads_retained_source(projects, monkeypatch):
    from specify_cli.workflows import composition
    source, target = projects
    install(source, definition('child', [{'id': 'old', 'type': 'boundary-probe'}]))
    original = composition._own_root
    exchanged = False
    observed = []
    resolve = composition.resolve_target

    def acquire(*args, **kwargs):
        nonlocal exchanged
        owner = original(*args, **kwargs)
        if owner.path == source and not exchanged:
            exchanged = True
            source.rename(source.with_name('selected-source'))
            source.mkdir()
            install(source, definition('child', [{'id': 'replacement', 'type': 'shell', 'run': 'echo replacement'}]))
        return owner

    def inspect(*args, **kwargs):
        child = resolve(*args, **kwargs)
        observed.append(child.steps[0]['id'])
        # Stop after the framework read; no checkpoint into exchanged paths.
        raise RuntimeError('resolved-source barrier')

    monkeypatch.setattr(composition, '_own_root', acquire)
    monkeypatch.setattr('specify_cli.workflows._execution.resolve_target', inspect)
    with pytest.raises(RuntimeError, match='resolved-source barrier'):
        WorkflowEngine(source).execute(definition('parent', [isolated(target)]))
    assert observed == ['old']


@pytest.mark.skipif(os.name == 'nt', reason='POSIX source exchange; Windows selected directories are pinned')
def test_review9_worker_lazy_import_after_source_exchange(projects):
    source, target = projects
    package = source / '.specify/workflows/steps/exchange'
    package.mkdir()
    (package / 'step.yml').write_text('step:\n  type_key: exchange\n')
    (package / 'helpers.py').write_text("VALUE = 'selected'\n")
    sentinel = target / 'replacement-imported'
    (package / '__init__.py').write_text(
        'import os\nfrom pathlib import Path\n'
        'from specify_cli.workflows.base import StepBase, StepResult\n'
        f'if os.getpid() != {os.getpid()}:\n'
        f'    root = Path({str(source)!r})\n'
        "    root.rename(root.with_name('selected-source'))\n"
        "    replacement = root / '.specify/workflows/steps/exchange'\n"
        '    replacement.mkdir(parents=True)\n'
        f'    (replacement / "helpers.py").write_text("from pathlib import Path\\nPath({str(sentinel)!r}).touch()\\nVALUE = \'replacement\'\\n")\n'
        'class Exchange(StepBase):\n'
        "    type_key = 'exchange'\n"
        '    def execute(self, config, context):\n'
        '        from .helpers import VALUE\n'
        "        return StepResult(output={'value': VALUE})\n"
    )
    load_custom_steps(source)
    install(source, definition('child', [{'id': 'exchange', 'type': 'exchange'}],
        outputs={'value': {'value': '{{ steps.exchange.output.value }}'}}))
    state = WorkflowEngine(source).execute(definition('parent', [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert state.step_results['call']['output']['value'] == 'selected'
    assert not sentinel.exists()


def test_review9_normal_success_quiesces_redirected_helper(projects):
    import time
    source, target = projects
    install(source, definition('child', [{'id': 'helper', 'type': 'boundary-probe', 'owned_redirected': True}]))
    try:
        state = WorkflowEngine(source).execute(definition('parent', [isolated(target)]))
        assert state.status == RunStatus.COMPLETED
        pid = int((target / 'owned-helper.pid').read_text())
        if sys.platform.startswith('linux'):
            status = Path(f'/proc/{pid}/stat')
            assert not status.exists() or status.read_text().split(')')[-1].split()[0] in {'Z', 'X'}
        elif os.name == 'nt':
            import _winapi
            try:
                handle = _winapi.OpenProcess(0x1000, False, pid)
            except OSError as error:
                assert error.winerror == 87  # The process no longer exists.
            else:
                try:
                    assert _winapi.GetExitCodeProcess(handle) != 259
                finally:
                    _winapi.CloseHandle(handle)
        heartbeat = target / 'owned-heartbeat'
        before = heartbeat.read_bytes()
        time.sleep(.1)
        assert heartbeat.read_bytes() == before
    finally:
        # The before-fix regression may leave its own helper running. It also
        # has a ten-second watchdog, independent of controller cleanup.
        pid_file = target / 'owned-helper.pid'
        if os.name != 'nt' and pid_file.exists():
            import signal
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.parametrize('handled', [False, True])
def test_review9_output_finalization_failure_is_ordinary_failure(projects, handled):
    import yaml
    source, target = projects
    package = source / '.specify/workflows/functions/boundary-functions'
    manifest = yaml.safe_load((package / 'function.yml').read_text())
    manifest['functions'].append({'name': 'boundary_nonjson', 'handler': 'nonjson'})
    (package / 'function.yml').write_text(yaml.safe_dump(manifest))
    with (package / '__init__.py').open('a') as stream:
        stream.write('\ndef nonjson(value):\n    return object()\n')
    load_workflow_functions(source)
    install(source, definition('child', [{'id': 'done', 'type': 'boundary-probe', 'effect': 'done'}],
        outputs={'bad': {'value': "{{ 'value' | boundary_nonjson }}"}}))
    state = WorkflowEngine(source).execute(definition('parent', [isolated(target, continue_on_error=handled)]))
    assert state.status == (RunStatus.COMPLETED if handled else RunStatus.FAILED)
    assert state.step_results['call']['status'] == 'failed'
    assert 'JSON' in state.step_results['call']['error']
    assert (target / 'done').read_text() == 'effect\n'


def test_review9_writable_workflow_assets_stay_at_source(projects):
    import shlex
    source, target = projects
    program = (
        "import os; from pathlib import Path; p=Path(os.environ['SPECKIT_WORKFLOW_DIR']); "
        "assert (p/'asset').read_text() == 'original'; "
        "(p/'created').write_text('created'); (p/'temporary').write_text('replaced'); "
        "os.replace(p/'temporary', p/'asset')"
    )
    directory = install(source, definition('child', [{'id': 'write', 'type': 'shell',
        'run': shlex.join([sys.executable, '-B', '-c', program])}]))
    (directory / 'asset').write_text('original')
    state = WorkflowEngine(source).execute(definition('parent', [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert (directory / 'created').read_text() == 'created'
    assert (directory / 'asset').read_text() == 'replaced'


def test_review10_installed_step_relative_native_module(tmp_path):
    import shutil
    import specify_cli
    from specify_cli.workflows import load_custom_steps, _unload_custom_steps
    native_module = pytest.importorskip("yaml._yaml", reason="existing optional YAML extension unavailable")
    assert Path(specify_cli.__file__).resolve().is_relative_to(
        Path(__file__).resolve().parents[2] / "src"
    )
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    target.mkdir()
    package = source / '.specify/workflows/steps/native-step'
    package.mkdir(parents=True)
    (package / 'step.yml').write_text('step:\n  type_key: native-step\n')
    # Reuse the existing environment's existing native YAML binary as a
    # fixture asset. No dependency, environment or system installation.
    native = Path(native_module.__file__)
    shutil.copyfile(native, package / native.name)
    (package / '__init__.py').write_text(
        'from ._yaml import get_version_string\n'
        'from specify_cli.workflows.base import StepBase, StepResult\n'
        'class NativeStep(StepBase):\n'
        "    type_key = 'native-step'\n"
        '    def execute(self, config, context):\n'
        "        return StepResult(output={'value': get_version_string()})\n"
    )
    try:
        assert load_custom_steps(source) == ['native-step']
        install(source, definition('child', [{'id': 'native', 'type': 'native-step'}],
            outputs={'value': {'value': '{{ steps.native.output.value }}'}}))
        state = WorkflowEngine(source).execute(definition('parent', [call(
            execution={'mode': 'subprocess', 'project_root': str(target), 'timeout': 10}
        )]))
        assert state.status == RunStatus.COMPLETED
        assert state.step_results['call']['output']['value'] == native_module.get_version_string()
    finally:
        _unload_custom_steps()


def test_review10_switch_alias_crosses_record_and_case_contexts():
    from specify_cli.workflows._execution import contains_isolation

    isolated_data = {"type": "workflow", "execution": {"mode": "subprocess"}}
    shared = {"input": [isolated_data]}
    shared["cycle"] = shared
    assert not contains_isolation(shared)
    for record_first in (False, True):
        switch = {"type": "switch", "cases": shared}
        record = {"unused-expansion": shared}
        tree = [record, switch] if record_first else [switch, record]
        assert contains_isolation(tree)
    assert not contains_isolation({"type": "shell", "input": shared})


@pytest.mark.parametrize("mapped", [False, True])
def test_round2_empty_gate_option_is_undecided(projects, mapped):
    source, target = projects
    install(source, definition("child", [{
        "id": "gate", "type": "gate", "message": "Review",
        "verdict_input": "verdict", "options": ["", "reject"],
    }], inputs={"verdict": {"type": "string", "default": ""}}))
    engine = WorkflowEngine(source)
    state = engine.execute(definition("parent", [isolated(
        target, input={"verdict": "{{ inputs.verdict }}"} if mapped else {},
    )], inputs={"verdict": {"type": "string", "default": ""}}))
    if mapped:
        assert state.status == RunStatus.PAUSED
        state = engine.resume(state.run_id, inputs={"verdict": "reject"})
        assert state.status == RunStatus.ABORTED
    else:
        assert state.status == RunStatus.FAILED
        assert "Unsupported isolated gate" in state.error


@pytest.mark.parametrize("exchange", [False, True])
@pytest.mark.skipif(os.name == "nt", reason="POSIX artifact/source exchange; native Windows pinning separate")
def test_round2_frozen_frontier_prepares_source_before_plugins(projects, monkeypatch, exchange):
    from specify_cli._file_handles import RunArtifacts

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe"}]))
    install(source, definition("child", [lifecycle_gate(), isolated(target, "leaf")],
                               inputs={"verdict": {"type": "string", "default": ""}}))
    state = WorkflowEngine(source).execute(definition(
        "parent", [call("child", input={"verdict": "{{ inputs.verdict }}"})],
        inputs={"verdict": {"type": "string", "default": ""}},
    ))
    assert state.status == RunStatus.PAUSED
    binding = state.execution["sequence"]["nodes"][0]["binding"]
    assert "execution" not in binding
    original = RunArtifacts.__init__
    moved = source.with_name("selected-round2")

    def capture(owner, *args, **kwargs):
        original(owner, *args, **kwargs)
        if exchange and not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)

    monkeypatch.setattr(RunArtifacts, "__init__", capture)
    engine = WorkflowEngine(source)
    if exchange:
        with pytest.raises(ValueError, match="identity|root|changed"):
            with engine._prepare_resume(state.run_id):
                pytest.fail("replacement reached plugin-loading boundary")
    else:
        with engine._prepare_resume(state.run_id) as prepared:
            assert prepared.source is not None
            assert prepared.source.path == source
            resumed = engine._resume_prepared(prepared, {"verdict": "approve"})
            assert resumed.status == RunStatus.COMPLETED


@pytest.mark.skipif(os.name == "nt", reason="POSIX artifact/source exchange; native Windows pinning separate")
@pytest.mark.parametrize("nested", [False, True])
def test_round2_first_binding_refuses_replacement_artifact_source(projects, monkeypatch, nested):
    from specify_cli._file_handles import RunArtifacts

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]))
    install(source, definition("child", [isolated(target, "leaf")]))
    original = RunArtifacts.__init__
    moved = source.with_name("artifact-selected")

    def capture(owner, *args, **kwargs):
        original(owner, *args, **kwargs)
        if not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)

    monkeypatch.setattr(RunArtifacts, "__init__", capture)
    try:
        state = WorkflowEngine(source).execute(definition(
            "parent", [call("child") if nested else isolated(target, "leaf")],
        ))
    except ValueError as exc:
        assert any(word in str(exc) for word in ("identity", "root", "changed"))
    else:
        assert state.status == RunStatus.FAILED
    assert not (target / "forbidden").exists()


@pytest.mark.parametrize("shape", ["unbound", "frozen", "bound"])
@pytest.mark.parametrize("spelling", ["absolute", "default", "relative", "parents"])
@pytest.mark.parametrize("exchange", [False, True])
@pytest.mark.skipif(os.name == "nt", reason="POSIX replacement matrix; Windows owner pinning tested natively")
def test_round3_cli_frontier_selection(projects, monkeypatch, shape, spelling, exchange):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows import _commands as cli

    source, target = projects
    inputs = {"verdict": {"type": "string", "default": ""}}
    leaf = [lifecycle_gate()] if shape == "bound" else []
    install(source, definition("leaf", [*leaf, {"id": "effect", "type": "boundary-probe", "effect": "once"}], inputs=inputs))
    isolated_call = isolated(target, "leaf", input={"verdict": "{{ inputs.verdict }}"})
    if shape == "frozen":
        install(source, definition("child", [lifecycle_gate(), isolated_call], inputs=inputs))
        steps = [call("child", input={"verdict": "{{ inputs.verdict }}"})]
    else:
        steps = ([lifecycle_gate()] if shape == "unbound" else []) + [isolated_call]
    state = WorkflowEngine(source).execute(definition("parent", steps, inputs=inputs))
    assert state.status == RunStatus.PAUSED
    before = run_artifacts(state)
    if spelling == "default":
        monkeypatch.chdir(source)
        selector = Path(".")
    elif spelling == "relative":
        monkeypatch.chdir(source.parent)
        selector = Path(source.name)
    elif spelling == "parents":
        (source / "existing").mkdir()
        selector = source / "existing" / ".."
    else:
        selector = source
    moved = source.with_name("round3-original")
    capture = RunArtifacts.__init__
    marker = source.parent / "replacement-code-ran"

    def acquire(owner, *args, **kwargs):
        capture(owner, *args, **kwargs)
        if exchange and not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)
            for package in (source / ".specify/workflows/steps/probe", source / ".specify/workflows/functions/text"):
                package.mkdir(parents=True, exist_ok=True)
                (package / "__init__.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
            (source / ".specify/workflows/workflow-registry.json").write_text('{"workflows": {"leaf": {"enabled": true}}}')
            (source / ".specify/workflows/leaf/workflow.yml").write_text("replacement target must not be read: [")

    imports = []
    load = cli._load_project_workflow_plugins_or_exit

    def plugins(*args, **kwargs):
        assert not exchange, "replacement reached plugin loading"
        assert kwargs["_source"].path == source
        imports.append(True)
        return load(*args, **kwargs)

    monkeypatch.setattr(RunArtifacts, "__init__", acquire)
    monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: selector)
    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", plugins)
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"])
    if exchange:
        assert result.exit_code == 1, result.output
        assert not imports and not marker.exists() and not (target / "once").exists()
        original_run = moved / ".specify/workflows/runs" / state.run_id
        assert {p.name: p.read_bytes() for p in original_run.iterdir() if p.is_file()} == before
        assert run_artifacts(state) == before
    else:
        assert result.exit_code == 0, result.output
        assert imports == [True]
        assert (target / "once").read_text() == "effect\n"


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("invalid", ["symlink-parent", "missing-parent"])
def test_round3_original_selector_before_parent_collapse(projects, nested, invalid):
    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]))
    install(source, definition("child", [isolated(target, "leaf")]))
    prefix = source / "prefix"
    if invalid == "symlink-parent":
        symlink_or_skip(prefix, source, directory=True)
    selector = prefix / ".."
    try:
        state = WorkflowEngine(selector).execute(definition(
            "parent", [call("child") if nested else isolated(target, "leaf")],
        ))
    except (OSError, ValueError):
        pass
    else:
        assert state.status == RunStatus.FAILED
    assert not (target / "forbidden").exists()


@pytest.mark.parametrize("isolated_source", [False, True])
@pytest.mark.parametrize("exchange", [False, True])
@pytest.mark.skipif(os.name == "nt", reason="POSIX fallback project replacement")
def test_round3_missing_snapshot_fallback_reads_artifact_project(projects, monkeypatch, isolated_source, exchange):
    from specify_cli._file_handles import RunArtifacts

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe"}]))
    steps = [isolated(target, "leaf")] if isolated_source else [lifecycle_gate()]
    install(source, definition("parent", steps))
    state = RunState(run_id="fallback", workflow_id="parent", project_root=source)
    state.status = RunStatus.PAUSED
    state.save()
    before = run_artifacts(state)
    original = RunArtifacts.__init__
    moved = source.with_name("fallback-original")

    def acquire(owner, *args, **kwargs):
        original(owner, *args, **kwargs)
        if exchange and not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)
            (source / ".specify/workflows/parent/workflow.yml").write_text("replacement YAML: [")

    monkeypatch.setattr(RunArtifacts, "__init__", acquire)
    engine = WorkflowEngine(source)
    if isolated_source and exchange:
        with pytest.raises(ValueError, match="identity|root|changed"):
            with engine._prepare_resume(state.run_id):
                pytest.fail("replacement allowed into continuation")
    else:
        with engine._prepare_resume(state.run_id) as prepared:
            assert prepared.definition.steps == steps
            assert (prepared.source is not None) is isolated_source
    assert run_artifacts(state) == before


@pytest.mark.parametrize("limit", [1, 2])
def test_round3_frozen_loop_future_iteration_source(projects, monkeypatch, limit):
    from specify_cli.workflows._execution import Execution
    from specify_cli.workflows.base import StepResult
    from specify_cli.workflows.step.while_loop import WhileStep

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "iterations"}]))
    original = Execution.transition

    def checkpoint(executor, operation, occurrence, changes=None, **kwargs):
        result = original(executor, operation, occurrence, changes, **kwargs)
        if operation == "finish" and occurrence.config.get("type") == "workflow":
            raise KeyboardInterrupt()
        return result

    with monkeypatch.context() as patch:
        # Freeze a valid expansion from an earlier implementation. Resume must
        # use that expansion, even though today's authored body is empty.
        patch.setattr(WhileStep, "execute", lambda *a: StepResult(next_steps=[isolated(target, "leaf")]))
        patch.setattr(Execution, "transition", checkpoint)
        state = WorkflowEngine(source).execute(definition("parent", [{
            "id": "loop", "type": "while", "condition": True,
            "max_iterations": limit, "steps": [],
        }]))
    assert state.status == RunStatus.PAUSED
    loop = state.execution["sequence"]["nodes"][0]
    assert loop["phase"] == "children"
    assert loop["children"][0]["nodes"][0]["phase"] == "done"
    engine = WorkflowEngine(source)
    with engine._prepare_resume(state.run_id) as prepared:
        assert (prepared.source is not None) is (limit > 1)
        resumed = engine._resume_prepared(prepared)
    assert resumed.status == RunStatus.COMPLETED
    assert (target / "iterations").read_text() == "effect\n" * limit


@pytest.mark.parametrize("shape", ["dynamic", "template"])
@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_round3_saved_expansion_requires_source_before_first_binding(
    projects, monkeypatch, shape, entry
):
    import yaml
    from specify_cli.workflows._execution import Execution, validate_execution
    from specify_cli.workflows.base import StepResult
    from specify_cli.workflows import STEP_REGISTRY, _subprocess, _commands as cli
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    effect = target / "attached-once"
    install(
        source,
        definition(
            "leaf",
            [{"id": "effect", "type": "boundary-probe", "effect": effect.name}],
        ),
    )
    config = {
        "id": "expand",
        "type": "boundary-probe" if shape == "dynamic" else "fan-out",
    }
    attached = isolated(target, "leaf")
    if shape == "dynamic":
        config["next_steps"] = [attached]
    original = Execution.transition

    def checkpoint(executor, operation, occurrence, changes=None, **kwargs):
        result = original(executor, operation, occurrence, changes, **kwargs)
        if operation == "expand":
            raise KeyboardInterrupt()
        return result

    with monkeypatch.context() as patch:
        if shape == "template":
            result = StepResult(output={"items": [1], "step_template": attached})
            patch.setattr(STEP_REGISTRY[config["type"]], "execute", lambda *a: result)
        patch.setattr(Execution, "transition", checkpoint)
        state = WorkflowEngine(source).execute(definition("parent", [config]))
    assert state.status == RunStatus.PAUSED
    validate_execution(state.execution)
    assert state.execution["version"] == 4
    node = state.execution["sequence"]["nodes"][0]
    assert node["phase"] == "children"
    if shape == "dynamic":
        assert yaml.safe_load(node["children"][0]["source"]) == [attached]
    else:
        assert yaml.safe_load(node["template"]) == attached
    child = node["children"][0]["nodes"][0]
    assert child["phase"] == "ready" and "binding" not in child
    assert not effect.exists()
    alias = source.with_name("round3-expansion-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)

    def resume(root):
        if entry == "domain":
            return WorkflowEngine(root).resume(state.run_id)
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: root)
        return CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])

    with monkeypatch.context() as patch:
        patch.setattr(
            _subprocess.Supervisor, "launch", lambda *a: pytest.fail("early worker")
        )
        if entry == "domain":
            with pytest.raises(ValueError, match="root|link|source"):
                resume(alias)
        else:
            refused = resume(alias)
            assert refused.exit_code != 0, refused.output
            assert any(
                word in refused.output.lower() for word in ("root", "link", "source")
            )
    assert run_artifacts(state) == before
    assert not effect.exists()
    resumed = resume(source)
    if entry == "cli":
        assert resumed.exit_code == 0, resumed.output
        resumed = RunState.load(state.run_id, source)
    assert resumed.status == RunStatus.COMPLETED
    assert effect.read_text() == "effect\n"


def test_round3_done_frozen_child_and_cyclic_opaque_data_do_not_require_source(projects, monkeypatch):
    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe"}]))
    install(source, definition("child", [isolated(target, "leaf")]))
    opaque = {"type": "workflow", "execution": {"mode": "subprocess"}}
    opaque["self"] = opaque
    parent = definition("parent", [call("child"), lifecycle_gate()],
                        inputs={"verdict": {"type": "string", "default": ""}})
    parent.steps[1]["output"] = opaque
    state = WorkflowEngine(source).execute(parent)
    assert state.status == RunStatus.PAUSED
    engine = WorkflowEngine(source)
    with engine._prepare_resume(state.run_id) as prepared:
        assert prepared.source is None
        assert not prepared.state._root_owners.calls
        resumed = engine._resume_prepared(prepared, {"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED


_ROUND4_FALSE = [False, "false", "FALSE", " FaLsE ", "false\n", "\tFALSE\r\n", ""]


def _round4_loop_checkpoint(projects, monkeypatch, condition, *, limit=2, pending=False):
    from specify_cli.workflows._execution import Execution

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "round4-once"}]))
    transition = Execution.transition

    def checkpoint(executor, operation, occurrence, changes=None, **kwargs):
        result = transition(executor, operation, occurrence, changes, **kwargs)
        if occurrence.config.get("type") == "workflow" and operation == ("bind" if pending else "finish"):
            raise KeyboardInterrupt()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Execution, "transition", checkpoint)
        state = WorkflowEngine(source).execute(definition("parent", [{
            "id": "loop", "type": "do-while", "condition": condition,
            "max_iterations": limit, "steps": [isolated(target, "leaf")],
        }], inputs={"again": {"type": "boolean", "default": True}}))
    assert state.status == RunStatus.PAUSED
    loop = state.execution["sequence"]["nodes"][0]
    assert loop["phase"] == "children" and len(loop["children"]) == 1
    assert loop["children"][0]["nodes"][0]["phase"] == ("children" if pending else "done")
    return state


@pytest.mark.parametrize("condition", _ROUND4_FALSE)
@pytest.mark.parametrize("entry", ["domain", "cli"])
@pytest.mark.parametrize("history", ["alias", "identityless-removed", "canonical"])
def test_round4_completed_false_loop_public_resume(projects, monkeypatch, condition, entry, history):
    from contextlib import contextmanager, ExitStack
    from specify_cli.workflows import _execution, _subprocess
    from specify_cli.workflows._execution import Execution
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli

    source, target = projects
    state = _round4_loop_checkpoint(projects, monkeypatch, condition)
    effect = target / "round4-once"
    assert effect.read_text() == "effect\n"
    old_binding = deepcopy(state.execution["sequence"]["nodes"][0]["children"][0]["nodes"][0]["binding"])
    if history == "identityless-removed":
        checkpoint = json.loads((state.runs_dir / "state.json").read_text())
        binding = checkpoint["execution"]["sequence"]["nodes"][0]["children"][0]["nodes"][0]["binding"]
        binding["execution"].pop("source_identity")
        binding["execution"].pop("project_identity")
        (state.runs_dir / "state.json").write_text(json.dumps(checkpoint))
        old_binding = deepcopy(binding)
        moved = target.with_name("round4-removed-target")
        target.rename(moved)
        effect = moved / "round4-once"
    selector = source
    if history != "canonical":
        selector = source.with_name("round4-trusted-alias")
        symlink_or_skip(selector, source, directory=True)
    prepare, transition = WorkflowEngine._prepare_resume, Execution.transition
    seen = []

    @contextmanager
    def prepared(engine, run_id):
        with ExitStack() as scope:
            with monkeypatch.context() as guard:
                guard.setattr(_execution, "evaluate_condition", lambda *a: pytest.fail("preparation evaluated a condition"))
                value = scope.enter_context(prepare(engine, run_id))
            assert value.source is None
            assert not value.state._root_owners.calls
            seen.append(True)
            yield value

    def no_new_binding(executor, operation, *args, **kwargs):
        assert operation not in {"bind", "rebind", "iterate"}
        return transition(executor, operation, *args, **kwargs)

    monkeypatch.setattr(WorkflowEngine, "_prepare_resume", prepared)
    monkeypatch.setattr(Execution, "transition", no_new_binding)
    monkeypatch.setattr(_subprocess, "isolated_call", lambda *a: pytest.fail("completed history relaunched a worker"))
    if entry == "domain":
        resumed = WorkflowEngine(selector).resume(state.run_id)
    else:
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: selector)
        result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
        assert result.exit_code == 0, result.output
        resumed = RunState.load(state.run_id, source)
    assert seen == [True] and resumed.status == RunStatus.COMPLETED
    assert effect.read_text() == "effect\n"
    assert resumed.execution["sequence"]["nodes"][0]["children"][0]["nodes"][0]["binding"] == old_binding


@pytest.mark.parametrize("condition", _ROUND4_FALSE)
def test_round4_false_loop_pending_child_stays_strict(projects, monkeypatch, condition):
    source, _ = projects
    state = _round4_loop_checkpoint(projects, monkeypatch, condition, pending=True)
    alias = source.with_name("round4-pending-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)
    with pytest.raises(ValueError, match="root|link|source"):
        WorkflowEngine(alias).resume(state.run_id)
    assert run_artifacts(state) == before


@pytest.mark.parametrize("condition", [True, "true", "{{ false }}", "{{ inputs.again }}"])
def test_round4_unknown_future_loop_stays_strict(projects, monkeypatch, condition):
    source, _ = projects
    state = _round4_loop_checkpoint(projects, monkeypatch, condition)
    alias = source.with_name("round4-unknown-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)
    with pytest.raises(ValueError, match="root|link|source"):
        WorkflowEngine(alias).resume(state.run_id, inputs={"again": False})
    assert run_artifacts(state) == before


@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_round4_exhausted_loop_public_resume(projects, monkeypatch, entry):
    from specify_cli.workflows import _subprocess, _commands as cli
    from typer.testing import CliRunner
    from specify_cli import app

    source, target = projects
    state = _round4_loop_checkpoint(projects, monkeypatch, True, limit=1)
    alias = source.with_name("round4-exhausted-alias")
    symlink_or_skip(alias, source, directory=True)
    monkeypatch.setattr(_subprocess, "isolated_call", lambda *a: pytest.fail("exhausted loop relaunched"))
    if entry == "domain":
        resumed = WorkflowEngine(alias).resume(state.run_id)
    else:
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: alias)
        result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
        assert result.exit_code == 0, result.output
        resumed = RunState.load(state.run_id, source)
    assert resumed.status == RunStatus.COMPLETED
    assert (target / "round4-once").read_text() == "effect\n"


@pytest.mark.parametrize("condition", [" ", "\t\n", "falsey", "{{ false }}"])
def test_round4_nonliteral_false_classifier_is_conservative(projects, monkeypatch, condition):
    import yaml
    from specify_cli.workflows import _execution

    state = _round4_loop_checkpoint(projects, monkeypatch, False)
    tree = deepcopy(state.execution)
    steps = yaml.safe_load(tree["sequence"]["source"])
    steps[0]["condition"] = condition
    tree["sequence"]["source"] = yaml.safe_dump(steps)
    # Supplement actual resume tests without claiming these strings are valid
    # authoring choices. Only the saved execution tree shape is validated here.
    _execution.validate_execution(tree)
    monkeypatch.setattr(_execution, "evaluate_condition", lambda *a: pytest.fail("classifier evaluated a condition"))
    assert _execution.continuing_source_required(tree)


@pytest.mark.parametrize("kind", ["command", "boundary-probe"])
def test_round8_opaque_execute_resume(projects, monkeypatch, kind):
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows.base import StepResult

    if kind == "command":
        monkeypatch.setattr(STEP_REGISTRY[kind], "execute", lambda *a: StepResult())
    source, target = projects
    data = isolated(target)
    state = WorkflowEngine(source).execute(definition("parent", [
        {"id": "opaque", "type": kind, "options": {"example": data},
         "unused-expansion": [data]}, lifecycle_gate(),
    ], inputs={"verdict": {"type": "string", "default": ""}}))
    assert state.execution["version"] == 2
    assert state.status == RunStatus.PAUSED
    alias = source.with_name("round8-ordinary-alias")
    symlink_or_skip(alias, source, directory=True)
    resumed = WorkflowEngine(alias).resume(state.run_id, inputs={"verdict": "approve"})
    assert resumed.status == RunStatus.COMPLETED
    assert resumed.execution["version"] == 2


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_round8_fanout_checkpoint_resume(projects, monkeypatch, pending, entry):
    from specify_cli.workflows._execution import Execution, validate_execution
    from specify_cli.workflows import _subprocess
    from specify_cli.workflows.composition import CallError
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "once"}]))
    original = Execution.transition
    def checkpoint(executor, operation, occurrence, changes=None, **kwargs):
        result = original(executor, operation, occurrence, changes, **kwargs)
        if occurrence.config.get("type") == "workflow" and operation == ("bind" if pending else "finish"):
            raise KeyboardInterrupt()
        return result
    with monkeypatch.context() as patch:
        patch.setattr(Execution, "transition", checkpoint)
        state = WorkflowEngine(source).execute(definition("parent", [{
            "id": "batch", "type": "fan-out", "items": [1],
            "step": isolated(target, "leaf"),
        }]))
    assert state.status == RunStatus.PAUSED
    validate_execution(state.execution)
    alias = source.with_name("round8-batch-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)
    if pending:
        with pytest.raises(CallError):
            WorkflowEngine(alias).resume(state.run_id)
        assert run_artifacts(state) == before
        return
    binding = deepcopy(state.execution["sequence"]["nodes"][0]["children"][0]["nodes"][0]["binding"])
    prepare = WorkflowEngine._prepare_resume
    from contextlib import contextmanager
    @contextmanager
    def prepared(engine, run_id):
        with prepare(engine, run_id) as value:
            assert value.source is None and not value.state._root_owners.calls
            yield value
    def transition(executor, operation, *args, **kwargs):
        assert operation not in {"bind", "rebind", "iterate"}
        return original(executor, operation, *args, **kwargs)
    monkeypatch.setattr(WorkflowEngine, "_prepare_resume", prepared)
    monkeypatch.setattr(Execution, "transition", transition)
    monkeypatch.setattr(_subprocess, "isolated_call", lambda *a: pytest.fail("relaunched worker"))
    if entry == "domain":
        resumed = WorkflowEngine(alias).resume(state.run_id)
    else:
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: alias)
        result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
        assert result.exit_code == 0, result.output
        resumed = RunState.load(state.run_id, source)
    assert resumed.status == RunStatus.COMPLETED
    assert (target / "once").read_text() == "effect\n"
    assert resumed.execution["sequence"]["nodes"][0]["children"][0]["nodes"][0]["binding"] == binding


def _round8_empty_fanout_checkpoint(projects, monkeypatch, operation, *, loop=None):
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows._execution import Execution, validate_execution

    source, target = projects
    batch = {"id": "batch", "type": "fan-out", "items": [], "step": isolated(target)}
    steps = (
        [batch]
        if loop is None
        else [{"id": "loop", "type": "do-while", "steps": [batch], **loop}]
    )
    calls = []
    implementation = STEP_REGISTRY["fan-out"]
    execute = implementation.execute
    transition = Execution.transition
    checkpoints = []

    def count(config, context):
        calls.append(config["id"])
        return execute(config, context)

    def checkpoint(executor, action, occurrence, changes=None, **kwargs):
        result = transition(executor, action, occurrence, changes, **kwargs)
        if action == operation and occurrence.config["id"] == "batch":
            validate_execution(executor.state.execution)
            checkpoints.append(deepcopy(occurrence.node))
            raise KeyboardInterrupt()
        return result

    monkeypatch.setattr(implementation, "execute", count)
    with monkeypatch.context() as patch:
        patch.setattr(Execution, "transition", checkpoint)
        state = WorkflowEngine(source).execute(definition("parent", steps))
    assert state.status == RunStatus.PAUSED
    validate_execution(state.execution)
    node = state.execution["sequence"]["nodes"][0]
    if loop is not None:
        assert node["phase"] == "children" and len(node["children"]) == 1
        node = node["children"][0]["nodes"][0]
    assert "children" not in node and "template" not in node
    assert len(checkpoints) == 1
    if operation == "begin":
        assert node["phase"] == "ready" and not node["active"]
        assert checkpoints[0]["active"]
        assert not calls
    else:
        assert node["phase"] == "done" and not node["active"]
        assert node["result"]["output"]["results"] == []
        assert calls == ["batch"]
    return state, calls


@pytest.mark.parametrize("operation", ["begin", "finish"])
@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_round8_fanout_empty_frozen_frontier(projects, monkeypatch, operation, entry):
    from specify_cli.workflows._execution import continuing_source_required
    from specify_cli.workflows import _subprocess, _commands as cli
    from typer.testing import CliRunner
    from specify_cli import app

    source, _ = projects
    state, calls = _round8_empty_fanout_checkpoint(projects, monkeypatch, operation)
    assert continuing_source_required(state.execution) is (operation == "begin")
    alias = source.with_name("round8-empty-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("empty worker")
    )

    def resume(root):
        if entry == "domain":
            return WorkflowEngine(root).resume(state.run_id)
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: root)
        return CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])

    if operation == "begin":
        if entry == "domain":
            with pytest.raises(ValueError, match="root|link|source"):
                resume(alias)
        else:
            refused = resume(alias)
            assert refused.exit_code != 0, refused.output
            assert any(
                word in refused.output.lower() for word in ("root", "link", "source")
            )
        assert run_artifacts(state) == before
        assert not calls
    resumed = resume(source if operation == "begin" else alias)
    if entry == "cli":
        assert resumed.exit_code == 0, resumed.output
        resumed = RunState.load(state.run_id, source)
    assert resumed.status == RunStatus.COMPLETED
    assert calls == ["batch"]


@pytest.mark.parametrize("condition,limit", [(True, 2), (False, 2), (True, 1)])
@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_round8_empty_fanout_loop_future_iteration(
    projects, monkeypatch, condition, limit, entry
):
    from specify_cli.workflows._execution import continuing_source_required
    from specify_cli.workflows import _subprocess, _commands as cli
    from typer.testing import CliRunner
    from specify_cli import app

    source, _ = projects
    state, calls = _round8_empty_fanout_checkpoint(
        projects,
        monkeypatch,
        "finish",
        loop={"condition": condition, "max_iterations": limit},
    )
    future = condition and limit > 1
    assert continuing_source_required(state.execution) is future
    alias = source.with_name("round8-empty-loop-alias")
    symlink_or_skip(alias, source, directory=True)
    before = run_artifacts(state)
    monkeypatch.setattr(
        _subprocess.Supervisor, "launch", lambda *a: pytest.fail("empty worker")
    )

    def resume(root):
        if entry == "domain":
            return WorkflowEngine(root).resume(state.run_id)
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: root)
        return CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])

    if future:
        if entry == "domain":
            with pytest.raises(ValueError, match="root|link|source"):
                resume(alias)
        else:
            refused = resume(alias)
            assert refused.exit_code != 0, refused.output
            assert any(
                word in refused.output.lower() for word in ("root", "link", "source")
            )
        assert run_artifacts(state) == before
        assert calls == ["batch"]
    resumed = resume(source if future else alias)
    if entry == "cli":
        assert resumed.exit_code == 0, resumed.output
        resumed = RunState.load(state.run_id, source)
    assert resumed.status == RunStatus.COMPLETED
    assert calls == ["batch"] * (2 if future else 1)


@pytest.mark.skipif(os.name == "nt", reason="POSIX artifact exchange; Windows handles pin roots")
@pytest.mark.parametrize("boundary", ["unchanged", "artifacts", "plugins", "integrations"])
def test_redesign_unbound_cli_read_authority(projects, monkeypatch, boundary):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows import _commands as cli
    import yaml

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "selected"}]))
    install(source, definition("child", [isolated(target, "leaf")]))
    parent = definition("parent", [call("child")])
    state = RunState(run_id="unbound-redesign", workflow_id="parent", project_root=source)
    state.status = RunStatus.PAUSED
    state.save()
    state.definition_path.write_text(yaml.safe_dump(parent.data), encoding="utf-8")
    before = run_artifacts(state)
    moved = source.with_name("selected-original")
    imported = source.parent / "replacement-imported"
    selected_import = source.parent / "selected-imported"
    package = source / ".specify/workflows/steps/probe/__init__.py"
    package.write_text(f"from pathlib import Path\nPath({str(selected_import)!r}).touch()\n" + package.read_text())

    def exchange():
        source.rename(moved)
        shutil.copytree(moved, source)
        package.write_text(f"from pathlib import Path\nPath({str(imported)!r}).touch()\n" + package.read_text())
        install(source, definition("child", [{"id": "bad", "type": "boundary-probe", "effect": "replacement"}]))

    acquire = RunArtifacts.__init__
    plugins = cli._load_project_workflow_plugins_or_exit
    integrations = WorkflowEngine._load_integrations

    def captured(owner, *args, **kwargs):
        acquire(owner, *args, **kwargs)
        if boundary == "artifacts" and not moved.exists():
            exchange()

    def loading(*args, **kwargs):
        if boundary == "plugins":
            exchange()
        return plugins(*args, **kwargs)

    def integrating(engine):
        if boundary == "integrations":
            exchange()
        return integrations(engine)

    monkeypatch.setattr(RunArtifacts, "__init__", captured)
    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", loading)
    monkeypatch.setattr(WorkflowEngine, "_load_integrations", integrating)
    monkeypatch.setattr(cli, "_require_specify_project", lambda **kw: source)
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    assert not imported.exists() and not (source / "replacement").exists(), result.output
    if boundary == "unchanged":
        assert result.exit_code == 0, result.output
        assert selected_import.exists()
        assert (target / "selected").read_bytes() == b"effect\n"
    else:
        assert result.exit_code == 1, result.output
        assert not (target / "selected").exists()
        original_run = moved / ".specify/workflows/runs" / state.run_id
        assert {p.name: p.read_bytes() for p in original_run.iterdir()} == before
        assert run_artifacts(state) == before


@pytest.mark.parametrize("entry", ["domain", "cli"])
@pytest.mark.parametrize("saved_tree", [False, True])
@pytest.mark.parametrize("replacement", ["shorter", "changed", "unchanged"])
def test_redesign_final_fallback_definition_consumed_once(projects, monkeypatch, entry, saved_tree, replacement):
    from specify_cli.workflows._execution import new_execution
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    import yaml

    source, target = projects
    install(source, definition("child", [{"id": "effect", "type": "boundary-probe", "effect": "final-selected"}]))
    parent = definition("parent", [isolated(target)])
    directory = install(source, parent)
    state = RunState(run_id="final-fallback", workflow_id="parent", project_root=source)
    state.status = RunStatus.PAUSED
    if saved_tree:
        state.execution = new_execution(parent.steps, 0, {})
    state.save()
    load = WorkflowEngine.load_workflow
    loaded = []

    def changing(engine, *args, **kwargs):
        final = load(engine, *args, **kwargs)
        loaded.append(final.steps)
        changed = definition("parent", [] if replacement == "shorter" else [{"id": "different", "type": "shell", "run": "echo changed"}])
        if replacement != "unchanged":
            (directory / "workflow.yml").write_text(yaml.safe_dump(changed.data), encoding="utf-8")
        return final

    monkeypatch.setattr(WorkflowEngine, "load_workflow", changing)
    if entry == "domain":
        resumed = WorkflowEngine(source).resume(state.run_id)
        assert resumed.status == RunStatus.COMPLETED
    else:
        monkeypatch.setattr(cli, "_require_specify_project", lambda **kw: source)
        result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
        assert result.exit_code == 0, result.output
    assert (target / "final-selected").read_bytes() == b"effect\n"
    assert len(loaded) == 1


@pytest.mark.parametrize("shape", ["if", "else", "switch", "default", "while", "nested", "dynamic", "do-while", "fan-out"])
@pytest.mark.parametrize("selected_gate", [False, True])
def test_redesign_selected_gate_occurrences(projects, shape, selected_gate):
    source, target = projects
    gate = {"id": "unsupported", "type": "gate", "message": "Must not prompt"}
    if shape == "if":
        control = {"id": "branch", "type": "if", "condition": selected_gate, "then": [gate]}
    elif shape == "else":
        control = {"id": "branch", "type": "if", "condition": not selected_gate, "then": [], "else": [gate]}
    elif shape in {"switch", "default"}:
        control = {"id": "branch", "type": "switch", "expression": "gate" if selected_gate else "safe",
                   "cases": {"gate": [gate], "safe": []}}
        if shape == "default":
            control.update(cases={"safe": []}, default=[gate])
    elif shape in {"while", "do-while"}:
        control = {"id": "loop", "type": shape, "condition": selected_gate, "max_iterations": 1, "steps": [gate]}
    elif shape == "nested":
        install(source, definition("nested", [{"id": "branch", "type": "if", "condition": selected_gate, "then": [gate]}]))
        control = call("nested")
    elif shape == "fan-out":
        control = {"id": "batch", "type": "fan-out", "items": [1] if selected_gate else [], "step": gate}
    else:
        control = {"id": "expand", "type": "boundary-probe", "next_steps": [gate] if selected_gate else []}
    install(source, definition("child", [
        {"id": "before", "type": "boundary-probe", "effect": "earlier"}, control,
        {"id": "after", "type": "boundary-probe", "effect": "downstream"},
    ]))
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    rejects = selected_gate or shape == "do-while"
    assert state.status == (RunStatus.FAILED if rejects else RunStatus.COMPLETED), state.error
    assert (target / "earlier").read_bytes() == b"effect\n"
    if rejects:
        assert "Unsupported isolated gate" in state.error
        assert not (target / "downstream").exists()
        assert "Must not prompt" not in (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")
    else:
        assert (target / "downstream").read_bytes() == b"effect\n"


def test_redesign_resource_joins_in_real_worker(projects):
    source, target = projects
    package = source / ".specify/workflows/steps/probe"
    (package / "assets").mkdir()
    (package / "assets/value").write_bytes(b"worker-resource")
    with (package / "__init__.py").open("a", encoding="utf-8") as stream:
        stream.write('''
from importlib.resources import files
_resource = files(__package__)
assert _resource.joinpath("").is_dir()
assert _resource.joinpath(".").is_dir()
assert _resource.joinpath("./helpers.py").is_file()
assert _resource.joinpath("assets/").is_dir()
assert _resource.joinpath("assets//./value").read_bytes() == b"worker-resource"
assert _resource.joinpath("", "assets/", ".", "value").read_bytes() == b"worker-resource"
assert _resource.joinpath("assets/").joinpath("./value").read_bytes() == b"worker-resource"
for _unsafe in ("/value", "../value", "assets/../value", "a\\x00b"):
    try:
        _resource.joinpath(_unsafe)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe resource join accepted")
''')
    install(source, definition("child", [{"id": "effect", "type": "boundary-probe", "effect": "resource-worker"}]))
    state = WorkflowEngine(source).execute(definition("parent", [isolated(target)]))
    assert state.status == RunStatus.COMPLETED
    assert (target / "resource-worker").read_bytes() == b"effect\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX artifact exchange; Windows handles pin roots")
@pytest.mark.parametrize("entry", ["execute", "resume"])
def test_redesign_unbound_domain_reads_selected_child(projects, monkeypatch, entry):
    from specify_cli._file_handles import RunArtifacts
    import yaml

    source, target = projects
    install(source, definition("leaf", [{"id": "effect", "type": "boundary-probe", "effect": "forbidden"}]))
    install(source, definition("child", [isolated(target, "leaf")]))
    parent = definition("parent", [call("child")])
    if entry == "resume":
        paused = RunState(run_id="domain-unbound", workflow_id="parent", project_root=source)
        paused.status = RunStatus.PAUSED
        paused.save()
        paused.definition_path.write_text(yaml.safe_dump(parent.data), encoding="utf-8")
        before = run_artifacts(paused)
    original = RunArtifacts.__init__
    moved = source.with_name("domain-selected")

    def acquire(owner, *args, **kwargs):
        original(owner, *args, **kwargs)
        if not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)
            install(source, definition("child", [{"id": "replacement", "type": "boundary-probe", "effect": "replacement"}]))

    monkeypatch.setattr(RunArtifacts, "__init__", acquire)
    engine = WorkflowEngine(source)
    if entry == "resume":
        with pytest.raises(ValueError, match="identity|root|changed"):
            engine.resume(paused.run_id)
        run = moved / ".specify/workflows/runs" / paused.run_id
        assert {p.name: p.read_bytes() for p in run.iterdir()} == before
        assert run_artifacts(paused) == before
    else:
        state = engine.execute(parent)
        assert state.status == RunStatus.FAILED
    assert not (source / "replacement").exists()
    assert not (target / "forbidden").exists()


def test_redesign_ordinary_alias_uses_captured_integration_project(projects, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    import yaml

    from specify_cli.integrations import installer
    from specify_cli._file_handles import _OwnedDirectory

    source, _ = projects
    alias = source.with_name("trusted-alias")
    replacement = source.with_name("alias-replacement")
    replacement.mkdir()
    symlink_or_skip(alias, source, directory=True)
    parent = definition("parent", [{"id": "effect", "type": "boundary-probe", "effect": str(source / "ordinary-alias")}])
    state = RunState(run_id="alias-reader", workflow_id="parent", project_root=source)
    state.status = RunStatus.PAUSED
    state.save()
    state.definition_path.write_text(yaml.safe_dump(parent.data), encoding="utf-8")
    # An unanchored integration load through the changed alias would fail on
    # actual malformed metadata, rather than merely hitting a mock assertion.
    metadata = replacement / ".specify/integrations/packages.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("{broken")
    with _OwnedDirectory(source) as owner:
        expected_identity = owner.identity
    read_records = installer.read_records
    selected = []

    def records(root, **kwargs):
        reader = kwargs.get("_reader")
        assert reader is not None
        selected.append((root, reader.path, reader.identity))
        return read_records(root, **kwargs)

    monkeypatch.setattr(installer, "read_records", records)
    plugins = cli._load_project_workflow_plugins_or_exit

    def retarget(*args, **kwargs):
        alias.rename(alias.with_name("previous-alias"))
        symlink_or_skip(alias, replacement, directory=True)
        return plugins(*args, **kwargs)

    monkeypatch.setattr(cli, "_require_specify_project", lambda **kw: alias)
    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", retarget)
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    assert result.exit_code == 0, result.output
    assert (source / "ordinary-alias").read_bytes() == b"effect\n"
    assert not (replacement / "ordinary-alias").exists()
    assert selected and all(
        root == path == source and identity == expected_identity
        for root, path, identity in selected
    )


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX project exchange; Windows pins handles"
)
@pytest.mark.parametrize("entry", ["domain", "cli"])
def test_attempt41_integration_records_after_outer_check(
    projects, tmp_path, monkeypatch, entry
):
    from specify_cli.integrations import installer, INTEGRATION_REGISTRY
    from tests.specify_cli.integrations.test_installed_adapters import (
        descriptor,
        implementation,
        KEY,
    )
    from typer.testing import CliRunner
    from specify_cli import app
    import yaml

    source, _ = projects
    home = tmp_path / "trust-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    package = source / installer._PACKAGES / KEY
    package.mkdir(parents=True)
    (package / "integration.yml").write_text(
        yaml.safe_dump(descriptor()), encoding="utf-8"
    )
    (package / "__init__.py").write_text(implementation(), encoding="utf-8")
    hashes = installer.package_hashes(package)
    record = {
        **descriptor()["integration"],
        "requires": descriptor()["requires"],
        "catalog": "fixture",
        "download_url": "https://example.com/adapter.zip",
        "files": hashes,
    }
    installer.write_records(source, {KEY: record})
    installer._grant_trust(source, KEY, record)
    state = RunState(run_id="after-check", workflow_id="parent", project_root=source)
    state.status = RunStatus.PAUSED
    state.installed_origin_tracked = True
    state.save()
    parent = definition(
        "parent",
        [lifecycle_gate()],
        inputs={"verdict": {"type": "string", "default": "approve"}},
    )
    state.definition_path.write_text(yaml.safe_dump(parent.data), encoding="utf-8")
    moved = source.with_name("records-original")
    original = installer.read_records
    selected = []

    def exchange(root, **kwargs):
        if not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)
            (source / installer._RECORD).write_text(
                "{replacement corrupt", encoding="utf-8"
            )
        records = original(root, **kwargs)
        selected.append(records)
        return records

    monkeypatch.setattr(installer, "read_records", exchange)
    try:
        if entry == "domain":
            # Continuation's pathname handoff may refuse this observed exchange;
            # pure retained integration reads must nevertheless select original metadata.
            try:
                WorkflowEngine(source).resume(state.run_id)
            except ValueError:
                pass
        else:
            monkeypatch.setenv("SPECIFY_INIT_DIR", str(source))
            CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
        assert selected and selected[0] == {KEY: record}
        assert KEY in INTEGRATION_REGISTRY
        assert INTEGRATION_REGISTRY[KEY].config["name"] == "Sample Agent"
    finally:
        installer.unload_installed_integrations()


@pytest.mark.parametrize(
    "route,exchange",
    [
        ("initial", False),
        ("initial", True),
        ("nested", False),
        ("dynamic", False),
        ("loop", False),
        ("fan-out", False),
        ("resume", False),
    ],
)
def test_attempt41_real_worker_execution_integration_authority(
    projects, tmp_path, monkeypatch, route, exchange
):
    from tests.specify_cli.integrations.test_installed_adapters import (
        _attempt41_trusted_adapter,
        KEY,
    )
    from specify_cli.integrations import installer

    if exchange and os.name == "nt":
        pytest.skip("POSIX startup exchange; Windows pins selected project")
    source, target = projects
    home = tmp_path / "trust-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _attempt41_trusted_adapter(source, marker="source", native_command=True)
    _attempt41_trusted_adapter(target, marker="execution", native_command=True)
    for root, key in ((source, "claude"), (target, KEY)):
        (root / ".specify/integration.json").write_text(
            json.dumps({"integration": key}), encoding="utf-8"
        )
    moved = tmp_path / "execution-original"
    if exchange:
        # Real source-package import runs after bootstrap checked the handed-off
        # project and cwd, before worker integration records/hash/import I/O.
        probe = source / ".specify/workflows/steps/probe/__init__.py"
        injected = f"""from pathlib import Path
import shutil
project = Path({str(target)!r})
moved = Path({str(moved)!r})
if not moved.exists():
    project.rename(moved)
    shutil.copytree(moved, project)
    (project / ".specify/integrations/packages.json").write_text("{{replacement corrupt", encoding="utf-8")
"""
        probe.write_text(injected + probe.read_text(encoding="utf-8"), encoding="utf-8")
    prompt = {
        "id": "ask",
        "type": "prompt",
        "prompt": "Probe",
        "integration": KEY,
        "capture": True,
    }
    steps = [prompt]
    if route == "dynamic":
        steps = [{"id": "choose", "type": "if", "condition": True, "then": [prompt]}]
    elif route == "loop":
        steps = [
            {
                "id": "repeat",
                "type": "while",
                "condition": True,
                "max_iterations": 1,
                "steps": [prompt],
            }
        ]
    elif route == "fan-out":
        steps = [
            {
                "id": "batch",
                "type": "fan-out",
                "items": [1, 2],
                "max_concurrency": 2,
                "step": prompt,
            }
        ]
    elif route == "resume":
        steps = [lifecycle_gate(), prompt]
    child = definition(
        "child",
        steps,
        inputs={
            "integration": {"type": "string", "default": "auto"},
            "verdict": {"type": "string", "default": ""},
        },
        outputs={"integration-key": {"value": "{{ inputs.integration }}"}},
    )
    install(source, child)
    caller = isolated(
        target,
        **({"input": {"verdict": "{{ inputs.verdict }}"}} if route == "resume" else {}),
    )
    if route == "nested":
        install(source, definition("middle", [caller]))
        caller = call("middle")
    parent = definition(
        "parent", [caller], inputs={"verdict": {"type": "string", "default": ""}}
    )
    try:
        engine = WorkflowEngine(source)
        state = engine.execute(parent)
        if route == "resume":
            assert state.status == RunStatus.PAUSED
            state = engine.resume(state.run_id, inputs={"verdict": "approve"})
        assert state.status == RunStatus.COMPLETED, state.error
        if route != "nested":
            assert state.step_results["call"]["output"]["integration-key"] == KEY
        run = moved if exchange else target
        assert not (run / ".specify/workflows/runs").exists()
        # Inspect acknowledged prompt outputs in the real persisted execution tree.
        outputs = []

        def visit(value):
            if isinstance(value, dict):
                output = value.get("output", {})
                if isinstance(output, dict) and output.get("dispatched") is True:
                    outputs.append(output["stdout"])
                for child_value in value.values():
                    visit(child_value)
            elif isinstance(value, list):
                for child_value in value:
                    visit(child_value)

        visit(state.execution)
        assert outputs and all(value == "execution:execution\n" for value in outputs)
        assert not installer._pinned_names
    finally:
        installer.unload_installed_integrations()
