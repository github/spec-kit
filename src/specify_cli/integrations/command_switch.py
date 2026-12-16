"""The ``specify integration switch`` command."""
from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.markup import escape

from .._console import console
from .._file_handles import file_identity as _file_identity, real_path as _real_path
from ..file_helper import FileHelper, SymlinkDeniedError
from ..integration_runtime import invoke_prefix_for_integration as _invoke_prefix_for_integration, invoke_separator_for_integration as _invoke_separator_for_integration
from ..integration_state import (
    dedupe_integration_keys as _dedupe_integration_keys,
    default_integration_key as _default_integration_key,
    installed_integration_keys as _installed_integration_keys,
    integration_settings as _integration_settings,
)
from ._commands import integration_app
from ._lifecycle import external_lifecycle, lifecycle_owns_rollback, lifecycle_success
from ._helpers import _MANIFEST_READ_ERRORS, _SharedTemplateRefreshError, _clear_init_options_for_integration, _cli_error_detail, _cli_phase_label, _get_speckit_version, _preflight_setup_or_exit, _read_integration_json, _register_extensions_for_agent, _register_presets_for_agent, _remove_integration_json, _resync_manifest_after_registration, _resolve_integration_options, _resolve_script_type, _set_default_integration, _set_default_integration_or_exit, _snapshot_manifest_before_registration, _unregister_extensions_for_agent, _unregister_presets_for_agent, _write_integration_json


def _missing_required_options(integration, parsed_options) -> list[str]:
    """Return the integration's required options that are absent or blank."""
    parsed = parsed_options or {}
    missing = []
    for option in integration.options():
        value = parsed.get(option.name.lstrip("-").replace("-", "_"))
        if option.required and (value is None or (isinstance(value, str) and not value.strip())):
            missing.append(option.name)
    return missing


def _setup_output_matcher(
    integration, project_root, parsed_options, raw_options, *, script_type=None, events=None
):
    """Return a predicate for the project paths ``setup()`` writes to.

    Queries ``integration.planned_setup_outputs()``, the event files
    ``setup()`` rewrites for *events* (``planned_event_outputs()``) and the
    files enabled presets and extensions register for the target afterwards
    (``PresetManager.planned_register_agent_outputs()``,
    ``ExtensionManager.planned_register_agent_outputs()``), and
    matches any project path whose real path equals a planned file's real
    path or that refers to the same existing file (device and inode), so
    symlinks (including through not-yet-created ``..`` components), hard
    links and case-insensitive spellings that ``setup()`` would write
    through match too. Registration follows leaf symlinks only for
    companion prompts and composed files. Other registration writers
    replace or reject the link, so match the directory entry itself.

    Files ``setup()`` merges into in place keep their
    other content, so they match only by device and inode (a file linked to
    one): the integration's own merges (``planned_setup_merge_outputs()``,
    Copilot's ``.vscode/settings.json``), the native event config
    (``planned_event_merge_outputs()``) and, with no target events, that
    config when it still holds Spec Kit hooks to strip
    (``planned_event_cleanup_outputs()``).
    """
    from ..events import (
        planned_event_cleanup_outputs,
        planned_event_merge_outputs,
        planned_event_outputs,
    )
    from ..extensions import ExtensionManager
    from ..presets import PresetManager

    opts = {"raw_options": raw_options}
    if script_type is not None:
        opts["script_type"] = script_type
    raw_planned = list(
        integration.planned_setup_outputs(
            project_root,
            parsed_options=parsed_options,
            **opts,
        )
    )
    raw_planned.extend(planned_event_outputs(integration, events or {}))
    skills_mode = integration.is_skills_mode(parsed_options, project_root)
    replacements: list[Path] = []
    for manager in (PresetManager(project_root), ExtensionManager(project_root)):
        for item in manager.planned_register_agent_outputs(
            integration.key, skills_mode=skills_mode
        ):
            path = project_root / item
            if path.parent.name == ".composed" or path.is_relative_to(project_root / ".github/prompts"):
                raw_planned.append(item)
            else:
                replacements.append(path)
    entries = {_entry_path_key(path) for path in replacements}

    planned = [_real_path(project_root / Path(item)) for item in raw_planned]
    paths = {os.path.normcase(path) for path in planned}
    merged = [
        _real_path(project_root / item)
        for item in [
            *integration.planned_setup_merge_outputs(
                project_root, parsed_options=parsed_options, **opts
            ),
            *planned_event_merge_outputs(integration, events or {}),
            *planned_event_cleanup_outputs(integration, project_root, events or {}),
        ]
    ]
    identities = {_file_identity(path) for path in [*planned, *merged]}
    identities.update(_file_identity(path, follow_symlinks=False) for path in replacements)
    identities.discard(None)

    def writes(rel: str) -> bool:
        path = _real_path(project_root / rel)
        return (
            os.path.normcase(path) in paths
            or _file_identity(path) in identities
            or _entry_path_key(project_root / rel) in entries
        )

    return writes


def _setup_output_matcher_or_exit(
    target, integration, project_root, parsed_options, raw_options, *, script_type=None, events=None
):
    """Build ``_setup_output_matcher`` or abort before teardown on planning errors."""
    try:
        return _setup_output_matcher(
            integration,
            project_root,
            parsed_options,
            raw_options,
            script_type=script_type,
            events=events,
        )
    except (ValueError, OSError) as exc:
        console.print(
            f"[red]Error:[/red] Cannot determine setup outputs for '{escape(target)}': "
            f"{escape(_cli_error_detail(exc))}"
        )
        console.print(
            "Use [cyan]--force[/cyan] to skip this check. No files were changed."
        )
        raise typer.Exit(1) from exc


def _entry_path_key(path: Path) -> str:
    """Return a key for *path*'s directory entry: real parent plus unresolved leaf."""
    return os.path.normcase(os.path.join(_real_path(path.parent), path.name))


def _names_a_preset(source: object, pack_ids: set[str]) -> bool:
    """Return True for a skill ``metadata.source`` that an installed preset wrote.

    ``_register_skills()`` writes ``preset:<id>`` (or ``override:<command>``),
    ``render_skill_command()`` writes ``<id>:<file>``.
    """
    if not isinstance(source, str):
        return False
    prefix, _, rest = source.partition(":")
    return (
        prefix == "override"
        or (prefix == "preset" and rest in pack_ids)
        or (prefix in pack_ids and bool(rest))
    )


def _unlink_loses_no_user_content(path: Path, pack_ids: set[str]) -> bool:
    """Return True when unlinking *path* removes only preset output or a link.

    Preset cleanup unlinks native preset skills without reading them, so a
    file the user replaced would be deleted. Exempt a regular file only while
    its ``SKILL.md`` frontmatter still names an installed preset as its
    ``metadata.source`` (the ownership test cleanup applies to shared preset
    skills). Command files carry no such marker, so they keep the guard.
    Unlinking a leaf symlink, or a path that is already gone, loses nothing.
    """
    from ..agents import CommandRegistrar

    try:
        with FileHelper(path.parent) as files:
            content = files.read_text(path.name)
    except (SymlinkDeniedError, FileNotFoundError):
        return True
    except (OSError, ValueError):
        return False
    frontmatter, _ = CommandRegistrar.parse_frontmatter(content)
    metadata = frontmatter.get("metadata")
    return _names_a_preset(
        metadata.get("source") if isinstance(metadata, dict) else None, pack_ids
    )


def _preset_removed_paths(project_root: Path, agent_key: str) -> set[str]:
    """Return directory-entry keys preset cleanup for *agent_key* unlinks without losing user content."""
    from ..presets import PresetManager

    try:
        manager = PresetManager(project_root)
        planned = manager.planned_unregister_agent_artifacts(agent_key)
        pack_ids = set(manager.registry.list())
    except Exception:
        # The cleanup itself is best-effort (_unregister_presets_for_agent);
        # if its plan fails, exempt nothing.
        return set()
    return {
        _entry_path_key(path)
        for path in planned
        if _unlink_loses_no_user_content(path, pack_ids)
    }


def _exit_if_setup_overwrites_modified(
    target, target_writes, manifest, project_root, removed_paths=frozenset()
) -> None:
    """Refuse before teardown when target setup would overwrite a modified file."""
    overwritten = [
        rel for rel in manifest.check_modified()
        if target_writes(rel)
        and _entry_path_key(project_root / rel) not in removed_paths
    ]
    if overwritten:
        console.print(
            f"[red]Error:[/red] Switching to '{escape(target)}' would overwrite "
            "modified files in its output directory:"
        )
        for rel in overwritten:
            console.print(f"    {escape(rel)}")
        console.print("Use [cyan]--force[/cyan] to overwrite them. No files were changed.")
        raise typer.Exit(1)


@integration_app.command("switch")
@external_lifecycle("switch")
def integration_switch(
    target: str = typer.Argument(help="Integration key to switch to"),
    script: str | None = typer.Option(None, "--script", help="Script type: sh, ps, or py (default: from init-options.json or platform default)"),
    force: bool = typer.Option(False, "--force", help="Force removal of modified files during uninstall of the previous integration and allow overwriting modified tracked files in the target's output; also overwrite modified or unowned extension resource copies when the target's skills are rendered"),
    refresh_shared_infra: bool = typer.Option(False, "--refresh-shared-infra", help="Overwrite customized shared scripts, templates, and .specify/.gitignore, including when the target is already the default"),
    integration_options: str | None = typer.Option(None, "--integration-options", help='Options for the target integration'),
    trust_integration: bool = typer.Option(False, "--trust-integration", help="Authorize executing a reviewed external integration package without prompting"),
):
    """Switch from the current integration to a different one."""
    from . import INTEGRATION_REGISTRY, get_integration
    from .manifest import IntegrationManifest
    from .. import _print_cli_warning, _require_specify_project, _install_shared_infra_or_exit

    project_root = _require_specify_project()
    target_integration = get_integration(target)
    if target_integration is None:
        console.print(f"[red]Error:[/red] Unknown integration '{target}'")
        available = ", ".join(sorted(INTEGRATION_REGISTRY.keys()))
        console.print(f"Available integrations: {available}")
        raise typer.Exit(1)

    current = _read_integration_json(project_root)
    installed_keys = _installed_integration_keys(current)
    installed_key = _default_integration_key(current)

    if installed_key == target:
        if integration_options is not None:
            console.print(
                "[red]Error:[/red] --integration-options cannot be used when switching "
                "to an already installed integration."
            )
            console.print(
                f"Run [cyan]specify integration upgrade {target} --integration-options ...[/cyan] "
                "to update managed files/options."
            )
            raise typer.Exit(1)
        if force or refresh_shared_infra:
            raw_options, parsed_options = _resolve_integration_options(
                target_integration, current, target, None
            )
            _set_default_integration_or_exit(
                project_root,
                current,
                target,
                target_integration,
                installed_keys,
                raw_options=raw_options,
                parsed_options=parsed_options,
                refresh_templates_force=True,
            )
            console.print(
                f"\n[green]✓[/green] Default integration remains [bold]{target}[/bold]; "
                "shared infrastructure refreshed."
            )
            raise typer.Exit(0)
        console.print(f"[yellow]Integration '{target}' is already the default integration. Nothing to switch.[/yellow]")
        raise typer.Exit(0)

    if target in installed_keys:
        if integration_options is not None:
            console.print(
                "[red]Error:[/red] --integration-options cannot be used when switching "
                "to an already installed integration."
            )
            console.print(
                f"Run [cyan]specify integration upgrade {target} --integration-options ...[/cyan] "
                f"to update managed files/options, then [cyan]specify integration use {target}[/cyan]."
            )
            raise typer.Exit(1)
        raw_options, parsed_options = _resolve_integration_options(
            target_integration, current, target, None
        )
        _set_default_integration_or_exit(
            project_root,
            current,
            target,
            target_integration,
            installed_keys,
            raw_options=raw_options,
            parsed_options=parsed_options,
            refresh_templates_force=force or refresh_shared_infra,
        )
        manifest, unmodified_files = _snapshot_manifest_before_registration(project_root, target)
        _register_extensions_for_agent(
            project_root,
            target,
            overwrite_modified=force,
            continuing=(
                "The integration switch succeeded, but installed extensions may "
                "need re-registration."
            ),
        )
        _register_presets_for_agent(
            project_root,
            target,
            continuing=(
                "The integration switch succeeded, but installed presets may "
                "need re-registration."
            ),
        )
        if manifest is not None:
            _resync_manifest_after_registration(
                manifest,
                target,
                unmodified_files=unmodified_files,
                continuing="The integration switch succeeded, but its manifest hashes may be stale.",
            )
        lifecycle_success(f"\n[green]✓[/green] Default integration set to [bold]{target}[/bold].")
        raise typer.Exit(0)

    selected_script = _resolve_script_type(project_root, script)

    # Resolve and validate target options before uninstalling the current
    # integration. Invalid options must not leave the project partially
    # switched with the previous integration already removed.
    target_raw_options, target_parsed_options = _resolve_integration_options(
        target_integration, current, target, integration_options
    )
    target_integration.is_skills_mode(target_parsed_options, project_root)
    # Required options are otherwise only enforced by setup(), which runs
    # after Phase 1 has already removed the current integration.
    missing_options = _missing_required_options(target_integration, target_parsed_options)
    if missing_options:
        console.print(
            f"[red]Error:[/red] Integration '{escape(target)}' requires "
            f"{', '.join(missing_options)} in --integration-options."
        )
        console.print("No files were changed.")
        raise typer.Exit(1)
    _preflight_setup_or_exit(
        target_integration,
        project_root,
        target_parsed_options,
        selected_script,
        "switch to",
    )

    # Resolve the target's events once, before teardown, so the overwrite
    # guard sees the event files setup() will rewrite (.specify/events.py).
    from ..events import resolve_events
    events_map = resolve_events(
        target_integration.key,
        target_integration.config,
        project_root,
        target_parsed_options,
    )

    # Phase 1: Uninstall current integration (if any)
    if installed_key:
        current_integration = get_integration(installed_key)
        manifest_path = project_root / ".specify" / "integrations" / f"{installed_key}.manifest.json"

        if current_integration and manifest_path.exists():
            console.print(f"Uninstalling current integration: [cyan]{installed_key}[/cyan]")
            try:
                old_manifest = IntegrationManifest.load(installed_key, project_root)
            except _MANIFEST_READ_ERRORS as exc:
                console.print(f"[red]Error:[/red] Could not read integration manifest for '{installed_key}': {manifest_path}")
                console.print(f"[dim]{exc}[/dim]")
                console.print(
                    f"To recover, delete the unreadable manifest at {manifest_path}, "
                    f"run [cyan]specify integration uninstall {installed_key}[/cyan], then retry."
                )
                raise typer.Exit(1)
            # Teardown keeps modified files, but target setup then writes its
            # command files, possibly at the same paths (Antigravity and Codex
            # both use .agents/skills; generic writes wherever --commands-dir
            # points). Refuse before removing anything when a modified file is
            # where the target writes, unless --force. Preset overrides for the
            # old agent count as modified (the manifest keeps the core hashes)
            # but are removed after teardown either way, so exact paths preset
            # cleanup will unlink don't count while they still hold preset
            # output. The target's event files and the preset and extension
            # commands registered for it after setup count too.
            if not force:
                _exit_if_setup_overwrites_modified(
                    target,
                    _setup_output_matcher_or_exit(
                        target,
                        target_integration,
                        project_root,
                        target_parsed_options,
                        target_raw_options,
                        script_type=selected_script,
                        events=events_map,
                    ),
                    old_manifest,
                    project_root,
                    _preset_removed_paths(project_root, installed_key),
                )
            removed, skipped = current_integration.teardown(
                project_root, old_manifest, force=force,
            )
            if removed:
                console.print(f"  Removed {len(removed)} file(s)")
            if skipped:
                console.print(f"  [yellow]⚠[/yellow]  {len(skipped)} modified file(s) preserved")
        elif not current_integration and manifest_path.exists():
            # Integration removed from registry but manifest exists — use manifest-only uninstall
            console.print(f"Uninstalling unknown integration '{installed_key}' via manifest")
            try:
                old_manifest = IntegrationManifest.load(installed_key, project_root)
                if not force:
                    _exit_if_setup_overwrites_modified(
                        target,
                        _setup_output_matcher_or_exit(
                            target,
                            target_integration,
                            project_root,
                            target_parsed_options,
                            target_raw_options,
                            script_type=selected_script,
                            events=events_map,
                        ),
                        old_manifest,
                        project_root,
                        _preset_removed_paths(project_root, installed_key),
                    )
                removed, skipped = old_manifest.uninstall(project_root, force=force)
                if removed:
                    console.print(f"  Removed {len(removed)} file(s)")
                if skipped:
                    console.print(f"  [yellow]⚠[/yellow]  {len(skipped)} modified file(s) preserved")
            except _MANIFEST_READ_ERRORS as exc:
                console.print(f"[yellow]Warning:[/yellow] Could not read manifest for '{installed_key}': {exc}")
        else:
            console.print(f"[red]Error:[/red] Integration '{installed_key}' is installed but has no manifest.")
            console.print(
                f"Run [cyan]specify integration uninstall {installed_key}[/cyan] to clear metadata, "
                f"then retry [cyan]specify integration switch {target}[/cyan]."
            )
            raise typer.Exit(1)

        # Unregister extension commands for the old agent so they don't
        # remain as orphans in the old agent's directory.
        _unregister_extensions_for_agent(
            project_root,
            installed_key,
            preserve_modified=not force,
            continuing="Continuing with integration switch; old extension artifacts may need manual cleanup.",
        )

        # Unregister preset commands/skills for the old agent for the same
        # reason: without this, a preset's command overrides (including
        # custom preset commands) and skill mirrors rendered for
        # installed_key would remain orphaned in its directory once a
        # different, possibly not-yet-installed integration becomes active
        # (#2948). Scoped strictly to installed_key; other agents' files,
        # tracking, and the preset packs themselves are untouched.
        _unregister_presets_for_agent(
            project_root,
            installed_key,
            continuing="Continuing with integration switch; old preset artifacts may need manual cleanup.",
        )

        # Clear metadata so a failed Phase 2 doesn't leave stale references
        installed_keys = [installed for installed in installed_keys if installed != installed_key]
        _clear_init_options_for_integration(project_root, installed_key)
        if installed_keys:
            fallback_key = installed_keys[0]
            fallback_integration = get_integration(fallback_key)
            if fallback_integration is not None:
                (
                    fallback_raw_options,
                    fallback_parsed_options,
                ) = _resolve_integration_options(
                    fallback_integration, current, fallback_key, None
                )
                _set_default_integration_or_exit(
                    project_root,
                    current,
                    fallback_key,
                    fallback_integration,
                    installed_keys,
                    raw_options=fallback_raw_options,
                    parsed_options=fallback_parsed_options,
                )
            else:
                _write_integration_json(
                    project_root, fallback_key, installed_keys, _integration_settings(current)
                )
        else:
            _remove_integration_json(project_root)
        current = _read_integration_json(project_root)

    # Refresh shared infrastructure to the current CLI version. Switching
    # integrations is exactly when stale vendored shared scripts (e.g.
    # update-agent-context.sh that pre-dates the target integration's
    # supported-agent list) would silently break the new integration.
    #
    # Use refresh_managed=True so only files that match their previously
    # recorded hash are overwritten — user customizations are detected via
    # hash divergence and preserved with a warning. Pass
    # --refresh-shared-infra to overwrite customizations as well. See #2293.
    _install_shared_infra_or_exit(
        project_root,
        selected_script,
        force=refresh_shared_infra,
        refresh_managed=True,
        invoke_separator=_invoke_separator_for_integration(
            target_integration, current, target, target_parsed_options,
            project_root=project_root,
        ),
        invoke_prefix=_invoke_prefix_for_integration(
            target_integration, target, target_parsed_options, project_root
        ),
        refresh_hint=(
            "To overwrite customizations, re-run with "
            "[cyan]specify integration switch ... --refresh-shared-infra[/cyan]."
        ),
    )
    if os.name != "nt":
        from .. import ensure_executable_scripts
        ensure_executable_scripts(project_root)

    # Phase 2: Install target integration
    console.print(f"Installing integration: [cyan]{target}[/cyan]")
    manifest = IntegrationManifest(
        target_integration.key, project_root, version=_get_speckit_version()
    )

    try:
        target_integration.setup(
            project_root, manifest,
            parsed_options=target_parsed_options,
            script_type=selected_script,
            raw_options=target_raw_options,
            events=events_map,
        )
        manifest.save()
        _set_default_integration(
            project_root,
            current,
            target_integration.key,
            target_integration,
            _dedupe_integration_keys([*installed_keys, target_integration.key]),
            script_type=selected_script,
            raw_options=target_raw_options,
            parsed_options=target_parsed_options,
        )

    except Exception as exc:
        if not lifecycle_owns_rollback():
            try:
                target_integration.teardown(project_root, manifest, force=True)
            except Exception as rollback_err:
                # Suppress so the original setup error remains the primary failure
                _print_cli_warning(
                    "rollback",
                    "integration",
                    target,
                    rollback_err,
                    continuing="The original switch failure is still the primary error.",
                )
            if installed_keys:
                fallback_key = installed_keys[0]
                fallback_integration = get_integration(fallback_key)
                if fallback_integration is not None:
                    raw_options, parsed_options = _resolve_integration_options(
                        fallback_integration, current, fallback_key, None
                    )
                    try:
                        _set_default_integration(
                            project_root,
                            current,
                            fallback_key,
                            fallback_integration,
                            installed_keys,
                            raw_options=raw_options,
                            parsed_options=parsed_options,
                        )
                    except _SharedTemplateRefreshError as restore_err:
                        console.print(
                            f"[yellow]Warning:[/yellow] Failed to restore default "
                            f"integration '{fallback_key}': {restore_err}"
                        )
                    else:
                        # Under active-only registration the fallback may never
                        # have received any extension/preset artifacts (it was
                        # installed while another integration was active), and
                        # Phase 1 already unregistered the outgoing agent's
                        # artifacts. Rescaffold so the restored default is
                        # actually usable. Both helpers are best-effort and
                        # cannot raise past this point.
                        fallback_manifest, unmodified_files = _snapshot_manifest_before_registration(
                            project_root, fallback_key
                        )
                        _register_extensions_for_agent(
                            project_root,
                            fallback_key,
                            continuing="The switch was rolled back; installed extensions may need re-registration.",
                        )
                        _register_presets_for_agent(
                            project_root,
                            fallback_key,
                            continuing="The switch was rolled back; installed presets may need re-registration.",
                        )
                        if fallback_manifest is not None:
                            _resync_manifest_after_registration(
                                fallback_manifest,
                                fallback_key,
                                unmodified_files=unmodified_files,
                                continuing="The switch was rolled back, but its manifest hashes may be stale.",
                            )
                else:
                    _write_integration_json(
                        project_root, fallback_key, installed_keys, _integration_settings(current)
                    )
            else:
                _remove_integration_json(project_root)
        console.print(
            f"[red]Error:[/red] Failed to {_cli_phase_label('install', 'integration', target)} "
            f"during switch: {_cli_error_detail(exc)}"
        )
        raise typer.Exit(1)

    # Re-register extension commands for the new agent so previously-installed
    # extensions are available in it. Done after the try/except (the switch has
    # committed) so this best-effort step can never trigger the rollback above.
    _register_extensions_for_agent(
        project_root,
        target,
        overwrite_modified=force,
        continuing="The integration switch succeeded, but installed extensions may need re-registration.",
    )
    _register_presets_for_agent(
        project_root,
        target,
        continuing="The integration switch succeeded, but installed presets may need re-registration.",
    )

    # The manifest was saved right before registration, so every tracked
    # file is unmodified; passing them all keeps recovered markers on files
    # registration didn't change.
    _resync_manifest_after_registration(
        manifest,
        target,
        unmodified_files=set(manifest.files),
        continuing="The integration switch succeeded, but its manifest hashes may be stale.",
    )

    name = (target_integration.config or {}).get("name", target)
    lifecycle_success(f"\n[green]✓[/green] Switched to integration '{escape(str(name))}'")
