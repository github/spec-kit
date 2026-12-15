"""Run, resume, add and update load project functions before using expressions."""

from __future__ import annotations

import errno
import json
import sys
from importlib.util import cache_from_source
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from specify_cli import app
from specify_cli.workflows.expressions import BUILTIN_FILTERS, FILTER_TABLE

from tests.specify_cli.workflows.function.helpers import install_dir, write_installed

pytestmark = pytest.mark.usefixtures("reset_custom_functions")

COLLIDING = [{"name": "upper", "handler": "trim"}]


def custom_filters():
    return sorted(set(FILTER_TABLE) - set(BUILTIN_FILTERS))


def python_run(project_dir, name, body, *args):
    """A shell ``run`` executing *body* with this interpreter.

    The shell step runs through the platform shell (``cmd.exe`` on Windows), so
    fixtures avoid POSIX utilities and ``;`` chaining and use double quotes only.
    """
    script = project_dir / name
    script.write_text(body, encoding="utf-8")
    quoted = "".join(f' "{arg}"' for arg in args)
    return f'"{sys.executable}" "{script}"{quoted}'


def workflow_yaml(steps, workflow_id="fn-wf", inputs=None):
    data = {
        "schema_version": "1.0",
        "workflow": {"id": workflow_id, "name": "Fn", "version": "1.0.0"},
        "steps": steps,
    }
    if inputs:
        data["inputs"] = inputs
    return yaml.safe_dump(data)


@pytest.fixture
def cli(project_dir, monkeypatch):
    monkeypatch.chdir(project_dir)
    runner = CliRunner()  # stdout and stderr are captured separately
    return lambda *args, **kw: runner.invoke(app, ["workflow", *args], **kw)


@pytest.fixture
def trim_wf(project_dir):
    path = project_dir / "wf.yml"
    path.write_text(
        workflow_yaml(
            [{
                "id": "w", "type": "shell",
                "run": python_run(
                    project_dir, "write_out.py",
                    "import sys\nopen('out.txt', 'w').write(sys.argv[1])\n",
                    "{{ inputs.s | trim }}",
                ),
            }],
            inputs={"s": {"type": "string", "default": "  hi  "}},
        ),
        encoding="utf-8",
    )
    return path


class TestRun:
    def test_functions_are_available_to_the_run(self, cli, project_dir, trim_wf):
        write_installed(project_dir, "text")
        result = cli("run", str(trim_wf), "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == "completed"
        assert (project_dir / "out.txt").read_text() == "hi"

    def test_unknown_filter_fails_the_run_without_the_package(self, cli, project_dir, trim_wf):
        result = cli("run", str(trim_wf), "--json")
        assert result.exit_code != 0
        assert not (project_dir / "out.txt").exists()

    def test_collision_text_mode(self, cli, project_dir, trim_wf):
        write_installed(project_dir, "text", COLLIDING)
        result = cli("run", str(trim_wf))
        assert result.exit_code == 1
        assert "collides" in result.output and "'upper'" in result.output
        assert "rename or remove the package" in result.output
        assert not (project_dir / "out.txt").exists()

    def test_collision_json_mode(self, cli, project_dir, trim_wf):
        write_installed(project_dir, "text", COLLIDING)
        result = cli("run", str(trim_wf), "--json")
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["status"] == "failed" and "collides" in payload["error"]
        assert not (project_dir / "out.txt").exists()

    def test_import_time_output_does_not_contaminate_json(self, cli, project_dir, trim_wf):
        write_installed(
            project_dir, "text",
            code="print('IMPORT-TIME-NOISE')\ndef trim(v):\n    return v.strip()\n",
        )
        result = cli("run", str(trim_wf), "--json")
        assert result.exit_code == 0, result.output
        assert "IMPORT-TIME-NOISE" not in result.stdout
        assert json.loads(result.stdout)["status"] == "completed"

    def test_broken_package_does_not_block_the_run(self, cli, project_dir, trim_wf):
        write_installed(project_dir, "text")
        write_installed(project_dir, "broken", [{"name": "x", "handler": "absent"}])
        assert cli("run", str(trim_wf), "--json").exit_code == 0


class TestResume:
    @pytest.fixture
    def failing_wf(self, project_dir):
        calls = project_dir / "calls.txt"
        write_installed(
            project_dir, "count",
            [{"name": "mark", "handler": "mark"}],
            code=(
                "def mark(value):\n"
                f"    with open({str(calls)!r}, 'a') as handle:\n"
                "        handle.write('x')\n"
                "    return value\n"
            ),
        )
        path = project_dir / "wf.yml"
        path.write_text(
            workflow_yaml(
                [
                    {"id": "done", "type": "shell", "run": "echo {{ inputs.s | mark }}"},
                    {
                        "id": "broken", "type": "shell",
                        "run": python_run(
                            project_dir, "fail.py", "raise SystemExit(1)\n", "{{ inputs.s | mark }}"
                        ),
                    },
                ],
                inputs={"s": {"type": "string", "default": "v"}},
            ),
            encoding="utf-8",
        )
        return path, calls

    def start(self, cli, path):
        result = cli("run", str(path), "--json")
        assert result.exit_code != 0, result.output
        return json.loads(result.stdout)["run_id"]

    def test_completed_steps_are_not_replayed_but_the_unfinished_step_is(self, cli, failing_wf):
        path, calls = failing_wf
        run_id = self.start(cli, path)
        assert calls.read_text() == "xx"  # both steps evaluated once
        resumed = cli("resume", run_id, "--json")
        assert resumed.exit_code != 0
        assert calls.read_text() == "xxx"  # only the failed step is re-evaluated

    def test_resume_loads_functions(self, cli, project_dir, failing_wf):
        path, _ = failing_wf
        run_id = self.start(cli, path)
        from specify_cli.workflows.function.loader import _unload_custom_functions

        _unload_custom_functions()
        assert custom_filters() == []
        cli("resume", run_id, "--json")
        assert custom_filters() == ["mark"]

    @pytest.mark.parametrize("json_mode", [False, True])
    def test_resume_collision(self, cli, project_dir, failing_wf, json_mode):
        path, calls = failing_wf
        run_id = self.start(cli, path)
        write_installed(project_dir, "clash", COLLIDING)
        args = ["resume", run_id] + (["--json"] if json_mode else [])
        result = cli(*args)
        assert result.exit_code == 1
        assert calls.read_text() == "xx"
        if json_mode:
            payload = json.loads(result.stdout)
            assert payload["status"] == "failed" and "collides" in payload["error"]
            assert payload["run_id"] == run_id
        else:
            assert "collides" in result.output


class TestAddAndUpdate:
    @pytest.fixture
    def workflow_dir(self, tmp_path):
        directory = tmp_path / "wf-src"
        directory.mkdir()
        (directory / "workflow.yml").write_text(
            workflow_yaml([{"id": "a", "type": "shell", "run": "echo hi"}], workflow_id="added"),
            encoding="utf-8",
        )
        return directory

    def test_add_loads_functions(self, cli, project_dir, workflow_dir):
        write_installed(project_dir, "text")
        result = cli("add", str(workflow_dir), "--dev")
        assert result.exit_code == 0, result.output
        assert custom_filters() == ["trim"]

    def test_add_collision(self, cli, project_dir, workflow_dir):
        write_installed(project_dir, "text", COLLIDING)
        result = cli("add", str(workflow_dir), "--dev")
        assert result.exit_code == 1 and "collides" in result.output
        assert not (project_dir / ".specify" / "workflows" / "added").exists()

    def test_update_loads_functions(self, cli, project_dir):
        write_installed(project_dir, "text")
        cli("update")
        assert custom_filters() == ["trim"]

    def test_update_collision(self, cli, project_dir):
        write_installed(project_dir, "text", COLLIDING)
        result = cli("update")
        assert result.exit_code == 1 and "collides" in result.output


class TestLoadingBoundaries:
    def test_function_commands_do_not_import_packages(self, cli, project_dir):
        marker = project_dir / "imported"
        write_installed(
            project_dir, "text",
            code=f"open({str(marker)!r}, 'w').close()\ndef trim(v):\n    return v\n",
        )
        for args in (("function", "list"), ("function", "list", "--json"), ("list",)):
            cli(*args)
        assert not marker.exists()

    def test_removing_a_package_removes_its_filter_on_next_load(self, cli, project_dir, trim_wf):
        write_installed(project_dir, "text")
        assert cli("run", str(trim_wf), "--json").exit_code == 0
        assert cli("function", "remove", "text").exit_code == 0
        assert not install_dir(project_dir, "text").exists()
        (project_dir / "out.txt").unlink()
        assert cli("run", str(trim_wf), "--json").exit_code != 0


class TestLoadFailures:
    """Expected plugin errors retain their existing rendering."""

    @pytest.fixture(params=[
        ("functions", "os"), ("steps", "os"),
        ("functions", "function"), ("steps", "function"),
    ])
    def failing_loader(self, request, monkeypatch):
        from specify_cli.workflows.function import WorkflowFunctionError

        phase, error_type = request.param

        def boom(root):
            error = OSError if error_type == "os" else WorkflowFunctionError
            raise error("permission denied")

        if phase == "functions":
            from specify_cli.workflows import function

            monkeypatch.setattr(function, "load_workflow_functions", boom)
        else:
            from specify_cli import workflows

            monkeypatch.setattr(workflows, "load_custom_steps", boom)
        return phase

    @pytest.fixture
    def wf(self, project_dir):
        path = project_dir / "wf.yml"
        path.write_text(workflow_yaml([{"id": "a", "type": "shell", "run": "echo hi"}]), encoding="utf-8")
        return path

    @pytest.mark.parametrize("command", ["run", "resume"])
    def test_json_mode_reports_a_failed_payload(self, cli, wf, failing_loader, command):
        args = ["run", str(wf), "--json"] if command == "run" else ["resume", "some-run", "--json"]
        result = cli(*args)
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        payload = json.loads(result.stdout)
        assert payload["status"] == "failed" and "permission denied" in payload["error"]
        assert payload["run_id"] == ("some-run" if command == "resume" else None)

    @pytest.mark.parametrize("command", ["run", "resume", "add", "update"])
    def test_text_mode_prints_the_error(self, cli, project_dir, wf, failing_loader, command):
        args = {
            "run": ["run", str(wf)],
            "resume": ["resume", "some-run"],
            "add": ["add", str(wf)],
            "update": ["update"],
        }[command]
        result = cli(*args)
        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "Error: permission denied" in " ".join(result.output.split())
        assert not (project_dir / ".specify" / "workflows" / "fn-wf").exists()

    def test_a_healthy_load_is_unaffected(self, cli, wf):
        assert cli("run", str(wf), "--json").exit_code == 0


@pytest.fixture(params=["steps", "functions"])
def loader_boundary(request, monkeypatch):
    from specify_cli import workflows
    from specify_cli.workflows import function

    monkeypatch.setattr(workflows, "load_custom_steps", lambda root: None)
    monkeypatch.setattr(function, "load_workflow_functions", lambda root: None)
    return ((workflows, "load_custom_steps") if request.param == "steps"
            else (function, "load_workflow_functions"))


@pytest.mark.parametrize("kind", ["graph", "errno", "message", "ambient", "base"])
def test_unrelated_loader_exceptions_preserved(loader_boundary, monkeypatch, tmp_path, kind):
    from specify_cli.workflows._commands import _load_project_workflow_plugins_or_exit

    class StopLoading(BaseException):
        pass

    error = StopLoading("stop") if kind == "base" else RuntimeError("ordinary failure")
    if kind == "graph":
        error.__cause__ = OSError(errno.EACCES, "unrelated")
        error.__context__ = TypeError("local context")
        error.__context__.__cause__ = error  # Cycle and both graph links survive.
    if kind == "errno":
        error = ValueError("unrelated errno")
        error.__cause__ = OSError(errno.EINVAL, "invalid argument")
    if kind == "base":
        error.__cause__ = OSError(errno.EMFILE, "descriptor limit")
    if kind == "message":
        error = TypeError("EMFILE: Too many open files")
    captured = []

    def boom(root):
        try:
            raise error
        except BaseException as exc:
            captured.append((exc.__cause__, exc.__context__, exc.__suppress_context__, exc.__traceback__))
            raise

    monkeypatch.setattr(*loader_boundary, boom)
    def invoke():
        with pytest.raises(type(error)) as caught:
            _load_project_workflow_plugins_or_exit(tmp_path, json_output=True)
        assert caught.value is error

    if kind == "ambient":
        try:
            raise OSError(errno.EMFILE, "ambient caller")
        except OSError:
            invoke()
    else:
        invoke()
    cause, context, suppressed, original_tb = captured[0]
    assert (error.__cause__, error.__context__, error.__suppress_context__) == (cause, context, suppressed)
    if kind == "graph":
        assert context.__cause__ is error
        assert cause.errno == errno.EACCES
    frames = []
    tb = error.__traceback__
    while tb is not None:
        frames.append(tb)
        tb = tb.tb_next
    assert original_tb in frames
    assert sum(t.tb_frame.f_code is _load_project_workflow_plugins_or_exit.__code__ for t in frames) == 1


def test_explicit_caller_cause_is_rendered(loader_boundary, monkeypatch, tmp_path, capsys):
    import typer
    from specify_cli.workflows._commands import _load_project_workflow_plugins_or_exit

    error = RuntimeError("explicit [bold]caller[/bold]")

    def boom(root):
        raise error from sys.exception()

    monkeypatch.setattr(*loader_boundary, boom)
    try:
        raise OSError(errno.ENFILE, "ambient caller")
    except OSError as caller:
        with pytest.raises(typer.Exit) as caught:
            _load_project_workflow_plugins_or_exit(tmp_path, json_output=True)
        assert error.__cause__ is caller
        assert error.__context__ is caller
        assert error.__suppress_context__ is True
    assert caught.value.exit_code == 1
    assert caught.value.__cause__ is error
    assert json.loads(capsys.readouterr().out)["error"] == str(error)


def _storage_snapshot(root: Path, *, imported_package: Path) -> dict[str, bytes | None]:
    """Observe storage except the explicitly imported package's bytecode cache."""
    cache_root = imported_package / "__pycache__"
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
        if path != cache_root and cache_root not in path.parents
    }


def test_storage_snapshot_ignores_imported_package_cache(tmp_path):
    root = tmp_path / "workflows"
    package = root / "steps" / "broken"
    package.mkdir(parents=True)
    (package / "__init__.py").write_bytes(b"source")
    cache = package / "__pycache__"
    assert not cache.exists()
    before = _storage_snapshot(root, imported_package=package)

    cache.mkdir()
    assert _storage_snapshot(root, imported_package=package) == before
    (cache / "sentinel.pyc").write_bytes(b"bytecode")
    (cache / "nested").mkdir()
    (cache / "nested" / "sentinel").write_bytes(b"nested cache")
    assert _storage_snapshot(root, imported_package=package) == before


@pytest.mark.parametrize("relative, mutation", [
    ("registry.json", "create"),
    ("registry.json", "change"),
    ("registry.json", "delete"),
    ("runs/sentinel/state.json", "create"),
    ("runs/sentinel/state.json", "change"),
    ("runs/sentinel/state.json", "delete"),
    ("steps/broken/step.yml", "change"),
    ("steps/broken/__init__.py", "change"),
    ("steps/broken/helpers.py", "change"),
    ("runs/sentinel/__pycache__/state.json", "create"),
    ("steps/unrelated/__pycache__/sentinel.pyc", "create"),
    ("steps/broken/unrelated.pyc", "create"),
    ("runs/empty-sentinel", "rmdir"),
])
def test_storage_snapshot_detects_meaningful_mutation(tmp_path, relative, mutation):
    root = tmp_path / "workflows"
    package = root / "steps" / "broken"
    package.mkdir(parents=True)
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if mutation == "rmdir":
        target.mkdir()
    elif mutation != "create":
        target.write_bytes(b"before")
    before = _storage_snapshot(root, imported_package=package)
    assert _storage_snapshot(root, imported_package=package) == before

    if mutation == "rmdir":
        assert before[str(target.relative_to(root))] is None
        target.rmdir()
    elif mutation == "delete":
        target.unlink()
    else:
        target.write_bytes(b"after!")
    assert _storage_snapshot(root, imported_package=package) != before


@pytest.mark.parametrize("command, phase", [("add", "import"), ("update", "discovery")])
def test_add_update_wrapped_exhaustion_preserves_storage(
    cli, project_dir, step_package, command, phase
):
    message = "wrapped [bold]limit[/bold]"
    step_package(phase, f"try:\n    raise OSError(errno.EMFILE, 'limit')\n"
                       f"except OSError as exc:\n    raise TypeError({message!r}) from exc")
    root = project_dir / ".specify" / "workflows"
    package = root / "steps" / "broken"
    cache = package / "__pycache__"
    expected_caches = [Path(cache_from_source(str(package / name)))
                       for name in ("__init__.py", "helpers.py")]
    assert not cache.exists()
    assert all(not path.exists() for path in expected_caches)

    before = _storage_snapshot(root, imported_package=package)
    result = cli(command, *([str(project_dir)] if command == "add" else []))
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert message in result.stdout
    assert cache.is_dir()
    assert all(path.read_bytes() for path in expected_caches)
    assert _storage_snapshot(root, imported_package=package) == before


@pytest.mark.parametrize("phase", ["import", "discovery"])
def test_ordinary_step_failure_still_allows_healthy_run(step_package, exhaustion_workflow, phase):
    from specify_cli.workflows import STEP_REGISTRY

    step_package(phase, "raise TypeError('ordinary failure')", fallback=phase == "discovery")
    wf = exhaustion_workflow
    result = wf.invoke("run", str(wf.write()), "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "completed"
    assert wf.marker.exists()
    assert ("broken" in STEP_REGISTRY) == (phase == "discovery")
