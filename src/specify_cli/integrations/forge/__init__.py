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

from ..base import MarkdownIntegration
from ..manifest import IntegrationManifest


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
        lines = list(StringIO(content))  # Unicode separators are data, not YAML line breaks.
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
        frontmatter_lines = lines[1:frontmatter_end]
        body_lines = lines[frontmatter_end + 1:]

        # YAML allows the whole root mapping to share a leading indentation.
        root_indent = ""
        for line in frontmatter_lines:
            text = line.rstrip("\r\n")
            content = text.lstrip(" \t")
            if content and not content.startswith("#"):
                root_indent = text[: len(text) - len(content)]
                break

        def root_content(text: str) -> str | None:
            if not text.startswith(root_indent):
                return None
            content = text[len(root_indent):]
            return None if content[:1] in (" ", "\t") else content

        # 1. Strip top-level 'handoffs' key and its block. Deeper-indented lines
        # and sequence items at root indentation belong to the block; comments
        # and blank lines before the next root key are preserved with that key.
        filtered_frontmatter: list[str] = []
        skip_until_outdent = False
        pending_separators: list[str] = []
        for line in frontmatter_lines:
            stripped = line.rstrip("\r\n")
            content = stripped.lstrip(" \t")
            if skip_until_outdent:
                if not content or content.startswith("#"):
                    pending_separators.append(line)
                    continue
                at_root = root_content(stripped)
                if stripped.startswith((f"{root_indent} ", f"{root_indent}\t")) or (
                    at_root is not None
                    and (at_root == "-" or at_root.startswith(("- ", "-\t")))
                ):
                    pending_separators.clear()
                    continue
                filtered_frontmatter.extend(pending_separators)
                pending_separators.clear()
                skip_until_outdent = False

            at_root = root_content(stripped)
            if at_root is not None and at_root.startswith("handoffs:"):
                skip_until_outdent = True
                continue

            filtered_frontmatter.append(line)
        if skip_until_outdent:
            filtered_frontmatter.extend(pending_separators)

        # 2. Inject top-level 'name' field if missing (using centralized formatter)
        has_name = any(
            (at_root := root_content(line.rstrip("\r\n"))) is not None
            and at_root.startswith("name:")
            for line in filtered_frontmatter
        )
        if not has_name:
            # Use centralized formatter to ensure consistent hyphenated format
            cmd_name = format_forge_command_name(template_name)
            insert_at = 0
            while insert_at < len(filtered_frontmatter):
                leading = filtered_frontmatter[insert_at].strip()
                if leading and not leading.startswith("#"):
                    break
                insert_at += 1
            filtered_frontmatter.insert(insert_at, f"{root_indent}name: {cmd_name}{eol}")

        return "".join([lines[0], *filtered_frontmatter, lines[frontmatter_end], *body_lines])
