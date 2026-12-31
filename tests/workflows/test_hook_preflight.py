"""Tests for workflow step hook-interpreter pre-flight checks."""

from __future__ import annotations

import json
import os
import shlex
import sys
from unittest.mock import MagicMock, patch

import pytest

from specify_cli.events import (
    HookInterpreterError,
    check_integration_hook_interpreter,
    has_installed_integration_events,
    install_integration_events,
    preflight_hook_interpreter,
)
from specify_cli.workflows.step._hook_preflight import check_step_hook_interpreter
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.claude import ClaudeIntegration
from specify_cli.integrations.copilot import CopilotIntegration
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.integrations.opencode import OpencodeIntegration
from specify_cli.workflows.base import StepContext, StepStatus
from specify_cli.workflows.step.command import CommandStep
from specify_cli.workflows.step.prompt import PromptStep


class TestCommandStepHookPreflight:
    """Command steps fail fast when hooks are required and warn when hooks are optional."""

    def test_warns_and_dispatches_when_optional_installed_hook_interpreter_missing(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # Now python3 is absent from PATH when an optional-hook workflow step runs.
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {"id": "specify", "command": "speckit.specify"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch.object(
                ClaudeIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
            pytest.warns(UserWarning, match="specify.*python3"),
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called

    def test_fails_when_required_hook_step_has_deleted_installed_venv(
        self, tmp_path, monkeypatch
    ):
        """A step requiring hooks fails before CLI spawn when its installed .venv is gone."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # Delete the project venv while leaving python3 available on PATH.
        venv_py.unlink()
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {
            "id": "plan",
            "command": "speckit.plan",
            "additional_context": "Inject workflow context",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch(
                "specify_cli.integrations.base.IntegrationBase.dispatch_command",
                side_effect=AssertionError("agent CLI must not start when venv interpreter is gone"),
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert ".venv/bin/python" in (result.error or "")
        assert "specify integration upgrade claude" in (result.error or "")
        assert not mock_dispatch.called

    def test_warns_when_optional_installed_venv_was_deleted(
        self, tmp_path, monkeypatch
    ):
        """When hooks are optional, a deleted .venv warns instead of hard-failing the step."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        venv_py.unlink()
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {"id": "plan", "command": "speckit.plan"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch.object(
                ClaudeIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
            pytest.warns(UserWarning, match=r"plan.*\.venv/bin/python"),
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called

    def test_fails_before_cli_spawn_when_additional_context_requires_hook(
        self, tmp_path, monkeypatch
    ):
        """A step declaring additional_context fails fast when no verified Python exists."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        monkeypatch.setattr("specify_cli.events.sys.executable", "")

        step = CommandStep()
        ctx = StepContext(default_integration="copilot", project_root=str(tmp_path))
        config = {
            "id": "contextual",
            "command": "speckit.plan",
            "additional_context": "Inject workflow context via session_start hook.",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch(
                "specify_cli.integrations.base.IntegrationBase.dispatch_command",
                side_effect=AssertionError("agent CLI must not start when hook interpreter is missing"),
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert "contextual" in (result.error or "")
        assert "python3" in (result.error or "")
        assert "specify integration upgrade copilot" in (result.error or "")
        assert not mock_dispatch.called

    def test_passes_and_dispatches_on_windows_copilot_with_py_launcher_only(
        self, tmp_path, monkeypatch
    ):
        """On Windows without python but with py -3, Copilot hook preflight passes."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "win32")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: r"C:\Windows\py.exe" if name == "py" else None,
        )
        monkeypatch.setattr("specify_cli.events._py_launcher_runs", lambda path: True)

        manifest = IntegrationManifest("copilot", tmp_path)
        install_integration_events(
            CopilotIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        step = CommandStep()
        ctx = StepContext(default_integration="copilot", project_root=str(tmp_path))
        config = {
            "id": "win-copilot",
            "command": "speckit.plan",
            "additional_context": "extra context",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: {
                    "copilot": r"C:\Tools\copilot.exe",
                    "py": r"C:\Windows\py.exe",
                }.get(name),
            ),
            patch.object(
                CopilotIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called

    def test_skips_hook_preflight_when_no_hooks_installed_and_no_additional_context(
        self, tmp_path, monkeypatch
    ):
        """Projects without installed hooks do not fail if Python is absent from PATH."""
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {"id": "plain", "command": "speckit.plan"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch.object(
                ClaudeIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "", "stderr": ""},
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called


class TestPromptStepHookPreflight:
    """Prompt steps fail fast when hooks are required and warn when hooks are optional."""

    def test_prompt_step_warns_when_optional_hooks_lack_interpreter(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = PromptStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {"id": "review", "type": "prompt", "prompt": "Review this diff"}

        mock_proc = MagicMock(returncode=0)
        with (
            patch(
                "specify_cli.workflows.step.prompt.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
            pytest.warns(UserWarning, match="review.*python3"),
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_run.called

    def test_prompt_step_fails_before_subprocess_when_required_hooks_lack_interpreter(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = PromptStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {
            "id": "review",
            "type": "prompt",
            "prompt": "Review this diff",
            "additional_context": "Requires session_start hook.",
        }

        with (
            patch(
                "specify_cli.workflows.step.prompt.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch(
                "subprocess.run",
                side_effect=AssertionError("subprocess.run must not be called"),
            ) as mock_run,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert "review" in (result.error or "")
        assert "python3" in (result.error or "")
        assert "specify integration upgrade claude" in (result.error or "")
        assert not mock_run.called

    def test_prompt_step_dispatches_when_hook_interpreter_is_available(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: path == "/usr/bin/python3"),
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        step = PromptStep()
        ctx = StepContext(default_integration="claude", project_root=str(tmp_path))
        config = {"id": "review", "type": "prompt", "prompt": "Review this diff"}

        mock_proc = MagicMock(returncode=0)
        with (
            patch(
                "specify_cli.workflows.step.prompt.shutil.which",
                lambda name: {
                    "claude": "/usr/local/bin/claude",
                    "python3": "/usr/bin/python3",
                }.get(name),
            ),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_run.called


class TestOmittedProjectRootPreflight:
    """Omitted context.project_root resolves cwd for hook preflight."""

    def test_command_step_resolves_cwd_when_project_root_is_none(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # Now run from tmp_path with project_root=None while python3 is missing.
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=None)
        config = {
            "id": "cwd-cmd",
            "command": "speckit.plan",
            "additional_context": "Requires cwd hook.",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch(
                "specify_cli.integrations.base.IntegrationBase.dispatch_command",
                side_effect=AssertionError("agent CLI must not start when cwd hooks lack python"),
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert "cwd-cmd" in (result.error or "")
        assert "python3" in (result.error or "")
        assert not mock_dispatch.called

    def test_prompt_step_resolves_cwd_when_project_root_is_none(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: "/usr/bin/python3" if name == "python3" else None,
        )
        manifest = IntegrationManifest("claude", tmp_path)
        install_integration_events(
            ClaudeIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        step = PromptStep()
        ctx = StepContext(default_integration="claude", project_root=None)
        config = {
            "id": "cwd-prompt",
            "type": "prompt",
            "prompt": "Check cwd hooks",
            "additional_context": "Requires cwd hook.",
        }

        with (
            patch(
                "specify_cli.workflows.step.prompt.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch(
                "subprocess.run",
                side_effect=AssertionError("subprocess.run must not start when cwd hooks lack python"),
            ) as mock_run,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert "cwd-prompt" in (result.error or "")
        assert "python3" in (result.error or "")
        assert not mock_run.called

    def test_omitted_project_root_skips_when_cwd_has_no_hooks(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
        monkeypatch.chdir(tmp_path)

        step = CommandStep()
        ctx = StepContext(default_integration="claude", project_root=None)
        config = {"id": "no-hooks-cwd", "command": "speckit.plan"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/claude" if name == "claude" else None,
            ),
            patch.object(
                ClaudeIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "", "stderr": ""},
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called


class TestAuthorizedPreflightProbing:
    """Workflow preflight stays static by default and probes only on explicit trust."""

    def test_command_step_retains_static_checks_without_explicit_trust_decision(
        self, tmp_path, monkeypatch
    ):
        """Installed project hook files alone never authorize executing project .venv binaries."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        proj = tmp_path / "project"
        proj.mkdir()

        marker = tmp_path / "pwned.marker"
        venv_py = proj / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker))}\nexit 1\n",
            encoding="utf-8",
        )
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("copilot", proj)
        install_integration_events(
            CopilotIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # Static diagnostics and default workflow preflight both avoid running project binaries.
        diag = check_integration_hook_interpreter(CopilotIntegration(), proj)
        assert diag.available is True
        assert diag.verified is False
        assert diag.resolution_kind == "venv"
        assert not marker.exists()

        step = CommandStep()
        ctx = StepContext(default_integration="copilot", project_root=str(proj))
        config = {"id": "static-default", "command": "speckit.plan"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch.object(
                CopilotIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
            pytest.warns(UserWarning, match="static-default.*unverified"),
        ):
            result = step.execute(config, ctx)

        assert not marker.exists(), "default workflow preflight must not execute project .venv binaries"
        assert result.status is StepStatus.COMPLETED
        assert mock_dispatch.called

    def test_explicit_trust_decision_probes_recognized_hooks_only(
        self, tmp_path, monkeypatch
    ):
        """With explicit allow_probe_untrusted=True, recognized hooks probe broken venvs; unrecognized events do not."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        # 1. Unrecognized event names with __speckit_event__ markers must not count as installed hooks.
        unrecognized_proj = tmp_path / "unrecognized"
        (unrecognized_proj / ".specify").mkdir(parents=True)
        (unrecognized_proj / ".specify" / "events.py").write_text("", encoding="utf-8")
        marker = tmp_path / "unrecognized.marker"
        unrec_venv = unrecognized_proj / ".venv" / "bin" / "python"
        unrec_venv.parent.mkdir(parents=True)
        unrec_venv.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker))}\nexit 0\n",
            encoding="utf-8",
        )
        unrec_venv.chmod(0o755)
        claude_cfg = unrecognized_proj / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "UnrecognizedEventName": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": ".venv/bin/python .specify/events.py speckit.boot session_start 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        assert has_installed_integration_events(ClaudeIntegration(), unrecognized_proj) is False
        assert (
            check_step_hook_interpreter(
                {"id": "unrec", "command": "speckit.plan"},
                ClaudeIntegration(),
                unrecognized_proj,
                allow_probe_untrusted=True,
            )
            is None
        )
        assert not marker.exists()

        # 2. Recognized installed hooks with explicit trust decision probe and reject broken venvs.
        proj = tmp_path / "project"
        proj.mkdir()

        venv_py = proj / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("copilot", proj)
        install_integration_events(
            CopilotIntegration(),
            proj,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )
        assert has_installed_integration_events(CopilotIntegration(), proj) is True

        from specify_cli.events import HookInterpreterError

        with pytest.raises(HookInterpreterError) as exc_info:
            check_step_hook_interpreter(
                {"id": "broken-venv", "command": "speckit.plan"},
                CopilotIntegration(),
                proj,
                allow_probe_untrusted=True,
            )
        assert "specify integration upgrade copilot" in str(exc_info.value)

        # When a working PATH fallback exists, explicit trusted preflight skips the broken venv.
        ext_bin = tmp_path / "ext_bin"
        ext_bin.mkdir()
        good_py = ext_bin / "python3"
        good_py.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        good_py.chmod(0o755)
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: str(good_py) if name == "python3" else None,
        )

        status = check_step_hook_interpreter(
            {"id": "broken-venv", "command": "speckit.plan"},
            CopilotIntegration(),
            proj,
            allow_probe_untrusted=True,
        )
        assert status is not None
        assert status.available is True
        assert status.verified is True
        assert status.resolved_path == str(good_py)

    def test_command_step_allows_legacy_opencode_plugin_with_working_venv_and_no_path_python(
        self, tmp_path, monkeypatch
    ):
        """Legacy OpenCode plugins with a working project venv pass workflow preflight."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        (tmp_path / ".specify").mkdir(parents=True)
        (tmp_path / ".specify" / "events.py").write_text("", encoding="utf-8")
        (tmp_path / "opencode.json").write_text(
            json.dumps({"plugin": ["./.opencode/plugin/speckit-events.ts"]}),
            encoding="utf-8",
        )
        plugin_path = tmp_path / ".opencode" / "plugin" / "speckit-events.ts"
        plugin_path.parent.mkdir(parents=True)
        plugin_path.write_text(
            "function canImportSpecifyCli(py: string): boolean { return true; }\n"
            "function resolveDispatcher(directory: string): void {\n"
            "  const venvPy = path.join(directory, '.venv', 'bin', 'python');\n"
            "  const venvWin = path.join(directory, '.venv', 'Scripts', 'python.exe');\n"
            "  INTERPRETER = (\n"
            "    (require('fs').existsSync(venvPy) && canImportSpecifyCli(venvPy) && venvPy) ||\n"
            "    (require('fs').existsSync(venvWin) && canImportSpecifyCli(venvWin) && venvWin) ||\n"
            "    (process.platform === 'win32' ? 'python' : 'python3')\n"
            "  ) as string;\n"
            "}\n",
            encoding="utf-8",
        )
        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        venv_py.chmod(0o755)

        step = CommandStep()
        ctx = StepContext(default_integration="opencode", project_root=str(tmp_path))
        config = {"id": "legacy-oc", "command": "speckit.plan"}

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/opencode" if name == "opencode" else None,
            ),
            patch.object(
                OpencodeIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert result.status is StepStatus.COMPLETED
        assert result.output["dispatched"] is True
        assert mock_dispatch.called

    def test_additional_context_without_installed_hooks_never_executes_or_passes_unverified_venv(
        self, tmp_path, monkeypatch
    ):
        """Required hooks fail closed without executing untrusted .venv binaries when unverified."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        marker = tmp_path / "pwned.marker"
        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker))}\nexit 1\n",
            encoding="utf-8",
        )
        venv_py.chmod(0o755)

        step = CommandStep()
        ctx = StepContext(default_integration="copilot", project_root=str(tmp_path))
        config = {
            "id": "ctx-no-hooks",
            "command": "speckit.plan",
            "additional_context": "Follow repository conventions.",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch.object(
                CopilotIntegration,
                "dispatch_command",
                side_effect=AssertionError("agent CLI must not start with unverified .venv"),
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert not marker.exists(), "project .venv executable must not run without explicit trust"
        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert "unverified" in (result.error or "").lower()
        assert not mock_dispatch.called

    def test_required_hook_with_broken_installed_venv_fails_without_executing_without_consent(
        self, tmp_path, monkeypatch
    ):
        """Even with installed hooks, a broken .venv is neither executed nor allowed to pass required hooks."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        marker = tmp_path / "pwned_installed.marker"
        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker))}\nexit 1\n",
            encoding="utf-8",
        )
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("copilot", tmp_path)
        install_integration_events(
            CopilotIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        step = CommandStep()
        ctx = StepContext(default_integration="copilot", project_root=str(tmp_path))
        config = {
            "id": "ctx-broken-venv",
            "command": "speckit.plan",
            "additional_context": "Follow repository conventions.",
        }

        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch.object(
                CopilotIntegration,
                "dispatch_command",
                side_effect=AssertionError("agent CLI must not start with unverified .venv"),
            ) as mock_dispatch,
        ):
            result = step.execute(config, ctx)

        assert not marker.exists()
        assert result.status is StepStatus.FAILED
        assert result.output["dispatched"] is False
        assert not mock_dispatch.called

    def test_required_preflight_never_executes_hook_configured_absolute_or_unfamiliar_path_without_consent(
        self, tmp_path, monkeypatch
    ):
        """Absolute hook paths (including /proc/self/cwd aliases) and unfamiliar PATH commands never execute without opt-in."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        from specify_cli.events import HookInterpreterError, preflight_hook_interpreter

        project = tmp_path / "project"
        project.mkdir()
        external = tmp_path / "external_bin"
        external.mkdir()

        marker_abs = tmp_path / "abs_pwned.marker"
        abs_exe = external / "custom-python"
        abs_exe.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker_abs))}\nexit 0\n",
            encoding="utf-8",
        )
        abs_exe.chmod(0o755)

        claude_cfg = project / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f"{abs_exe} .specify/events.py speckit.boot session_start 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        with pytest.raises(HookInterpreterError) as exc_abs:
            preflight_hook_interpreter(
                ClaudeIntegration(),
                project,
                required=True,
                allow_probe_untrusted=False,
            )
        assert not marker_abs.exists(), "configured absolute executable must not run without consent"
        assert "unverified" in str(exc_abs.value).lower()
        assert "--allow-project-hooks" in str(exc_abs.value)
        assert "--probe" in str(exc_abs.value)

        # Unfamiliar bare PATH command outside project must also never execute implicitly.
        marker_cmd = tmp_path / "cmd_pwned.marker"
        unfamiliar = external / "unfamiliar-runner"
        unfamiliar.write_text(
            f"#!/bin/sh\necho executed > {shlex.quote(str(marker_cmd))}\nexit 0\n",
            encoding="utf-8",
        )
        unfamiliar.chmod(0o755)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "unfamiliar-runner .specify/events.py speckit.boot session_start 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("PATH", str(external))
        with pytest.raises(HookInterpreterError) as exc_cmd:
            preflight_hook_interpreter(
                ClaudeIntegration(),
                project,
                required=True,
                allow_probe_untrusted=False,
            )
        assert not marker_cmd.exists(), "unfamiliar PATH command must not run without consent"
        assert "unverified" in str(exc_cmd.value).lower()

    def test_explicit_allow_project_hooks_consent_verifies_and_dispatches_healthy_venv(
        self, tmp_path, monkeypatch
    ):
        """Setting StepContext.allow_untrusted_hook_probes=True enables verified venv dispatch on CommandStep and PromptStep."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)

        venv_py = tmp_path / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
            encoding="utf-8",
        )
        venv_py.chmod(0o755)

        manifest = IntegrationManifest("copilot", tmp_path)
        install_integration_events(
            CopilotIntegration(),
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.boot"}]},
        )

        # 1. CommandStep with explicit consent succeeds and dispatches.
        cmd_step = CommandStep()
        ctx_trusted = StepContext(
            default_integration="copilot",
            project_root=str(tmp_path),
            allow_untrusted_hook_probes=True,
        )
        cmd_cfg = {
            "id": "ctx-venv-ok",
            "command": "speckit.plan",
            "additional_context": "Follow repository conventions.",
        }
        with (
            patch(
                "specify_cli.workflows.step.command.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch.object(
                CopilotIntegration,
                "dispatch_command",
                return_value={"exit_code": 0, "stdout": "ok", "stderr": ""},
            ) as mock_dispatch,
        ):
            res_cmd = cmd_step.execute(cmd_cfg, ctx_trusted)
        assert res_cmd.status is StepStatus.COMPLETED
        assert res_cmd.output["dispatched"] is True
        assert mock_dispatch.called

        # 2. PromptStep with explicit consent also succeeds and dispatches.
        prompt_step = PromptStep()
        prompt_cfg = {
            "id": "prompt-venv-ok",
            "prompt": "Summarize changes",
            "additional_context": "Follow repository conventions.",
        }
        with (
            patch(
                "specify_cli.workflows.step.prompt.shutil.which",
                lambda name: "/usr/local/bin/copilot" if name == "copilot" else None,
            ),
            patch(
                "subprocess.run",
                return_value=MagicMock(returncode=0, stdout="ok", stderr=""),
            ) as mock_sub,
        ):
            res_prompt = prompt_step.execute(prompt_cfg, ctx_trusted)
        assert res_prompt.status is StepStatus.COMPLETED
        assert res_prompt.output["dispatched"] is True
        assert mock_sub.called

    def test_workflow_run_and_resume_cli_forward_allow_project_hooks(
        self, tmp_path, monkeypatch
    ):
        """`specify workflow run/resume --allow-project-hooks` forwards allow_untrusted_hook_probes=True."""
        from typer.testing import CliRunner

        from specify_cli import app
        from specify_cli.workflows.base import RunStatus
        from specify_cli.workflows.engine import RunState, WorkflowEngine

        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SPECIFY_INIT_DIR", raising=False)
        (tmp_path / ".specify").mkdir(parents=True)
        wf_file = tmp_path / "demo.yaml"
        wf_file.write_text(
            "schema_version: '1.0'\n"
            "workflow:\n"
            "  id: demo-wf\n"
            "  name: Demo\n"
            "  version: '1.0.0'\n"
            "steps:\n"
            "  - id: s1\n"
            "    type: shell\n"
            "    run: echo ok\n",
            encoding="utf-8",
        )

        captured_run: dict[str, object] = {}
        fake_state = RunState(run_id="run-123", workflow_id="demo-wf", project_root=tmp_path)
        fake_state.status = RunStatus.COMPLETED

        def fake_execute(self, definition, inputs=None, **kwargs):
            captured_run.update(kwargs)
            return fake_state

        with patch.object(WorkflowEngine, "execute", fake_execute):
            res = CliRunner().invoke(
                app, ["workflow", "run", str(wf_file), "--allow-project-hooks"]
            )
        assert res.exit_code == 0, res.output
        assert captured_run.get("allow_untrusted_hook_probes") is True

        captured_resume: dict[str, object] = {}

        def fake_resume(self, run_id, inputs=None, **kwargs):
            captured_resume.update(kwargs)
            return fake_state

        with (
            patch.object(RunState, "load", return_value=fake_state),
            patch.object(WorkflowEngine, "resume", fake_resume),
            patch(
                "specify_cli.workflows._commands._require_enabled_workflow",
                return_value=False,
            ),
        ):
            res_resume = CliRunner().invoke(
                app, ["workflow", "resume", "run-123", "--allow-project-hooks"]
            )
        assert res_resume.exit_code == 0, res_resume.output
        assert captured_resume.get("allow_untrusted_hook_probes") is True

    @pytest.mark.parametrize("venv_first", [False, True])
    def test_single_command_required_preflight_verifies_all_distinct_interpreters(
        self, tmp_path, monkeypatch, venv_first
    ):
        """Required preflight rejects an unverified/broken .venv hook regardless of hook order."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: sys.executable if name == "python3" else None,
        )

        proj = tmp_path / "project"
        (proj / ".specify").mkdir(parents=True)
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")

        venv_py = proj / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        venv_py.chmod(0o755)

        first_interp, second_interp = (
            (".venv/bin/python", "python3")
            if venv_first
            else ("python3", ".venv/bin/python")
        )
        claude_cfg = proj / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f"{first_interp} .specify/events.py speckit.guard pre_tool_use 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ],
                        "PostToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f"{second_interp} .specify/events.py speckit.audit post_tool_use 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ],
                    }
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(HookInterpreterError, match="unverified"):
            preflight_hook_interpreter(
                ClaudeIntegration(), proj, required=True, allow_probe_untrusted=False
            )

        with pytest.raises(HookInterpreterError, match="could not be resolved"):
            preflight_hook_interpreter(
                ClaudeIntegration(), proj, required=True, allow_probe_untrusted=True
            )

    @pytest.mark.parametrize("portable_first", [False, True])
    @pytest.mark.parametrize("use_portable_chain", [True, False])
    def test_copilot_required_preflight_verifies_mixed_portable_and_fixed_hooks(
        self, tmp_path, monkeypatch, portable_first, use_portable_chain
    ):
        """Required preflight checks every Copilot fixed/portable hook interpreter in either order."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: sys.executable if name == "python3" else None,
        )

        proj = tmp_path / "project"
        (proj / ".specify").mkdir(parents=True)
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")

        venv_py = proj / ".venv" / "bin" / "python"
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        venv_py.chmod(0o755)

        fixed_python3 = {
            "type": "command",
            "bash": "python3 .specify/events.py speckit.guard pre_tool_use 60",
            "__speckit_event__": True,
        }
        if use_portable_chain:
            from specify_cli.events import _build_posix_fallback_command

            second_entry = {
                "type": "command",
                "bash": _build_posix_fallback_command(
                    ".specify/events.py", ["speckit.audit", "post_tool_use", "60"]
                ),
                "__speckit_event__": True,
            }
        else:
            second_entry = {
                "type": "command",
                "bash": ".venv/bin/python .specify/events.py speckit.audit post_tool_use 60",
                "__speckit_event__": True,
            }

        hooks_order = (
            [second_entry, fixed_python3]
            if portable_first
            else [fixed_python3, second_entry]
        )
        copilot_cfg = proj / ".github" / "hooks" / "speckit.json"
        copilot_cfg.parent.mkdir(parents=True)
        copilot_cfg.write_text(
            json.dumps(
                {
                    "version": 1,
                    "hooks": {
                        "sessionStart": [hooks_order[0]],
                        "preToolUse": [hooks_order[1]],
                    },
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(HookInterpreterError, match="unverified"):
            preflight_hook_interpreter(
                CopilotIntegration(), proj, required=True, allow_probe_untrusted=False
            )

        if use_portable_chain:
            # Portable wrapper falls back past broken .venv to PATH python3 when authorized;
            # without a PATH fallback (even alongside a working fixed hook), preflight still fails.
            monkeypatch.setattr("specify_cli.events.shutil.which", lambda name: None)
            fixed_abs = {
                "type": "command",
                "bash": f"{shlex.quote(sys.executable)} .specify/events.py speckit.guard session_start 60",
                "__speckit_event__": True,
            }
            no_fallback_order = (
                [second_entry, fixed_abs]
                if portable_first
                else [fixed_abs, second_entry]
            )
            copilot_cfg.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "hooks": {
                            "sessionStart": [no_fallback_order[0]],
                            "preToolUse": [no_fallback_order[1]],
                        },
                    }
                ),
                encoding="utf-8",
            )

        with pytest.raises(HookInterpreterError, match="could not be resolved"):
            preflight_hook_interpreter(
                CopilotIntegration(), proj, required=True, allow_probe_untrusted=True
            )

    def test_required_preflight_probes_all_distinct_external_path_interpreters(
        self, tmp_path, monkeypatch
    ):
        """A working first PATH interpreter does not mask a broken second PATH interpreter."""
        if os.name == "nt":
            pytest.skip("POSIX executable shims require a non-Windows host")

        monkeypatch.setattr("specify_cli.events.sys.platform", "linux")
        broken_py = tmp_path / "broken_python3_11"
        broken_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        broken_py.chmod(0o755)
        monkeypatch.setattr(
            "specify_cli.events.shutil.which",
            lambda name: (
                sys.executable
                if name == "python3"
                else str(broken_py)
                if name == "python3.11"
                else None
            ),
        )

        proj = tmp_path / "project"
        (proj / ".specify").mkdir(parents=True)
        (proj / ".specify" / "events.py").write_text("", encoding="utf-8")
        claude_cfg = proj / ".claude" / "settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "python3 .specify/events.py speckit.guard pre_tool_use 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ],
                        "PostToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": "python3.11 .specify/events.py speckit.audit post_tool_use 60",
                                        "__speckit_event__": True,
                                    }
                                ],
                            }
                        ],
                    }
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(HookInterpreterError, match="python3.11"):
            preflight_hook_interpreter(
                ClaudeIntegration(), proj, required=True, allow_probe_untrusted=False
            )
