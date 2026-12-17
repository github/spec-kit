"""Child-only environment transport across dispatch paths."""

import os
import sys
from types import SimpleNamespace

import pytest

from specify_cli.integrations._capture import CapturedProcess, run_captured
from specify_cli.integrations._context import (
    ADDITIONAL_CONTEXT_ENV,
    dispatch_environment,
)
from specify_cli.integrations.claude import ClaudeIntegration
from specify_cli.integrations.copilot import CopilotIntegration


@pytest.mark.parametrize("integration", ["base", "copilot"])
@pytest.mark.parametrize("path", ["stream", "bounded", "unbounded"])
@pytest.mark.parametrize("value", [None, "", "private-context"])
def test_dispatch_environment_all_paths(monkeypatch, integration, path, value):
    monkeypatch.setenv(ADDITIONAL_CONTEXT_ENV, "inherited")
    monkeypatch.setenv("PATH", "./tools")
    seen = []

    def run(args, **kwargs):
        seen.append((args, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def capture(args, **kwargs):
        seen.append((args, kwargs["env"]))
        return CapturedProcess(exit_code=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", run)
    if integration == "base":
        import specify_cli.integrations.base as module

        impl = ClaudeIntegration()
        monkeypatch.setattr(
            impl, "build_exec_args", lambda prompt, **kwargs: ["agent", prompt]
        )
    else:
        import specify_cli.integrations.copilot as module

        impl = CopilotIntegration()
    monkeypatch.setattr(module, "run_captured", capture)
    if integration == "base":
        monkeypatch.setattr(module, "dispatch_which", lambda name: name)
    kwargs = {"stream": path == "stream"}
    if path == "bounded":
        kwargs["capture_max_bytes"] = 100
    impl.dispatch_command(
        "speckit.plan", args="same arguments", additional_context=value, **kwargs
    )
    assert len(seen) == 1
    assert seen[0][1].get(ADDITIONAL_CONTEXT_ENV) == (value or None)
    assert seen[0][1]["PATH"] == os.path.join(os.getcwd(), "./tools")
    assert os.environ["PATH"] == "./tools"
    assert os.environ[ADDITIONAL_CONTEXT_ENV] == "inherited"


def test_windows_case_insensitive_removal(monkeypatch):
    import specify_cli.integrations._context as module

    monkeypatch.setattr(
        module.os, "environ", {"speckit_additional_context": "old", "OTHER": "ok"}
    )
    monkeypatch.setattr(module.os, "name", "nt")
    assert dispatch_environment(None) == {"OTHER": "ok"}
    assert dispatch_environment("new") == {"OTHER": "ok", ADDITIONAL_CONTEXT_ENV: "new"}


def test_bounded_capture_receives_explicit_environment():
    result = run_captured(
        [sys.executable, "-c", 'import os; print(os.environ.get("ONLY_TEST_VALUE"))'],
        env={"ONLY_TEST_VALUE": "ok"},
    )
    assert result.stdout == "ok\n"


def test_env_key_matches():
    from specify_cli.integrations._context import env_key_matches

    assert env_key_matches("PATH", "PATH", os_name="posix")
    assert not env_key_matches("path", "PATH", os_name="posix")
    assert env_key_matches("path", "PATH", os_name="nt")
    assert not env_key_matches(123, "PATH", os_name="nt")
    assert not env_key_matches(None, "PATH", os_name="posix")
