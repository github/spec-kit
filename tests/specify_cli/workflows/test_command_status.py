"""Command-focused workflow tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import typer

from tests.specify_cli.workflows.helpers import skip_unless_symlinks_supported


class TestWorkflowJsonOutput:
    """Test the --json machine-readable output for run/resume/status."""

    _WF = """
schema_version: "1.0"
workflow:
  id: "json-wf"
  name: "JSON WF"
  version: "1.0.0"
steps:
  - id: ask
    type: gate
    message: "Review"
    options: [approve, reject]
  - id: after
    type: shell
    run: "echo done"
"""

    _WF_FAIL = """
schema_version: "1.0"
workflow:
  id: "json-fail"
  name: "JSON Fail"
  version: "1.0.0"
steps:
  - id: boom
    type: shell
    run: "exit 3"
"""

    def _write_wf(self, project_dir, text, name):
        path = project_dir / f"{name}.yml"
        path.write_text(text, encoding="utf-8")
        return path

    def _invoke(self, project_dir, args):
        from typer.testing import CliRunner
        from unittest.mock import patch
        from specify_cli import app

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            return runner.invoke(app, args, catch_exceptions=False)

    def test_status_json_failed_includes_error(self, project_dir):
        # `status --json` reuses the shared payload, so a failed run inspected
        # after the fact surfaces the same error text as `run`/`resume`.
        wf = self._write_wf(project_dir, self._WF_FAIL, "boom2")
        rid = json.loads(
            self._invoke(
                project_dir, ["workflow", "run", str(wf), "--json"]
            ).stdout
        )["run_id"]
        status = json.loads(
            self._invoke(
                project_dir, ["workflow", "status", rid, "--json"]
            ).stdout
        )
        assert status["status"] == "failed"
        assert status.get("error")

    def test_status_text_preserves_brackets_in_step_id(self, project_dir):
        step_id = "review[qa]"
        workflow = self._write_wf(
            project_dir, self._WF.replace("id: ask", f'id: "{step_id}"'), "qa"
        )
        run = self._invoke(project_dir, ["workflow", "run", str(workflow), "--json"])
        assert run.exit_code == 0, run.output
        run_id = json.loads(run.stdout)["run_id"]

        status = self._invoke(project_dir, ["workflow", "status", run_id])

        assert status.exit_code == 0, status.output
        assert f"Current:  {step_id}" in status.stdout
        assert f"{step_id}: paused" in status.stdout

        json_status = self._invoke(project_dir, ["workflow", "status", run_id, "--json"])
        assert json_status.exit_code == 0, json_status.output
        payload = json.loads(json_status.stdout)
        assert payload["current_step_id"] == step_id
        assert payload["steps"][step_id] == "paused"

    def test_status_json_single_and_list(self, project_dir):
        wf = self._write_wf(project_dir, self._WF, "gated2")
        run = json.loads(
            self._invoke(project_dir, ["workflow", "run", str(wf), "--json"]).stdout
        )
        rid = run["run_id"]

        single = json.loads(
            self._invoke(project_dir, ["workflow", "status", rid, "--json"]).stdout
        )
        assert single["run_id"] == rid
        assert single["status"] == "paused"
        assert single["steps"]["ask"] == "paused"
        # status --json carries the same step-position fields as run/resume
        # so automation never has to branch on which command produced it.
        assert single["current_step_id"] == run["current_step_id"]
        assert single["current_step_index"] == run["current_step_index"]

        listing = json.loads(
            self._invoke(project_dir, ["workflow", "status", "--json"]).stdout
        )
        assert any(r["run_id"] == rid for r in listing["runs"])

    @pytest.mark.parametrize("json_output", [False, True])
    @pytest.mark.parametrize(
        "symlink_target", ["run-directory", "state.json", "dangling-runs-root"]
    )
    def test_status_list_rejects_symlinked_storage(
        self, project_dir, tmp_path, symlink_target, json_output
    ):
        skip_unless_symlinks_supported(tmp_path)
        runs_dir = project_dir / ".specify" / "workflows" / "runs"
        runs_dir.mkdir(parents=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "state.json").write_text(
            json.dumps({
                "run_id": "run-1",
                "workflow_id": "external-secret-wf",
                "status": "paused",
            }),
            encoding="utf-8",
        )
        if symlink_target == "run-directory":
            (runs_dir / "run-1").symlink_to(outside, target_is_directory=True)
        elif symlink_target == "state.json":
            run_dir = runs_dir / "run-1"
            run_dir.mkdir()
            (run_dir / "state.json").symlink_to(outside / "state.json")
        else:
            runs_dir.rmdir()
            runs_dir.symlink_to(tmp_path / "missing", target_is_directory=True)

        args = ["workflow", "status"] + (["--json"] if json_output else [])
        result = self._invoke(project_dir, args)

        assert result.exit_code == 1
        if json_output or symlink_target == "dangling-runs-root":
            assert result.stdout == ""
            assert "symlinked" in result.stderr
        else:
            assert "symlinked" in result.stdout
            assert result.stderr == ""
        assert "external-secret-wf" not in (result.stdout + result.stderr)

    @pytest.mark.skipif(
        os.name != "posix" or not getattr(os, "O_NOFOLLOW", 0),
        reason="POSIX no-follow opens required",
    )
    @pytest.mark.parametrize("json_output", [False, True])
    def test_status_list_rejects_symlink_at_fallback_open(
        self, project_dir, tmp_path, monkeypatch, json_output
    ):
        from specify_cli.file_helper import FileHelper
        from specify_cli.workflows.engine import RunState

        skip_unless_symlinks_supported(tmp_path)
        RunState(run_id="run-1", workflow_id="workflow", project_root=project_dir).save()
        RunState(run_id="run-2", workflow_id="workflow", project_root=project_dir).save()
        artifact = project_dir / ".specify/workflows/runs/run-1/state.json"
        outside = tmp_path / "outside"
        outside.write_text('{"run_id": "external-secret"}', encoding="utf-8")
        monkeypatch.setattr(
            FileHelper, "_supports_scoped_descriptors", staticmethod(lambda: False)
        )
        original_open = os.open
        swapped = False

        def swap_at_open(name, flags, *args, **kwargs):
            nonlocal swapped
            if str(name) == str(artifact) and not swapped:
                swapped = True
                artifact.unlink()
                artifact.symlink_to(outside)
            return original_open(name, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", swap_at_open)
        args = ["workflow", "status"] + (["--json"] if json_output else [])
        result = self._invoke(project_dir, args)

        assert swapped
        assert result.exit_code == 1
        error = result.stderr if json_output else result.stdout
        assert "symlinked workflow run artifact 'state.json'" in error
        assert (result.stdout if json_output else result.stderr) == ""
        assert "external-secret" not in result.stdout + result.stderr
        assert outside.read_text(encoding="utf-8") == '{"run_id": "external-secret"}'

    @pytest.mark.parametrize("json_output", [False, True])
    @pytest.mark.parametrize(
        "symlink_target", ["run-directory", "state.json", "dangling-runs-root"]
    )
    def test_status_single_rejects_symlinked_storage(
        self, project_dir, tmp_path, symlink_target, json_output
    ):
        skip_unless_symlinks_supported(tmp_path)
        runs_dir = project_dir / ".specify" / "workflows" / "runs"
        runs_dir.mkdir(parents=True)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "state.json").write_text(
            json.dumps({
                "run_id": "run-1",
                "workflow_id": "external-secret-wf",
                "status": "failed",
                "error": "external-secret-error",
            }),
            encoding="utf-8",
        )
        if symlink_target == "run-directory":
            (runs_dir / "run-1").symlink_to(outside, target_is_directory=True)
            expected = "Refusing to use symlinked workflow run path"
        elif symlink_target == "state.json":
            run_dir = runs_dir / "run-1"
            run_dir.mkdir()
            (run_dir / "state.json").symlink_to(outside / "state.json")
            expected = "Refusing to use symlinked workflow run artifact 'state.json' path"
        else:
            runs_dir.rmdir()
            runs_dir.symlink_to(tmp_path / "missing", target_is_directory=True)
            expected = "Refusing to use symlinked .specify/workflows/runs path"

        result = self._invoke(
            project_dir,
            ["workflow", "status", "run-1", *(["--json"] if json_output else [])],
        )

        assert result.exit_code == 1
        if json_output or symlink_target == "dangling-runs-root":
            assert result.stdout == ""
            assert expected in result.stderr
        else:
            assert expected in result.stdout
            assert result.stderr == ""
        combined = result.stdout + result.stderr
        assert "external-secret-wf" not in combined
        assert "external-secret-error" not in combined

    def test_composed_gate_status_and_resume(self, project_dir):
        from specify_cli.workflows.catalog import WorkflowRegistry

        child_dir = project_dir / ".specify" / "workflows" / "child"
        child_dir.mkdir(parents=True)
        (child_dir / "workflow.yml").write_text(
            "workflow: {id: child, name: Child}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - {id: review, type: gate, message: Review, verdict_input: verdict}\n",
            encoding="utf-8",
        )
        WorkflowRegistry(project_dir).add("child", {"enabled": True})
        root = self._write_wf(
            project_dir,
            "workflow: {id: parent, name: Parent}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - id: call\n    type: workflow\n    workflow: child\n"
            "    input: {verdict: '{{ inputs.verdict }}'}\n",
            "parent",
        )
        run = json.loads(self._invoke(project_dir, ["workflow", "run", str(root), "--json"]).stdout)
        assert run["status"] == "paused", run
        status = json.loads(self._invoke(project_dir, ["workflow", "status", run["run_id"], "--json"]).stdout)
        assert status["gate"] == run["gate"]
        assert status["gate"]["scope_path"] == ["call"]
        assert status["workflow_scopes"] == [{"scope_path": ["call"], "workflow_id": "child", "status": "paused"}]
        human = self._invoke(project_dir, ["workflow", "status", run["run_id"]])
        assert "child: paused" in human.stdout
        resumed = self._invoke(project_dir, ["workflow", "resume", run["run_id"], "--input", "verdict=approve", "--json"])
        assert resumed.exit_code == 0
        assert json.loads(resumed.stdout)["status"] == "completed"

    @pytest.mark.parametrize("failure, expected", [
        (KeyboardInterrupt, "paused"),
        (RuntimeError, "failed"),
    ])
    def test_status_reports_interrupted_call_in_json_and_text(
        self, project_dir, monkeypatch, failure, expected
    ):
        from specify_cli.workflows import STEP_REGISTRY
        from specify_cli.workflows.base import StepBase
        from specify_cli.workflows.catalog import WorkflowRegistry
        from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

        class Explode(StepBase):
            type_key = "explode"

            def execute(self, config, context):
                raise failure("boom")

        monkeypatch.setitem(STEP_REGISTRY, "explode", Explode())
        child_dir = project_dir / ".specify" / "workflows" / "child"
        child_dir.mkdir(parents=True)
        (child_dir / "workflow.yml").write_text(
            "workflow: {id: child, name: Child}\n"
            "steps:\n  - {id: work, type: explode}\n",
            encoding="utf-8",
        )
        WorkflowRegistry(project_dir).add("child", {"enabled": True})
        engine = WorkflowEngine(project_dir)
        root = WorkflowDefinition({
            "workflow": {"id": "parent", "name": "Parent"},
            "steps": [{"id": "call", "type": "workflow", "workflow": "child"}],
        })
        if failure is RuntimeError:
            with pytest.raises(RuntimeError, match="boom"):
                engine.execute(root, run_id="interrupted-call")
        else:
            engine.execute(root, run_id="interrupted-call")

        status = self._invoke(project_dir, [
            "workflow", "status", "interrupted-call", "--json",
        ])
        assert status.exit_code == 0, status.output
        assert json.loads(status.stdout)["workflow_scopes"] == [
            {"scope_path": ["call"], "workflow_id": "child", "status": expected}
        ]
        human = self._invoke(project_dir, ["workflow", "status", "interrupted-call"])
        assert human.exit_code == 0, human.output
        assert f"child: {expected}" in human.stdout

    def test_status_reports_failed_call_after_resumed_gate(
        self, project_dir, monkeypatch
    ):
        from specify_cli.workflows import STEP_REGISTRY
        from specify_cli.workflows.base import StepBase
        from specify_cli.workflows.catalog import WorkflowRegistry
        from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

        class Explode(StepBase):
            type_key = "explode"

            def execute(self, config, context):
                raise RuntimeError("boom")

        monkeypatch.setitem(STEP_REGISTRY, "explode", Explode())
        child_dir = project_dir / ".specify" / "workflows" / "child"
        child_dir.mkdir(parents=True)
        (child_dir / "workflow.yml").write_text(
            "workflow: {id: child, name: Child}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n"
            "  - {id: review, type: gate, message: Review, verdict_input: verdict}\n"
            "  - {id: work, type: explode}\n",
            encoding="utf-8",
        )
        WorkflowRegistry(project_dir).add("child", {"enabled": True})
        engine = WorkflowEngine(project_dir)
        root = WorkflowDefinition({
            "workflow": {"id": "parent", "name": "Parent"},
            "inputs": {"verdict": {"type": "string", "default": ""}},
            "steps": [{
                "id": "call", "type": "workflow", "workflow": "child",
                "input": {"verdict": "{{ inputs.verdict }}"},
            }],
        })
        assert engine.execute(root, run_id="resumed-call").status.value == "paused"
        with pytest.raises(RuntimeError, match="boom"):
            engine.resume("resumed-call", {"verdict": "approve"})

        status = self._invoke(project_dir, ["workflow", "status", "resumed-call", "--json"])
        assert status.exit_code == 0, status.output
        payload = json.loads(status.stdout)
        assert payload["status"] == "failed"
        assert payload["workflow_scopes"] == [
            {"scope_path": ["call"], "workflow_id": "child", "status": "failed"}
        ]
        human = self._invoke(project_dir, ["workflow", "status", "resumed-call"])
        assert human.exit_code == 0, human.output
        assert "child: failed" in human.stdout
        assert "child: paused" not in human.stdout

    @pytest.mark.parametrize("nested", [False, True])
    def test_interrupted_resumed_gate_keeps_its_prompt_in_status(
        self, project_dir, monkeypatch, nested
    ):
        # A leaf step's record describes that same step, so re-entering a
        # pending gate must not discard its prompt; only call summaries reset.
        from specify_cli.workflows import STEP_REGISTRY
        from specify_cli.workflows.catalog import WorkflowRegistry
        from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

        gate = {
            "id": "review", "type": "gate", "message": "Approve?",
            "options": ["approve", "reject"], "verdict_input": "verdict",
        }
        inputs = {"verdict": {"type": "string", "default": ""}}
        steps = [gate]
        if nested:
            child_dir = project_dir / ".specify" / "workflows" / "child"
            child_dir.mkdir(parents=True)
            (child_dir / "workflow.yml").write_text(
                json.dumps({
                    "workflow": {"id": "child", "name": "Child"},
                    "inputs": inputs,
                    "steps": [gate],
                }),
                encoding="utf-8",
            )
            WorkflowRegistry(project_dir).add("child", {"enabled": True})
            steps = [{
                "id": "call", "type": "workflow", "workflow": "child",
                "input": {"verdict": "{{ inputs.verdict }}"},
            }]
        engine = WorkflowEngine(project_dir)
        root = WorkflowDefinition({
            "workflow": {"id": "parent", "name": "Parent"},
            "inputs": inputs,
            "steps": steps,
        })
        assert engine.execute(root, run_id="gate-retry").status.value == "paused"

        def interrupt(self, config, context):
            raise KeyboardInterrupt

        # Patch the class, not the shared registry instance: undoing an
        # instance patch leaves the bound method as an instance attribute,
        # which shadows later class-level patches in other tests.
        monkeypatch.setattr(type(STEP_REGISTRY["gate"]), "execute", interrupt)
        assert engine.resume("gate-retry").status.value == "paused"

        status = self._invoke(project_dir, ["workflow", "status", "gate-retry", "--json"])
        assert status.exit_code == 0, status.output
        payload = json.loads(status.stdout)
        expected = {
            "step_id": "review", "message": "Approve?",
            "options": ["approve", "reject"], "choice": None,
        }
        if nested:
            expected["scope_path"] = ["call"]
            assert payload["workflow_scopes"] == [
                {"scope_path": ["call"], "workflow_id": "child", "status": "paused"}
            ]
        assert payload["gate"] == expected



class TestWorkflowCliAlignment:
    """CLI alignment with extension/preset commands (#2342)."""

    _GATED_WORKFLOW_YAML = """
schema_version: "1.0"
workflow:
  id: "gated-wf"
  name: "Gated Workflow"
  version: "1.0.0"
steps:
  - id: ask
    type: gate
    message: "Review"
    options: [approve, reject]
"""

    def _install_and_run_gated(self, runner, app, project_dir):
        """Install a gate-step workflow and run it to a paused state.

        Returns the run_id. The gate step pauses without any interactive
        input, giving a resumable run tied to an installed workflow ID.
        """
        src = project_dir / "gated-src"
        src.mkdir(exist_ok=True)
        (src / "workflow.yml").write_text(self._GATED_WORKFLOW_YAML, encoding="utf-8")
        result = runner.invoke(app, ["workflow", "add", str(src), "--dev"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(app, ["workflow", "run", "gated-wf", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["status"] == "paused"
        return payload["run_id"]

    @pytest.mark.parametrize(
        "field, bad_value",
        [
            ("installed_workflow_id", 123),
            ("installed_workflow_id", ["gated-wf"]),
            ("installed_registry_root", 123),
            ("installed_registry_root", ["."]),
        ],
    )
    def test_status_rejects_malformed_run_state_origin_fields(
        self, project_dir, monkeypatch, field, bad_value
    ):
        """`workflow status <run_id>` calls RunState.load() same as resume,
        but only caught FileNotFoundError -- the new type validation there
        (int/list instead of str-or-null) raises ValueError, which leaked
        as a raw unhandled traceback instead of `workflow resume`'s clean
        `[red]Error:[/red] {exc}` + exit 1. Must get the identical clean
        boundary, leaving the no-run-id list path (and FileNotFoundError
        behavior) unchanged."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data[field] = bad_value
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "status", run_id])
        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Error" in result.output

    def test_status_run_not_found_unchanged(self, project_dir, monkeypatch):
        """FileNotFoundError behavior for a nonexistent run_id must remain
        exactly as before this fix."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        (project_dir / ".specify" / "workflows").mkdir(parents=True, exist_ok=True)
        runner = CliRunner()
        result = runner.invoke(app, ["workflow", "status", "nonexistent-run"])
        assert result.exit_code != 0
        assert "Run not found: nonexistent-run" in result.output

    def test_status_json_not_found_error_goes_to_stderr(
        self, project_dir, monkeypatch, capsys
    ):
        """Under --json, the not-found/invalid-run error must go to stderr so the
        stdout JSON stream stays parseable (empty on the error path) — mirroring
        `workflow run`/`workflow resume`. Before this fix both handlers used the
        stdout console, corrupting a consumer's json.loads(stdout)."""
        from specify_cli.workflows import _commands

        (project_dir / ".specify" / "workflows").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            _commands, "_require_specify_project", lambda: project_dir
        )
        with pytest.raises(typer.Exit) as exc:
            _commands.workflow_status("does-not-exist", json_output=True)
        assert exc.value.exit_code == 1
        captured = capsys.readouterr()
        assert "Run not found" in captured.err
        assert "Run not found" not in captured.out
        # stdout carries no partial/corrupt JSON on the error path.
        assert captured.out.strip() == ""

    def test_status_json_invalid_run_error_goes_to_stderr(
        self, project_dir, monkeypatch, capsys
    ):
        """The ValueError handler (a malformed/invalid run state) must ALSO route
        to stderr under --json, not just the FileNotFoundError one — otherwise a
        regression there would silently corrupt the JSON stream and this suite
        wouldn't catch it."""
        from specify_cli.workflows import _commands
        from specify_cli.workflows.engine import RunState

        (project_dir / ".specify" / "workflows").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            _commands, "_require_specify_project", lambda: project_dir
        )

        def _raise_value_error(*args, **kwargs):
            raise ValueError("corrupt run state: bad status")

        monkeypatch.setattr(RunState, "load", _raise_value_error)

        with pytest.raises(typer.Exit) as exc:
            _commands.workflow_status("some-run", json_output=True)
        assert exc.value.exit_code == 1
        captured = capsys.readouterr()
        assert "corrupt run state" in captured.err
        assert "corrupt run state" not in captured.out
        assert captured.out.strip() == ""

    def test_status_unreadable_run_state_exits_cleanly(
        self, project_dir, monkeypatch
    ):
        """`workflow status <run_id>` gained a ValueError boundary to match
        `workflow resume`, but not resume's OSError one -- so an unreadable
        state.json (bad permissions, a directory in its place, an I/O error)
        still leaked a raw traceback. exists() is True for a directory, so
        the guard passes and open() raises OSError."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runs_dir = project_dir / ".specify" / "workflows" / "runs" / "abc123"
        runs_dir.mkdir(parents=True, exist_ok=True)
        # A directory where state.json should be: exists() passes, open() fails.
        (runs_dir / "state.json").mkdir(exist_ok=True)

        runner = CliRunner()
        result = runner.invoke(app, ["workflow", "status", "abc123"])
        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Error" in result.output

    def test_status_json_unreadable_run_state_error_goes_to_stderr(
        self, project_dir, monkeypatch, capsys
    ):
        """The OSError handler must route to stderr under --json too, so the
        stdout JSON stream stays parseable -- mirroring the sibling
        FileNotFoundError/ValueError handlers."""
        from specify_cli.workflows import _commands
        from specify_cli.workflows.engine import RunState

        (project_dir / ".specify" / "workflows").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            _commands, "_require_specify_project", lambda: project_dir
        )

        def _raise_os_error(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(RunState, "load", _raise_os_error)

        with pytest.raises(typer.Exit) as exc:
            _commands.workflow_status("some-run", json_output=True)
        assert exc.value.exit_code == 1
        captured = capsys.readouterr()
        assert "Permission denied" in captured.err
        assert "Permission denied" not in captured.out
        assert captured.out.strip() == ""

    @pytest.mark.parametrize(
        "state_text, fragment",
        [
            ("[" * 100000, "Invalid"),  # nesting; error type varies by interpreter
            ("{bad", "Invalid run state for"),  # decoder error is run-scoped
        ],
        ids=["nested-too-deeply", "decoder-error"],
    )
    @pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
    def test_status_unparseable_run_state_exits_cleanly(
        self, project_dir, monkeypatch, json_output, state_text, fragment
    ):
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)
        state = project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        state.write_text(state_text, encoding="utf-8")

        args = ["workflow", "status", run_id] + (["--json"] if json_output else [])
        result = runner.invoke(app, args)

        assert result.exit_code == 1, result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Traceback" not in result.output
        if json_output:
            assert result.stdout == ""
            assert fragment in result.stderr
        else:
            assert fragment in result.output

    def test_status_no_run_id_list_path_unaffected(self, project_dir, monkeypatch):
        """The no-run-id list-all-runs path must remain unaffected by the
        new single-run ValueError boundary."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        (project_dir / ".specify" / "workflows").mkdir(parents=True, exist_ok=True)
        runner = CliRunner()
        result = runner.invoke(app, ["workflow", "status"])
        assert result.exit_code == 0, result.output
