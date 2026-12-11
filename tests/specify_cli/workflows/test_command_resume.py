"""Command-focused workflow tests."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("failure", ["missing-run", "missing-definition", "unreadable", "invalid", "unexpected"])
def test_coder45_preparation_diagnostic_contract(project_dir, monkeypatch, json_output, failure):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands
    from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine, _diagnostic_capture

    engine = WorkflowEngine(project_dir)
    state = engine.execute(WorkflowDefinition({
        "workflow": {"id": "diagnostic", "name": "Diagnostic"},
        "steps": [{"id": "review", "type": "gate", "message": "Review", "mode": "manual"}],
    }))
    if failure == "missing-definition":
        state.definition_path.rename(state.runs_dir / "unavailable-snapshot")
    elif failure != "missing-run":
        error_type = {"unreadable": OSError, "invalid": ValueError, "unexpected": RuntimeError}[failure]

        def fail(*args, **kwargs):
            raise error_type("diagnostic snapshot failure")

        monkeypatch.setattr(RunState, "load_definition", fail)
    before = {path.name: path.read_bytes() for path in state.runs_dir.iterdir()}

    def forbidden(*args, **kwargs):
        pytest.fail("preparation failure reached plugin loading")

    monkeypatch.setattr(_commands, "_load_project_workflow_plugins_or_exit", forbidden)
    monkeypatch.chdir(project_dir)
    run_id = "absent" if failure == "missing-run" else state.run_id
    result = CliRunner().invoke(app, ["workflow", "resume", run_id, *(["--json"] if json_output else [])])
    assert result.exit_code == 1, result.output
    message = {
        "missing-run": "Run not found: absent",
        "missing-definition": "Workflow not found: diagnostic",
    }.get(failure, "diagnostic snapshot failure")
    if json_output and failure in {"missing-run", "missing-definition", "unreadable"}:
        payload = json.loads(result.stdout)
        assert payload["status"] == "failed" and payload["error"] == message
        assert payload["run_id"] == run_id
        assert payload["workflow_id"] == (None if failure == "missing-run" else "diagnostic")
        assert result.stderr == ""
    elif json_output:
        assert result.stdout == "" and message in result.stderr
        assert ("Error:" if failure == "invalid" else "Resume failed:") in result.stderr
    else:
        assert message in result.stdout
        assert ("Error:" if failure in {"missing-run", "invalid"} else "Resume failed:") in result.stdout
    assert {path.name: path.read_bytes() for path in state.runs_dir.iterdir()} == before
    assert engine._execution_state.get() is None and _diagnostic_capture.get() is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX exchange; Windows selected owners are pinned")
@pytest.mark.parametrize("origin", ["explicit", "legacy", "separate"])
@pytest.mark.parametrize("enabled", [False, True])
def test_prepared_registry_authorization_keeps_its_selected_owner(tmp_path, monkeypatch, origin, enabled):
    from typer.testing import CliRunner
    from specify_cli import app, workflows
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import RunState, WorkflowDefinition, WorkflowEngine

    root = tmp_path / "source"
    root.mkdir()
    owner = tmp_path / "owner" if origin == "separate" else root
    registry = owner / ".specify/workflows/workflow-registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(json.dumps({"workflows": {"sample": {"enabled": enabled}}}))
    state = RunState(run_id="selected-run", workflow_id="sample", project_root=root,
                     installed_workflow_id="sample",
                     installed_registry_root=str(owner) if origin == "separate" else None)
    state.status = RunStatus.PAUSED
    state.save()
    definition = WorkflowDefinition({
        "workflow": {"id": "sample", "name": "Sample"},
        "steps": [{"id": "call", "type": "workflow", "workflow": "child",
                   "execution": {"mode": "subprocess", "project_root": str(root)}}],
    })
    import yaml
    state.definition_path.write_text(yaml.safe_dump(definition.data))
    if origin == "legacy":
        path = state.runs_dir / "state.json"
        data = json.loads(path.read_text())
        data.pop("installed_workflow_id")
        data.pop("installed_registry_root")
        path.write_text(json.dumps(data))
    before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
    selected = owner.with_name("retained-owner")
    calls = []

    def exchange(*args, **kwargs):
        owner.rename(selected)
        registry.parent.mkdir(parents=True)
        registry.write_text(json.dumps({"workflows": {"sample": {"enabled": True}}}))
        return []

    def continued(engine, prepared, inputs=None):
        calls.append(prepared)
        assert prepared.registry_source.read_text((".specify", "workflows", "workflow-registry.json")) == (selected / ".specify/workflows/workflow-registry.json").read_text()
        return prepared.state

    monkeypatch.setattr(workflows, "load_custom_steps", exchange)
    monkeypatch.setattr(WorkflowEngine, "_load_integrations", lambda *a: None)
    monkeypatch.setattr(WorkflowEngine, "_resume_prepared", continued)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json", "--input", "value=changed"])
    assert bool(calls) is enabled, result.output
    if not enabled:
        assert result.exit_code == 1 and "disabled" in result.output
        selected_run = root / ".specify/workflows/runs" / state.run_id if origin == "separate" else selected / ".specify/workflows/runs" / state.run_id
        assert {p.name: p.read_bytes() for p in selected_run.iterdir()} == before
        assert not (root / ".specify/workflows/runs").exists() if origin != "separate" else True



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

    _WF_RAISE = """
schema_version: "1.0"
workflow:
  id: "json-raise"
  name: "JSON Raise"
  version: "1.0.0"
inputs:
  verdict:
    type: string
    default: ""
  payload:
    type: string
    default: "[]"
steps:
  - id: ask
    type: gate
    message: "Review"
    options: [approve, reject]
    verdict_input: verdict
  - id: parse
    type: if
    condition: "{{ inputs.payload | from_json | length }}"
    then:
      - id: after
        type: shell
        run: "echo parsed"
"""

    _WF_FAIL = """
schema_version: "1.0"
workflow:
  id: "json-fail"
  name: "JSON Fail"
  version: "1.0.0"
inputs:
  count:
    type: number
    default: 1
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

    def test_resume_json(self, project_dir):
        wf = self._write_wf(project_dir, self._WF, "gated3")
        rid = json.loads(
            self._invoke(project_dir, ["workflow", "run", str(wf), "--json"]).stdout
        )["run_id"]
        # Non-interactive resume re-runs the gate, which pauses again.
        resumed = json.loads(
            self._invoke(project_dir, ["workflow", "resume", rid, "--json"]).stdout
        )
        assert resumed["run_id"] == rid
        assert resumed["status"] == "paused"

    def test_resume_json_step_exception_reports_failed_run(self, project_dir):
        wf = self._write_wf(project_dir, self._WF_RAISE, "raise")
        rid = json.loads(
            self._invoke(project_dir, ["workflow", "run", str(wf), "--json"]).stdout
        )["run_id"]
        # The approved gate lets the run reach `parse`, whose `from_json`
        # raises on the supplied payload and fails the resumed run.
        result = self._invoke(
            project_dir,
            [
                "workflow", "resume", rid, "--json",
                "--input", "verdict=approve", "--input", "payload=not json",
            ],
        )
        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["run_id"] == rid
        assert payload["status"] == "failed"
        assert payload["current_step_id"] == "parse"
        assert payload["error"].startswith("from_json: invalid JSON")
        assert result.stderr == ""

    def test_resume_json_refused_before_running_is_not_a_run_outcome(
        self, project_dir
    ):
        from specify_cli.workflows.engine import RunState

        wf = self._write_wf(project_dir, self._WF_FAIL, "fail")
        failed = json.loads(
            self._invoke(project_dir, ["workflow", "run", str(wf), "--json"]).stdout
        )
        assert failed["status"] == "failed"
        # Input validation rejects the resume before the run continues, so
        # the run's recorded failure is not this error and is not reported.
        result = self._invoke(
            project_dir,
            ["workflow", "resume", failed["run_id"], "--json", "--input", "count=abc"],
        )
        assert result.exit_code == 1
        assert result.stdout == ""
        assert "Input 'count' expected a number" in result.stderr
        state = RunState.load(failed["run_id"], project_dir)
        assert state.error == failed["error"]

    def test_resume_json_refused_with_matching_old_error_is_not_a_run_outcome(
        self, project_dir
    ):
        """A refused resume is not reported as the run's outcome even when the
        previously recorded failure has exactly the same message."""
        from specify_cli.workflows.engine import RunState

        wf = self._write_wf(project_dir, self._WF_FAIL, "fail")
        failed = json.loads(
            self._invoke(project_dir, ["workflow", "run", str(wf), "--json"]).stdout
        )
        message = "Input 'count' expected a number, got 'abc'."
        state = RunState.load(failed["run_id"], project_dir)
        state.error = message
        state.save()

        result = self._invoke(
            project_dir,
            ["workflow", "resume", failed["run_id"], "--json", "--input", "count=abc"],
        )
        assert result.exit_code == 1
        assert result.stdout == ""
        assert message in result.stderr



class TestResumeWithInputs:
    """Test that `workflow resume` can accept updated workflow inputs."""

    _WF_NUM = """
schema_version: "1.0"
workflow:
  id: "resume-num-wf"
  name: "Resume Num WF"
  version: "1.0.0"
inputs:
  count:
    type: number
    default: 1
steps:
  - id: gate
    type: gate
    message: "Review"
    options: [approve, reject]
"""

    def _engine(self, project_dir):
        from specify_cli.workflows.engine import WorkflowEngine
        return WorkflowEngine(project_dir)

    def test_cli_resume_input_invalid_format_errors(self, project_dir):
        from typer.testing import CliRunner
        from unittest.mock import patch
        from specify_cli import app
        from specify_cli.workflows.engine import WorkflowDefinition

        definition = WorkflowDefinition.from_string(self._WF_NUM)
        state = self._engine(project_dir).execute(definition)

        runner = CliRunner()
        with patch.object(Path, "cwd", return_value=project_dir):
            result = runner.invoke(
                app, ["workflow", "resume", state.run_id, "--input", "bogus"]
            )
        assert result.exit_code == 1
        assert "Invalid input format" in result.stdout



class TestWorkflowStepStartProgressLine:
    """The `run`/`resume` step-progress line must render the step id literally.

    The line is built as `  ▸ [<id>] <label> …`, so Rich parsed the bracketed id
    as a style tag: it silently swallowed the id (the only identifying content
    on the line), applied it as formatting when the id happened to be a real
    style like `bold`, and raised MarkupError — failing the whole run — when the
    id formed a closing tag such as `/`. `validate_workflow` places no charset
    restriction on step ids, so all of these are accepted workflows.
    """

    def test_resume_progress_line_shows_step_id(self, tmp_path, monkeypatch):
        """`workflow resume` installs its own copy of the same callback, so it
        needs independent coverage — a one-line fix would miss the twin."""
        import json as _json

        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(tmp_path)
        path = tmp_path / "wf.yml"
        path.write_text(
            'schema_version: "1.0"\n'
            "workflow:\n"
            '  id: "probe-resume"\n'
            '  name: "Probe"\n'
            '  version: "1.0.0"\n'
            "steps:\n"
            "  - id: boom\n"
            "    type: shell\n"
            '    run: "exit 1"\n',
            encoding="utf-8",
        )
        runner = CliRunner()
        first = runner.invoke(app, ["workflow", "run", str(path), "--json"])
        run_id = _json.loads(first.stdout).get("run_id")
        assert run_id

        resumed = runner.invoke(app, ["workflow", "resume", run_id])
        assert "[boom]" in resumed.stdout



class TestWorkflowRunExitCodes:
    """CLI-level tests for the run/resume process exit codes."""

    _WF_FAIL = """
schema_version: "1.0"
workflow:
  id: "exit-fail"
  name: "Exit Fail"
  version: "1.0.0"
steps:
  - id: boom
    type: shell
    run: "exit 1"
"""

    def _write(self, tmp_path, content):
        path = tmp_path / "wf.yml"
        path.write_text(content, encoding="utf-8")
        return path

    def test_resume_failed_run_exits_nonzero(self, tmp_path, monkeypatch):
        # End-to-end coverage for the `workflow resume` exit-code mapping:
        # resuming a run whose outcome is still `failed` must exit non-zero,
        # mirroring `workflow run`. Resume re-executes the failed step, which
        # fails again, so the resumed outcome stays `failed`.
        import json as _json
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(tmp_path)
        (tmp_path / ".specify").mkdir()  # `workflow resume` requires a project
        runner = CliRunner()
        run = runner.invoke(
            app,
            ["workflow", "run", str(self._write(tmp_path, self._WF_FAIL)), "--json"],
        )
        assert run.exit_code == 1, run.stdout
        run_id = _json.loads(run.stdout)["run_id"]

        resumed = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert resumed.exit_code == 1, resumed.stdout
        payload = _json.loads(resumed.stdout)
        assert payload["status"] == "failed"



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

    def test_resume_blocks_when_installed_workflow_disabled(
        self, project_dir, monkeypatch
    ):
        """A run started from an installed workflow must not resume once
        that workflow is disabled. engine.resume() replays the persisted
        run directly from disk with no registry awareness at all, so the
        installed workflow's origin (id + owning registry root) is
        persisted at run start and re-checked against the registry's
        *current* state before resuming, mirroring `workflow run`'s
        disabled guard."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        result = runner.invoke(app, ["workflow", "disable", "gated-wf"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert "disabled" in result.output

        # Re-enabling must unblock the exact same run.
        result = runner.invoke(app, ["workflow", "enable", "gated-wf"])
        assert result.exit_code == 0, result.output
        result = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert result.exit_code == 0, result.output
        resumed = json.loads(result.stdout)
        assert resumed["run_id"] == run_id

    def test_resume_rejects_corrupted_registry_entry(
        self, project_dir, monkeypatch
    ):
        from typer.testing import CliRunner
        from specify_cli import app
        from specify_cli.workflows.catalog import WorkflowRegistry

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        registry = WorkflowRegistry(project_dir)
        registry.data["workflows"]["gated-wf"] = "corrupted"
        registry.save()

        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert "corrupted" in result.output

    def test_resume_preload_io_error_is_reported_cleanly(
        self, project_dir, monkeypatch
    ):
        from unittest.mock import patch
        from typer.testing import CliRunner
        from specify_cli import app
        from specify_cli.workflows.engine import RunState

        monkeypatch.chdir(project_dir)
        (project_dir / ".specify/workflows/runs/unreadable-run").mkdir(parents=True)
        with patch.object(
            RunState, "load", side_effect=OSError("permission [denied]")
        ):
            result = CliRunner().invoke(
                app, ["workflow", "resume", "unreadable-run"]
            )

        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Resume failed" in result.output
        assert "permission [denied]" in result.output

    def test_resume_legacy_migration_checkpoint_error_is_reported_cleanly(
        self, project_dir, monkeypatch
    ):
        from typer.testing import CliRunner
        from specify_cli import app
        from specify_cli.workflows._execution import CheckpointError
        from specify_cli.workflows.engine import RunState

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)
        state_path = project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data.pop("installed_workflow_id", None)
        data.pop("installed_registry_root", None)
        state_path.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(RunState, "save", lambda _: (_ for _ in ()).throw(CheckpointError("disk full")))

        result = runner.invoke(app, ["workflow", "resume", run_id])

        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Resume failed" in result.output
        assert "disk full" in result.output

    @pytest.mark.parametrize("malformation", ["non-object", "missing-run-id"])
    def test_resume_preload_rejects_malformed_state_cleanly(
        self, project_dir, monkeypatch, malformation
    ):
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)
        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )

        if malformation == "non-object":
            state_path.write_text("[]", encoding="utf-8")
        else:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            data.pop("run_id")
            state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "resume", run_id])

        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Invalid run state" in result.output

    def test_resume_rejects_out_of_range_current_step_index(
        self, project_dir, monkeypatch
    ):
        """An out-of-range positive index must fail cleanly, not silently
        complete the run with no steps executed.

        ``resume()`` slices ``definition.steps[state.current_step_index:]``;
        for any index >= len(steps) that slice is an empty list, so the run
        would otherwise finish with status "completed" having executed
        nothing.
        """
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)
        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["current_step_index"] = 5
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "resume", run_id])

        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Invalid run state" in result.output
        assert "out of range" in result.output

        reloaded = json.loads(state_path.read_text(encoding="utf-8"))
        assert reloaded["status"] == "paused"

    def test_resume_legacy_run_respects_current_disabled_state(
        self, project_dir, monkeypatch
    ):
        """Legacy runs infer same-project registry ownership before resume."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data.pop("installed_workflow_id", None)
        data.pop("installed_registry_root", None)
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "disable", "gated-wf"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert result.exit_code != 0
        assert "disabled" in result.output

    def test_resume_migrates_legacy_installed_origin_metadata(
        self, project_dir, monkeypatch
    ):
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data.pop("installed_workflow_id", None)
        data.pop("installed_registry_root", None)
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert result.exit_code == 0, result.output

        migrated = json.loads(state_path.read_text(encoding="utf-8"))
        assert migrated["installed_workflow_id"] == "gated-wf"
        assert migrated["installed_registry_root"] is None

    def test_resume_blocks_after_project_moved_following_disable(
        self, temp_dir, monkeypatch
    ):
        """Renaming/moving the entire project after starting a run must not
        let a subsequent disable-then-resume bypass the guard. Persisting
        the run's *creation-time absolute* project path would make resume
        open a now-nonexistent old root (WorkflowRegistry falls back to an
        empty default there), missing the disabled entry that actually
        lives in the *current* (moved) project's registry. The common,
        same-project case must instead re-derive the owning root from the
        project's current location on every resume."""
        from typer.testing import CliRunner
        from specify_cli import app

        project_v1 = temp_dir / "project-v1"
        (project_v1 / ".specify" / "workflows").mkdir(parents=True)
        monkeypatch.chdir(project_v1)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_v1)

        project_v2 = temp_dir / "project-v2"
        monkeypatch.chdir(temp_dir)
        shutil.move(str(project_v1), str(project_v2))
        monkeypatch.chdir(project_v2)

        result = runner.invoke(app, ["workflow", "disable", "gated-wf"])
        assert result.exit_code == 0, result.output

        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert "disabled" in result.output

    def test_resume_after_project_moved_still_works_when_enabled(
        self, temp_dir, monkeypatch
    ):
        """The inverse of the move regression: an enabled workflow's run
        must still resume normally after the project is moved -- the
        current-project fallback must not itself block legitimate
        resumes."""
        from typer.testing import CliRunner
        from specify_cli import app

        project_v1 = temp_dir / "project-v1-ok"
        (project_v1 / ".specify" / "workflows").mkdir(parents=True)
        monkeypatch.chdir(project_v1)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_v1)

        project_v2 = temp_dir / "project-v2-ok"
        monkeypatch.chdir(temp_dir)
        shutil.move(str(project_v1), str(project_v2))
        monkeypatch.chdir(project_v2)

        result = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert result.exit_code == 0, result.output

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks are unavailable")
    def test_resume_respects_cross_project_registry_root(
        self, temp_dir, monkeypatch
    ):
        """A run started via a direct workflow.yml path belonging to a
        different project than the cwd used for `workflow run`/`workflow
        resume` must still gate resuming on *that* owning project's
        registry, not the cwd project's (which has no entry for this ID
        at all). This is the genuine cross-project case that must remain
        unaffected by only special-casing the common same-project one."""
        from typer.testing import CliRunner
        from specify_cli import app

        owner_project = temp_dir / "owner-project"
        (owner_project / ".specify" / "workflows").mkdir(parents=True)
        monkeypatch.chdir(owner_project)
        runner = CliRunner()
        src = owner_project / "gated-src"
        src.mkdir()
        (src / "workflow.yml").write_text(self._GATED_WORKFLOW_YAML, encoding="utf-8")
        result = runner.invoke(app, ["workflow", "add", str(src), "--dev"])
        assert result.exit_code == 0, result.output

        unrelated_cwd = temp_dir / "unrelated-cwd"
        unrelated_cwd.mkdir()
        monkeypatch.chdir(unrelated_cwd)

        owner_alias = temp_dir / "owner-project-alias"
        owner_alias.symlink_to(owner_project, target_is_directory=True)
        target = owner_alias / ".specify" / "workflows" / "gated-wf" / "workflow.yml"
        result = runner.invoke(app, ["workflow", "run", str(target), "--json"])
        assert result.exit_code == 0, result.output
        run_id = json.loads(result.stdout)["run_id"]
        state_path = (
            unrelated_cwd
            / ".specify"
            / "workflows"
            / "runs"
            / run_id
            / "state.json"
        )
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["installed_registry_root"] == str(owner_project.resolve())

        monkeypatch.chdir(owner_project)
        result = runner.invoke(app, ["workflow", "disable", "gated-wf"])
        assert result.exit_code == 0, result.output

        # Resume must run from unrelated_cwd (where this run's own
        # state.json actually lives) yet still be blocked by the owner
        # project's disabled entry.
        monkeypatch.chdir(unrelated_cwd)
        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert "disabled" in result.output

    def test_resume_rejects_missing_cross_project_owner_root(
        self, temp_dir, monkeypatch
    ):
        """A vanished explicit cross-project owner cannot be safely
        rediscovered, so resume must fail closed instead of consulting the
        unrelated project that stores the run state."""
        from typer.testing import CliRunner
        from specify_cli import app

        owner_project = temp_dir / "owner-project-2"
        (owner_project / ".specify" / "workflows").mkdir(parents=True)
        monkeypatch.chdir(owner_project)
        runner = CliRunner()
        src = owner_project / "gated-src"
        src.mkdir()
        (src / "workflow.yml").write_text(self._GATED_WORKFLOW_YAML, encoding="utf-8")
        result = runner.invoke(app, ["workflow", "add", str(src), "--dev"])
        assert result.exit_code == 0, result.output

        unrelated_cwd = temp_dir / "unrelated-cwd-2"
        unrelated_cwd.mkdir()
        monkeypatch.chdir(unrelated_cwd)

        target = owner_project / ".specify" / "workflows" / "gated-wf" / "workflow.yml"
        result = runner.invoke(app, ["workflow", "run", str(target), "--json"])
        assert result.exit_code == 0, result.output
        run_id = json.loads(result.stdout)["run_id"]

        # owner_project vanishes entirely -- its persisted absolute root
        # is now dangling.
        shutil.rmtree(owner_project)

        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert "owner" in result.output.lower()
        assert "unavailable" in result.output.lower()

    @pytest.mark.parametrize(
        "field, bad_value",
        [
            ("installed_workflow_id", 123),
            ("installed_workflow_id", ["gated-wf"]),
            ("installed_workflow_id", {"id": "gated-wf"}),
            ("installed_workflow_id", True),
            ("installed_workflow_id", ""),
            ("installed_workflow_id", "gated-wf\n"),
            ("installed_registry_root", 123),
            ("installed_registry_root", ["."]),
            ("installed_registry_root", {"root": "."}),
            ("installed_registry_root", False),
            ("installed_registry_root", ""),
            ("installed_registry_root", "relative-owner"),
        ],
    )
    def test_resume_rejects_malformed_run_state_origin_fields(
        self, project_dir, monkeypatch, field, bad_value
    ):
        """RunState.load() rejects malformed or unsafe origin metadata
        before registry/path lookups and reports a clean CLI error."""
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

        result = runner.invoke(app, ["workflow", "resume", run_id])
        assert result.exit_code != 0
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Error" in result.output

    @pytest.mark.parametrize("command", ["resume", "status"])
    def test_state_load_errors_escape_rich_markup(
        self, project_dir, monkeypatch, command
    ):
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        malicious_status = "[bold red]forged[/bold red]"
        data["status"] = malicious_status
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", command, run_id])

        assert result.exit_code != 0
        assert malicious_status in result.output

    @pytest.mark.parametrize(
        "installed_workflow_id, installed_registry_root",
        [
            (None, None),
            ("gated-wf", None),
        ],
    )
    def test_resume_accepts_valid_run_state_origin_fields(
        self, project_dir, monkeypatch, installed_workflow_id, installed_registry_root
    ):
        """Valid installed-origin values continue to load and resume."""
        from typer.testing import CliRunner
        from specify_cli import app

        monkeypatch.chdir(project_dir)
        runner = CliRunner()
        run_id = self._install_and_run_gated(runner, app, project_dir)

        state_path = (
            project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        )
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["installed_workflow_id"] = installed_workflow_id
        data["installed_registry_root"] = installed_registry_root
        state_path.write_text(json.dumps(data), encoding="utf-8")

        result = runner.invoke(app, ["workflow", "resume", run_id, "--json"])
        assert result.exit_code == 0, result.output


def test_review9_prepared_resume_import_uses_selected_source(tmp_path, monkeypatch):
    import json
    import os
    import pytest
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli import workflows
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import RunState, WorkflowEngine

    if os.name == 'nt':
        pytest.skip('POSIX source exchange; Windows selected roots are pinned')
    root = tmp_path / 'source'
    root.mkdir()
    package = root / '.specify/workflows/steps/identity'
    package.mkdir(parents=True)
    (package / 'step.yml').write_text('step:\n  type_key: identity\n')
    code = ('from specify_cli.workflows.base import StepBase, StepResult\n'
            'class Identity(StepBase):\n'
            "    type_key = 'identity'\n"
            "    origin = 'selected'\n"
            '    def execute(self, config, context): return StepResult()\n')
    (package / '__init__.py').write_text(code)
    state = RunState(run_id='sample-run', workflow_id='sample', project_root=root)
    state.status = RunStatus.PAUSED
    state.save()
    state.definition_path.write_text('workflow:\n  id: sample\n  name: sample\nsteps:\n  - id: pending\n    type: workflow\n    workflow: child\n    execution:\n      mode: subprocess\n      project_root: .\n')
    sentinel = tmp_path / 'replacement-imported'
    loader = workflows.load_custom_steps
    observed = []

    def exchange(project_root, **kwargs):
        root.rename(tmp_path / 'selected')
        package.mkdir(parents=True)
        (package / 'step.yml').write_text('step:\n  type_key: identity\n')
        (package / '__init__.py').write_text(f'from pathlib import Path\nPath({str(sentinel)!r}).touch()\n' + code.replace("'selected'", "'replacement'"))
        result = loader(project_root, **kwargs)
        observed.append(workflows.STEP_REGISTRY['identity'].origin)
        return result

    def barrier(engine):
        raise OSError('after plugin loading barrier')

    monkeypatch.setattr(workflows, 'load_custom_steps', exchange)
    monkeypatch.setattr(WorkflowEngine, '_load_integrations', barrier)
    monkeypatch.setenv('SPECIFY_INIT_DIR', str(root))
    try:
        result = CliRunner().invoke(app, ['workflow', 'resume', 'sample-run', '--json'])
        assert result.exit_code == 1
        assert 'after plugin loading barrier' in json.loads(result.stdout)['error']
        assert observed == ['selected']
        assert not sentinel.exists()
    finally:
        workflows._unload_custom_steps()


def test_round3_missing_registry_refuses_cli_before_effects(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    from specify_cli.workflows.engine import RunState, WorkflowEngine
    from specify_cli.workflows.base import RunStatus

    state = RunState(run_id="missing-owner", workflow_id="sample", project_root=tmp_path,
                     installed_workflow_id="sample", installed_registry_root=str(tmp_path / "absent"))
    state.status = RunStatus.PAUSED
    state.save()
    state.definition_path.write_text("workflow: {id: sample, name: Sample}\nsteps: [{id: gate, type: gate, message: Review}]\n")
    before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
    monkeypatch.setattr(cli, "_require_specify_project", lambda **kwargs: tmp_path)
    calls = []
    original = cli._resolve_run_owner_root

    def resolve(*args):
        calls.append(args)
        return original(*args)

    def forbidden(*args, **kwargs):
        pytest.fail("missing owner reached plugin, input, log or persistence effects")

    monkeypatch.setattr(cli, "_resolve_run_owner_root", resolve)
    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", forbidden)
    monkeypatch.setattr(WorkflowEngine, "_merge_inputs", forbidden)
    monkeypatch.setattr(RunState, "save", forbidden)
    monkeypatch.setattr(RunState, "append_log", forbidden)
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json", "--input", "value=changed"])
    assert result.exit_code == 1 and "owner is unavailable" in result.output
    assert calls == [(str(tmp_path / "absent"), tmp_path)]
    assert {p.name: p.read_bytes() for p in state.runs_dir.iterdir()} == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX same-project registry replacement")
@pytest.mark.parametrize("owner_spelling", ["absolute", "parents"])
def test_round3_explicit_same_project_registry_matches_artifacts(tmp_path, monkeypatch, owner_spelling):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli._file_handles import RunArtifacts
    from specify_cli.workflows import _commands as cli
    from specify_cli.workflows.engine import RunState, WorkflowEngine
    from specify_cli.workflows.base import RunStatus

    source = tmp_path / "source"
    (source / "existing").mkdir(parents=True)
    owner = source if owner_spelling == "absolute" else source / "existing" / ".."
    registry = source / ".specify/workflows/workflow-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"workflows": {"sample": {"enabled": False}}}))
    state = RunState(run_id="same-owner", workflow_id="sample", project_root=source,
                     installed_workflow_id="sample", installed_registry_root=str(owner))
    state.status = RunStatus.PAUSED
    state.save()
    state.definition_path.write_text("workflow: {id: sample, name: Sample}\nsteps: [{id: gate, type: gate, message: Review}]\n")
    before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
    moved = tmp_path / "original"
    original = RunArtifacts.__init__

    def acquire(artifacts, *args, **kwargs):
        original(artifacts, *args, **kwargs)
        if not moved.exists():
            source.rename(moved)
            shutil.copytree(moved, source)
            registry.write_text(json.dumps({"workflows": {"sample": {"enabled": True}}}))

    continued = []

    def resume(engine, prepared, inputs=None):
        continued.append(True)
        return prepared.state

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_require_specify_project", lambda **kw: Path("source"))
    monkeypatch.setattr(RunArtifacts, "__init__", acquire)
    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", lambda *a, **kw: None)
    monkeypatch.setattr(WorkflowEngine, "_load_integrations", lambda *a: None)
    monkeypatch.setattr(WorkflowEngine, "_resume_prepared", resume)
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    assert not continued, result.output
    assert result.exit_code == 1
    assert {p.name: p.read_bytes() for p in (moved / ".specify/workflows/runs/same-owner").iterdir()} == before


@pytest.mark.parametrize("entry", ["cli", "domain"])
@pytest.mark.parametrize("change", ["shorter", "saved-tree-change", "legacy-no-tree", "unchanged"])
def test_redesign_fallback_validation_precedes_effects(tmp_path, monkeypatch, entry, change):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    from specify_cli.workflows._execution import new_execution
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import RunState, WorkflowEngine
    from tests.workflows.test_composition_execution import definition, install

    root = tmp_path / "source"
    root.mkdir()
    marker = tmp_path / "imported"
    package = root / ".specify/workflows/steps/marker"
    package.mkdir(parents=True)
    (package / "step.yml").write_text("step: {type_key: marker}\n")
    (package / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        "from specify_cli.workflows.base import StepBase, StepResult\n"
        "class Marker(StepBase):\n    type_key = 'marker'\n"
        "    def execute(self, config, context): return StepResult()\n"
    )
    original = definition("parent", [{"id": "original", "type": "gate", "message": "Review"}])
    steps = [] if change == "shorter" else [{"id": "changed", "type": "gate", "message": "Review"}]
    install(root, definition("parent", original.steps if change == "unchanged" else steps))
    state = RunState(run_id="fallback-validation", workflow_id="parent", project_root=root)
    state.status = RunStatus.PAUSED
    if change != "legacy-no-tree":
        state.execution = new_execution(original.steps, 0, {})
    state.save()
    checkpoint = state.runs_dir / "state.json"
    data = json.loads(checkpoint.read_text(encoding="utf-8"))
    data.pop("installed_workflow_id")
    data.pop("installed_registry_root")
    checkpoint.write_text(json.dumps(data), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in state.runs_dir.iterdir()}
    invalid = change in {"shorter", "saved-tree-change"}
    try:
        if entry == "cli":
            monkeypatch.setattr(cli, "_require_specify_project", lambda **kw: root)
            result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
            assert result.exit_code == (1 if invalid else 0), result.output
        elif invalid:
            with pytest.raises(ValueError, match="Invalid|match|range"):
                WorkflowEngine(root).resume(state.run_id)
        else:
            assert WorkflowEngine(root).resume(state.run_id).status == RunStatus.PAUSED
        if invalid:
            assert not marker.exists()
            assert {p.name: p.read_bytes() for p in state.runs_dir.iterdir()} == before
        else:
            persisted = json.loads((state.runs_dir / "state.json").read_text(encoding="utf-8"))
            assert "installed_workflow_id" in persisted
    finally:
        from specify_cli.workflows import _unload_custom_steps
        _unload_custom_steps()


def _attempt42_legacy_run(tmp_path, *, registered=True):
    from specify_cli.workflows.base import RunStatus
    from specify_cli.workflows.engine import RunState, WorkflowDefinition
    import yaml

    root = tmp_path / "source"
    root.mkdir()
    if registered:
        registry = root / ".specify/workflows/workflow-registry.json"
        registry.parent.mkdir(parents=True)
        registry.write_text(
            json.dumps({"workflows": {"sample": {"enabled": True}}}), encoding="utf-8"
        )
    definition = WorkflowDefinition(
        {
            "workflow": {"id": "sample", "name": "Sample"},
            "inputs": {"verdict": {"type": "string", "default": ""}},
            "steps": [{"id": "review", "type": "gate", "verdict_input": "verdict"}],
        }
    )
    state = RunState(run_id="legacy-handoff", workflow_id="sample", project_root=root)
    state.status = RunStatus.PAUSED
    state.inputs = {"verdict": ""}
    state.save()
    state.definition_path.write_text(yaml.safe_dump(definition.data), encoding="utf-8")
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("installed_workflow_id")
    data.pop("installed_registry_root")
    path.write_text(json.dumps(data), encoding="utf-8")
    return root, state


def _attempt42_artifacts(root, run_id):
    directory = root / ".specify/workflows/runs" / run_id
    return {path.name: path.read_bytes() for path in directory.iterdir()}


def _attempt42_evidence(path, **values):
    import hashlib

    def encode(value):
        if isinstance(value, bytes):
            return {"sha256": hashlib.sha256(value).hexdigest(), "size": len(value)}
        raise TypeError(type(value).__name__)

    path.write_text(json.dumps(values, default=encode, indent=2), encoding="utf-8")


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX execution pathname exchange; Windows pins roots"
)
@pytest.mark.parametrize("json_output", [False, True])
def test_attempt42_legacy_exchange_after_authorization_is_readonly(
    tmp_path, monkeypatch, json_output
):
    from contextlib import contextmanager
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    from specify_cli.workflows.engine import WorkflowEngine, RunState
    from specify_cli.workflows.step.gate import GateStep

    root, state = _attempt42_legacy_run(tmp_path)
    before = _attempt42_artifacts(root, state.run_id)
    moved = tmp_path / "retained-original"
    events, prepared_values, replacement_before = [], [], []
    authorize = cli._require_enabled_workflow
    prepare = WorkflowEngine._prepare_resume
    check = WorkflowEngine._check_execution_handoff
    save = RunState.save
    merge = WorkflowEngine._merge_inputs
    execute = GateStep.execute

    @contextmanager
    def capture(engine, run_id):
        with prepare(engine, run_id) as prepared:
            prepared_values.append(prepared)
            yield prepared

    def authorized(*args, **kwargs):
        result = authorize(*args, **kwargs)
        assert result is True
        events.append("authorize")
        root.rename(moved)
        shutil.copytree(moved, root)
        replacement_before.append(_attempt42_artifacts(root, state.run_id))
        return result

    def checked(engine, value):
        events.append("check")
        return check(engine, value)

    def saving(value):
        events.append("save")
        return save(value)

    def merging(*args, **kwargs):
        events.append("merge")
        return merge(*args, **kwargs)

    def executing(*args, **kwargs):
        events.append("step")
        return execute(*args, **kwargs)

    monkeypatch.setattr(WorkflowEngine, "_prepare_resume", capture)
    monkeypatch.setattr(cli, "_require_enabled_workflow", authorized)
    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(RunState, "save", saving)
    monkeypatch.setattr(WorkflowEngine, "_merge_inputs", merging)
    monkeypatch.setattr(GateStep, "execute", executing)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    args = ["workflow", "resume", state.run_id, "--input", "verdict=approve"]
    result = CliRunner().invoke(app, args + (["--json"] if json_output else []))
    original_after = _attempt42_artifacts(moved, state.run_id)
    replacement_after = _attempt42_artifacts(root, state.run_id)
    prepared = prepared_values[0]
    _attempt42_evidence(
        tmp_path / "exchange-evidence.json",
        before=before,
        original_after=original_after,
        replacement_before=replacement_before[0],
        replacement_after=replacement_after,
        events=events,
        stdout=result.stdout,
        stderr=result.stderr,
    )
    assert result.exit_code == 1 and "identity changed" in result.output
    assert original_after == before
    assert replacement_after == replacement_before[0] == before
    assert prepared.state.inputs == {"verdict": ""}
    assert prepared.state.installed_workflow_id is None
    assert prepared.state.installed_origin_tracked is False
    assert events == ["authorize", "check"]
    assert prepared.active is False
    with pytest.raises(ValueError, match="closed"):
        prepared.read_source.read_text(
            (".specify", "workflows", "workflow-registry.json")
        )


@pytest.mark.parametrize("registered", [False, True])
def test_attempt42_legacy_inspection_does_not_persist_origin(
    tmp_path, monkeypatch, registered
):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows.engine import WorkflowEngine, RunState

    root, state = _attempt42_legacy_run(tmp_path, registered=registered)
    before = _attempt42_artifacts(root, state.run_id)
    inspections, saves = [], []
    save = RunState.save

    def inspection(engine, prepared, inputs=None):
        inspections.append(prepared)
        assert prepared.active
        return prepared.state

    def saving(value):
        saves.append(value)
        return save(value)

    monkeypatch.setattr(WorkflowEngine, "_resume_prepared", inspection)
    monkeypatch.setattr(RunState, "save", saving)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    result = CliRunner().invoke(app, ["workflow", "resume", state.run_id, "--json"])
    after = _attempt42_artifacts(root, state.run_id)
    _attempt42_evidence(
        tmp_path / "inspection-evidence.json",
        before=before,
        after=after,
        saves=len(saves),
    )
    assert result.exit_code == 0, result.output
    assert after == before
    assert saves == []
    prepared = inspections[0]
    assert prepared.state.installed_origin_tracked is False
    assert prepared.state.installed_workflow_id is None
    assert prepared._pending_origin == ("sample" if registered else None, True)
    assert prepared.active is False


def _attempt42_capture_preparation(monkeypatch):
    from contextlib import contextmanager
    from specify_cli.workflows.engine import WorkflowEngine

    values = []
    original = WorkflowEngine._prepare_resume

    @contextmanager
    def capture(engine, run_id):
        with original(engine, run_id) as prepared:
            values.append(prepared)
            yield prepared

    monkeypatch.setattr(WorkflowEngine, "_prepare_resume", capture)
    return values


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX separate registry exchange; Windows pins owners"
)
@pytest.mark.parametrize("enabled", [False, True])
def test_attempt42_real_separate_owner_authorization(tmp_path, monkeypatch, enabled):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows import _commands as cli
    from specify_cli.workflows.engine import WorkflowEngine
    from specify_cli.workflows.step.gate import GateStep

    root, state = _attempt42_legacy_run(tmp_path, registered=False)
    owner = tmp_path / "registry-owner"
    registry = owner / ".specify/workflows/workflow-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"workflows": {"sample": {"enabled": enabled}}}), encoding="utf-8"
    )
    path = state.runs_dir / "state.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(installed_workflow_id="sample", installed_registry_root=str(owner))
    path.write_text(json.dumps(data), encoding="utf-8")
    before = _attempt42_artifacts(root, state.run_id)
    values = _attempt42_capture_preparation(monkeypatch)
    events = []
    plugins = cli._load_project_workflow_plugins_or_exit
    authorize = cli._require_enabled_workflow
    check = WorkflowEngine._check_execution_handoff
    execute = GateStep.execute

    def loading(*args, **kwargs):
        result = plugins(*args, **kwargs)
        owner.rename(tmp_path / "retained-registry")
        registry.parent.mkdir(parents=True)
        registry.write_text(
            json.dumps({"workflows": {"sample": {"enabled": not enabled}}}),
            encoding="utf-8",
        )
        return result

    def authorized(*args, **kwargs):
        events.append("authorize")
        return authorize(*args, **kwargs)

    def checked(engine, value):
        events.append("check")
        return check(engine, value)

    def executing(*args, **kwargs):
        events.append("step")
        return execute(*args, **kwargs)

    monkeypatch.setattr(cli, "_load_project_workflow_plugins_or_exit", loading)
    monkeypatch.setattr(cli, "_require_enabled_workflow", authorized)
    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(GateStep, "execute", executing)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    result = CliRunner().invoke(
        app,
        ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"],
    )
    if enabled:
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == "completed"
        assert events == ["authorize", "check", "step"]
    else:
        assert result.exit_code == 1 and "disabled" in result.output
        assert events == ["authorize"]
        assert _attempt42_artifacts(root, state.run_id) == before
    assert values[0]._pending_origin is None
    assert values[0]._continuation_ready is False
    assert values[0].active is False
    with pytest.raises(ValueError, match="closed"):
        values[0].registry_source.read_text(
            (".specify", "workflows", "workflow-registry.json")
        )


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("invalid_input", [False, True])
def test_attempt42_real_migration_precedes_typed_inputs(
    tmp_path, monkeypatch, registered, invalid_input
):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows.engine import WorkflowEngine, RunState
    from specify_cli.workflows.step.gate import GateStep
    import yaml

    root, state = _attempt42_legacy_run(tmp_path, registered=registered)
    definition = yaml.safe_load(state.definition_path.read_text(encoding="utf-8"))
    definition["inputs"]["count"] = {"type": "number", "default": 1}
    state.definition_path.write_text(yaml.safe_dump(definition), encoding="utf-8")
    values = _attempt42_capture_preparation(monkeypatch)
    events, snapshots = [], []
    check = WorkflowEngine._check_execution_handoff
    save = RunState.save
    merge = WorkflowEngine._merge_inputs
    execute = GateStep.execute

    def checked(engine, value):
        events.append("check")
        assert value.installed_origin_tracked is False
        return check(engine, value)

    def saving(value):
        events.append("save")
        snapshots.append(
            (
                value.status.value,
                value.installed_workflow_id,
                value.installed_origin_tracked,
                dict(value.inputs),
            )
        )
        return save(value)

    def merging(*args, **kwargs):
        events.append("merge")
        return merge(*args, **kwargs)

    def executing(*args, **kwargs):
        events.append("step")
        assert values[0]._continuation_ready is False
        return execute(*args, **kwargs)

    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(RunState, "save", saving)
    monkeypatch.setattr(WorkflowEngine, "_merge_inputs", merging)
    monkeypatch.setattr(GateStep, "execute", executing)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    args = ["workflow", "resume", state.run_id, "--json", "--input", "verdict=approve"]
    if invalid_input:
        args += ["--input", "count=not-a-number"]
    result = CliRunner().invoke(app, args)
    assert events[:3] == ["check", "save", "merge"]
    assert snapshots[0] == (
        "paused",
        "sample" if registered else None,
        True,
        {"verdict": ""},
    )
    stored = RunState.load(state.run_id, root)
    assert stored.installed_origin_tracked is True
    assert stored.installed_workflow_id == ("sample" if registered else None)
    assert stored.installed_registry_root is None
    if invalid_input:
        assert result.exit_code == 1 and "count" in result.output
        assert events == ["check", "save", "merge"]
        assert stored.inputs == {"verdict": ""}
        assert stored.status.value == "paused"
    else:
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == "completed"
        assert events.count("step") == 1
        assert stored.inputs == {"verdict": "approve", "count": 1}
    assert values[0]._continuation_ready is False
    assert values[0].active is False


@pytest.mark.parametrize("failure", ["checkpoint", "os"])
@pytest.mark.parametrize("json_output", [False, True])
def test_attempt42_migration_failure_keeps_cli_diagnostics(
    tmp_path, monkeypatch, failure, json_output
):
    from typer.testing import CliRunner
    from specify_cli import app
    from specify_cli.workflows.engine import WorkflowEngine, RunState
    from specify_cli.workflows._execution import CheckpointError

    root, state = _attempt42_legacy_run(tmp_path)
    before = _attempt42_artifacts(root, state.run_id)
    values = _attempt42_capture_preparation(monkeypatch)
    events, caught = [], []
    fault = (CheckpointError if failure == "checkpoint" else OSError)(
        "bounded origin migration failure"
    )
    check = WorkflowEngine._check_execution_handoff
    resume = WorkflowEngine._resume_prepared

    def checked(engine, value):
        events.append("check")
        return check(engine, value)

    def saving(value):
        events.append("save")
        assert value.installed_origin_tracked is True
        assert value.status.value == "paused"
        raise fault

    def entry(engine, prepared, inputs=None):
        try:
            return resume(engine, prepared, inputs)
        except BaseException as exc:
            caught.append(exc)
            raise

    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(WorkflowEngine, "_resume_prepared", entry)
    monkeypatch.setattr(RunState, "save", saving)
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(root))
    args = ["workflow", "resume", state.run_id, "--input", "verdict=approve"]
    result = CliRunner().invoke(app, args + (["--json"] if json_output else []))
    assert result.exit_code == 1
    assert (
        "Resume failed" in result.output
        and "bounded origin migration failure" in result.output
    )
    if json_output:
        assert result.stdout == ""
        assert "Resume failed" in result.stderr
    assert events == ["check", "save"]
    assert len(caught) == 1 and isinstance(caught[0], CheckpointError)
    assert (caught[0].__cause__ is fault) if failure == "os" else (caught[0] is fault)
    assert _attempt42_artifacts(root, state.run_id) == before
    assert values[0].state._recorded_exception is None
    assert values[0]._continuation_ready is False
    assert values[0].active is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX domain execution pathname exchange")
def test_attempt42_domain_handoff_exchange_has_no_migration(tmp_path, monkeypatch):
    from specify_cli.workflows.engine import WorkflowEngine, RunState

    root, state = _attempt42_legacy_run(tmp_path, registered=False)
    before = _attempt42_artifacts(root, state.run_id)
    moved = tmp_path / "domain-original"
    values = _attempt42_capture_preparation(monkeypatch)
    events, replacement_before = [], []
    load = WorkflowEngine._load_integrations
    check = WorkflowEngine._check_execution_handoff
    merge = WorkflowEngine._merge_inputs
    save = RunState.save

    def loading(engine):
        load(engine)
        root.rename(moved)
        shutil.copytree(moved, root)
        replacement_before.append(_attempt42_artifacts(root, state.run_id))

    def checked(engine, value):
        events.append("check")
        return check(engine, value)

    def merging(*args, **kwargs):
        events.append("merge")
        return merge(*args, **kwargs)

    def saving(value):
        events.append("save")
        return save(value)

    monkeypatch.setattr(WorkflowEngine, "_load_integrations", loading)
    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(WorkflowEngine, "_merge_inputs", merging)
    monkeypatch.setattr(RunState, "save", saving)
    with pytest.raises(ValueError, match="identity changed"):
        WorkflowEngine(root).resume(state.run_id, {"verdict": "approve"})
    original_after = _attempt42_artifacts(moved, state.run_id)
    replacement_after = _attempt42_artifacts(root, state.run_id)
    _attempt42_evidence(
        tmp_path / "domain-evidence.json",
        before=before,
        original_after=original_after,
        replacement_before=replacement_before[0],
        replacement_after=replacement_after,
        events=events,
    )
    assert original_after == replacement_after == replacement_before[0] == before
    assert values[0].state.installed_origin_tracked is False
    assert values[0].state.inputs == {"verdict": ""}
    assert events == ["check"]
    assert values[0]._continuation_ready is False
    assert values[0].active is False


@pytest.mark.parametrize("failure", [None, "error", "interrupt"])
def test_attempt42_private_continuation_readiness_is_one_use(
    tmp_path, monkeypatch, failure
):
    from specify_cli.workflows.engine import WorkflowEngine
    from specify_cli.workflows.step.gate import GateStep

    root, state = _attempt42_legacy_run(tmp_path, registered=False)
    engine, other = WorkflowEngine(root), WorkflowEngine(root)
    before = _attempt42_artifacts(root, state.run_id)
    checks, steps, ready_values = [], [], []
    check = WorkflowEngine._check_execution_handoff
    continuation = WorkflowEngine._continue_resume
    execute = GateStep.execute

    def checked(value, run):
        checks.append(run)
        return check(value, run)

    def executing(*args, **kwargs):
        steps.append(True)
        assert prepared._continuation_ready is False
        with pytest.raises(ValueError, match="continuation"):
            continuation(engine, prepared)
        return execute(*args, **kwargs)

    def continuing(value, prepared, inputs=None):
        ready_values.append(prepared._continuation_ready)
        with pytest.raises(ValueError, match="another engine"):
            continuation(other, prepared, inputs)
        assert prepared._continuation_ready is True
        if failure is not None:
            raise (
                ValueError("bounded continuation failure")
                if failure == "error"
                else KeyboardInterrupt()
            )
        result = continuation(value, prepared, inputs)
        with pytest.raises(ValueError, match="continuation"):
            continuation(value, prepared, inputs)
        return result

    monkeypatch.setattr(WorkflowEngine, "_check_execution_handoff", checked)
    monkeypatch.setattr(WorkflowEngine, "_continue_resume", continuing)
    monkeypatch.setattr(GateStep, "execute", executing)
    with engine._prepare_resume(state.run_id) as unused:
        pass
    with pytest.raises(ValueError, match="closed"):
        continuation(engine, unused)
    with pytest.raises(ValueError, match="closed"):
        engine._resume_prepared(unused)
    with engine._prepare_resume(state.run_id) as prepared:
        assert prepared._continuation_ready is False
        with pytest.raises(ValueError, match="continuation"):
            continuation(engine, prepared)
        with pytest.raises(ValueError, match="another engine"):
            other._resume_prepared(prepared)
        assert checks == [] and prepared.consumed is False
        if failure is None:
            result = engine._resume_prepared(prepared, {"verdict": "approve"})
            assert result.status.value == "completed"
            assert steps == [True]
        else:
            with pytest.raises(ValueError if failure == "error" else KeyboardInterrupt):
                engine._resume_prepared(prepared, {"verdict": "approve"})
            assert steps == []
            assert _attempt42_artifacts(root, state.run_id) == before
        assert ready_values == [True]
        assert len(checks) == 1
        assert prepared._continuation_ready is False
        with pytest.raises(ValueError, match="consumed"):
            engine._resume_prepared(prepared)
        with pytest.raises(ValueError, match="continuation"):
            continuation(engine, prepared)
    assert prepared.active is False and prepared._continuation_ready is False
    with pytest.raises(ValueError, match="closed"):
        continuation(engine, prepared)
