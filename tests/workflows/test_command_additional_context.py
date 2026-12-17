"""Command additional_context validation, dispatch and run-state behavior."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
import yaml

from specify_cli.events import ADDITIONAL_CONTEXT_HANDLER, install_integration_events, resolve_events
from specify_cli.integrations import INTEGRATION_REGISTRY
from tests.fixtures.context_delivery import FakeContextIntegration
from specify_cli.integrations._context import ADDITIONAL_CONTEXT_ENV
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.workflows.base import StepContext, StepStatus
from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
from specify_cli.workflows.step.command import CommandStep


@pytest.fixture
def isolated_registry():
    """Restore derived agent caches after removing test-only integrations."""
    from specify_cli.integrations.installer import _refresh_configs

    with pytest.MonkeyPatch.context() as registry:
        yield registry
    _refresh_configs()


@pytest.fixture
def installed(project_dir, isolated_registry):
    impl = FakeContextIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    state = project_dir / ".specify/integration.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {"default_integration": "fake-context", "installed_integrations": ["fake-context"]}
        ), encoding="utf-8"
    )
    install_integration_events(
        impl,
        project_dir,
        IntegrationManifest("fake-context", project_dir, version="test"),
        resolve_events("fake-context", impl.config, project_dir, None),
    )
    return impl


def config(value):
    return {"id": "ask", "command": "speckit.plan", "additional_context": value}


@pytest.mark.parametrize(
    "value", [None, "", "hello", "{{ inputs.ctx }}", "a" * 16384, "é" * 8192]
)
def test_validate_valid(value):
    assert CommandStep().validate(config(value)) == []


@pytest.mark.parametrize(
    "value", [False, 0, [], "SECRET\x00", "SECRET" + "a" * 16384, "\ud800"]
)
def test_validate_invalid_never_discloses_value(value):
    errors = CommandStep().validate(config(value))
    assert errors
    assert "SECRET" not in str(errors)


@pytest.mark.parametrize(
    "value", [False, 0, [], "SECRET\x00", "SECRET" + "a" * 16384, "\ud800"]
)
def test_expression_invalid_before_dispatch(monkeypatch, value):
    monkeypatch.setattr(
        "shutil.which", lambda _: pytest.fail("must validate before executable lookup")
    )
    result = CommandStep().execute(
        config("{{ inputs.ctx }}"),
        StepContext(inputs={"ctx": value}, default_integration="fake-context"),
    )
    assert result.status == StepStatus.FAILED
    assert "SECRET" not in result.error


@pytest.mark.parametrize("value", [None, ""])
def test_unset_skips_capability_check(monkeypatch, value):
    called = []

    def dispatch(*args, **kwargs):
        called.append(kwargs)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(CommandStep, "_try_dispatch", dispatch)
    result = CommandStep().execute(
        config("{{ inputs.ctx }}"), StepContext(inputs={"ctx": value})
    )
    assert result.status == StepStatus.COMPLETED
    assert result.output["additional_context"] is None
    assert "additional_context" not in called[0]


def test_missing_root_and_unsupported_fail_before_executable(monkeypatch, isolated_registry):
    isolated_registry.setitem(INTEGRATION_REGISTRY, "fake-context", FakeContextIntegration())
    monkeypatch.setattr(
        "shutil.which",
        lambda _: pytest.fail("capability must precede executable lookup"),
    )
    step = CommandStep()
    result = step.execute(config("SECRET"), StepContext(default_integration="fake-context"))
    assert "project root" in result.error
    assert "SECRET" not in result.error
    result = step.execute(config("SECRET"), StepContext(default_integration="claude"))
    assert "not declared" in result.error
    assert "fake-context" in result.error
    assert "SECRET" not in result.error


@pytest.mark.parametrize("source", ["resolved", "native"])
def test_duplicate_context_handlers_fail_before_command_dispatch(project_dir, installed, monkeypatch, source):
    if source == "resolved":
        (project_dir / ".specify/integration-events.yml").write_text(
            "integrations:\n  fake-context:\n    events:\n      session_start:\n"
            f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n"
            f"        - command: {ADDITIONAL_CONTEXT_HANDLER}\n",
            encoding="utf-8",
        )
    else:
        path = project_dir / installed.events_config_file
        native = json.loads(path.read_text(encoding="utf-8"))
        entries = native["hooks"]["sessionStart"]
        entries.append(dict(entries[0]))
        path.write_text(json.dumps(native), encoding="utf-8")
    monkeypatch.setattr(
        "specify_cli.workflows.step.command.dispatch_which",
        lambda _: pytest.fail("duplicate hooks must fail before executable lookup"),
    )
    result = CommandStep().execute(
        config("SECRET"),
        StepContext(default_integration="fake-context", project_root=str(project_dir)),
    )
    assert result.status == StepStatus.FAILED
    assert "duplicate" in result.error and ADDITIONAL_CONTEXT_HANDLER in result.error
    assert "SECRET" not in result.error


def test_expression_dispatch_and_prompt_unchanged(project_dir, installed, monkeypatch):
    calls = []

    class Result:
        returncode = 0

    def fake_run(args, **kwargs):
        calls.append((args, kwargs["env"]))
        return Result()

    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    monkeypatch.setattr("subprocess.run", fake_run)
    step = CommandStep()
    context = StepContext(
        inputs={"ctx": "é" * 8192},
        default_integration="fake-context",
        project_root=str(project_dir),
    )
    plain = step.execute(
        {"id": "ask", "command": "speckit.plan", "input": {"args": "hello"}}, context
    )
    with_context = step.execute(
        {**config("{{ inputs.ctx }}"), "input": {"args": "hello"}}, context
    )
    assert plain.status == with_context.status == StepStatus.COMPLETED
    assert calls[0][0] == calls[1][0]
    assert ADDITIONAL_CONTEXT_ENV not in calls[0][1]
    assert calls[1][1][ADDITIONAL_CONTEXT_ENV] == "é" * 8192
    assert with_context.output["additional_context"] == "é" * 8192


def test_old_override_rejected_only_when_set(project_dir, installed, monkeypatch):
    cls = type(installed)
    calls = []

    def old(
        self,
        command,
        args="",
        *,
        project_root=None,
        model=None,
        integration_args=None,
        integration_options=None,
    ):
        calls.append(args)
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(cls, "dispatch_command", old)
    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    context = StepContext(default_integration="fake-context", project_root=str(project_dir))
    bad = CommandStep().execute(config("SECRET"), context)
    assert bad.status == StepStatus.FAILED and "does not accept" in bad.error
    assert "SECRET" not in bad.error and not calls
    good = CommandStep().execute(config(None), context)
    assert good.status == StepStatus.COMPLETED and len(calls) == 1


def test_concurrent_dispatch_isolation(project_dir, installed, monkeypatch):
    seen = []

    def fake_run(args, **kwargs):
        seen.append((args[2], kwargs["env"].get(ADDITIONAL_CONTEXT_ENV)))
        return type("Result", (), {"returncode": 0})()

    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    monkeypatch.setattr("subprocess.run", fake_run)

    def run(value):
        context = StepContext(
            item=value, default_integration="fake-context", project_root=str(project_dir)
        )
        return CommandStep().execute(
            {**config("{{ item }}"), "input": {"args": "{{ item }}"}}, context
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, ["one", "two"]))
    assert all(result.status == StepStatus.COMPLETED for result in results)
    assert sorted(seen) == [("/speckit.plan one", "one"), ("/speckit.plan two", "two")]


def test_resume_and_recording(project_dir, installed, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(kwargs["env"][ADDITIONAL_CONTEXT_ENV])
        return type("Result", (), {"returncode": 1 if len(calls) == 1 else 0})()

    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    monkeypatch.setattr("subprocess.run", fake_run)
    definition = WorkflowDefinition.from_string(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "workflow": {
                    "id": "context-resume",
                    "name": "Context Resume",
                    "version": "1.0.0",
                },
                "inputs": {"ctx": {"type": "string", "default": "first-secret"}},
                "steps": [{**config("{{ inputs.ctx }}"), "integration": "fake-context"}],
            }
        )
    )
    engine = WorkflowEngine(project_dir)
    state = engine.execute(definition)
    assert state.status.value == "failed"
    resumed = engine.resume(state.run_id, {"ctx": "second-secret"})
    assert resumed.status.value == "completed"
    assert calls == ["first-secret", "second-secret"]
    run_dir = resumed.runs_dir
    saved = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    assert (
        saved["step_results"]["ask"]["output"]["additional_context"] == "second-secret"
    )
    assert "secret" not in (run_dir / "log.jsonl").read_text(encoding="utf-8")


def test_fan_out_with_distinct_contexts(project_dir, installed, monkeypatch):
    seen = []

    def fake_run(args, **kwargs):
        seen.append((args[2], kwargs["env"][ADDITIONAL_CONTEXT_ENV]))
        return type("Result", (), {"returncode": 0})()

    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    monkeypatch.setattr("subprocess.run", fake_run)
    definition = WorkflowDefinition.from_string(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "workflow": {
                    "id": "context-fan",
                    "name": "Context Fan",
                    "version": "1.0.0",
                },
                "steps": [
                    {
                        "id": "fan",
                        "type": "fan-out",
                        "items": ["one", "two"],
                        "max_concurrency": 2,
                        "step": {
                            **config("{{ item }}"),
                            "integration": "fake-context",
                            "input": {"args": "{{ item }}"},
                        },
                    }
                ],
            }
        )
    )
    state = WorkflowEngine(project_dir).execute(definition)
    assert state.status.value == "completed"
    assert sorted(seen) == [("/speckit.plan one", "one"), ("/speckit.plan two", "two")]


def test_resume_does_not_repeat_completed_command(project_dir, installed, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(kwargs["env"][ADDITIONAL_CONTEXT_ENV])
        return type("Result", (), {"returncode": 1 if len(calls) == 2 else 0})()

    for module in ("specify_cli.integrations.base", "specify_cli.workflows.step.command"):
        monkeypatch.setattr(f"{module}.dispatch_which", lambda name: name)
    monkeypatch.setattr("subprocess.run", fake_run)
    definition = WorkflowDefinition.from_string(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "workflow": {
                    "id": "context-completed",
                    "name": "Context Completed",
                    "version": "1.0.0",
                },
                "inputs": {"ctx": {"type": "string", "default": "first"}},
                "steps": [
                    {**config("{{ inputs.ctx }}"), "integration": "fake-context"},
                    {
                        **config("{{ inputs.ctx }}"),
                        "id": "second",
                        "integration": "fake-context",
                    },
                ],
            }
        )
    )
    engine = WorkflowEngine(project_dir)
    state = engine.execute(definition)
    assert state.status.value == "failed"
    resumed = engine.resume(state.run_id, {"ctx": "changed"})
    assert resumed.status.value == "completed"
    assert calls == ["first", "first", "changed"]
    assert resumed.step_results["ask"]["output"]["additional_context"] == "first"


def test_additional_context_expression_error_continues_without_disclosure(project_dir):
    definition = WorkflowDefinition.from_string(yaml.safe_dump({
        "schema_version": "1.0",
        "workflow": {"id": "context-error", "name": "Context Error", "version": "1.0.0"},
        "inputs": {"ctx": {"type": "string", "default": "NaN"}},
        "steps": [
            {**config("{{ inputs.ctx | from_json }}"), "continue_on_error": True},
            {"id": "after", "type": "shell", "run": "echo after"},
        ],
    }))
    state = WorkflowEngine(project_dir).execute(definition)
    assert state.step_results["ask"]["status"] == "failed"
    assert state.step_results["ask"]["error"] == "Command step 'ask': additional_context: expression could not be evaluated."
    assert state.step_results["after"]["status"] == "completed"
    assert "NaN" not in state.step_results["ask"]["error"]
    assert "NaN" not in (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("data", [[[0]], [0]], ids=["index-error", "type-error"])
@pytest.mark.parametrize("continue_on_error", [False, True], ids=["halt", "continue"])
def test_chained_context_index_failure_respects_continue_on_error(
    project_dir, monkeypatch, data, continue_on_error,
):
    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("Invalid additional_context must not reach dispatch")

    monkeypatch.setattr(CommandStep, "_try_dispatch", unexpected_dispatch)
    script = project_dir / "seed.py"
    script.write_text(f"print({json.dumps(data)!r})\n", encoding="utf-8")
    definition = WorkflowDefinition.from_string(yaml.safe_dump({
        "schema_version": "1.0",
        "workflow": {"id": "chained-context", "name": "Chained Context", "version": "1.0.0"},
        "steps": [
            {"id": "seed", "type": "shell", "run": f'"{sys.executable}" "{script}"', "output_format": "json"},
            {**config("{{ steps.seed.output.data[0][1] }}"), "continue_on_error": continue_on_error},
            {"id": "after", "type": "shell", "run": "echo after"},
        ],
    }))
    engine = WorkflowEngine(project_dir)
    assert engine.validate(definition) == []
    state = engine.execute(definition)
    assert state.step_results["ask"]["status"] == "failed"
    assert state.step_results["ask"]["error"] == "Command step 'ask': additional_context: expression could not be evaluated."
    assert state.status.value == ("completed" if continue_on_error else "failed")
    assert ("after" in state.step_results) is continue_on_error
    if continue_on_error:
        assert state.step_results["after"]["status"] == "completed"
    log = (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")
    assert "list index out of range" not in log
    assert "Cannot index a non-list value" not in log


@pytest.mark.parametrize("error_type", [ValueError, IndexError, TypeError, RecursionError])
def test_context_expression_exception_does_not_disclose_details(monkeypatch, error_type):
    def fail_expression(*args, **kwargs):
        raise error_type("private-context-value")

    monkeypatch.setattr("specify_cli.workflows.step.command.evaluate_expression", fail_expression)
    result = CommandStep().execute(config("{{ inputs.ctx }}"), StepContext())
    assert result.status == StepStatus.FAILED
    assert result.error == "Command step 'ask': additional_context: expression could not be evaluated."


def test_context_to_json_recursion_fails_without_disclosure(monkeypatch):
    from specify_cli.workflows.expressions import evaluate_expression

    # Python 3.14's C encoder can serialize beyond the Python recursion limit.
    # Exercise the real pure-Python encoder, which can still raise RecursionError.
    monkeypatch.setattr(json.encoder, "c_make_encoder", None)

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("Invalid additional_context must not reach dispatch")

    monkeypatch.setattr(CommandStep, "_try_dispatch", unexpected_dispatch)
    secret = "secret-nested-marker"
    data = secret
    for _ in range(sys.getrecursionlimit() + 50):
        data = [data]
    context = StepContext(steps={"seed": {"output": {"data": data}}})
    expression = "{{ steps.seed.output.data | to_json }}"
    # Prove this is a real serializer recursion failure, not a mocked exception.
    with pytest.raises(RecursionError):
        evaluate_expression(expression, context)
    result = CommandStep().execute(config(expression), context)
    assert result.status == StepStatus.FAILED
    assert result.error == "Command step 'ask': additional_context: expression could not be evaluated."
    assert result.output == {}
    assert secret not in result.error


@pytest.mark.parametrize("continue_on_error", [False, True], ids=["halt", "continue"])
def test_context_recursion_respects_continue_on_error_without_disclosure(
    project_dir, monkeypatch, continue_on_error,
):
    def fail_expression(*args, **kwargs):
        raise RecursionError("private-recursion-detail")

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("Invalid additional_context must not reach dispatch")

    monkeypatch.setattr("specify_cli.workflows.step.command.evaluate_expression", fail_expression)
    monkeypatch.setattr(CommandStep, "_try_dispatch", unexpected_dispatch)
    definition = WorkflowDefinition.from_string(yaml.safe_dump({
        "schema_version": "1.0",
        "workflow": {"id": "context-recursion", "name": "Context Recursion", "version": "1.0.0"},
        "steps": [
            {**config("{{ inputs.ctx | to_json }}"), "continue_on_error": continue_on_error},
            {"id": "after", "type": "shell", "run": "echo after"},
        ],
    }))
    engine = WorkflowEngine(project_dir)
    assert engine.validate(definition) == []
    state = engine.execute(definition)
    assert state.step_results["ask"]["status"] == "failed"
    assert state.step_results["ask"]["error"] == "Command step 'ask': additional_context: expression could not be evaluated."
    assert state.status.value == ("completed" if continue_on_error else "failed")
    assert ("after" in state.step_results) is continue_on_error
    if continue_on_error:
        assert state.step_results["after"]["status"] == "completed"
    assert "private-recursion-detail" not in (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")
    assert "private-recursion-detail" not in (state.runs_dir / "state.json").read_text(encoding="utf-8")


def test_context_to_json_success(monkeypatch):
    def dispatch(*args, **kwargs):
        assert kwargs["additional_context"] == '[["context text"]]'
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(CommandStep, "_try_dispatch", dispatch)
    context = StepContext(steps={"seed": {"output": {"data": [["context text"]]}}})
    result = CommandStep().execute(config("{{ steps.seed.output.data | to_json }}"), context)
    assert result.status == StepStatus.COMPLETED
    assert result.output["additional_context"] == '[["context text"]]'


def test_chained_context_index_success(monkeypatch):
    def dispatch(*args, **kwargs):
        assert kwargs["additional_context"] == "context text"
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(CommandStep, "_try_dispatch", dispatch)
    context = StepContext(steps={"seed": {"output": {"data": [[0, "context text"]]}}})
    result = CommandStep().execute(config("{{ steps.seed.output.data[0][1] }}"), context)
    assert result.status == StepStatus.COMPLETED
    assert result.output["additional_context"] == "context text"


def test_additional_context_deeply_nested_json_continues_without_disclosure(
    project_dir, monkeypatch
):
    secret = "secret-nested-marker"

    def raise_recursion(*args, **kwargs):
        raise RecursionError(secret)

    monkeypatch.setattr("specify_cli.workflows._json.json.loads", raise_recursion)
    definition = WorkflowDefinition.from_string(yaml.safe_dump({
        "schema_version": "1.0",
        "workflow": {"id": "context-nested", "name": "Context Nested", "version": "1.0.0"},
        "inputs": {"ctx": {"type": "string", "default": "[[[]]]"}},
        "steps": [
            {**config("{{ inputs.ctx | from_json }}"), "continue_on_error": True},
            {"id": "after", "type": "shell", "run": "echo after"},
        ],
    }))
    state = WorkflowEngine(project_dir).execute(definition)
    assert state.step_results["ask"]["status"] == "failed"
    assert state.step_results["ask"]["error"] == "Command step 'ask': additional_context: expression could not be evaluated."
    assert state.step_results["after"]["status"] == "completed"
    assert secret not in state.step_results["ask"]["error"]
    assert secret not in (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("continue_on_error", [False, True], ids=["halt", "continue"])
def test_malformed_saved_options_fail_step_and_respect_continue_on_error(
    project_dir, installed, capsys, continue_on_error
):
    state_path = project_dir / ".specify/integration.json"
    state_path.write_text(
        json.dumps(
            {
                "default_integration": "fake-context",
                "installed_integrations": ["fake-context"],
                "integration_settings": {
                    "fake-context": {"raw_options": '--events "false'},
                },
            }
        ),
        encoding="utf-8",
    )
    definition = WorkflowDefinition.from_string(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "workflow": {
                    "id": "context-bad-options",
                    "name": "Context Bad Options",
                    "version": "1.0.0",
                },
                "steps": [
                    {
                        **config("SECRET"),
                        "integration": "fake-context",
                        "continue_on_error": continue_on_error,
                    },
                    {"id": "after", "type": "shell", "run": "echo after"},
                ],
            }
        )
    )
    state = WorkflowEngine(project_dir).execute(definition)
    captured = capsys.readouterr()
    assert "Could not parse integration options" not in captured.out
    assert state.step_results["ask"]["status"] == "failed"
    step_error = state.step_results["ask"]["error"]
    assert "saved integration options" in step_error
    assert ".specify/integration.json" in step_error
    assert "SECRET" not in step_error
    assert "SECRET" not in (state.runs_dir / "log.jsonl").read_text(encoding="utf-8")
    assert state.status.value == ("completed" if continue_on_error else "failed")
    assert ("after" in state.step_results) is continue_on_error
    if continue_on_error:
        assert state.step_results["after"]["status"] == "completed"


def test_non_session_start_context_handler_fails_before_command_dispatch(
    project_dir, installed, monkeypatch
):
    (project_dir / ".specify/integration-events.yml").write_text(
        "integrations:\n  fake-context:\n    events:\n"
        f"      session_start:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n"
        f"      stop:\n        command: {ADDITIONAL_CONTEXT_HANDLER}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "specify_cli.workflows.step.command.dispatch_which",
        lambda _: pytest.fail("non-session_start context hooks must fail before executable lookup"),
    )
    result = CommandStep().execute(
        config("SECRET"),
        StepContext(default_integration="fake-context", project_root=str(project_dir)),
    )
    assert result.status == StepStatus.FAILED
    assert ADDITIONAL_CONTEXT_HANDLER in result.error
    assert "stop" in result.error
    assert "SECRET" not in result.error
