"""Regression tests for integration subprocess executable and hook lookup."""

import json
import os
import sys

import pytest

from specify_cli.events import install_integration_events, resolve_events
from specify_cli.integrations import INTEGRATION_REGISTRY
from specify_cli.integrations.manifest import IntegrationManifest
from tests.specify_cli.events.test_json_named import FakeNamedIntegration


@pytest.fixture
def isolated_registry():
    """Restore derived agent caches after removing test-only integrations."""
    from specify_cli.integrations.installer import _refresh_configs

    with pytest.MonkeyPatch.context() as registry:
        yield registry
    _refresh_configs()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell and executable scripts")
def test_relative_path_survives_agent_and_generated_hook_cwd(tmp_path, monkeypatch, isolated_registry):
    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    (tools / "python3").symlink_to(sys.executable)
    agent = tools / "fake-named"
    agent.write_text(
        f"#!{sys.executable}\n"
        "import json, subprocess\n"
        "from pathlib import Path\n"
        "config = json.loads(Path('.agents/hooks.json').read_text())\n"
        "hook = config['__speckit_event__']['SessionStart'][0]['command']\n"
        "result = subprocess.run(['/bin/sh', '-c', hook], cwd='.agents', "
        "input='{}', text=True, capture_output=True)\n"
        "print(result.stdout, end='')\n"
        "print(result.stderr, end='', file=__import__('sys').stderr)\n"
        "raise SystemExit(result.returncode)\n",
        encoding="utf-8",
    )
    agent.chmod(0o755)
    impl = FakeNamedIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./tools")
    install_integration_events(
        impl, root, IntegrationManifest(impl.key, root),
        resolve_events(impl.key, impl.config, root, None),
    )
    result = impl.dispatch_command(
        "speckit.plan", project_root=root, stream=False,
        additional_context="caller context",
    )
    assert result["exit_code"] == 0, result["stderr"]
    assert json.loads(result["stdout"]) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "caller context"}}]
    }
    assert os.environ["PATH"] == "./tools"


def test_path_normalization_preserves_order_duplicates_and_dotdot(tmp_path, monkeypatch):
    from specify_cli.integrations._context import integration_dispatch, integration_environment

    monkeypatch.chdir(tmp_path)
    value = os.pathsep.join(["tools with spaces", "", "link/../bin", "tools with spaces", str(tmp_path)])
    monkeypatch.setenv("PATH", value)
    with integration_dispatch():
        env = integration_environment("secret")
    assert env["PATH"].split(os.pathsep) == [
        str(tmp_path / "tools with spaces"), str(tmp_path) + os.sep,
        os.path.join(str(tmp_path), "link/../bin"), str(tmp_path / "tools with spaces"), str(tmp_path),
    ]
    assert env["SPECKIT_ADDITIONAL_CONTEXT"] == "secret"
    assert os.environ["PATH"] == value


@pytest.mark.parametrize("value", [None, ""])
def test_absent_and_empty_path_are_unchanged(monkeypatch, value):
    from specify_cli.integrations._context import integration_dispatch, integration_environment

    if value is None:
        monkeypatch.delenv("PATH", raising=False)
    else:
        monkeypatch.setenv("PATH", value)
    with integration_dispatch():
        env = integration_environment(None)
    assert env.get("PATH") == value
    assert ("PATH" in env) == (value is not None)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
@pytest.mark.parametrize("kind", ["base", "prompt"])
def test_relative_executable_override_selects_caller_not_project(tmp_path, monkeypatch, isolated_registry, kind):
    from specify_cli.integrations import INTEGRATION_REGISTRY
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.step.prompt import PromptStep

    root = tmp_path / "project"
    caller = root / "caller"
    caller.mkdir(parents=True)
    for directory, text in [(root, "wrong"), (caller, "right")]:
        executable = directory / "agent"
        executable.write_text(f"#!/bin/sh\nprintf {text}", encoding="utf-8")
        executable.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "/bin")
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: ["./agent"])
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    if kind == "prompt":
        result = PromptStep._try_dispatch(
            "prompt", impl.key, None, StepContext(project_root=str(root)), capture_max_bytes=100
        )
    else:
        result = impl.dispatch_command("plan", project_root=root, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"] == "right"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_missing_cli_never_falls_through_to_project_directory(tmp_path, monkeypatch, isolated_registry):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.step.prompt import PromptStep
    from specify_cli.integrations import INTEGRATION_REGISTRY

    root = tmp_path / "project"
    caller = root / "caller"
    caller.mkdir(parents=True)
    executable = root / "fake-named"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    impl = FakeNamedIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./missing")
    with pytest.raises(FileNotFoundError):
        impl.dispatch_command("plan", project_root=root)
    assert PromptStep._try_dispatch("x", impl.key, None, StepContext(project_root=str(root))) is None


@pytest.mark.skipif(os.name != "nt", reason="native Windows PATH and PATHEXT semantics")
def test_windows_native_path_and_executable_search(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from specify_cli.integrations._context import integration_dispatch, integration_environment, dispatch_which

    caller = tmp_path / "caller"
    project = tmp_path / "project"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    project.mkdir()
    # cmd.exe is self-contained with respect to the system DLL search path.
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), tools / "agent.exe")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", ".\\tools")
    (tools / "agent.cmd").write_text("@echo cmd\n", encoding="ascii")
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
    monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
    with integration_dispatch():
        found = dispatch_which("agent")
        assert found and os.path.samefile(found, tools / "agent.cmd")
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    with integration_dispatch():
        env = integration_environment(None)
        found = dispatch_which("agent")
        assert found and os.path.samefile(found, tools / "agent.exe")
        result = subprocess.run([found, "/c", "echo", "right"], cwd=project, env=env, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip() == "right"
    assert os.environ["PATH"] == ".\\tools"


@pytest.mark.skipif(os.name != "nt", reason="native Windows drive-relative paths")
def test_windows_native_drive_relative_and_rooted_path(tmp_path, monkeypatch):
    from specify_cli.integrations._context import capture_dispatch_location, integration_dispatch, integration_environment

    monkeypatch.chdir(tmp_path)
    drive = os.path.splitdrive(str(tmp_path))[0]
    other = "D:" if drive.upper() != "D:" else "C:"
    expected_other = os.path.abspath(other + ".")
    location = capture_dispatch_location()
    monkeypatch.setenv("PATH", os.pathsep.join([drive + "tools", other + "tools", "\\tools"]))
    with integration_dispatch(location):
        parts = integration_environment(None)["PATH"].split(os.pathsep)
    assert parts == [
        os.path.join(str(tmp_path), "tools"), os.path.join(expected_other, "tools"), drive + "\\tools"
    ]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell syntax")
@pytest.mark.parametrize("override, expected", [(None, "./caller-tools"), ("./explicit", "./explicit")])
def test_shell_path_is_not_normalized(tmp_path, monkeypatch, override, expected):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.step.shell import ShellStep

    monkeypatch.setenv("PATH", "./caller-tools")
    config = {"id": "shell", "run": 'printf %s "$PATH"'}
    if override is not None:
        config["env"] = {"PATH": override}
    result = ShellStep().execute(config, StepContext(project_root=str(tmp_path)))
    assert result.output["stdout"] == expected
    assert os.environ["PATH"] == "./caller-tools"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and interpreter names")
def test_changed_interpreter_does_not_weaken_hook_verification(tmp_path, monkeypatch, isolated_registry):
    from specify_cli.events import context_delivery_error
    from specify_cli.integrations._context import integration_dispatch

    root = tmp_path / "project"
    caller = root / "caller"
    first = caller / "first"
    second = caller / "second"
    first.mkdir(parents=True)
    second.mkdir()
    (first / "python3").symlink_to(sys.executable)
    (second / "python").symlink_to(sys.executable)
    impl = FakeNamedIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./first")
    install_integration_events(
        impl, root, IntegrationManifest(impl.key, root),
        resolve_events(impl.key, impl.config, root, None),
    )
    (root / ".specify/integration.json").write_text(
        json.dumps({"default_integration": impl.key, "installed_integrations": [impl.key]}), encoding="utf-8"
    )
    with integration_dispatch():
        assert context_delivery_error(impl, root) is None
    monkeypatch.setenv("PATH", "./second")
    with integration_dispatch():
        assert "missing or outdated" in context_delivery_error(impl, root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell and executable scripts")
def test_ordinary_generated_hook_and_its_tool_use_caller_path(tmp_path, monkeypatch):
    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    (tools / "python3").symlink_to(sys.executable)
    tool = tools / "ordinary-tool"
    tool.write_text("#!/bin/sh\nprintf ordinary", encoding="utf-8")
    tool.chmod(0o755)
    agent = tools / "fake-named"
    agent.write_text(
        f"#!{sys.executable}\n"
        "import json, subprocess\nfrom pathlib import Path\n"
        "config=json.loads(Path('.agents/hooks.json').read_text())\n"
        "hook=config['__speckit_event__']['SessionStart'][0]['command']\n"
        "r=subprocess.run(['/bin/sh','-c',hook],cwd='.agents',input='{}',text=True,capture_output=True)\n"
        "print(r.stdout,end='');print(r.stderr,end='',file=__import__('sys').stderr)\n"
        "raise SystemExit(r.returncode)\n", encoding="utf-8"
    )
    agent.chmod(0o755)
    template = root / ".specify/templates/commands/probe.md"
    template.parent.mkdir(parents=True)
    template.write_text("---\nscripts:\n  sh: scripts/probe.sh\n---\n", encoding="utf-8")
    script = root / ".specify/scripts/probe.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nordinary-tool\n", encoding="utf-8")
    script.chmod(0o755)
    impl = FakeNamedIntegration()
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./tools")
    install_integration_events(
        impl, root, IntegrationManifest(impl.key, root),
        {"session_start": [{"command": "speckit.probe"}]},
    )
    result = impl.dispatch_command("plan", project_root=root, stream=False)
    assert result["exit_code"] == 0, result["stderr"]
    assert json.loads(result["stdout"]) == {
        "injectSteps": [{"systemMessage": {"systemMessage": "ordinary"}}]
    }


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_workflow_run_and_resume_capture_their_own_caller(tmp_path, monkeypatch, isolated_registry):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine

    root = tmp_path / "project"
    first = root / "first"
    second = root / "second"
    for directory in (first, second):
        tools = directory / "tools"
        tools.mkdir(parents=True)
        executable = tools / "fake-named"
        executable.write_text(
            "#!/bin/sh\nif [ ! -e .specify/once ]; then : > .specify/once; exit 1; fi\nprintf %s \"$PATH\"\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
    (root / ".specify").mkdir()
    impl = FakeNamedIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.setenv("PATH", "./tools")
    definition = WorkflowDefinition({
        "schema_version": "1.0",
        "workflow": {"id": "path-resume", "name": "Path", "version": "1.0.0", "integration": impl.key},
        "steps": [{"id": "ask", "command": "plan", "capture": True}],
    })
    engine = WorkflowEngine(root)
    monkeypatch.setattr(engine, "_load_integrations", lambda: os.chdir(root))
    monkeypatch.chdir(first)
    state = engine.execute(definition)
    assert state.status.value == "failed"
    monkeypatch.chdir(second)
    state = engine.resume(state.run_id)
    assert state.status.value == "completed"
    assert state.step_results["ask"]["output"]["stdout"] == os.path.join(str(second), "./tools")
    assert os.environ["PATH"] == "./tools"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_fan_out_and_child_workflow_keep_run_caller(tmp_path, monkeypatch, isolated_registry):
    from specify_cli.workflows.engine import WorkflowDefinition, WorkflowEngine
    from tests.workflows.test_composition_execution import install

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    agent = tools / "fake-named"
    agent.write_text('#!/bin/sh\nprintf %s "$PATH"\n', encoding="utf-8")
    agent.chmod(0o755)
    impl = FakeNamedIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.setenv("PATH", "./tools")
    child = WorkflowDefinition({
        "workflow": {"id": "child", "name": "Child", "integration": impl.key},
        "steps": [{"id": "child-step", "command": "plan", "capture": True}],
        "outputs": {"path": {"value": "{{ steps.child-step.output.stdout }}"}},
    })
    install(root, child)
    definition = WorkflowDefinition({
        "workflow": {"id": "parent", "name": "Parent", "integration": impl.key},
        "steps": [
            {"id": "fan", "type": "fan-out", "items": ["a", "b"], "max_concurrency": 2,
             "step": {"id": "ask", "command": "plan", "capture": True}},
            {"id": "call", "type": "workflow", "workflow": "child"},
        ],
    })
    engine = WorkflowEngine(root)
    monkeypatch.setattr(engine, "_load_integrations", lambda: os.chdir(root))
    monkeypatch.chdir(caller)
    state = engine.execute(definition)
    assert state.status.value == "completed"
    expected = os.path.join(str(caller), "./tools")
    assert state.step_results["call"]["output"]["path"] == expected
    assert [item["stdout"] for item in state.step_results["fan"]["output"]["results"]] == [expected, expected]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink traversal")
def test_path_symlink_dotdot_keeps_kernel_traversal(tmp_path, monkeypatch):
    root = tmp_path / "project"
    caller = root / "caller"
    nested = tmp_path / "external/nested"
    real_bin = tmp_path / "external/bin"
    wrong_bin = caller / "bin"
    for directory in (caller, nested, real_bin, wrong_bin):
        directory.mkdir(parents=True, exist_ok=True)
    (caller / "link").symlink_to(nested, target_is_directory=True)
    for directory, text in ((real_bin, "right"), (wrong_bin, "wrong")):
        exe = directory / "fake-named"
        exe.write_text(f"#!/bin/sh\nprintf {text}", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "link/../bin")
    result = FakeNamedIntegration().dispatch_command("plan", project_root=root, stream=False)
    assert result["stdout"] == "right"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_docker_plugin_probe_and_dispatch_share_search_environment(tmp_path, monkeypatch):
    from specify_cli.integrations.docker_agent import DockerAgentIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    docker = tools / "docker"
    docker.write_text(
        '#!/bin/sh\nif [ "$2" = version ]; then printf %s "$PATH" > probe-path; exit 0; fi\n'
        'printf "run:%s" "$PATH"\n', encoding="utf-8"
    )
    docker.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./tools")
    result = DockerAgentIntegration().dispatch_command(
        "plan", project_root=root, stream=False, integration_args=["agent.yaml"]
    )
    expected = os.path.join(str(caller), "./tools")
    assert (caller / "probe-path").read_text(encoding="utf-8") == expected
    assert result["exit_code"] == 0
    assert result["stdout"] == "run:" + expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX execvpe with an empty PATH")
def test_docker_plugin_empty_path_bare_override_probes_local_docker(tmp_path, monkeypatch):
    from specify_cli.integrations.docker_agent import DockerAgentIntegration

    caller = tmp_path / "caller"
    caller.mkdir()
    docker = caller / "docker"
    docker.write_text(
        '#!/bin/sh\n'
        'if [ "$1" = agent ] && [ "$2" = version ]; then exit 0; fi\n'
        'if [ "$1" = agent ] && [ "$2" = run ]; then printf plugin; exit 0; fi\n'
        'printf "unexpected:%s" "$1"; exit 1\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("SPECKIT_INTEGRATION_DOCKER_AGENT_EXECUTABLE", "docker")

    result = DockerAgentIntegration().dispatch_command(
        "plan", project_root=caller, stream=False, integration_args=["agent.yaml"]
    )
    assert result["exit_code"] == 0
    assert result["stdout"] == "plugin"


@pytest.mark.skipif(os.name == "nt", reason="POSIX execvpe with an empty PATH")
def test_docker_plugin_empty_path_bare_override_without_plugin_returns_none(tmp_path, monkeypatch):
    from specify_cli._utils import docker_agent_command
    from specify_cli.integrations._context import integration_dispatch

    caller = tmp_path / "caller"
    caller.mkdir()
    docker = caller / "docker"
    docker.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    docker.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "")

    with integration_dispatch():
        assert docker_agent_command("docker") is None
        assert docker_agent_command("./missing/docker") is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX PATH separator in directory name")
def test_path_separator_in_caller_never_selects_decoy(tmp_path, monkeypatch):
    parent = tmp_path / "work"
    caller = tmp_path / "work:space"
    (caller / "tools").mkdir(parents=True)
    parent.mkdir()
    for directory, output in ((parent, "decoy"), (caller / "tools", "correct")):
        executable = directory / "fake-named"
        executable.write_text(f'#!/bin/sh\nprintf {output} > "$PWD/agent-ran"', encoding="utf-8")
        executable.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "tools")
    with pytest.raises(ValueError, match="PATH.*separator"):
        FakeNamedIntegration().dispatch_command("plan", project_root=caller, stream=False)
    assert not (caller / "agent-ran").exists()
    assert os.environ["PATH"] == "tools"


@pytest.mark.skipif(os.name == "nt", reason="POSIX execvpe with an empty PATH")
def test_direct_dispatch_with_empty_path_keeps_project_cwd_lookup(tmp_path, monkeypatch):
    project = tmp_path / "project"
    caller = tmp_path / "caller"
    project.mkdir()
    caller.mkdir()
    executable = project / "fake-named"
    executable.write_text("#!/bin/sh\nprintf project", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "")
    result = FakeNamedIntegration().dispatch_command("plan", project_root=project, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"] == "project"
    assert os.environ["PATH"] == ""


@pytest.mark.skipif(os.name == "nt", reason="POSIX PATH separator in directory name")
@pytest.mark.parametrize("kind", ["command", "prompt"])
def test_workflow_reports_unrepresentable_path(tmp_path, monkeypatch, isolated_registry, kind):
    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep
    from specify_cli.workflows.step.prompt import PromptStep

    caller = tmp_path / "work:space"
    caller.mkdir()
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "tools")
    isolated_registry.setitem(INTEGRATION_REGISTRY, "fake-named", FakeNamedIntegration())
    context = StepContext(project_root=str(caller), default_integration="fake-named")
    result = (
        CommandStep().execute({"id": "ask", "command": "plan"}, context)
        if kind == "command"
        else PromptStep().execute({"id": "ask", "prompt": "hello"}, context)
    )
    assert result.status == StepStatus.FAILED
    assert "PATH" in result.error and "separator" in result.error
    assert result.output["dispatched"] is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX execvpe with an empty PATH")
def test_empty_path_allows_project_local_relative_override_and_rejects_missing(tmp_path, monkeypatch):
    project = tmp_path / "project"
    caller = tmp_path / "caller"
    project.mkdir()
    caller.mkdir()
    executable = project / "agent"
    executable.write_text("#!/bin/sh\nprintf project-agent\n", encoding="utf-8")
    executable.chmod(0o755)
    impl = FakeNamedIntegration()
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "")

    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: ["./agent"])
    result = impl.dispatch_command("plan", project_root=project, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"] == "project-agent"

    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: ["./missing"])
    with pytest.raises(FileNotFoundError):
        impl.dispatch_command("plan", project_root=project, stream=False)


@pytest.mark.skipif(os.name != "nt" or sys.version_info >= (3, 12), reason="native Windows Python 3.11")
def test_windows_311_literal_dot_keeps_path_order(tmp_path, monkeypatch):
    import shutil
    from specify_cli.integrations._context import dispatch_which, integration_dispatch

    caller = tmp_path / "caller"
    trusted = tmp_path / "trusted"
    caller.mkdir()
    trusted.mkdir()
    cmd = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
    for directory in (caller, trusted):
        shutil.copyfile(cmd, directory / "agent.exe")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("Path", str(trusted) + ";.")
    monkeypatch.setenv("PATHEXT", ".EXE")
    with integration_dispatch():
        found = dispatch_which("agent")
    assert found and os.path.samefile(found, trusted / "agent.exe")


@pytest.mark.skipif(os.name != "nt", reason="native Windows executable and environment semantics")
def test_windows_snapshot_explicit_override_and_invalid_path_entry(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from specify_cli.integrations._context import dispatch_which, integration_dispatch

    caller = tmp_path / "caller"
    trusted = tmp_path / "trusted"
    caller.mkdir()
    trusted.mkdir()
    cmd = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
    for directory in (caller, trusted):
        shutil.copyfile(cmd, directory / "agent.exe")
    (trusted / "agent.cmd").write_text("@echo cmd\r\n", encoding="ascii")
    (trusted / "agent.exe.cmd").write_text("@echo wrong\r\n", encoding="ascii")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("Path", "1:bad;" + str(trusted))
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
    monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
    with integration_dispatch():
        monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
        monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath")
        found = dispatch_which("agent")
        if sys.version_info >= (3, 12):
            assert found and os.path.samefile(found, trusted / "agent.cmd")
            run = subprocess.run([found], capture_output=True, text=True, cwd=trusted)
            assert run.returncode == 0 and run.stdout.strip() == "cmd"
    monkeypatch.setenv("PATHEXT", ".CMD")
    with integration_dispatch():
        found = dispatch_which(str(trusted / "agent.exe"))
    expected = trusted / ("agent.exe" if sys.version_info < (3, 12) else "agent.exe.cmd")
    assert found and os.path.samefile(found, expected)
    (caller / "agent.exe").unlink()
    with integration_dispatch():
        found = dispatch_which("agent.exe")
    assert found and os.path.samefile(found, trusted / "agent.exe.cmd")


@pytest.mark.skipif(os.name != "nt", reason="native Windows quoted PATH behavior")
def test_windows_quoted_path_does_not_hide_later_valid_entry(tmp_path, monkeypatch):
    import shutil
    from specify_cli.integrations._context import dispatch_which, integration_dispatch

    caller = tmp_path / "caller"
    trusted = tmp_path / "trusted"
    caller.mkdir()
    trusted.mkdir()
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), trusted / "agent.exe")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("Path", f'"{caller}";{trusted}')
    monkeypatch.setenv("PATHEXT", ".EXE")
    monkeypatch.setenv("NoDefaultCurrentDirectoryInExePath", "1")
    with integration_dispatch():
        found = dispatch_which("agent")
    assert found and os.path.samefile(found, trusted / "agent.exe")


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 5.1 generated hook")
def test_windows_powershell_51_generated_hook_uses_dispatch_path(tmp_path, monkeypatch, isolated_registry):
    import subprocess
    from specify_cli.integrations._context import integration_dispatch, integration_environment
    from tests.fixtures.context_delivery import FakeContextIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    (tools / "python.cmd").write_text(f'@echo off\r\n"{sys.executable}" %*\r\n', encoding="utf-8")
    impl = FakeContextIntegration()
    impl.events_cwd_is_config_dir = True
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", ".\\tools")
    install_integration_events(
        impl, root, IntegrationManifest(impl.key, root),
        resolve_events(impl.key, impl.config, root, None),
    )
    hooks = json.loads((root / ".fake/hooks.json").read_text(encoding="utf-8"))
    hook = hooks["hooks"]["sessionStart"][0]["powershell"]
    powershell = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    version = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", "$PSVersionTable.PSVersion.Major"],
        capture_output=True, text=True, check=True,
    )
    assert version.stdout.strip() == "5"
    with integration_dispatch():
        env = integration_environment("windows context")
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", hook],
            cwd=root / ".fake", env=env, input="{}", capture_output=True, text=True,
        )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"additionalContext": "windows context"}
    assert os.environ["PATH"] == ".\\tools"


@pytest.mark.skipif(os.name == "nt", reason="POSIX execvpe with an empty PATH")
def test_direct_copilot_with_empty_path_keeps_project_cwd_lookup(tmp_path, monkeypatch):
    from specify_cli.integrations.copilot import CopilotIntegration

    project = tmp_path / "project"
    caller = tmp_path / "caller"
    project.mkdir()
    caller.mkdir()
    executable = project / "copilot"
    executable.write_text("#!/bin/sh\nprintf project", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.delenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", raising=False)
    monkeypatch.setenv("PATH", "")
    result = CopilotIntegration().dispatch_command("plan", project_root=project, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"] == "project"


@pytest.mark.skipif(os.name != "nt", reason="native Windows exact executable lookup")
def test_windows_qualified_executable_returns_checked_spelling(tmp_path, monkeypatch):
    import shutil
    from specify_cli.integrations._context import dispatch_which, integration_dispatch

    trusted = tmp_path / "trusted"
    trusted.mkdir()
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), trusted / "agent.exe")
    monkeypatch.setenv("PATH", str(trusted))
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    candidate = str(trusted) + "\\\\agent.exe"
    with integration_dispatch():
        selected = dispatch_which(candidate)
    checked = os.path.join(*os.path.split(candidate)) if sys.version_info >= (3, 12) else candidate
    assert selected == checked
    assert os.path.samefile(selected, trusted / "agent.exe")


@pytest.mark.skipif(os.name != "nt", reason="native Windows PATHEXT semantics")
def test_windows_qualified_extensionless_executable_version_precedence(tmp_path, monkeypatch):
    from specify_cli.integrations._context import dispatch_which, integration_dispatch

    trusted = tmp_path / "trusted"
    trusted.mkdir()
    (trusted / "agent").write_text("not a Windows executable", encoding="utf-8")
    (trusted / "agent.cmd").write_text("@echo selected\r\n", encoding="ascii")
    monkeypatch.setenv("PATH", str(trusted))
    monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
    candidate = str(trusted / "agent")
    with integration_dispatch():
        selected = dispatch_which(candidate)
    expected = trusted / ("agent" if sys.version_info < (3, 12) else "agent.cmd")
    assert selected and os.path.samefile(selected, expected)


@pytest.mark.skipif(os.name != "nt", reason="native Windows Copilot argv baseline")
def test_windows_copilot_keeps_main_bare_argv_and_stabilizes_child_path(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from specify_cli.integrations.copilot import CopilotIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    (tools / "copilot.cmd.exe").write_text("decoy", encoding="ascii")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", ".\\tools")
    monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
    monkeypatch.delenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", raising=False)
    monkeypatch.setenv("SPECKIT_ADDITIONAL_CONTEXT", "parent")
    calls = []

    def run(args, **kwargs):
        calls.append((list(args), kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    result = CopilotIntegration().dispatch_command("plan", project_root=root, stream=False)
    assert result["exit_code"] == 0
    assert calls[0][0][0] == "copilot.cmd"
    assert calls[0][1]["env"]["PATH"] == os.path.join(str(caller), ".\\tools")
    assert "SPECKIT_ADDITIONAL_CONTEXT" not in calls[0][1]["env"]


@pytest.mark.skipif(
    os.name != "nt" or sys.version_info < (3, 12),
    reason="native Windows extended path lookup on Python 3.12+",
)
def test_windows_extended_executable_starts_checked_spelling(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from specify_cli.integrations._context import dispatch_which, integration_dispatch, integration_environment

    trusted = tmp_path / "trusted"
    trusted.mkdir()
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), trusted / "agent.exe")
    path = str(trusted)
    extended = "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path
    candidate = extended + "\\\\agent.exe"
    checked = os.path.join(*os.path.split(candidate))
    monkeypatch.setenv("PATH", str(trusted))
    monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
    with integration_dispatch():
        selected = dispatch_which(candidate)
        assert selected == checked
        result = subprocess.run(
            [selected, "/c", "echo", "checked"], env=integration_environment(None),
            capture_output=True, text=True,
        )
    assert result.returncode == 0
    assert result.stdout.strip() == "checked"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_copilot_keeps_bare_argv_and_stabilizes_child_path(tmp_path, monkeypatch):
    from specify_cli.integrations.copilot import CopilotIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    agent = tools / "copilot"
    agent.write_text('#!/bin/sh\nprintf "%s|" "$SPECKIT_ADDITIONAL_CONTEXT"\nhelper\n', encoding="utf-8")
    agent.chmod(0o755)
    helper = tools / "helper"
    helper.write_text("#!/bin/sh\nprintf helper\n", encoding="utf-8")
    helper.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./tools")
    monkeypatch.setenv("SPECKIT_ADDITIONAL_CONTEXT", "parent")
    monkeypatch.delenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", raising=False)
    result = CopilotIntegration().dispatch_command(
        "plan", project_root=root, stream=False, additional_context="private"
    )
    assert result["exit_code"] == 0, result["stderr"]
    assert result["stdout"] == "private|helper"
    assert os.environ["PATH"] == "./tools"
    assert os.environ["SPECKIT_ADDITIONAL_CONTEXT"] == "parent"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_copilot_relative_path_missing_does_not_find_project_executable(tmp_path, monkeypatch):
    from specify_cli.integrations.copilot import CopilotIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    caller.mkdir(parents=True)
    decoy = root / "copilot"
    decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    decoy.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./missing")
    monkeypatch.delenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", raising=False)
    with pytest.raises(FileNotFoundError):
        CopilotIntegration().dispatch_command("plan", project_root=root, stream=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_copilot_relative_override_keeps_main_child_cwd_behavior(tmp_path, monkeypatch):
    from specify_cli.integrations.copilot import CopilotIntegration

    root = tmp_path / "project"
    caller = root / "caller"
    caller.mkdir(parents=True)
    for directory, output in ((caller, "caller"), (root, "project")):
        exe = directory / "agent"
        exe.write_text(f"#!/bin/sh\nprintf {output}", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "/bin")
    monkeypatch.setenv("SPECKIT_INTEGRATION_COPILOT_EXECUTABLE", "./agent")
    result = CopilotIntegration().dispatch_command("plan", project_root=root, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"] == "project"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_prompt_missing_fallback_keeps_main_integration_key_behavior(tmp_path, monkeypatch, isolated_registry):
    from specify_cli.workflows.base import StepContext
    from specify_cli.workflows.step.prompt import PromptStep

    root = tmp_path / "project"
    caller = root / "caller"
    tools = caller / "tools"
    tools.mkdir(parents=True)
    cli = tools / "fake-named"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    fallback = root / "agent"
    fallback.write_text("#!/bin/sh\nprintf project", encoding="utf-8")
    fallback.chmod(0o755)
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: ["./agent"])
    isolated_registry.setitem(INTEGRATION_REGISTRY, impl.key, impl)
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "./tools")
    result = PromptStep._try_dispatch(
        "prompt", impl.key, None, StepContext(project_root=str(root)), capture_max_bytes=100
    )
    assert result["exit_code"] == 0
    assert result["stdout"] == "project"


@pytest.mark.skipif(os.name != "nt", reason="native Windows fully qualified executable dispatch")
def test_windows_base_fully_qualified_executable_falls_back_to_os(tmp_path, monkeypatch):
    import shutil

    agent = tmp_path / "agent.exe"
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe"), agent)
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: [str(agent), "/d", "/c", "echo", "absolute"])
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".CMD")
    result = impl.dispatch_command("plan", project_root=tmp_path, stream=False)
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "absolute"


@pytest.mark.skipif(os.name != "nt", reason="native Windows missing executable error")
def test_windows_base_missing_fully_qualified_executable_reports_os_error(tmp_path, monkeypatch):
    agent = tmp_path / "missing.exe"
    impl = FakeNamedIntegration()
    monkeypatch.setattr(impl, "build_exec_args", lambda *a, **k: [str(agent)])
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".CMD")
    with pytest.raises(FileNotFoundError) as error:
        impl.dispatch_command("plan", project_root=tmp_path, stream=False)
    assert error.value.winerror == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
@pytest.mark.parametrize("codex_on_path", [True, False])
def test_project_local_codex_executable_from_nested_dir(tmp_path, monkeypatch, codex_on_path):
    from specify_cli.integrations.codex import CodexIntegration
    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep
    from specify_cli.workflows.step.prompt import PromptStep

    root = tmp_path / "project"
    nested = root / "nested"
    bin_dir = root / "bin"
    nested.mkdir(parents=True)
    bin_dir.mkdir(parents=True)
    shim = bin_dir / "codex"
    shim.write_text("#!/bin/sh\nprintf project-codex\n", encoding="utf-8")
    shim.chmod(0o755)

    if codex_on_path:
        path_bin = tmp_path / "path_bin"
        path_bin.mkdir()
        decoy = path_bin / "codex"
        decoy.write_text("#!/bin/sh\nprintf wrong-path-codex\nexit 1\n", encoding="utf-8")
        decoy.chmod(0o755)
        monkeypatch.setenv("PATH", f"{path_bin}:/bin")
    else:
        monkeypatch.setenv("PATH", "/bin")

    monkeypatch.setenv("SPECKIT_INTEGRATION_CODEX_EXECUTABLE", "./bin/codex")
    monkeypatch.chdir(nested)

    context = StepContext(project_root=str(root), default_integration="codex")
    cmd_result = CommandStep().execute(
        {"id": "plan", "command": "speckit.plan", "capture": True}, context
    )
    assert cmd_result.status == StepStatus.COMPLETED, cmd_result.error
    assert cmd_result.output["dispatched"] is True
    assert cmd_result.output["stdout"] == "project-codex"

    prompt_result = PromptStep().execute(
        {"id": "ask", "prompt": "hello", "capture": True}, context
    )
    assert prompt_result.status == StepStatus.COMPLETED, prompt_result.error
    assert prompt_result.output["dispatched"] is True
    assert prompt_result.output["stdout"] == "project-codex"

    direct_result = CodexIntegration().dispatch_command(
        "speckit.plan", project_root=root, stream=False
    )
    assert direct_result["exit_code"] == 0
    assert direct_result["stdout"] == "project-codex"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_relative_codex_executable_prefers_caller_over_project(tmp_path, monkeypatch):
    from specify_cli.integrations.codex import CodexIntegration
    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep
    from specify_cli.workflows.step.prompt import PromptStep

    root = tmp_path / "project"
    nested = root / "nested"
    for directory, label in ((root / "bin", "project-codex"), (nested / "bin", "caller-codex")):
        directory.mkdir(parents=True)
        shim = directory / "codex"
        shim.write_text(f"#!/bin/sh\nprintf {label}\n", encoding="utf-8")
        shim.chmod(0o755)

    monkeypatch.setenv("PATH", "/bin")
    monkeypatch.setenv("SPECKIT_INTEGRATION_CODEX_EXECUTABLE", "./bin/codex")
    monkeypatch.chdir(nested)

    context = StepContext(project_root=str(root), default_integration="codex")
    cmd_result = CommandStep().execute(
        {"id": "plan", "command": "speckit.plan", "capture": True}, context
    )
    assert cmd_result.status == StepStatus.COMPLETED, cmd_result.error
    assert cmd_result.output["stdout"] == "caller-codex"

    prompt_result = PromptStep().execute(
        {"id": "ask", "prompt": "hello", "capture": True}, context
    )
    assert prompt_result.status == StepStatus.COMPLETED, prompt_result.error
    assert prompt_result.output["stdout"] == "caller-codex"

    direct_result = CodexIntegration().dispatch_command(
        "speckit.plan", project_root=root, stream=False
    )
    assert direct_result["exit_code"] == 0
    assert direct_result["stdout"] == "caller-codex"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable scripts")
def test_missing_relative_and_bare_codex_executables_fail_cleanly(tmp_path, monkeypatch):
    from specify_cli.integrations.codex import CodexIntegration
    from specify_cli.workflows.base import StepContext, StepStatus
    from specify_cli.workflows.step.command import CommandStep
    from specify_cli.workflows.step.prompt import PromptStep

    root = tmp_path / "project"
    nested = root / "nested"
    nested.mkdir(parents=True)
    # Bare executable at project root must never be picked up by a bare command lookup.
    bare_decoy = root / "codex"
    bare_decoy.write_text("#!/bin/sh\nprintf wrong-bare\n", encoding="utf-8")
    bare_decoy.chmod(0o755)

    monkeypatch.chdir(nested)
    monkeypatch.setenv("PATH", "./missing")
    monkeypatch.delenv("SPECKIT_INTEGRATION_CODEX_EXECUTABLE", raising=False)
    context = StepContext(project_root=str(root), default_integration="codex")

    bare_cmd = CommandStep().execute({"id": "plan", "command": "speckit.plan"}, context)
    assert bare_cmd.status == StepStatus.FAILED
    assert bare_cmd.output["dispatched"] is False
    assert "CLI not found or not installed" in (bare_cmd.error or "")

    bare_prompt = PromptStep().execute({"id": "ask", "prompt": "hello"}, context)
    assert bare_prompt.status == StepStatus.FAILED
    assert bare_prompt.output["dispatched"] is False

    with pytest.raises(FileNotFoundError):
        CodexIntegration().dispatch_command("speckit.plan", project_root=root, stream=False)

    # Missing explicit relative override must also fail cleanly even if codex is on PATH.
    path_bin = tmp_path / "path_bin"
    path_bin.mkdir()
    path_codex = path_bin / "codex"
    path_codex.write_text("#!/bin/sh\nprintf path-codex\n", encoding="utf-8")
    path_codex.chmod(0o755)
    monkeypatch.setenv("PATH", str(path_bin))
    monkeypatch.setenv("SPECKIT_INTEGRATION_CODEX_EXECUTABLE", "./bin/missing")

    rel_cmd = CommandStep().execute({"id": "plan", "command": "speckit.plan"}, context)
    assert rel_cmd.status == StepStatus.FAILED
    assert rel_cmd.output["dispatched"] is False
    assert "CLI not found or not installed" in (rel_cmd.error or "")

    with pytest.raises(FileNotFoundError):
        CodexIntegration().dispatch_command("speckit.plan", project_root=root, stream=False)
