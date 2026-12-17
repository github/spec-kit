"""Forge integration — forgecode.dev AI coding agent.

Forge has several unique behaviors compared to standard markdown agents:
- Uses `{{parameters}}` instead of `$ARGUMENTS` for argument passing
- Strips `handoffs` frontmatter key (Claude Code feature that causes Forge to hang)
- Injects `name` field into frontmatter when missing
- Uses a hyphenated frontmatter `name` value (e.g., `speckit-foo-bar`) for shell compatibility, especially with ZSH
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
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

    def command_filename(self, template_name: str) -> str:
        """Match the hyphenated filenames presets and extensions are written to."""
        return format_forge_command_name(template_name) + ".md"

    def tracks_dotted_commands(self, manifest: IntegrationManifest) -> bool:
        """Whether *manifest* still owns files named ``speckit.<command>.md``."""
        prefix = f"{self.registrar_config['dir']}/speckit."
        return any(
            rel.startswith(prefix) and (manifest.project_root / rel).exists()
            for rel in manifest.files
        )

    def unrecognized_commands(self, manifest: IntegrationManifest) -> list[str]:
        """List untracked files at core command paths that Spec Kit can't regenerate.

        Before core commands used hyphenated filenames, only presets wrote these
        paths, and the manifest has no hash for them. A file is an unmodified
        generated command only if rendering it again gives the same bytes. The
        render runs against this project, so it sees the same interpreter and
        trusted integrations, and it keeps the output in memory.
        """
        from ...agents import CommandRegistrar
        from ...file_helper import FileHelper
        from ...presets import PresetManager, PresetResolver

        root, key = manifest.project_root, self.key
        command_dir = self.registrar_config["dir"]
        untracked = {}
        for template in self.list_command_templates():
            rel = f"{command_dir}/{self.command_filename(template.stem)}"
            if rel not in manifest.files and ((root / rel).exists() or (root / rel).is_symlink()):
                untracked[rel] = f"speckit.{template.stem}"
        if not untracked:
            return []
        rendered: dict[str, str] = {}

        class Capture(CommandRegistrar):
            def __init__(self, project_root: Path, **kwargs: Any) -> None:
                super().__init__(project_root, **kwargs)
                self.AGENT_CONFIGS = {key: self.AGENT_CONFIGS[key]}

            def _write_registered_output(self, dest_file: Path, content: str, *args: Any, **kwargs: Any) -> None:
                rendered[Path(dest_file).name] = content

        class Preview(PresetManager):
            def _command_registrar(self) -> CommandRegistrar:
                return Capture(self.project_root, include_generic=False)

            def _merge_pack_registered_commands(self, *args: Any) -> None:
                pass

            def _merge_extension_registered_commands(self, *args: Any) -> None:
                pass

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                resolver = PresetResolver(root)
                # ponytail: composed commands write a cache file when rendered, so they count as unrecognized.
                names = [
                    name for name in untracked.values()
                    if all(layer["strategy"] == "replace" for layer in resolver.collect_all_layers(name, "command")[:1])
                ]
                Preview(root)._reconcile_composed_commands(names, extra_agents={key})
            except Exception:  # noqa: BLE001, S110 - a file that can't be rendered is unrecognized
                pass

        with FileHelper(root) as files:

            def recognized(rel: str) -> bool:
                try:
                    text = files.read_bytes(rel).decode("utf-8").replace("\r\n", "\n")
                except (OSError, ValueError):  # FileHelperError: links, FIFOs
                    return False
                return text == rendered.get(Path(rel).name)

            return [rel for rel in untracked if not recognized(rel)]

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
        # Parse frontmatter
        lines = content.split('\n')
        if not lines or lines[0].strip() != '---':
            return content

        # Find end of frontmatter
        frontmatter_end = -1
        for i in range(1, len(lines)):
            if lines[i].strip() == '---':
                frontmatter_end = i
                break

        if frontmatter_end == -1:
            return content

        frontmatter_lines = lines[1:frontmatter_end]
        body_lines = lines[frontmatter_end + 1:]

        # 1. Strip 'handoffs' key
        filtered_frontmatter = []
        skip_until_outdent = False
        for line in frontmatter_lines:
            if skip_until_outdent:
                # Skip indented lines under handoffs:
                if line and (line[0] == ' ' or line[0] == '\t'):
                    continue
                else:
                    skip_until_outdent = False

            if line.strip().startswith('handoffs:'):
                skip_until_outdent = True
                continue

            filtered_frontmatter.append(line)

        # 2. Inject 'name' field if missing (using centralized formatter)
        has_name = any(line.strip().startswith('name:') for line in filtered_frontmatter)
        if not has_name:
            # Use centralized formatter to ensure consistent hyphenated format
            cmd_name = format_forge_command_name(template_name)
            filtered_frontmatter.insert(0, f'name: {cmd_name}')

        # Reconstruct content
        result = ['---'] + filtered_frontmatter + ['---'] + body_lines
        return '\n'.join(result)
