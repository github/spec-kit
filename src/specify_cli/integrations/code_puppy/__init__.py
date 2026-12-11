"""Code Puppy integration (dual-mode; skills by default).

Code Puppy 1.0 and newer, built on Pydantic AI Pax, discovers project Agent
Skills from ``.agents/skills/<name>/SKILL.md`` and exposes each one as a
``/<name>`` command that replaces ``$ARGUMENTS``. Spec Kit installs
``speckit-<command>`` skills there by default.

Code Puppy releases before 1.0, including distributions built on them, do
not read ``.agents/skills``. They load Markdown commands from
``.agents/commands`` instead, so ``--integration-options "--commands"``
installs ``.agents/commands/speckit.<command>.md`` for them. Those releases
append the text typed after a command to its prompt as ``Additional
context`` rather than substituting ``$ARGUMENTS``.

Whether a project uses skills or commands is a configuration choice resolved
by :meth:`CodePuppyIntegration.is_skills_mode`, as for Bob and Copilot.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import typer

from ..base import (
    IntegrationBase,
    IntegrationOption,
    MarkdownIntegration,
    SkillsIntegration,
)
from ..manifest import IntegrationManifest

_INSTALL_URL = "https://github.com/mpfaffenberger/code_puppy"

# Code Puppy commands keep $ARGUMENTS verbatim and append the user's text at
# the end of the prompt, so point the model there instead. No quotes: the
# text may be rendered inside YAML strings.
_COMMANDS_ARGS_FALLBACK = (
    "(the text typed after the command, appended at the end of this prompt)"
)


def _validate_mode_options(parsed_options: Mapping[str, Any]) -> None:
    """Reject ``--skills`` and ``--commands`` used together."""
    if parsed_options.get("skills") and parsed_options.get("commands"):
        from ..._console import console

        console.print(
            "[red]Error:[/red] --skills and --commands are mutually exclusive; "
            "pass only one."
        )
        raise typer.Exit(1)


class _CodePuppySkillsHelper(SkillsIntegration):
    """Default layout for Code Puppy 1.0+: ``.agents/skills/speckit-<name>/SKILL.md``.

    Not registered in the integration registry; used as a delegate by
    :class:`CodePuppyIntegration` in skills mode.
    """

    key = "code-puppy"
    config = {
        "name": "Code Puppy",
        "folder": ".agents/",
        "commands_subdir": "skills",
        "install_url": _INSTALL_URL,
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".agents/skills",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": "/SKILL.md",
    }


class _CodePuppyCommandsHelper(MarkdownIntegration):
    """Layout for Code Puppy before 1.0: ``.agents/commands/speckit.<name>.md``.

    Not registered in the integration registry; used as a delegate by
    :class:`CodePuppyIntegration` when ``--commands`` is passed.
    """

    key = "code-puppy"
    invoke_separator = "."
    config = {
        "name": "Code Puppy",
        "folder": ".agents/",
        "commands_subdir": "commands",
        "install_url": _INSTALL_URL,
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".agents/commands",
        "format": "markdown",
        "args": _COMMANDS_ARGS_FALLBACK,
        "extension": ".md",
        "invoke_separator": ".",
    }


class CodePuppyIntegration(IntegrationBase):
    """Integration for the Code Puppy CLI.

    ``registrar_config`` mirrors the commands layout, as Bob and Copilot do:
    extension and preset commands register into ``.agents/commands`` for
    commands-mode projects, while skills-mode projects skip that
    registration and receive skills in ``.agents/skills`` instead.
    """

    key = "code-puppy"
    invoke_separator = "-"
    config = {
        "name": "Code Puppy",
        "folder": ".agents/",
        "commands_subdir": "commands",
        "install_url": _INSTALL_URL,
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".agents/commands",
        "format": "markdown",
        "args": _COMMANDS_ARGS_FALLBACK,
        "extension": ".md",
    }
    # Both layouts share directories with other integrations: .agents/skills
    # with Codex and Zed, and .agents/commands with Amp. Keep co-installation
    # opt-in until shared manifest ownership is supported.
    multi_install_safe = False

    @classmethod
    def options(cls) -> list[IntegrationOption]:
        return [
            IntegrationOption(
                "--skills",
                is_flag=True,
                default=False,
                help=(
                    "Use the default skills layout (.agents/skills/) for Code "
                    "Puppy 1.0 and newer, overriding an installed commands layout"
                ),
            ),
            IntegrationOption(
                "--commands",
                is_flag=True,
                default=False,
                help=(
                    "Install .agents/commands/*.md commands for Code Puppy "
                    "releases before 1.0 instead of skills"
                ),
            ),
        ]

    def is_skills_mode(
        self,
        parsed_options: dict[str, Any] | None = None,
        project_root: Path | None = None,
    ) -> bool:
        """Code Puppy is skills-first; ``--commands`` opts into commands.

        Explicit flags win. Otherwise a project keeps the layout recorded in
        its Code Puppy manifest, so ``use``, ``upgrade``, and workflow
        dispatch without flags do not migrate it. Projects without that
        manifest default to skills.
        """
        opts = parsed_options or {}
        _validate_mode_options(opts)
        if opts.get("skills"):
            return True
        if opts.get("commands"):
            return False
        if project_root is not None:
            tracked = self._tracked_files(Path(project_root))
            if any(
                path.startswith(".agents/skills/speckit-")
                and path.endswith("/SKILL.md")
                for path in tracked
            ):
                return True
            if any(
                path.startswith(".agents/commands/speckit.")
                and path.endswith(".md")
                for path in tracked
            ):
                return False
        return True

    def _tracked_files(self, project_root: Path) -> list[str]:
        """Files recorded by this integration's manifest, if it has one.

        The manifest, not the directory contents, decides the layout:
        Codex and Zed also write ``.agents/skills/speckit-*`` and Amp writes
        ``.agents/commands/speckit.*.md``.
        """
        manifest_path = (
            project_root / ".specify" / "integrations" / f"{self.key}.manifest.json"
        )
        if not manifest_path.is_file():
            return []
        try:
            return list(IntegrationManifest.load(self.key, project_root).files)
        except (OSError, ValueError):
            return []

    def effective_invoke_separator(
        self,
        parsed_options: dict[str, Any] | None = None,
        project_root: Path | None = None,
    ) -> str:
        """``"-"`` for skills, ``"."`` for commands."""
        return "-" if self.is_skills_mode(parsed_options, project_root) else "."

    def invoke_separator_for_mode(self, skills_enabled: bool) -> str:
        """Resolve the command-reference separator from the persisted mode."""
        return "-" if skills_enabled else "."

    def build_command_invocation(
        self,
        command_name: str,
        args: str = "",
        *,
        project_root: Path | None = None,
    ) -> str:
        """Render ``/speckit-<cmd>`` for skills, ``/speckit.<cmd>`` for commands."""
        if not self.is_skills_mode(None, project_root):
            return super().build_command_invocation(command_name, args)
        return _CodePuppySkillsHelper().build_command_invocation(command_name, args)

    def _build_dispatch_prompt(
        self,
        command_name: str,
        args: str,
        project_root: Path | None,
    ) -> str:
        """Resolve the layout of the project being dispatched into.

        ``dispatch_command`` runs ``code-puppy`` in ``project_root``, or in the
        current directory when no root is given, so detect that layout.
        """
        root = project_root if project_root is not None else Path.cwd()
        return self.build_command_invocation(command_name, args, project_root=root)

    def build_exec_args(
        self,
        prompt: str,
        *,
        model: str | None = None,
        output_json: bool = True,
        integration_args: Sequence[str] | None = None,
        integration_options: Mapping[str, Any] | None = None,
        project_root: Path | None = None,
    ) -> list[str] | None:
        """Build ``code-puppy -p <prompt>`` for non-interactive runs.

        Released Code Puppy versions, before and after 1.0, accept ``-p`` and
        ``--model`` but have no structured-output flag, so *output_json* is
        ignored.
        """
        self.validate_runtime_config(integration_args, integration_options)
        args = [self._resolve_executable(), "-p", prompt]
        self._apply_extra_args_env_var(args)
        if model:
            args.extend(["--model", model])
        return args

    def post_process_skill_content(self, content: str) -> str:
        """Apply the skills helper's processing to extension and preset skills."""
        return _CodePuppySkillsHelper().post_process_skill_content(content)

    def setup(
        self,
        project_root: Path,
        manifest: IntegrationManifest,
        parsed_options: dict[str, Any] | None = None,
        **opts: Any,
    ) -> list[Path]:
        parsed_options = parsed_options or {}
        if self.is_skills_mode(parsed_options, project_root):
            return _CodePuppySkillsHelper().setup(
                project_root, manifest, parsed_options, **opts
            )
        return _CodePuppyCommandsHelper().setup(
            project_root, manifest, parsed_options, **opts
        )
