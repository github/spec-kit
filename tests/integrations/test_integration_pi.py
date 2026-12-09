"""Tests for PiIntegration."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.base import IntegrationBase

from .test_integration_base_markdown import MarkdownIntegrationTests


class TestPiIntegration(MarkdownIntegrationTests):
    KEY = "pi"
    FOLDER = ".pi/"
    COMMANDS_SUBDIR = "prompts"
    REGISTRAR_DIR = ".pi/prompts"

    def _expected_files(self, script_variant: str) -> list[str]:
        return sorted(
            super()._expected_files(script_variant)
            + [".pi/extensions/speckit-events.ts", ".specify/events.py"]
        )

    def test_multi_install_safe(self):
        # Pi writes only to its isolated, static root .pi, disjoint from
        # every other integration, so it must be co-install safe (mirrors
        # qwen/shai/qodercli and the kiro-cli #3471 precedent).
        assert get_integration(self.KEY).multi_install_safe is True

    def test_build_exec_args_uses_prompt_flag(self):
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "/speckit.specify build a login page",
            output_json=False,
        )

        assert args == ["pi", "-p", "/speckit.specify build a login page"]

    def test_build_exec_args_requests_json_mode(self):
        """Pi has no `--output-format`; JSONL events are selected with `--mode json`."""
        integration = get_integration(self.KEY)

        args = integration.build_exec_args("/speckit.plan add OAuth", output_json=True)

        assert args == ["pi", "-p", "/speckit.plan add OAuth", "--mode", "json"]
        assert "--output-format" not in args

    def test_build_exec_args_forwards_model(self):
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "/speckit.specify build a login page",
            model="openai/gpt-4o",
            output_json=False,
        )

        assert args == [
            "pi",
            "-p",
            "/speckit.specify build a login page",
            "--model",
            "openai/gpt-4o",
        ]

    def test_build_exec_args_applies_extra_args(self, monkeypatch):
        monkeypatch.setenv("SPECKIT_INTEGRATION_PI_EXTRA_ARGS", "--thinking high")
        integration = get_integration(self.KEY)

        args = integration.build_exec_args(
            "check the build", model="openai/gpt-4o", output_json=True
        )

        assert args == [
            "pi",
            "-p",
            "check the build",
            "--thinking",
            "high",
            "--model",
            "openai/gpt-4o",
            "--mode",
            "json",
        ]

    def test_dispatch_command_fails_closed_when_no_runnable_python_for_additional_context(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        # Simulate a broken .venv python and a broken PATH python (e.g. Windows Store stub).
        venv_py = (
            tmp_path / ".venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else tmp_path / ".venv" / "bin" / "python"
        )
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")

        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda name: "/broken/python3" if name == "python3" else None,
        )
        monkeypatch.setattr(IntegrationBase, "_interpreter_runs", staticmethod(lambda _p: False))

        with patch("subprocess.run") as mock_run:
            with pytest.raises(ValueError) as exc_info:
                integration.dispatch_command(
                    "speckit.specify",
                    "build a login page",
                    project_root=tmp_path,
                    additional_context="extra context",
                )
            mock_run.assert_not_called()

        message = str(exc_info.value)
        assert ".specify/events.py" in message
        assert "additional_context" in message
        assert ".venv" in message
        assert "uv venv" in message
        assert "PATH" in message

    def test_dispatch_command_proceeds_with_runnable_venv_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        venv_py = (
            tmp_path / ".venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else tmp_path / ".venv" / "bin" / "python"
        )
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("", encoding="utf-8")

        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda _name: None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: Path(path) == venv_py),
        )
        monkeypatch.setattr(
            "specify_cli.integrations.base.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )

        completed = subprocess.CompletedProcess(
            args=["/usr/bin/pi"], returncode=0, stdout="ok", stderr=""
        )
        real_run = subprocess.run
        pi_calls: list[dict[str, object]] = []

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "/usr/bin/pi":
                pi_calls.append({"cmd": cmd, "kwargs": kwargs})
                return completed
            return real_run(cmd, *args, **kwargs)

        with patch("subprocess.run", side_effect=fake_run):
            result = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                additional_context="extra context",
            )

        assert result["exit_code"] == 0
        assert len(pi_calls) == 1
        assert pi_calls[0]["kwargs"]["env"]["SPECKIT_ADDITIONAL_CONTEXT"] == "extra context"

    def test_dispatch_command_proceeds_with_runnable_path_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda name: sys.executable if name in ("python3", "python") else None,
        )
        monkeypatch.setattr(
            "specify_cli.integrations.base.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )

        completed = subprocess.CompletedProcess(
            args=["/usr/bin/pi"], returncode=0, stdout="ok", stderr=""
        )
        real_run = subprocess.run
        pi_calls: list[dict[str, object]] = []

        def fake_run(cmd, *args, **kwargs):
            if cmd[0] == "/usr/bin/pi":
                pi_calls.append({"cmd": cmd, "kwargs": kwargs})
                return completed
            return real_run(cmd, *args, **kwargs)

        with patch("subprocess.run", side_effect=fake_run):
            result = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                additional_context="extra context",
            )

        assert result["exit_code"] == 0
        assert len(pi_calls) == 1
        assert pi_calls[0]["kwargs"]["env"]["SPECKIT_ADDITIONAL_CONTEXT"] == "extra context"

    def test_dispatch_command_without_additional_context_ignores_missing_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda _name: None,
        )
        monkeypatch.setattr(IntegrationBase, "_interpreter_runs", staticmethod(lambda _p: False))
        monkeypatch.setattr(
            "specify_cli.integrations.base.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )

        completed = subprocess.CompletedProcess(
            args=["/usr/bin/pi"], returncode=0, stdout="ok", stderr=""
        )
        with patch("subprocess.run", return_value=completed) as mock_run:
            result = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                additional_context=None,
            )

        assert result["exit_code"] == 0
        mock_run.assert_called_once()
        assert "SPECKIT_ADDITIONAL_CONTEXT" not in mock_run.call_args.kwargs["env"]

    def test_dispatch_command_omitted_project_root_uses_cwd_venv_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.chdir(tmp_path)
        venv_py = (
            tmp_path / ".venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else tmp_path / ".venv" / "bin" / "python"
        )
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("", encoding="utf-8")

        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda _name: None,
        )
        monkeypatch.setattr(
            IntegrationBase,
            "_interpreter_runs",
            staticmethod(lambda path: Path(path) == venv_py),
        )
        monkeypatch.setattr(
            "specify_cli.integrations.base.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )

        completed = subprocess.CompletedProcess(
            args=["/usr/bin/pi"], returncode=0, stdout="ok", stderr=""
        )
        with patch("subprocess.run", return_value=completed) as mock_run:
            result = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                stream=False,
                additional_context="extra context",
            )

        assert result["exit_code"] == 0
        mock_run.assert_called_once()
        assert mock_run.call_args.kwargs["env"]["SPECKIT_ADDITIONAL_CONTEXT"] == "extra context"

    def test_dispatch_command_omitted_project_root_fails_closed_without_runnable_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.chdir(tmp_path)
        venv_py = (
            tmp_path / ".venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else tmp_path / ".venv" / "bin" / "python"
        )
        venv_py.parent.mkdir(parents=True)
        venv_py.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")

        monkeypatch.setattr(
            "specify_cli.integrations.pi._events.dispatch_which",
            lambda _name: None,
        )
        monkeypatch.setattr(IntegrationBase, "_interpreter_runs", staticmethod(lambda _p: False))

        with patch("subprocess.run") as mock_run:
            with pytest.raises(ValueError, match=r"\.specify/events\.py"):
                integration.dispatch_command(
                    "speckit.specify",
                    "build a login page",
                    additional_context="extra context",
                )
            mock_run.assert_not_called()
