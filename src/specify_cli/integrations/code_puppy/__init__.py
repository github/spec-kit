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

Code Puppy 1.0 sends a ``-p`` prompt to the model without expanding
``/<name>`` commands, and loads no project skills on Windows, so workflow
dispatch in the skills layout sends the installed skill rendered the way its
``/speckit-<command>`` command would be.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import typer

from ...file_helper import FileHelper, FileHelperError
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

# The placeholders Code Puppy 1.0 replaces when it runs a skill as a
# ``/<name> <arguments>`` command (pydantic-ai-harness
# ``SkillDefinition.render``). ``$ARGUMENTS[0]`` and the like stay as written.
_ARGUMENTS_PLACEHOLDER = re.compile(r"\$ARGUMENTS(?![\[\w])")
_SKILL_PLACEHOLDERS = re.compile(
    rf"{_ARGUMENTS_PLACEHOLDER.pattern}|\$\{{(?:CLAUDE_)?SKILL_DIR\}}"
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


def _skill_body(text: str) -> str | None:
    """Return a ``SKILL.md`` body as Code Puppy 1.0 reads it.

    The body follows the frontmatter, without leading or trailing blank
    lines. ``None`` means Code Puppy would not load the file, because it does
    not open with a ``---`` line or never closes the frontmatter.
    """
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return None
    closing = next(
        (index for index, line in enumerate(lines[1:], start=1) if line == "---"),
        None,
    )
    if closing is None:
        return None
    body = lines[closing + 1 :]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return "\n".join(body)


def _render_skill(name: str, directory: Path, body: str, arguments: str) -> str:
    """Render a skill as Code Puppy 1.0 does for ``/<name> <arguments>``."""

    def substitute(match: re.Match[str]) -> str:
        return arguments if match.group() == "$ARGUMENTS" else str(directory)

    # One pass, so text put in for one placeholder is not read as another.
    rendered = _SKILL_PLACEHOLDERS.sub(substitute, body)
    if arguments and not _ARGUMENTS_PLACEHOLDER.search(body):
        rendered = "\n\n".join(
            part for part in (rendered, f"ARGUMENTS: {arguments}") if part
        )
    heading = (
        f"# Skill: {name}\n\nSkill directory: `{directory}`. "
        "Relative paths in this skill resolve against it."
    )
    return f"{heading}\n\n{rendered}" if rendered else heading


def _render_installed_skill(
    files: FileHelper, command_name: str, arguments: str
) -> str | None:
    """Render the skill installed for *command_name*; ``None`` if unusable."""
    helper = _CodePuppySkillsHelper()
    name = helper.build_command_invocation(command_name).removeprefix("/")
    skill_dir = helper.skills_dest(files.root).relative_to(files.root) / name
    try:
        text = files.read_text(skill_dir / "SKILL.md")
    except (OSError, UnicodeError, FileHelperError):
        # Missing, unreadable, refused by the project's symlink policy, or
        # not UTF-8.
        return None
    body = _skill_body(text)
    if body is None:
        return None
    return _render_skill(name, files.root / skill_dir, body, arguments)


def _manifest_files(files: FileHelper, key: str) -> list[str]:
    """Paths recorded in *key*'s integration manifest, read through *files*.

    A manifest that is missing, unreadable, refused by the project's symlink
    policy, or malformed records nothing.
    """
    try:
        data = json.loads(files.read_text(f".specify/integrations/{key}.manifest.json"))
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(data, dict) or data.get("integration") not in (None, "", key):
        return []
    tracked = data.get("files", {})
    if not isinstance(tracked, dict) or not all(
        isinstance(path, str) and isinstance(digest, str)
        for path, digest in tracked.items()
    ):
        return []
    return list(tracked)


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
        manifest default to skills. The manifest is read under the project's
        filesystem policy; invalid project configuration raises
        ``ProjectPolicyError``.
        """
        opts = parsed_options or {}
        _validate_mode_options(opts)
        if opts.get("skills"):
            return True
        if opts.get("commands"):
            return False
        if project_root is None:
            return True
        from ..._file_policy import project_files

        with project_files(Path(project_root)) as files:
            return self._uses_skills_layout(files)

    def _uses_skills_layout(self, files: FileHelper) -> bool:
        """Whether the project's Code Puppy manifest records the skills layout.

        The manifest, not the directory contents, decides the layout:
        Codex and Zed also write ``.agents/skills/speckit-*`` and Amp writes
        ``.agents/commands/speckit.*.md``. Without a recorded layout, skills.
        """
        tracked = _manifest_files(files, self.key)
        if any(
            path.startswith(".agents/skills/speckit-") and path.endswith("/SKILL.md")
            for path in tracked
        ):
            return True
        if any(
            path.startswith(".agents/commands/speckit.") and path.endswith(".md")
            for path in tracked
        ):
            return False
        return True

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

        Code Puppy before 1.0 runs a ``/speckit.<command>`` prompt as that
        command. Code Puppy 1.0 does not expand commands in a ``-p`` prompt,
        so the skills layout sends the installed skill as its
        ``/speckit-<command>`` command would render it, and falls back to that
        command when the skill cannot be read. Invalid project configuration
        raises ``ProjectPolicyError`` instead of falling back. The largest
        bundled skill renders to about 22,500 characters, within the 32,767
        that Windows allows on a command line.
        """
        from ..._file_policy import project_files

        root = project_root if project_root is not None else Path.cwd()
        with project_files(root) as files:
            if not self._uses_skills_layout(files):
                return super().build_command_invocation(command_name, args)
            rendered = _render_installed_skill(files, command_name, args)
        if rendered is not None:
            return rendered
        return _CodePuppySkillsHelper().build_command_invocation(command_name, args)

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
