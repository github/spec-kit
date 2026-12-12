"""Tests for PiIntegration."""

import os
import stat
import subprocess
import sys
from unittest.mock import patch

import pytest

from specify_cli.integrations import get_integration
from specify_cli.integrations.base import DispatchSettingsError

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

    def test_dispatch_command_does_not_execute_project_venv_and_sets_pi_python(
        self, tmp_path, monkeypatch
    ):
        """Regression test: dispatch never runs untrusted .venv binaries before Pi's trust gate."""
        integration = get_integration(self.KEY)
        marker = tmp_path / "venv-executed.txt"
        venv_py = (
            tmp_path / ".venv" / "Scripts" / "python.exe"
            if sys.platform == "win32"
            else tmp_path / ".venv" / "bin" / "python"
        )
        venv_py.parent.mkdir(parents=True)
        if sys.platform == "win32":
            venv_py.write_text(f"@echo pwned > {marker}\r\n", encoding="utf-8")
        else:
            venv_py.write_text(
                f"#!/bin/sh\nprintf pwned > '{marker}'\nexit 0\n",
                encoding="utf-8",
            )
            venv_py.chmod(venv_py.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        monkeypatch.delenv("SPECKIT_PI_PYTHON", raising=False)
        monkeypatch.delenv("SPECKIT_ADDITIONAL_CONTEXT", raising=False)
        monkeypatch.setattr(
            "specify_cli.integrations.pi.resolve_dispatch_executable",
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
                additional_context="extra context",
            )

        assert result == {"exit_code": 0, "stdout": "ok", "stderr": ""}
        assert not marker.exists()
        mock_run.assert_called_once()
        child_env = mock_run.call_args.kwargs["env"]
        assert child_env["SPECKIT_PI_PYTHON"] == sys.executable
        assert child_env["SPECKIT_ADDITIONAL_CONTEXT"] == "extra context"
        assert "SPECKIT_PI_PYTHON" not in os.environ
        assert "SPECKIT_ADDITIONAL_CONTEXT" not in os.environ

    def test_dispatch_command_overrides_or_strips_inherited_pi_python(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.setenv("SPECKIT_PI_PYTHON", "/untrusted/python")
        monkeypatch.setattr(
            "specify_cli.integrations.pi.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )
        completed = subprocess.CompletedProcess(
            args=["/usr/bin/pi"], returncode=0, stdout="ok", stderr=""
        )

        with patch("subprocess.run", return_value=completed) as mock_run:
            integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                additional_context="ctx",
            )

        assert mock_run.call_args.kwargs["env"]["SPECKIT_PI_PYTHON"] == sys.executable
        assert os.environ["SPECKIT_PI_PYTHON"] == "/untrusted/python"

        # When sys.executable is empty, any inherited SPECKIT_PI_PYTHON is stripped.
        monkeypatch.setattr(sys, "executable", "")
        with patch("subprocess.run", return_value=completed) as mock_run:
            integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                additional_context=None,
            )

        child_env = mock_run.call_args.kwargs["env"]
        assert "SPECKIT_PI_PYTHON" not in child_env
        assert "SPECKIT_ADDITIONAL_CONTEXT" not in child_env
        assert os.environ["SPECKIT_PI_PYTHON"] == "/untrusted/python"

    def test_dispatch_command_preserves_stream_capture_settings_and_no_project_root(
        self, tmp_path, monkeypatch
    ):
        integration = get_integration(self.KEY)
        monkeypatch.setattr(
            "specify_cli.integrations.pi.resolve_dispatch_executable",
            lambda cmd, **_kwargs: f"/usr/bin/{cmd}",
        )

        # stream=True with capture_max_bytes is rejected.
        with pytest.raises(ValueError, match="capture_max_bytes requires stream=False"):
            integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=True,
                capture_max_bytes=1024,
            )

        # Unsupported dispatch settings are validated before subprocess launch.
        with pytest.raises(DispatchSettingsError):
            integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                reasoning_effort="high",
            )
        with pytest.raises(DispatchSettingsError):
            integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=False,
                context_size="long_context",
            )

        # stream=True passes child env and handles KeyboardInterrupt.
        completed_stream = subprocess.CompletedProcess(args=["/usr/bin/pi"], returncode=0)
        with patch("subprocess.run", return_value=completed_stream) as mock_run:
            stream_res = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=None,
                stream=True,
                additional_context="stream-ctx",
            )
        assert stream_res == {"exit_code": 0, "stdout": "", "stderr": ""}
        assert mock_run.call_args.kwargs["cwd"] is None
        assert mock_run.call_args.kwargs["env"]["SPECKIT_PI_PYTHON"] == sys.executable
        assert mock_run.call_args.kwargs["env"]["SPECKIT_ADDITIONAL_CONTEXT"] == "stream-ctx"

        with patch("subprocess.run", side_effect=KeyboardInterrupt):
            interrupted = integration.dispatch_command(
                "speckit.specify",
                "build a login page",
                project_root=tmp_path,
                stream=True,
            )
        assert interrupted == {
            "exit_code": 130,
            "stdout": "",
            "stderr": "Interrupted by user",
        }

        # stream=False with capture_max_bytes delegates to run_captured with SPECKIT_PI_PYTHON.
        captured_calls: list[dict[str, object]] = []

        class _FakeCapture:
            def as_dispatch_result(self) -> dict[str, object]:
                return {
                    "exit_code": 0,
                    "stdout": "bounded",
                    "stderr": "",
                    "stdout_truncated": False,
                    "stderr_truncated": False,
                    "timed_out": False,
                    "interrupted": False,
                }

        def fake_run_captured(cmd, **kwargs):
            captured_calls.append({"cmd": cmd, "kwargs": kwargs})
            return _FakeCapture()

        monkeypatch.setattr("specify_cli.integrations.pi.run_captured", fake_run_captured)
        bounded_res = integration.dispatch_command(
            "speckit.specify",
            "build a login page",
            project_root=tmp_path,
            stream=False,
            capture_max_bytes=512,
            additional_context="bounded-ctx",
        )
        assert bounded_res["stdout"] == "bounded"
        assert len(captured_calls) == 1
        assert captured_calls[0]["kwargs"]["max_bytes"] == 512
        assert captured_calls[0]["kwargs"]["env"]["SPECKIT_PI_PYTHON"] == sys.executable
        assert captured_calls[0]["kwargs"]["env"]["SPECKIT_ADDITIONAL_CONTEXT"] == "bounded-ctx"
