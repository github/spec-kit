"""Forge integration — forgecode.dev AI coding agent.

Forge has several unique behaviors compared to standard markdown agents:
- Uses `{{parameters}}` instead of `$ARGUMENTS` for argument passing
- Strips `handoffs` frontmatter key (Claude Code feature that causes Forge to hang)
- Injects `name` field into frontmatter when missing
- Uses a hyphenated frontmatter `name` value (e.g., `speckit-foo-bar`) for shell compatibility, especially with ZSH
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from io import StringIO
from pathlib import Path
from typing import Any

import yaml

from ..base import MarkdownIntegration
from ..manifest import IntegrationManifest


def _split_yaml_lines(text: str) -> list[str]:
    """Split text at the line breaks recognized by PyYAML scanners."""
    lines: list[str] = []
    start = 0
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\r" and i + 1 < len(text) and text[i + 1] == "\n":
            i += 2
        elif char in "\r\n\x85\u2028\u2029":
            i += 1
        else:
            i += 1
            continue
        lines.append(text[start:i])
        start = i
    if start < len(text):
        lines.append(text[start:])
    return lines


def format_forge_command_name(cmd_name: str) -> str:
    """Convert command name to Forge-compatible hyphenated format.

    Forge requires command names to use hyphens instead of dots for
    compatibility with ZSH and other shells. This function converts
    dot-notation command names to hyphenated format.

    The function is idempotent: already-formatted names are returned unchanged.

    Examples:
        >>> format_forge_command_name("plan")
        'speckit-plan'
        >>> format_forge_command_name("speckit.plan")
        'speckit-plan'
        >>> format_forge_command_name("speckit-plan")
        'speckit-plan'
        >>> format_forge_command_name("speckit.my-extension.example")
        'speckit-my-extension-example'
        >>> format_forge_command_name("speckit-my-extension-example")
        'speckit-my-extension-example'
        >>> format_forge_command_name("speckit.jira.sync-status")
        'speckit-jira-sync-status'

    Args:
        cmd_name: Command name in dot notation (speckit.foo.bar),
                  hyphenated format (speckit-foo-bar), or plain name (foo)

    Returns:
        Hyphenated command name with 'speckit-' prefix
    """
    # Already in hyphenated format - return as-is (idempotent)
    if cmd_name.startswith("speckit-"):
        return cmd_name

    # Strip 'speckit.' prefix if present
    short_name = cmd_name
    if short_name.startswith("speckit."):
        short_name = short_name[len("speckit."):]

    # Replace all dots with hyphens
    short_name = short_name.replace(".", "-")

    # Return with 'speckit-' prefix
    return f"speckit-{short_name}"


class ForgeIntegration(MarkdownIntegration):
    """Integration for Forge (forgecode.dev).

    Extends MarkdownIntegration to add Forge-specific processing:
    - Replaces $ARGUMENTS with {{parameters}}
    - Strips 'handoffs' frontmatter key (incompatible with Forge)
    - Injects 'name' field into frontmatter when missing
    """

    key = "forge"
    config = {
        "name": "Forge",
        "folder": ".forge/",
        "commands_subdir": "commands",
        "install_url": "https://forgecode.dev/docs/",
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".forge/commands",
        "format": "markdown",
        "args": "{{parameters}}",
        "extension": ".md",
        "strip_frontmatter_keys": ["handoffs"],
        "inject_name": True,
        "format_name": format_forge_command_name,  # Custom name formatter
        "invoke_separator": "-",
    }
    invoke_separator = "-"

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
        """Build CLI arguments for non-interactive ``forge`` execution.

        ``MarkdownIntegration``'s default appends ``--model`` and
        ``--output-format``, neither of which exists in the Forge CLI (see
        issue #4666) — a dispatched step exits 2 at argument parsing
        whenever either flag ends up appended (a configured ``model``, or
        ``output_json=True``). Forge only accepts ``-p/--prompt``; ``model``
        is deliberately dropped rather than remapped, since Forge selects it
        out of band via ``forge config set model`` and its ``--agent`` flag
        selects an agent ID, not a model.
        """
        self.validate_runtime_config(integration_args, integration_options)
        args = [self._resolve_executable()]
        # Forge's global flags parse before -p, so extra args go first
        # (matches opencode / goose / codex / cursor-agent ordering).
        self._apply_extra_args_env_var(args)
        args.extend(["-p", prompt])
        return args

    def build_command_invocation(self, command_name: str, args: str = "") -> str:
        """Forge installs hyphenated slash-commands (``/speckit-<name>``), so the
        dispatch invocation must match. The inherited MarkdownIntegration default
        builds the dotted ``/speckit.<name>``, which references a command Forge
        never registered. Reuse the same hyphenation as the installed frontmatter
        ``name`` (see ``format_forge_command_name``), mirroring the skills agents.
        """
        invocation = "/" + format_forge_command_name(command_name)
        if args:
            invocation = f"{invocation} {args}"
        return invocation

    def setup(
        self,
        project_root: Path,
        manifest: IntegrationManifest,
        parsed_options: dict[str, Any] | None = None,
        **opts: Any,
    ) -> list[Path]:
        """Install Forge commands with custom processing.

        Extends MarkdownIntegration.setup() to inject Forge-specific transformations
        after standard template processing.
        """
        templates = self.list_command_templates()
        if not templates:
            return []

        project_root_resolved = project_root.resolve()
        if manifest.project_root != project_root_resolved:
            raise ValueError(
                f"manifest.project_root ({manifest.project_root}) does not match "
                f"project_root ({project_root_resolved})"
            )

        dest = self.commands_dest(project_root).resolve()
        try:
            dest.relative_to(project_root_resolved)
        except ValueError as exc:
            raise ValueError(
                f"Integration destination {dest} escapes "
                f"project root {project_root_resolved}"
            ) from exc
        from .._file_changes import make_directories

        make_directories(dest)

        script_type = opts.get("script_type", "sh")
        arg_placeholder = self.registrar_config.get("args", "{{parameters}}")
        created: list[Path] = []

        for src_file in templates:
            raw = src_file.read_text(encoding="utf-8")
            # Process template with standard MarkdownIntegration logic
            processed = self.process_template(
                raw, self.key, script_type, arg_placeholder,
                invoke_separator=self.invoke_separator,
                project_root=project_root,
            )

            # FORGE-SPECIFIC: Ensure any remaining $ARGUMENTS placeholders are
            # converted to {{parameters}}
            processed = processed.replace("$ARGUMENTS", arg_placeholder)

            # FORGE-SPECIFIC: Apply frontmatter transformations
            processed = self._apply_forge_transformations(processed, src_file.stem)

            dst_name = self.command_filename(src_file.stem)
            dst_file = self.write_file_and_record(
                processed, dest / dst_name, project_root, manifest
            )
            created.append(dst_file)


        return created

    def _apply_forge_transformations(self, content: str, template_name: str) -> str:
        """Apply Forge-specific transformations to processed content.

        1. Strip 'handoffs' frontmatter key (from Claude Code templates; incompatible with Forge)
        2. Inject 'name' field if missing (using hyphenated format)
        """
        lines = list(StringIO(content))  # Scan fences on LF; YAML coordinates split below.
        if not lines or lines[0].rstrip() != "---":
            return content

        # Find end of frontmatter
        frontmatter_end = -1
        for i in range(1, len(lines)):
            if lines[i].rstrip() == "---":
                frontmatter_end = i
                break

        if frontmatter_end == -1:
            return content

        eol = "\r\n" if lines[0].endswith("\r\n") else "\n"
        body_lines = lines[frontmatter_end + 1:]
        frontmatter_text = "".join(lines[1:frontmatter_end])
        frontmatter_lines = _split_yaml_lines(frontmatter_text)

        try:
            root = yaml.compose(frontmatter_text)
        except yaml.YAMLError:
            return content

        # Only mapping frontmatter has top-level keys to strip or inject.
        if root is not None and not isinstance(root, yaml.MappingNode):
            return content

        if isinstance(root, yaml.MappingNode) and root.flow_style:
            try:
                data = yaml.safe_load(frontmatter_text)
                if not isinstance(data, dict):
                    return content
                data = {k: v for k, v in data.items() if k != "handoffs"}
                if "name" not in data:
                    data = {"name": format_forge_command_name(template_name), **data}
                dumped = yaml.safe_dump(
                    data,
                    sort_keys=False,
                    allow_unicode=True,
                    default_flow_style=True,
                    width=10**9,
                ).replace("\n", eol)
            except yaml.YAMLError:
                return content
            leading_comments = frontmatter_lines[: root.start_mark.line]
            new_frontmatter = leading_comments + list(StringIO(dumped))
            return "".join(
                [lines[0], *new_frontmatter, lines[frontmatter_end], *body_lines]
            )

        if root is None:
            # Comment- or blank-only frontmatter: still inject the name key.
            cmd_name = format_forge_command_name(template_name)
            new_frontmatter = [
                *frontmatter_lines,
                f"name: {cmd_name}{eol}",
            ]
            return "".join(
                [lines[0], *new_frontmatter, lines[frontmatter_end], *body_lines]
            )

        # 1. Locate top-level keys via the YAML node tree so quoted keys,
        # whitespace before ':', explicit keys, and indented/flow roots all work.
        root_key_lines: set[int] = set()
        handoffs_key_lines: list[int] = []
        has_name = False
        for key_node, _value_node in root.value:
            root_key_lines.add(key_node.start_mark.line)
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            if key_node.value == "name":
                has_name = True
            elif key_node.value == "handoffs":
                handoffs_key_lines.append(key_node.start_mark.line)

        removed = [False] * len(frontmatter_lines)
        sorted_key_lines = sorted(root_key_lines)
        for start_line in handoffs_key_lines:
            next_key_lines = [line for line in sorted_key_lines if line > start_line]
            end_line = (
                next_key_lines[0] if next_key_lines else len(frontmatter_lines)
            )
            # Keep blank/comment separators trailing the stripped block.
            while end_line > start_line + 1:
                text = frontmatter_lines[end_line - 1].strip()
                if text and not text.startswith("#"):
                    break
                end_line -= 1
            for i in range(start_line, min(end_line, len(frontmatter_lines))):
                removed[i] = True

        kept = [
            (i, line)
            for i, line in enumerate(frontmatter_lines)
            if not removed[i]
        ]

        # 2. Inject top-level 'name' field if missing.
        if not has_name:
            cmd_name = format_forge_command_name(template_name)
            insert_line = root.start_mark.line
            insert_at = sum(1 for i, _ in kept if i < insert_line)
            root_indent = frontmatter_lines[insert_line][: root.start_mark.column]
            kept.insert(insert_at, (insert_line, f"{root_indent}name: {cmd_name}{eol}"))

        return "".join(
            [lines[0], *(line for _, line in kept), lines[frontmatter_end], *body_lines]
        )
