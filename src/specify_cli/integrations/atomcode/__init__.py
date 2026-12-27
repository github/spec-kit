"""AtomCode integration — skills-based agent.

AtomCode discovers project skills from
``.atomcode/skills/speckit-<name>/SKILL.md`` and exposes each one as a
``/speckit-<name>`` command.

See: https://github.com/atomgit-atomcode/atomcode
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..base import IntegrationOption, SkillsIntegration

# When the model loads a skill itself, AtomCode tells it to resolve every
# relative path in the skill against the skill's own directory. Spec Kit's
# scripts, templates, and specs live under the project root instead.
_PROJECT_PATHS_NOTE = (
    "> Paths in this skill that start with `.specify/` or `specs/` are relative "
    "to the project root, not to this skill's directory."
)
_FRONTMATTER = re.compile(
    r"\A---[ \t]*\r?\n.*?^---[ \t]*(\r?\n|\Z)", re.DOTALL | re.MULTILINE
)


class AtomcodeIntegration(SkillsIntegration):
    """Integration for the AtomCode CLI."""

    key = "atomcode"
    config = {
        "name": "AtomCode",
        "folder": ".atomcode/",
        "commands_subdir": "skills",
        "install_url": "https://github.com/atomgit-atomcode/atomcode#installation",
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".atomcode/skills",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": "/SKILL.md",
    }
    multi_install_safe = True

    @classmethod
    def options(cls) -> list[IntegrationOption]:
        opts = super().options()
        opts.append(
            IntegrationOption(
                "--skills",
                is_flag=True,
                default=True,
                help="Install as agent skills (default for AtomCode)",
            )
        )
        return opts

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
        """Build CLI arguments for non-interactive ``atomcode`` execution.

        The prompt is attached to its flag because AtomCode rejects
        ``-p <prompt>`` when the prompt starts with ``-``, as a Markdown list
        does. Structured output is ``jsonl``; AtomCode does not accept
        ``json``.
        """
        self.validate_runtime_config(integration_args, integration_options)
        args = [self._resolve_executable(), f"--prompt={prompt}"]
        self._apply_extra_args_env_var(args)
        if model:
            args.extend(["--model", model])
        if output_json:
            args.extend(["--output-format", "jsonl"])
        return args

    def post_process_skill_content(self, content: str) -> str:
        """Tell the model where Spec Kit's project paths are."""
        content = super().post_process_skill_content(content)
        if _PROJECT_PATHS_NOTE in content:
            return content
        match = _FRONTMATTER.match(content)
        if match is None:
            return content
        eol = match.group(1) or "\n"
        head = content[: match.end()]
        if not match.group(1):
            head += eol
        return f"{head}{eol}{_PROJECT_PATHS_NOTE}{eol}{content[match.end():]}"
