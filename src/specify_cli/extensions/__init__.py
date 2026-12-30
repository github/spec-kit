"""
Extension Manager for Spec Kit

Handles installation, removal, and management of Spec Kit extensions.
Extensions are modular packages that add commands and functionality to spec-kit
without bloating the core framework.

CLI handlers live in ``command_*.py`` modules, registered through
``_commands.py``. Command-private phases use ``_command_<name>_*.py``;
nested catalog handlers live under ``catalog/``.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO, Callable, Dict, Iterable, List, Optional, Set

import pathspec
import yaml
from packaging import version as pkg_version
from packaging.specifiers import InvalidSpecifier, SpecifierSet

from .._assets import _locate_core_pack, _repo_root
from .._download_security import (
    archive_format_from_name,
    archive_suffix,
    MAX_JSON_CATALOG_BYTES,
    build_safe_download_path,
    detect_archive_format,
    is_https_or_localhost_http,
    read_response_limited,
    safe_extract_archive,
)
from .._init_options import is_ai_skills_enabled
from .._install_ignore import load_install_ignore
from .._invocation_style import is_dollar_skills_agent, is_slash_skills_agent
from .._utils import dump_frontmatter, relative_extension_path_violation, version_satisfies
from ..catalogs import CatalogEntry as BaseCatalogEntry
from ..catalogs import CatalogStackBase
from ..integration_state import (
    INTEGRATION_STATE_SCHEMA,
    default_integration_key,
    integration_setting,
    try_read_integration_json,
)
from ..integrations._registration import project_registration
from ..shared_infra import verify_archive_sha256

_FALLBACK_CORE_COMMAND_NAMES = frozenset(
    {
        "analyze",
        "checklist",
        "clarify",
        "constitution",
        "converge",
        "implement",
        "plan",
        "specify",
        "tasks",
    }
)
EXTENSION_COMMAND_NAME_PATTERN = re.compile(r"^speckit\.([a-z0-9-]+)\.([a-z0-9-]+)$")

# Naming pattern for provides.templates / provides.scripts entries. Unlike
# commands, these are not namespaced (they aren't invoked via a command
# name), so they follow the same plain slug pattern as extension.id.
VALID_EXTENSION_ARTIFACT_NAME_PATTERN = re.compile(r"^[a-z0-9-]+$")

VALID_SCRIPT_RUNTIMES = frozenset({"bash", "powershell", "python"})

VALID_EFFECTS = frozenset({"read-only", "read-write"})

DEFAULT_HOOK_PRIORITY = 10

REINSTALL_COMMAND = "uv tool install specify-cli --force --from git+https://github.com/github/spec-kit.git"


def _load_core_command_names() -> frozenset[str]:
    """Discover bundled core command names from the packaged templates.

    Prefer the wheel-time ``core_pack`` bundle when present, and fall back to
    the source checkout when running from the repository. If neither is
    available, use the baked-in fallback set so validation still works.

    Path resolution is delegated to the canonical ``_assets`` resolvers
    (``_locate_core_pack`` / ``_repo_root``) — the same ones the presets and
    bundle loaders use — rather than bespoke ``Path(__file__)`` arithmetic.
    Hand-counted ``.parent`` chains silently broke discovery once already: the
    #3014 move of this module from ``specify_cli/extensions.py`` to
    ``specify_cli/extensions/__init__.py`` pushed the file one directory deeper
    without updating the counts, so both candidates resolved to non-existent
    paths and every call fell through to the fallback (#3274). The shared
    resolvers are anchored to the package root, so discovery survives future
    module moves.
    """
    core_pack = _locate_core_pack()
    candidate_dirs = [
        # Wheel install: force-include maps templates/commands → core_pack/commands.
        core_pack / "commands" if core_pack is not None else None,
        # Source checkout / editable install: repo-root templates/commands.
        _repo_root() / "templates" / "commands",
    ]

    for commands_dir in candidate_dirs:
        if commands_dir is None or not commands_dir.is_dir():
            continue

        command_names = {
            command_file.stem
            for command_file in commands_dir.iterdir()
            if command_file.is_file() and command_file.suffix == ".md"
        }
        if command_names:
            return frozenset(command_names)

    return _FALLBACK_CORE_COMMAND_NAMES


CORE_COMMAND_NAMES = _load_core_command_names()


def _fsync_fd(fd: int) -> None:
    """Sync a file descriptor, raising on real storage errors."""
    try:
        os.fsync(fd)
    except AttributeError:
        return
    except NotImplementedError:
        return
    except OSError as exc:
        if exc.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.EBADF}:
            return
        raise


def _fsync_directory(path: Path) -> None:
    """Sync a directory when the platform supports it."""
    if not path.exists():
        return
    if os.name == "nt":
        return
    try:
        dir_fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except (AttributeError, NotImplementedError):
        return
    except OSError as exc:
        if exc.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.EBADF}:
            return
        try:
            dir_fd = os.open(str(path), os.O_RDONLY)
        except (AttributeError, NotImplementedError):
            return
        except OSError as exc2:
            if exc2.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.EBADF}:
                return
            raise
    try:
        _fsync_fd(dir_fd)
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            # Cleanup after an fsync failure should not mask the original error.
            pass


class ExtensionError(Exception):
    """Base exception for extension-related errors."""

    pass


class ValidationError(ExtensionError):
    """Raised when extension manifest validation fails."""

    pass


class CompatibilityError(ExtensionError):
    """Raised when extension is incompatible with current environment."""

    pass


def normalize_priority(value: Any, default: int = DEFAULT_HOOK_PRIORITY) -> int:
    """Normalize a stored priority value for sorting and display.

    Corrupted registry data may contain missing, non-numeric, non-positive, or
    boolean values. In those cases, fall back to the default priority.

    Args:
        value: Priority value to normalize (may be int, str, None, etc.)
        default: Default priority to use for invalid values

    Returns:
        Normalized priority as positive integer (>= 1)
    """
    if isinstance(value, bool):
        return default
    try:
        priority = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return priority if priority >= 1 else default


def coerce_hook_entries(hook_config: Any) -> List[Any]:
    """Return a hook event's config as a list of entries.

    A hook event may be declared as a single mapping or a list of mappings.
    Both shapes are normalized to a list so callers can iterate uniformly.
    """
    return hook_config if isinstance(hook_config, list) else [hook_config]


@dataclass
class CatalogEntry(BaseCatalogEntry):
    """Represents a single catalog entry in the catalog stack."""


class ExtensionManifest:
    """Represents and validates an extension manifest (extension.yml)."""

    SCHEMA_VERSION = "1.0"
    REQUIRED_FIELDS = ["schema_version", "extension", "requires", "provides"]

    def __init__(self, manifest_path: Path):
        """Load and validate extension manifest.

        Args:
            manifest_path: Path to extension.yml file

        Raises:
            ValidationError: If manifest is invalid
        """
        self.path = manifest_path
        self.warnings: List[str] = []
        self.data = self._load_yaml(manifest_path)
        self._validate()

    def _load_yaml(self, path: Path) -> dict:
        """Load YAML file safely."""
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ValidationError(f"Invalid YAML in {path}: {e}")
        except FileNotFoundError:
            raise ValidationError(f"Manifest not found: {path}")
        except UnicodeDecodeError as e:
            raise ValidationError(
                f"Manifest is not valid UTF-8: {path} ({e.reason} at byte {e.start})"
            )
        except OSError as e:
            raise ValidationError(f"Could not read manifest {path}: {e}")
        if not isinstance(data, dict):
            raise ValidationError(
                f"Manifest must be a YAML mapping, got {type(data).__name__}: {path}"
            )
        return data

    def _validate(self):
        """Validate manifest structure and required fields."""
        # Check required top-level fields
        for field in self.REQUIRED_FIELDS:
            if field not in self.data:
                raise ValidationError(f"Missing required field: {field}")

        # Validate schema version
        if self.data["schema_version"] != self.SCHEMA_VERSION:
            raise ValidationError(
                f"Unsupported schema version: {self.data['schema_version']} "
                f"(expected {self.SCHEMA_VERSION})"
            )

        # The REQUIRED_FIELDS loop above only checks key PRESENCE, so a section
        # that is written but left empty (``provides:`` -> None) or given the
        # wrong shape (``provides: []``) passes it and then fails on first use:
        # ``field not in None`` raises TypeError and ``None.get(...)`` raises
        # AttributeError. Neither is a ValidationError, so both escape the
        # callers that already handle malformed manifests -- list_installed()'s
        # "Corrupted extension" fallback catches ValidationError only, so one bad
        # extension made ``specify extension list`` exit 1 with a raw
        # AttributeError instead of listing the rest. Guard each required
        # section's shape, mirroring the nested guards below ("Invalid
        # provides.commands: expected a list", "Invalid hooks: expected a
        # mapping") and _load_yaml's document-root check.

        # Validate extension metadata
        ext = self.data["extension"]
        if not isinstance(ext, dict):
            raise ValidationError(
                f"Invalid extension: expected a mapping, got {type(ext).__name__}"
            )
        # Check presence AND type: the format/version checks below feed these
        # values straight to ``re.match`` and ``packaging.Version``, both of
        # which raise a bare TypeError on a non-string. YAML makes that an easy
        # authoring slip -- unquoted ``version: 1.0`` parses as a float and
        # ``id: 2`` as an int -- and TypeError is not a ValidationError, so it
        # escapes every caller that already handles a malformed manifest (see
        # list_installed()'s "Corrupted extension" fallback, which catches
        # ValidationError only, making one bad extension exit ``specify
        # extension list`` with a raw traceback and hide the healthy ones).
        # Mirrors the sibling IntegrationDescriptor, which already type-checks
        # the same four fields.
        for field in ["id", "name", "version", "description"]:
            if field not in ext:
                raise ValidationError(f"Missing extension.{field}")
            if not isinstance(ext[field], str):
                raise ValidationError(
                    f"Invalid extension.{field}: expected a string, "
                    f"got {type(ext[field]).__name__}"
                )

        # Validate extension ID format
        if not re.fullmatch(r"[a-z0-9-]+", ext["id"]):
            raise ValidationError(
                f"Invalid extension ID '{ext['id']}': "
                "must be lowercase alphanumeric with hyphens only"
            )

        # Validate semantic version
        try:
            pkg_version.Version(ext["version"])
        except pkg_version.InvalidVersion:
            raise ValidationError(f"Invalid version: {ext['version']}")

        # Validate optional category field (free-form string)
        if "category" in ext:
            if not isinstance(ext["category"], str) or not ext["category"].strip():
                raise ValidationError(
                    "Invalid extension.category: must be a non-empty string"
                )

        # Validate optional effect field
        if "effect" in ext:
            if not isinstance(ext["effect"], str) or ext["effect"] not in VALID_EFFECTS:
                raise ValidationError(
                    f"Invalid extension.effect '{ext.get('effect')}': "
                    f"must be one of {sorted(VALID_EFFECTS)}"
                )

        # Validate requires section
        requires = self.data["requires"]
        if not isinstance(requires, dict):
            raise ValidationError(
                f"Invalid requires: expected a mapping, got {type(requires).__name__}"
            )
        if "speckit_version" not in requires:
            raise ValidationError("Missing requires.speckit_version")
        # Presence alone is not enough: check_compatibility() feeds this value to
        # ``SpecifierSet(required)``, guarded only by ``except InvalidSpecifier``,
        # which a non-string escapes two different ways. A float/int/bool/None
        # raises TypeError from the constructor, while a list or dict is an
        # *iterable*, so SpecifierSet accepts it and the failure surfaces much
        # later as ``AttributeError: 'str' object has no attribute 'filter'`` from
        # inside .contains(). Neither is a CompatibilityError, so both bypass the
        # CLI's "Compatibility Error" handler and exit 1 with a raw traceback
        # naming no field. An unquoted ``speckit_version: 1.0`` is an easy YAML
        # slip. Mirrors the sibling IntegrationDescriptor, which already requires
        # a non-empty string here.
        if (
            not isinstance(requires["speckit_version"], str)
            or not requires["speckit_version"].strip()
        ):
            raise ValidationError(
                "Invalid requires.speckit_version: expected a non-empty string, "
                f"got {type(requires['speckit_version']).__name__}"
            )

        # Validate provides section
        provides = self.data["provides"]
        if not isinstance(provides, dict):
            raise ValidationError(
                f"Invalid provides: expected a mapping, got {type(provides).__name__}"
            )
        commands = provides.get("commands", [])
        templates = provides.get("templates", [])
        scripts = provides.get("scripts", [])
        hooks = self.data.get("hooks")
        events = self.data.get("events")

        if "commands" in provides and not isinstance(commands, list):
            raise ValidationError("Invalid provides.commands: expected a list")
        if "templates" in provides and not isinstance(templates, list):
            raise ValidationError("Invalid provides.templates: expected a list")
        if "scripts" in provides and not isinstance(scripts, list):
            raise ValidationError("Invalid provides.scripts: expected a list")
        if "hooks" in self.data and not isinstance(hooks, dict):
            raise ValidationError("Invalid hooks: expected a mapping")
        if "events" in self.data:
            from ..events import validate_events
            validate_events(self.data)

        has_commands = bool(commands)
        has_hooks = bool(hooks)
        has_events = bool(events)
        has_templates = bool(templates)
        has_scripts = bool(scripts)

        if not has_commands and not has_hooks and not has_events and not has_templates and not has_scripts:
            raise ValidationError(
                "Extension must provide at least one command, hook, or event "
                "(or a declared template/script)"
            )

        self._validate_provided_artifacts(templates, section="templates", singular="template")
        self._validate_provided_artifacts(scripts, section="scripts", singular="script")

        # Validate hook values (if present).
        # Each event is a single mapping or a list of mappings.
        if hooks:
            for hook_name, hook_config in hooks.items():
                if isinstance(hook_config, list) and not hook_config:
                    raise ValidationError(
                        f"Invalid hook '{hook_name}': list must contain at least one entry"
                    )
                for entry in coerce_hook_entries(hook_config):
                    if not isinstance(entry, dict):
                        raise ValidationError(
                            f"Invalid hook '{hook_name}': "
                            "expected a mapping or list of mappings"
                        )
                    command = entry.get("command")
                    # #5080: same rule as validate_events() in events/__init__.py.
                    # A truthy non-string (e.g. command: [foo]) passed a bare
                    # truthiness check and crashed hook registration mid-install.
                    if not isinstance(command, str) or not command.strip():
                        raise ValidationError(
                            f"Hook '{hook_name}' missing required 'command' string"
                        )
                    if "priority" in entry:
                        priority = entry["priority"]
                        if not isinstance(priority, int) or isinstance(priority, bool):
                            raise ValidationError(
                                f"Hook '{hook_name}' has invalid 'priority': "
                                "must be an integer"
                            )
                        if priority < 1:
                            raise ValidationError(
                                f"Hook '{hook_name}' has invalid 'priority': "
                                "must be >= 1"
                            )

        # Validate commands; track renames so hook references can be rewritten.
        rename_map: Dict[str, str] = {}
        for cmd in commands:
            if not isinstance(cmd, dict):
                raise ValidationError(
                    "Each command entry in 'provides.commands' must be a mapping"
                )
            if "name" not in cmd or "file" not in cmd:
                raise ValidationError("Command missing 'name' or 'file'")
            # The pattern match below would raise a bare TypeError on a
            # non-string name (``name: 2``), escaping the ValidationError
            # contract. The 'file' field needs no check here:
            # relative_extension_path_violation() below already rejects a
            # non-string value.
            if not isinstance(cmd["name"], str):
                raise ValidationError(
                    f"Invalid command name: expected a string, "
                    f"got {type(cmd['name']).__name__}"
                )

            # Validate the 'file' field at manifest-load time using the single
            # shared policy in relative_extension_path_violation(), so manifest
            # validation cannot drift from the runtime registrar guard. This is
            # defense-in-depth: the command/skill/preset readers also contain
            # the resolved path, but rejecting an unsafe value here surfaces a
            # clear error instead of silently skipping the command.
            cmd_file = cmd["file"]
            reason = relative_extension_path_violation(cmd_file)
            if reason:
                label = repr(cmd_file) if isinstance(cmd_file, str) else f"for command '{cmd.get('name')}'"
                raise ValidationError(f"Invalid command 'file' {label}: {reason}")

            # Validate command name format
            if not EXTENSION_COMMAND_NAME_PATTERN.match(cmd["name"]):
                corrected = self._try_correct_command_name(cmd["name"], ext["id"])
                if corrected:
                    self.warnings.append(
                        f"Command name '{cmd['name']}' does not follow the required pattern "
                        f"'speckit.{{extension}}.{{command}}'. Registering as '{corrected}'. "
                        f"The extension author should update the manifest to use this name."
                    )
                    rename_map[cmd["name"]] = corrected
                    cmd["name"] = corrected
                else:
                    raise ValidationError(
                        f"Invalid command name '{cmd['name']}': "
                        "must follow pattern 'speckit.{extension}.{command}'"
                    )

            resources = cmd.get("resources", [])
            if not isinstance(resources, list):
                raise ValidationError(
                    f"Resources for command '{cmd['name']}' must be a list"
                )
            normalized_resources = []
            for resource in resources:
                if not isinstance(resource, str) or not resource.strip():
                    raise ValidationError(
                        f"Resources for command '{cmd['name']}' must be non-empty strings"
                    )
                resource = resource.strip().replace("\\", "/")
                if (
                    resource.startswith(("/", "!"))
                    or PureWindowsPath(resource).drive
                    or ".." in resource.split("/")
                ):
                    raise ValidationError(
                        f"Invalid resource {resource!r} for command '{cmd['name']}': "
                        "must be a relative, non-negated pattern without '..' segments"
                    )
                try:
                    pathspec.GitIgnoreSpec.from_lines([resource])
                except (ValueError, re.error) as e:
                    raise ValidationError(
                        f"Invalid resource pattern {resource!r} for command '{cmd['name']}': {e}"
                    ) from e
                normalized_resources.append(resource)
            cmd["resources"] = normalized_resources

            # Validate alias types; no pattern enforcement on aliases — they are
            # intentionally free-form to preserve community extension compatibility
            # (e.g. 'speckit.verify' short aliases used by existing extensions).
            aliases = cmd.get("aliases")
            if aliases is None:
                cmd["aliases"] = []
                aliases = []
            if not isinstance(aliases, list):
                raise ValidationError(
                    f"Aliases for command '{cmd['name']}' must be a list"
                )
            for alias in aliases:
                if not isinstance(alias, str):
                    raise ValidationError(
                        f"Aliases for command '{cmd['name']}' must be strings"
                    )
                alias_reason = relative_extension_path_violation(alias)
                if alias_reason:
                    raise ValidationError(
                        f"Invalid alias {alias!r} for command "
                        f"'{cmd['name']}': {alias_reason}"
                    )

        # Rewrite any hook command references that pointed at a renamed command or
        # an alias-form ref (ext.cmd → speckit.ext.cmd).  Always emit a warning when
        # the reference is changed so extension authors know to update the manifest.
        for hook_name, hook_data in self.data.get("hooks", {}).items():
            for entry in coerce_hook_entries(hook_data):
                if not isinstance(entry, dict):
                    raise ValidationError(
                        f"Hook '{hook_name}' must be a mapping or list of mappings, "
                        f"got {type(entry).__name__}"
                    )
                command_ref = entry.get("command")
                if not isinstance(command_ref, str):
                    continue
                # Step 1: apply any rename from the auto-correction pass.
                after_rename = rename_map.get(command_ref, command_ref)
                # Step 2: lift alias-form '{ext_id}.cmd' to canonical 'speckit.{ext_id}.cmd'.
                parts = after_rename.split(".")
                if len(parts) == 2 and parts[0] == ext["id"]:
                    final_ref = f"speckit.{ext['id']}.{parts[1]}"
                else:
                    final_ref = after_rename
                if final_ref != command_ref:
                    entry["command"] = final_ref
                    self.warnings.append(
                        f"Hook '{hook_name}' referenced command '{command_ref}'; "
                        f"updated to canonical form '{final_ref}'. "
                        f"The extension author should update the manifest."
                    )

        # C11: apply the same rename + alias-lift canonicalization to event
        # command references. Without this, an event referencing a command
        # that was auto-corrected (e.g. speckit.boot -> speckit.<id>.boot)
        # keeps the obsolete name, dispatch reports no command, and the event
        # silently no-ops.
        events_data = self.data.get("events", {})
        if isinstance(events_data, dict):
            for event_name, event_config in events_data.items():
                if not isinstance(event_config, dict):
                    continue
                command_ref = event_config.get("command")
                if not isinstance(command_ref, str):
                    continue
                after_rename = rename_map.get(command_ref, command_ref)
                parts = after_rename.split(".")
                if len(parts) == 2 and parts[0] == ext["id"]:
                    final_ref = f"speckit.{ext['id']}.{parts[1]}"
                else:
                    final_ref = after_rename
                if final_ref != command_ref:
                    event_config["command"] = final_ref
                    self.warnings.append(
                        f"Event '{event_name}' referenced command '{command_ref}'; "
                        f"updated to canonical form '{final_ref}'. "
                        f"The extension author should update the manifest."
                    )

    @staticmethod
    def _validate_provided_artifacts(entries: List[Any], section: str, singular: str) -> None:
        """Validate provides.templates / provides.scripts entries.

        Mirrors the shape/path-safety checks PresetManifest applies to its
        non-command templates, minus 'type' (the section name already
        distinguishes template vs script) and 'strategy' (extension-provided
        artifacts are always 'replace' -- see the forced-replace resolver
        behavior for extension layers in presets/__init__.py). A present
        'strategy' key is rejected rather than silently ignored, so an author
        who copies a preset-style entry gets a clear error instead of a
        silently-dropped field. Duplicate names within a section are also
        rejected: the resolver returns the first matching entry by name
        (``PresetResolver._extension_manifest_declared_template``), so a
        later duplicate would be silently unreachable while still being
        exposed by ``ExtensionManifest.templates``/``.scripts``.
        """
        seen_names: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValidationError(
                    f"Each entry in 'provides.{section}' must be a mapping"
                )
            if "name" not in entry or "file" not in entry:
                raise ValidationError(f"{singular.capitalize()} missing 'name' or 'file'")

            name = entry["name"]
            if not isinstance(name, str):
                raise ValidationError(
                    f"Invalid {singular} name: expected a string, got {type(name).__name__}"
                )
            if not VALID_EXTENSION_ARTIFACT_NAME_PATTERN.match(name):
                raise ValidationError(
                    f"Invalid {singular} name '{name}': "
                    "must be lowercase alphanumeric with hyphens only"
                )
            if name in seen_names:
                raise ValidationError(
                    f"Duplicate {singular} name '{name}' in 'provides.{section}'"
                )
            seen_names.add(name)

            file_value = entry["file"]
            reason = relative_extension_path_violation(file_value)
            if reason:
                label = repr(file_value) if isinstance(file_value, str) else f"for {singular} '{name}'"
                raise ValidationError(f"Invalid {singular} 'file' {label}: {reason}")

            if "description" in entry and not isinstance(entry["description"], str):
                raise ValidationError(
                    f"Invalid {singular} description for '{name}': expected a string"
                )

            if "strategy" in entry:
                raise ValidationError(
                    f"Invalid {singular} entry '{name}': 'strategy' is not authorable for "
                    "extension-provided artifacts, which always use 'replace' semantics"
                )

            if section == "scripts" and "runtimes" in entry:
                runtimes = entry["runtimes"]
                if not isinstance(runtimes, list) or not all(
                    isinstance(r, str) for r in runtimes
                ):
                    raise ValidationError(
                        f"Invalid runtimes for script '{name}': expected a list of strings"
                    )
                invalid = sorted(set(runtimes) - VALID_SCRIPT_RUNTIMES)
                if invalid:
                    raise ValidationError(
                        f"Invalid runtimes {invalid} for script '{name}': "
                        f"must be one of {sorted(VALID_SCRIPT_RUNTIMES)}"
                    )

    @staticmethod
    def _try_correct_command_name(name: str, ext_id: str) -> Optional[str]:
        """Try to auto-correct a non-conforming command name to the required pattern.

        Handles the two legacy formats used by community extensions:
          - 'speckit.command'  → 'speckit.{ext_id}.command'
          - '{ext_id}.command' → 'speckit.{ext_id}.command'

        The 'X.Y' form is only corrected when X matches ext_id to ensure the
        result passes the install-time namespace check. Any other prefix is
        uncorrectable and will produce a ValidationError at the call site.

        Returns the corrected name, or None if no safe correction is possible.
        """
        parts = name.split(".")
        if len(parts) == 2:
            if parts[0] == "speckit" or parts[0] == ext_id:
                candidate = f"speckit.{ext_id}.{parts[1]}"
                if EXTENSION_COMMAND_NAME_PATTERN.match(candidate):
                    return candidate
        return None

    @property
    def id(self) -> str:
        """Get extension ID."""
        return self.data["extension"]["id"]

    @property
    def name(self) -> str:
        """Get extension name."""
        return self.data["extension"]["name"]

    @property
    def version(self) -> str:
        """Get extension version."""
        return self.data["extension"]["version"]

    @property
    def description(self) -> str:
        """Get extension description."""
        return self.data["extension"]["description"]

    @property
    def category(self) -> Optional[str]:
        """Get extension category (free-form; common values: docs, code, process, integration, visibility)."""
        return self.data["extension"].get("category")

    @property
    def effect(self) -> Optional[str]:
        """Get extension effect (read-only, read-write)."""
        return self.data["extension"].get("effect")

    @property
    def requires_speckit_version(self) -> str:
        """Get required spec-kit version range."""
        return self.data["requires"]["speckit_version"]

    @property
    def commands(self) -> List[Dict[str, Any]]:
        """Get list of provided commands."""
        return self.data.get("provides", {}).get("commands", [])

    @property
    def config(self) -> List[Dict[str, Any]]:
        """Get list of provided config templates, normalized to dictionaries."""
        raw = self.data.get("provides", {}).get("config", [])
        if not isinstance(raw, list) or not all(isinstance(entry, dict) for entry in raw):
            return []
        return raw

    @property
    def templates(self) -> List[Dict[str, Any]]:
        """Get list of declared templates (provides.templates)."""
        return self.data.get("provides", {}).get("templates", [])

    @property
    def scripts(self) -> List[Dict[str, Any]]:
        """Get list of declared scripts (provides.scripts)."""
        return self.data.get("provides", {}).get("scripts", [])

    @property
    def hooks(self) -> Dict[str, Any]:
        """Get hook definitions."""
        return self.data.get("hooks", {})

    def get_hash(self) -> str:
        """Calculate SHA256 hash of manifest file."""
        h = hashlib.sha256()
        with open(self.path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return f"sha256:{h.hexdigest()}"


class ExtensionRegistry:
    """Manages the registry of installed extensions."""

    REGISTRY_FILE = ".registry"
    SCHEMA_VERSION = "1.0"

    def __init__(self, extensions_dir: Path):
        """Initialize registry.

        Args:
            extensions_dir: Path to .specify/extensions/ directory
        """
        self.extensions_dir = extensions_dir
        self.registry_path = extensions_dir / self.REGISTRY_FILE
        self.data = self._load()

    def _load(self) -> dict:
        """Load registry from disk."""
        if not self.registry_path.exists():
            return {"schema_version": self.SCHEMA_VERSION, "extensions": {}}

        # A non-regular file (e.g. a directory at the registry path) is not a
        # readable registry. Recover to empty so construction — used by the
        # install/enable/disable flows — does not crash. Resolution paths that
        # must fail closed consult is_corrupt() instead of relying on this.
        if not self.registry_path.is_file():
            return {"schema_version": self.SCHEMA_VERSION, "extensions": {}}

        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Validate loaded data is a dict (handles corrupted registry files)
            if not isinstance(data, dict):
                return {"schema_version": self.SCHEMA_VERSION, "extensions": {}}
            # Normalize extensions field (handles corrupted extensions value)
            if not isinstance(data.get("extensions"), dict):
                data["extensions"] = {}
            return data
        except (json.JSONDecodeError, UnicodeDecodeError, FileNotFoundError):
            # Corrupted or missing registry, start fresh. A registry whose
            # bytes cannot be decoded as UTF-8 is the same corruption class as
            # malformed JSON — only the exception type differs, and it is
            # raised by the text-mode read before JSON parsing begins. OSError
            # is deliberately not caught: the data may be intact on disk, and
            # starting fresh would let a later _save() wipe it.
            return {"schema_version": self.SCHEMA_VERSION, "extensions": {}}

    def is_corrupt(self) -> bool:
        """Report whether an existing registry file is present but unreadable.

        ``_load`` deliberately recovers from a corrupt registry by normalizing
        it to an empty mapping so install/enable/disable flows keep working.
        Resolution paths, however, must fail closed: a corrupt registry that
        normalizes to ``{}`` would otherwise cause every on-disk extension
        directory to be admitted as an unregistered, enabled extension. This
        probe lets those callers distinguish "no registry" (safe) from
        "registry exists but is invalid" (unsafe) without changing recovery
        behavior. An absent registry returns ``False``; a directory, broken
        or dangling symlink, non-regular file, unreadable file, non-mapping
        root, or non-mapping ``extensions`` value returns ``True``.
        """
        # os.path.lexists (not Path.exists) so a dangling symlink is detected
        # rather than followed to a non-existent target and mistaken for an
        # absent registry — which would reopen the fail-open directory scan.
        if not os.path.lexists(self.registry_path):
            return False
        if not self.registry_path.is_file():
            return True
        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return True
        if not isinstance(data, dict):
            return True
        if "extensions" in data and not isinstance(data["extensions"], dict):
            return True
        return False

    def _save(self):
        """Save registry to disk."""
        from ..integrations._file_changes import after_file_change, before_file_change

        before_file_change(self.registry_path)
        self.extensions_dir.mkdir(parents=True, exist_ok=True)
        with open(self.registry_path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        after_file_change(self.registry_path)

    def add(self, extension_id: str, metadata: dict):
        """Add extension to registry.

        Args:
            extension_id: Extension ID
            metadata: Extension metadata (version, source, etc.)
        """
        self.data["extensions"][extension_id] = {
            **copy.deepcopy(metadata),
            "installed_at": datetime.now(timezone.utc).isoformat(),
        }
        self._save()

    def update(self, extension_id: str, metadata: dict):
        """Update extension metadata in registry, merging with existing entry.

        Merges the provided metadata with the existing entry, preserving any
        fields not specified in the new metadata. The installed_at timestamp
        is always preserved from the original entry.

        Use this method instead of add() when updating existing extension
        metadata (e.g., enabling/disabling) to preserve the original
        installation timestamp and other existing fields.

        Args:
            extension_id: Extension ID
            metadata: Extension metadata fields to update (merged with existing)

        Raises:
            KeyError: If extension is not installed
        """
        extensions = self.data.get("extensions")
        if not isinstance(extensions, dict) or extension_id not in extensions:
            raise KeyError(f"Extension '{extension_id}' is not installed")
        # Merge new metadata with existing, preserving original installed_at
        existing = extensions[extension_id]
        # Handle corrupted registry entries (e.g., string/list instead of dict)
        if not isinstance(existing, dict):
            existing = {}
        # Merge: existing fields preserved, new fields override (deep copy to prevent caller mutation)
        merged = {**existing, **copy.deepcopy(metadata)}
        # Always preserve original installed_at based on key existence, not truthiness,
        # to handle cases where the field exists but may be falsy (legacy/corruption)
        if "installed_at" in existing:
            merged["installed_at"] = existing["installed_at"]
        else:
            # If not present in existing, explicitly remove from merged if caller provided it
            merged.pop("installed_at", None)
        extensions[extension_id] = merged
        self._save()

    def restore(self, extension_id: str, metadata: dict):
        """Restore extension metadata to registry without modifying timestamps.

        Use this method for rollback scenarios where you have a complete backup
        of the registry entry (including installed_at) and want to restore it
        exactly as it was.

        Args:
            extension_id: Extension ID
            metadata: Complete extension metadata including installed_at

        Raises:
            ValueError: If metadata is None or not a dict
        """
        if metadata is None or not isinstance(metadata, dict):
            raise ValueError(
                f"Cannot restore '{extension_id}': metadata must be a dict"
            )
        # Ensure extensions dict exists (handle corrupted registry)
        if not isinstance(self.data.get("extensions"), dict):
            self.data["extensions"] = {}
        self.data["extensions"][extension_id] = copy.deepcopy(metadata)
        self._save()

    def remove(self, extension_id: str):
        """Remove extension from registry.

        Args:
            extension_id: Extension ID
        """
        extensions = self.data.get("extensions")
        if not isinstance(extensions, dict):
            return
        if extension_id in extensions:
            del extensions[extension_id]
            self._save()

    def get(self, extension_id: str) -> Optional[dict]:
        """Get extension metadata from registry.

        Returns a deep copy to prevent callers from accidentally mutating
        nested internal registry state without going through the write path.

        Args:
            extension_id: Extension ID

        Returns:
            Deep copy of extension metadata, or None if not found or corrupted
        """
        extensions = self.data.get("extensions")
        if not isinstance(extensions, dict):
            return None
        entry = extensions.get(extension_id)
        # Return None for missing or corrupted (non-dict) entries
        if entry is None or not isinstance(entry, dict):
            return None
        return copy.deepcopy(entry)

    def list(self) -> Dict[str, dict]:
        """Get all installed extensions with valid metadata.

        Returns a deep copy of extensions with dict metadata only.
        Corrupted entries (non-dict values) are filtered out.

        Returns:
            Dictionary of extension_id -> metadata (deep copies), empty dict if corrupted
        """
        extensions = self.data.get("extensions", {}) or {}
        if not isinstance(extensions, dict):
            return {}
        # Filter to only valid dict entries to match type contract
        return {
            ext_id: copy.deepcopy(meta)
            for ext_id, meta in extensions.items()
            if isinstance(meta, dict)
        }

    def keys(self) -> set:
        """Get all extension IDs including corrupted entries.

        Lightweight method that returns IDs without deep-copying metadata.
        Use this when you only need to check which extensions are tracked.

        Returns:
            Set of extension IDs (includes corrupted entries)
        """
        extensions = self.data.get("extensions", {}) or {}
        if not isinstance(extensions, dict):
            return set()
        return set(extensions.keys())

    def is_installed(self, extension_id: str) -> bool:
        """Check if extension is installed.

        Args:
            extension_id: Extension ID

        Returns:
            True if extension is installed, False if not or registry corrupted
        """
        extensions = self.data.get("extensions")
        if not isinstance(extensions, dict):
            return False
        return extension_id in extensions

    def list_by_priority(self, include_disabled: bool = False) -> List[tuple]:
        """Get all installed extensions sorted by priority.

        Lower priority number = higher precedence (checked first).
        Extensions with equal priority are sorted alphabetically by ID
        for deterministic ordering.

        Args:
            include_disabled: If True, include disabled extensions. Default False.

        Returns:
            List of (extension_id, metadata_copy) tuples sorted by priority.
            Metadata is deep-copied to prevent accidental mutation.
        """
        extensions = self.data.get("extensions", {}) or {}
        if not isinstance(extensions, dict):
            extensions = {}
        sortable_extensions = []
        for ext_id, meta in extensions.items():
            if not isinstance(meta, dict):
                continue
            # Skip disabled extensions unless explicitly requested
            if not include_disabled and not meta.get("enabled", True):
                continue
            metadata_copy = copy.deepcopy(meta)
            metadata_copy["priority"] = normalize_priority(
                metadata_copy.get("priority", 10)
            )
            sortable_extensions.append((ext_id, metadata_copy))
        return sorted(
            sortable_extensions,
            key=lambda item: (item[1]["priority"], item[0]),
        )


class ExtensionManager:
    """Manages extension lifecycle: installation, removal, updates."""

    def __init__(self, project_root: Path):
        """Initialize extension manager.

        Args:
            project_root: Path to project root directory
        """
        self.project_root = project_root
        self.extensions_dir = project_root / ".specify" / "extensions"
        self.registry = ExtensionRegistry(self.extensions_dir)

    def _rescue_staging_dir(self, extension_id: str) -> Path:
        """Fixed-length staging directory path for a preserved-config rescue.

        The extension ID can be arbitrarily long (manifest validation caps only
        the character set, not the length), so embedding it verbatim in a single
        path component could push the ``.rescue-staging-<id>`` directory past a
        filesystem's per-component byte limit and make every reinstall after
        ``--keep-config`` fail with ``ENAMETOOLONG`` even though the extension
        installs fine at ``dest_dir``. Hash the ID to a fixed-length suffix so
        the component length is bounded regardless of ID length.
        """
        digest = hashlib.sha256(extension_id.encode("utf-8")).hexdigest()[:16]
        return self.extensions_dir / f".rescue-staging-{digest}"

    @staticmethod
    def _has_keep_config_marker(directory: Path) -> bool:
        """Return True when *directory* contains a valid ``.keep-config`` marker.

        The marker is a regular (non-symlink) file written by
        ``remove(..., keep_config=True)`` to record explicit provenance.  Its
        content is intentionally empty — only presence matters, not content.
        The symlink guard prevents a crafted symlink from fooling the check.
        """
        marker = directory / ".keep-config"
        return marker.is_file() and not marker.is_symlink()

    @staticmethod
    def _is_legacy_keep_config_leftover(directory: Path) -> bool:
        """Return True for the pre-marker ``remove(..., keep_config=True)`` layout.

        Older CLI releases preserved only top-level config files and removed every
        other entry, but they did not write ``.keep-config``. Recognize that exact
        config-only leftover so upgrades still preserve user config, while
        excluding partially-failed installs that still contain copied payload such
        as ``extension.yml`` or command directories.
        """
        if not directory.is_dir() or directory.is_symlink():
            return False

        has_config = False
        for entry in directory.iterdir():
            if entry.name.endswith(("-config.yml", "-config.local.yml")) and (
                entry.is_file() or entry.is_symlink()
            ):
                has_config = True
                continue
            return False
        return has_config

    @staticmethod
    def _collect_manifest_command_names(manifest: ExtensionManifest) -> Dict[str, str]:
        """Collect command and alias names declared by a manifest.

        Performs install-time validation for extension-specific constraints:
        - primary commands must use the canonical `speckit.{extension}.{command}` shape
        - primary commands must use this extension's namespace
        - command namespaces must not shadow core commands
        - duplicate command/alias names inside one manifest are rejected
        - aliases are free-form but must remain safe relative output paths

        Args:
            manifest: Parsed extension manifest

        Returns:
            Mapping of declared command/alias name -> kind ("command"/"alias")

        Raises:
            ValidationError: If any declared name is invalid
        """
        if manifest.id in CORE_COMMAND_NAMES:
            raise ValidationError(
                f"Extension ID '{manifest.id}' conflicts with core command namespace '{manifest.id}'"
            )

        declared_names: Dict[str, str] = {}

        for cmd in manifest.commands:
            primary_name = cmd["name"]
            aliases = cmd.get("aliases", [])

            if aliases is None:
                aliases = []
            if not isinstance(aliases, list):
                raise ValidationError(
                    f"Aliases for command '{primary_name}' must be a list"
                )

            for kind, name in [("command", primary_name)] + [
                ("alias", alias) for alias in aliases
            ]:
                if not isinstance(name, str):
                    raise ValidationError(
                        f"{kind.capitalize()} for command '{primary_name}' must be a string"
                    )

                path_reason = relative_extension_path_violation(name)
                if path_reason:
                    raise ValidationError(
                        f"Invalid {kind} {name!r}: {path_reason}"
                    )

                # Enforce canonical pattern only for primary command names;
                # aliases are free-form to preserve community extension compat.
                if kind == "command":
                    match = EXTENSION_COMMAND_NAME_PATTERN.match(name)
                    if match is None:
                        raise ValidationError(
                            f"Invalid {kind} '{name}': "
                            "must follow pattern 'speckit.{extension}.{command}'"
                        )

                    namespace = match.group(1)
                    if namespace != manifest.id:
                        raise ValidationError(
                            f"{kind.capitalize()} '{name}' must use extension namespace '{manifest.id}'"
                        )

                    if namespace in CORE_COMMAND_NAMES:
                        raise ValidationError(
                            f"{kind.capitalize()} '{name}' conflicts with core command namespace '{namespace}'"
                        )

                if name in declared_names:
                    raise ValidationError(
                        f"Duplicate command or alias '{name}' in extension manifest"
                    )

                declared_names[name] = kind

        return declared_names

    def _get_installed_command_name_map(
        self,
        exclude_extension_id: Optional[str] = None,
    ) -> Dict[str, str]:
        """Return registered command and alias names for installed extensions."""
        installed_names: Dict[str, str] = {}

        for ext_id in self.registry.keys():
            if ext_id == exclude_extension_id:
                continue

            manifest = self.get_extension(ext_id)
            if manifest is None:
                continue

            for cmd in manifest.commands:
                cmd_name = cmd.get("name")
                if isinstance(cmd_name, str):
                    installed_names.setdefault(cmd_name, ext_id)

                aliases = cmd.get("aliases", [])
                if not isinstance(aliases, list):
                    continue

                for alias in aliases:
                    if isinstance(alias, str):
                        installed_names.setdefault(alias, ext_id)

        return installed_names

    @staticmethod
    def _normalize_shadow_name(name: str) -> str:
        """Normalize a command/alias name to its on-disk output form.

        Agent integrations (Cline, Forge, Junie) and the SKILL.md output-name
        computation (``CommandRegistrar._compute_output_name``) all collapse
        dots to hyphens and prefix a bare name with ``speckit-``.
        Normalize before comparing so all of
        them are caught, not just the exact dotted spelling.
        """
        hyphenated = name.replace(".", "-")
        if not hyphenated.startswith("speckit-"):
            hyphenated = f"speckit-{hyphenated}"
        return hyphenated

    def _validate_install_conflicts(self, manifest: ExtensionManifest) -> None:
        """Reject installs that would shadow core or installed extension commands.

        Primary command names are already namespace-checked against
        ``CORE_COMMAND_NAMES`` in ``_collect_manifest_command_names``, but
        aliases are intentionally free-form (see the comment there) and so
        can only be caught here, by comparing declared names' normalized
        on-disk form (see ``_normalize_shadow_name``) against core command
        names rather than relying on ``_get_installed_command_name_map``,
        which only knows about installed extensions.
        """
        declared_names = self._collect_manifest_command_names(manifest)
        installed_names = self._get_installed_command_name_map(
            exclude_extension_id=manifest.id
        )
        core_shadow_names = {
            self._normalize_shadow_name(f"speckit.{name}") for name in CORE_COMMAND_NAMES
        }

        collisions = []
        for name in sorted(declared_names):
            if name in installed_names:
                collisions.append(
                    f"{name} (already provided by extension '{installed_names[name]}')"
                )
            elif self._normalize_shadow_name(name) in core_shadow_names:
                collisions.append(f"{name} (conflicts with core command)")

        if collisions:
            raise ValidationError(
                "Extension commands conflict with core or installed extension commands:\n- "
                + "\n- ".join(collisions)
            )

    @staticmethod
    def _load_extensionignore(
        source_dir: Path,
    ) -> Optional[Callable[[str, List[str]], Set[str]]]:
        """Load .extensionignore and return an ignore function for shutil.copytree.

        The .extensionignore file uses .gitignore-compatible patterns (one per line).
        Lines starting with '#' are comments. Blank lines are ignored.
        The .extensionignore file itself is always excluded.

        Pattern semantics mirror .gitignore:
        - '*' matches anything except '/'
        - '**' matches zero or more directories
        - '?' matches any single character except '/'
        - Trailing '/' restricts a pattern to directories only
        - Patterns with '/' (other than trailing) are anchored to the root
        - '!' negates a previously excluded pattern

        Args:
            source_dir: Path to the extension source directory

        Returns:
            An ignore function compatible with shutil.copytree, or None
            if no .extensionignore file exists.
        """
        return load_install_ignore(source_dir, ".extensionignore", ValidationError)

    @project_registration
    def _get_skills_dir(self, *, create: bool = True) -> Optional[Path]:
        """Return the active skills directory for extension skill registration.

        Delegates to :func:`resolve_active_skills_dir` which reads
        init-options, applies the Kimi native-skills fallback, and
        safely creates the directory when ``ai_skills`` is enabled and
        ``create`` is true. Read-only callers can pass ``create=False`` to
        resolve the configured target without changing the filesystem.

        Returns ``None`` (instead of raising) when the directory cannot
        be created due to symlink, containment, or permission issues so
        that callers can fall back gracefully.
        """
        from .. import (
            _get_skills_dir as resolve_configured_skills_dir,
            _print_cli_warning,
            load_init_options,
            resolve_active_skills_dir,
        )

        def _ensure_usable(skills_dir: Path) -> Optional[Path]:
            try:
                skills_dir.mkdir(parents=True, exist_ok=True)
                if not skills_dir.is_dir():
                    raise NotADirectoryError(f"{skills_dir} is not a directory")
            except (OSError, ValueError) as exc:
                _print_cli_warning(
                    "resolve",
                    "skills directory",
                    str(skills_dir),
                    exc,
                    continuing="Continuing without skill registration.",
                )
                return None
            return skills_dir

        opts = load_init_options(self.project_root)
        if not isinstance(opts, dict):
            return None
        selected_ai = opts.get("ai")
        if not isinstance(selected_ai, str) or not selected_ai:
            return None

        from ..agents import CommandRegistrar

        registrar = CommandRegistrar(self.project_root)
        agent_config = registrar.AGENT_CONFIGS.get(selected_ai)
        ai_skills_enabled = is_ai_skills_enabled(opts)
        if not create:
            if not ai_skills_enabled and selected_ai != "kimi":
                return None
            configured_skills_dir = resolve_configured_skills_dir(
                self.project_root, selected_ai
            )
            from ..shared_infra import _validate_safe_shared_directory

            try:
                _validate_safe_shared_directory(
                    self.project_root, configured_skills_dir
                )
            except (OSError, ValueError):
                return None
            skills_dir = configured_skills_dir
            if agent_config and agent_config.get("extension") == "/SKILL.md":
                skills_dir = registrar._resolve_agent_dir(
                    selected_ai, agent_config, self.project_root
                )
            if ai_skills_enabled:
                return skills_dir
            return skills_dir if skills_dir.is_dir() else None

        try:
            skills_dir = resolve_active_skills_dir(self.project_root)
        except (ValueError, OSError) as exc:
            _print_cli_warning(
                "resolve",
                "skills directory",
                None,
                exc,
                continuing="Continuing without skill registration.",
            )
            return None
        if skills_dir is None:
            return None

        if agent_config and agent_config.get("extension") == "/SKILL.md":
            skills_dir = registrar._resolve_agent_dir(
                selected_ai, agent_config, self.project_root
            )
        return _ensure_usable(skills_dir)

    @staticmethod
    def _skill_name_for_command(command_name: str) -> str:
        """Return the generated skill directory name for an extension command."""
        short_name = command_name
        if short_name.startswith("speckit."):
            short_name = short_name[len("speckit.") :]
        return f"speckit-{short_name.replace('.', '-')}"

    def _active_command_registration_scope(self) -> Optional[set[str]]:
        """Return the agents a new extension install may render commands for.

        ``None`` means legacy detection-based registration when init-options
        is absent. An empty set means registration must fail closed.
        """
        from .. import load_init_options
        from .._init_options import (
            MISSING_INIT_OPTIONS_FILE,
            resolve_active_agent_for_registration,
        )

        active_agent = resolve_active_agent_for_registration(self.project_root)
        if active_agent is MISSING_INIT_OPTIONS_FILE:
            return None
        if active_agent is None:
            return set()

        from ..agents import CommandRegistrar as AgentRegistrar

        agent_config = AgentRegistrar(self.project_root).AGENT_CONFIGS.get(active_agent)
        if (
            agent_config
            and is_ai_skills_enabled(load_init_options(self.project_root))
            and agent_config.get("extension") != "/SKILL.md"
        ):
            # Command-backed integrations render extension artifacts through
            # _register_extension_skills while their skills mode is active.
            return set()
        return {active_agent}

    def _command_registration_targets(self) -> Dict[str, Path]:
        """Return current or recoverable command roots for a new install."""
        from ..agents import CommandRegistrar as AgentRegistrar

        registrar = AgentRegistrar(self.project_root)
        agent_scope = self._active_command_registration_scope()
        active_skills_agent = registrar._active_skills_agent(self.project_root)
        recoverable_active_skills_dir = (
            self._get_skills_dir(create=False)
            if active_skills_agent is not None
            else None
        )
        targets: Dict[str, Path] = {}

        for agent_name, agent_config in registrar.AGENT_CONFIGS.items():
            if agent_scope is not None and agent_name not in agent_scope:
                continue

            active_skills_output = (
                agent_name == active_skills_agent
                and agent_config.get("extension") == "/SKILL.md"
            )
            commands_dir = registrar._resolve_agent_dir(
                agent_name, agent_config, self.project_root
            )
            active_output_is_recoverable = (
                active_skills_output
                and recoverable_active_skills_dir is not None
                and registrar._same_lexical_path(
                    commands_dir, recoverable_active_skills_dir
                )
            )
            detect_dir = agent_config.get("detect_dir")
            if (
                detect_dir
                and not (self.project_root / detect_dir).is_dir()
                and not active_output_is_recoverable
            ):
                continue

            if commands_dir.is_dir() or active_output_is_recoverable:
                targets[agent_name] = commands_dir

        return targets

    def _register_commands_for_active_agent(
        self,
        manifest: ExtensionManifest,
        extension_dir: Path,
        link_outputs: bool = False,
        *, previous_resource_hashes: Optional[dict] = None,
        resource_hashes: Optional[dict] = None,
        overwrite_modified: bool = False,
    ) -> Dict[str, List[str]]:
        """Register extension commands for the active integration only.

        Maintainer-requested behavior for #2948: ``extension add`` treats the
        project as single-active — only the integration recorded in
        init-options gets command files. Non-active integrations receive them
        when selected via ``integration use`` / ``switch`` (rescaffold).

        Projects without a recorded active integration at all (pre-init-options
        layouts or direct library use, i.e. init-options.json does not
        exist) fall back to detection-based registration for all agents. A
        recorded active generic key uses its persisted output directory,
        not detection-based fallback to other agents.

        An init-options.json that exists but is corrupted, unreadable, or
        has a malformed/empty ``ai`` value (e.g. ``[]`` or ``null``) is also
        not "no active integration" — fail closed (register nothing) rather
        than fall back to registering every detected agent, which would
        otherwise happen because a corrupted file loads the same as an
        absent one.

        Returns:
            Mapping of agent name to registered command names, matching the
            ``registered_commands`` registry shape.
        """
        if not manifest.commands:
            return {}
        registrar = CommandRegistrar(self.project_root)
        agent_scope = self._active_command_registration_scope()

        if agent_scope is None:
            return registrar.register_commands_for_all_agents(
                manifest,
                extension_dir,
                self.project_root,
                link_outputs=link_outputs,
                create_missing_active_skills_dir=True,
                previous_resource_hashes=previous_resource_hashes,
                resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
            )

        if not agent_scope:
            # init-options.json exists but could not provide a valid active
            # agent, or the active command-backed integration is in skills
            # mode. Fail closed instead of falling back to all agents.
            return {}

        active_agent = next(iter(agent_scope))

        # Route through the all-agents pass restricted to the active agent so
        # detection and missing-skills-dir recovery safeguards still apply.
        return registrar.register_commands_for_all_agents(
            manifest,
            extension_dir,
            self.project_root,
            link_outputs=link_outputs,
            create_missing_active_skills_dir=True,
            only_agent=active_agent,
            previous_resource_hashes=previous_resource_hashes,
            resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
        )

    @project_registration
    def _register_extension_skills(
        self,
        manifest: ExtensionManifest,
        extension_dir: Path,
        link_outputs: bool = False,
        force: bool = False,
        *, previous_resource_hashes: Optional[dict] = None,
        resource_hashes: Optional[dict] = None,
        overwrite_modified: bool = False,
    ) -> List[str]:
        """Generate SKILL.md files for extension commands as agent skills.

        For every command in the extension manifest, creates a SKILL.md
        file in the agent's skills directory following the agentskills.io
        specification.  This is only done when skills mode was used
        during project initialisation.

        Args:
            manifest: Extension manifest.
            extension_dir: Installed extension directory.
            link_outputs: If True, create dev-mode symlinks for rendered
                skill files when supported by the OS.
            force: If True, overwrite existing SKILL.md files even when they
                are not dev-mode symlinks.  Use in the upgrade path, where
                ``setup()`` has just freshly regenerated core-template skill
                files and the skip guard would otherwise prevent extension
                content from being layered on top.

        A pre-existing directory without a SKILL.md is skipped as the user's
        unless removal recorded it as retained (see
        :meth:`_remember_retained_skill_dir`): it was this extension's skill
        directory, kept alive only by the user's own files, and the skill is
        recreated beside them.

        Returns:
            List of skill names that were created (for registry storage).
        """
        if not manifest.commands or not self._get_skills_dir():
            return []

        # Take the record lock before the first write: if it is unavailable,
        # nothing has been generated that a retry would not recognize. Without
        # a record there is nothing to update, and creating the lock file would
        # leave it behind when a failed install is rolled back.
        forgotten: List[tuple[Path, str, List[int | str]] | None] = []
        has_records = bool(self._load_retained_skill_dirs(manifest.id))
        with self._retained_skill_dirs_lock() if has_records else contextlib.nullcontext():
            written = self._write_extension_skills(
                manifest, extension_dir, forgotten,
                has_records=has_records, link_outputs=link_outputs, force=force,
                previous_resource_hashes=previous_resource_hashes,
                resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
            )
        self._retire_retained_markers(manifest.id, forgotten)
        return written

    def _write_extension_skills(
        self,
        manifest: ExtensionManifest,
        extension_dir: Path,
        forgotten: List[tuple[Path, str, List[int | str]] | None],
        *, has_records: bool, link_outputs: bool, force: bool,
        previous_resource_hashes: Optional[dict],
        resource_hashes: Optional[dict],
        overwrite_modified: bool,
    ) -> List[str]:
        """Render the skills, holding the retained-record lock if *has_records*.

        Records dropped for recreated skills are appended to *forgotten*.
        Without *has_records* the lock is not held, so records are not used.
        """
        skills_dir = self._get_skills_dir()
        if not skills_dir:
            return []

        from ._skill_resources import deliver_skill_resources, resolve_skill_resources

        resolved_resources = {
            cmd["name"]: resolve_skill_resources(extension_dir, cmd["resources"])
            for cmd in manifest.commands if cmd.get("resources")
        }
        if resolved_resources and resource_hashes is None:
            raise ValueError(
                "resource_hashes is required when registering commands with skill resources"
            )
        from .. import load_init_options
        from ..agents import CommandRegistrar
        from ..integrations import get_integration
        from ..integrations.base import IntegrationBase
        from ..integrations._file_changes import changing_file, unlink, write_text

        written: List[str] = []
        opts = load_init_options(self.project_root)
        if not isinstance(opts, dict):
            opts = {}
        selected_ai = opts.get("ai")
        if not isinstance(selected_ai, str) or not selected_ai:
            return []
        registrar = CommandRegistrar(self.project_root)
        agent_config = registrar.AGENT_CONFIGS.get(selected_ai, {})
        integration = get_integration(selected_ai)
        ai_skills_enabled = is_ai_skills_enabled(opts)

        def _resolve_command_ref_tokens(body: str) -> str:
            """Resolve explicit command-ref tokens with the active skill style."""

            def _replacement(match: re.Match[str]) -> str:
                command_name = "speckit." + match.group(1).lower().replace("_", ".")
                if is_dollar_skills_agent(selected_ai, ai_skills_enabled):
                    return "$" + command_name.replace("speckit.", "speckit-").replace(
                        ".", "-"
                    )
                if is_slash_skills_agent(selected_ai, ai_skills_enabled):
                    return "/" + command_name.replace("speckit.", "speckit-").replace(
                        ".", "-"
                    )
                if integration is not None:
                    return integration.build_command_invocation(command_name)
                return IntegrationBase.resolve_command_refs(
                    match.group(0), agent_config.get("invoke_separator", ".")
                )

            return re.sub(
                r"__SPECKIT_COMMAND_([A-Z][A-Z0-9_-]*)__", _replacement, body
            )

        for cmd_info in manifest.commands:
            cmd_name = cmd_info["name"]
            cmd_file_rel = cmd_info["file"]

            # Guard against path traversal: reject absolute paths and ensure
            # the resolved file stays within the extension directory.
            cmd_path = Path(cmd_file_rel)
            if cmd_path.is_absolute():
                continue
            try:
                ext_root = extension_dir.resolve()
                source_file = (ext_root / cmd_path).resolve()
                source_file.relative_to(ext_root)  # raises ValueError if outside
            except (OSError, ValueError):
                continue

            if not source_file.is_file():
                continue

            # Derive skill name from command name using the same hyphenated
            # convention as hook rendering and preset skill registration.
            skill_name = self._skill_name_for_command(cmd_name)

            # Check if skill already exists before creating the directory
            skill_subdir = skills_dir / skill_name
            skill_file = skill_subdir / "SKILL.md"
            cache_root = extension_dir / ".specify-dev" / "extension-skills"
            cache_file = cache_root / skill_name / "SKILL.md"
            use_dev_symlink = link_outputs and not agent_config.get("dev_no_symlink")
            skill_dir_preexists = (
                skill_subdir.exists() or skill_subdir.is_symlink()
            )
            CommandRegistrar._ensure_inside(cache_file, cache_root)
            if selected_ai == "generic" and skill_dir_preexists:
                metadata = self.registry.get(manifest.id) or {}
                if skill_name not in self._generic_owned_names(
                    metadata, [skill_name], skills=True, extension_id=manifest.id
                ):
                    continue
            if skill_file.exists() or skill_file.is_symlink():
                is_expected_dev_symlink = self._is_expected_dev_symlink(
                    skill_file, cache_file
                )
                # Do not overwrite user-customized skills, but allow dev-mode
                # symlinks that point back to this extension's generated cache
                # to be refreshed on a subsequent dev install.  In the upgrade
                # path (force=True) the file was just written by setup(), so
                # overwriting it with the composed extension content is correct.
                if not is_expected_dev_symlink and not force:
                    continue
            elif skill_dir_preexists and not force:
                # Never add files to a pre-existing user directory. Without a
                # verifiable SKILL.md ownership marker, rollback/removal cannot
                # distinguish our output from unrelated user artifacts.
                # Skipped when force=True (upgrade path), and for a directory
                # removal recorded as retained: its ownership was verified
                # before its SKILL.md was removed, and only the user's own
                # files kept it alive, so the skill is recreated beside them.
                if not has_records or not self._is_retained_skill_dir(manifest.id, skill_subdir):
                    continue

            # Create skill directory; track whether we created it so we can clean
            # up safely if reading the source file subsequently fails.
            created_now = not skill_subdir.exists()
            skill_preexists = skill_file.exists() or skill_file.is_symlink()
            skill_subdir.mkdir(parents=True, exist_ok=True)

            # Parse the command file — guard against IsADirectoryError / decode errors
            try:
                content = source_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                if created_now:
                    try:
                        skill_subdir.rmdir()  # undo the mkdir; dir is empty at this point
                    except OSError:
                        pass  # best-effort cleanup
                continue
            frontmatter, body = registrar.parse_frontmatter(content)
            copy_mode = bool(cmd_info.get("resources"))
            if not copy_mode:
                frontmatter = registrar._adjust_script_paths(
                    frontmatter, extension_id=manifest.id
                )
                body = registrar.rewrite_extension_paths(body, manifest.id, extension_dir)
            body = registrar.resolve_skill_placeholders(
                selected_ai, frontmatter, body, self.project_root, extension_id=manifest.id,
                rewrite_paths=not copy_mode,
            )
            body = _resolve_command_ref_tokens(body)

            original_desc = frontmatter.get("description", "")
            description = original_desc or f"Extension command: {cmd_name}"

            frontmatter_data = registrar.build_skill_frontmatter(
                selected_ai,
                skill_name,
                description,
                f"extension:{manifest.id}",
                author=manifest.data["extension"].get("author"),
                version=manifest.version,
            )
            # Preserve the command's argument-hint in the generated skill,
            # mirroring the core template path (ClaudeIntegration.setup injects
            # it for built-in commands). See CommandRegistrar.apply_argument_hint
            # for why the value is added to the dict before serialization rather
            # than via the string-based inject_argument_hint helper.
            registrar.apply_argument_hint(frontmatter, frontmatter_data, integration)
            frontmatter_text = dump_frontmatter(frontmatter_data)

            # Derive a human-friendly title from the command name
            short_name = cmd_name
            if short_name.startswith("speckit."):
                short_name = short_name[len("speckit.") :]
            title_name = short_name.replace(".", " ").replace("-", " ").title()

            skill_content = (
                f"---\n{frontmatter_text}\n---\n\n# {title_name} Skill\n\n{body}\n"
            )
            if integration is not None and hasattr(
                integration, "post_process_skill_content"
            ):
                skill_content = integration.post_process_skill_content(skill_content)

            if use_dev_symlink:
                try:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    write_text(cache_file, skill_content, encoding="utf-8")
                    if skill_file.exists() or skill_file.is_symlink():
                        unlink(skill_file)
                    target = os.path.relpath(cache_file, skill_file.parent)
                    with changing_file(skill_file):
                        os.symlink(target, skill_file)
                except (OSError, ValueError):
                    if skill_file.is_symlink():
                        unlink(skill_file)
                    write_text(skill_file, skill_content, encoding="utf-8")
            else:
                if skill_file.is_symlink():
                    unlink(skill_file)
                write_text(skill_file, skill_content, encoding="utf-8")
            # The directory carries its ownership marker again.
            try:
                if has_records:
                    forgotten.append(self._drop_retained_record(manifest.id, skill_subdir))
            except BaseException:
                if not skill_preexists:
                    # Unrecorded output would be skipped by the next attempt
                    # and then left behind by removal.
                    unlink(skill_file)
                    if created_now:
                        with contextlib.suppress(OSError):
                            skill_subdir.rmdir()
                raise
            written.append(skill_name)
            if copy_mode:
                assert resource_hashes is not None
                deliver_skill_resources(
                    self.project_root, manifest.id, skills_dir, skill_name, extension_dir,
                    resolved_resources[cmd_name], previous_resource_hashes or {},
                    resource_hashes,
                    overwrite_modified=overwrite_modified,
                )

        return written

    @staticmethod
    def _is_expected_dev_symlink(skill_file: Path, cache_file: Path) -> bool:
        """Return True when an existing skill file links to its dev cache."""
        if not skill_file.is_symlink():
            return False

        try:
            return skill_file.resolve(strict=False) == cache_file.resolve(strict=False)
        except OSError:
            return False

    def _find_extension_skill_dirs(
        self,
        skill_names: List[str],
        extension_id: str,
        skills_dir: Optional[Path] = None,
        *,
        create_skills_dir: bool = True,
    ) -> List[Path]:
        """Return owned skill directories that removal is allowed to delete.

        This is the single discovery path used by both update backups and
        unregistration. Keeping the ownership and containment checks shared
        prevents rollback from backing up a different set of artifacts than
        ``remove()`` later deletes.
        """
        if not skill_names:
            return []

        from ..file_helper import FileHelper
        from ._skill_resources import locate_skills_dir, skill_name_parts, skill_roots

        project_root = Path(os.path.abspath(self.project_root))
        candidate_dirs = skill_roots(self.project_root, skills_dir=skills_dir)
        if skills_dir is None:
            candidate_dirs = {
                candidate: trusted_root
                for candidate, trusted_root in candidate_dirs.items()
                if trusted_root == project_root
            }

        from ..shared_infra import _validate_safe_shared_directory

        cache_root = Path(os.path.abspath(self.extensions_dir / extension_id / ".specify-dev/extension-skills"))
        owned_dirs: List[Path] = []
        seen_dirs: set[Path] = set()
        for skills_candidate, trusted_root in candidate_dirs.items():
            try:
                # Validate roots lexically before resolving them. Otherwise a
                # symlinked root resolves to its target and makes descendants
                # appear contained within itself. Explicit configured roots can
                # legitimately be global (for example Hermes), while fallback
                # roots remain restricted to this project.
                _validate_safe_shared_directory(trusted_root, skills_candidate)
            except (OSError, ValueError):
                continue
            if not skills_candidate.is_dir():
                continue
            for skill_name in skill_names:
                # Guard against path traversal from a corrupted registry entry.
                name_parts = skill_name_parts(skill_name)
                if name_parts is None:
                    continue
                skill_subdir = skills_candidate.joinpath(*name_parts)
                try:
                    _validate_safe_shared_directory(trusted_root, skill_subdir)
                    resolved_skill_dir = skill_subdir.resolve()
                except (OSError, ValueError):
                    continue
                if resolved_skill_dir in seen_dirs or not skill_subdir.is_dir():
                    continue

                skill_md = skill_subdir / "SKILL.md"
                if not skill_md.is_file():
                    continue
                try:
                    from ..agents import CommandRegistrar as _Registrar

                    with FileHelper(trusted_root) as files:
                        target = files.resolve_link_target(skill_md)
                    if target is not None:
                        target_location = locate_skills_dir(self.project_root, target)
                        expected = cache_root.joinpath(*name_parts, "SKILL.md")
                        if target_location is None or target_location[0] != expected:
                            continue

                    raw = skill_md.read_text(encoding="utf-8")
                    fm, _ = _Registrar.parse_frontmatter(raw)
                    source = (
                        fm.get("metadata", {}).get("source", "")
                        if isinstance(fm, dict)
                        else ""
                    )
                    if source != f"extension:{extension_id}":
                        continue
                except Exception:
                    # If ownership cannot be verified, preserve the directory.
                    continue

                seen_dirs.add(resolved_skill_dir)
                owned_dirs.append(resolved_skill_dir)

        return owned_dirs

    def _extension_skill_trusted_root(self, candidate: Path) -> Optional[Path]:
        """Return the project or home root allowed to contain *candidate*."""
        from ._skill_resources import locate_skills_dir

        located = locate_skills_dir(self.project_root, candidate)
        return located[1] if located else None

    def _extension_skill_candidate_dirs(self) -> Dict[Path, Path]:
        """Return every configured skill output and its trusted root."""
        from ._skill_resources import configured_skill_roots

        return configured_skill_roots(self.project_root)

    def _generic_artifact_hashes(
        self,
        registered_commands: Dict[str, List[str]],
        registered_skills: List[str],
        previous: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        """Record generic-owned output by path and hash for safe later removal."""
        from ..integrations.generic import registration_directory
        from ..shared_infra import _validate_safe_shared_directory

        if not registered_commands.get("generic") and not registered_skills:
            return previous or {}
        output_dir = registration_directory(self.project_root)
        root = self.project_root.resolve()
        paths = [
            output_dir / f"{name}.md"
            for name in registered_commands.get("generic", [])
        ] + [output_dir / name / "SKILL.md" for name in registered_skills]
        hashes = dict(previous or {})
        for path in paths:
            try:
                _validate_safe_shared_directory(root, path.parent)
            except (OSError, ValueError):
                continue
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            hashes[relative] = digest
        return hashes

    def _snapshot_generic_refresh_artifacts(
        self, extension_id: str, manifest: Optional[ExtensionManifest],
        metadata: Dict[str, Any],
        *, skills_mode_active: bool, include_current_candidates: bool = True,
    ) -> Dict[Path, tuple[bytes | None, str | None, Path, int | None]]:
        """Remember owned outputs and absent candidates for generic rollback.

        Each entry is ``(content, symlink target, anchor, mode)``. ``anchor`` is
        the nearest directory that exists now: an output that is absent is
        removed on failure together with the empty directories below it, and
        nothing at or above the anchor. The permission bits matter for
        executable resource scripts.
        """
        from ..integrations.generic import registration_directory
        from ..shared_infra import _validate_safe_shared_directory

        root = self.project_root.resolve()
        output_dir = (
            registration_directory(self.project_root)
            if include_current_candidates else None
        )
        source = (self.extensions_dir / extension_id).resolve()
        hashes = metadata.get("generic_artifact_hashes", {})
        if not isinstance(hashes, dict):
            hashes = {}
        from ._skill_resources import recorded_resource_hashes

        # Resource removal follows recorded paths from both buckets, so rollback
        # must as well: each path is validated against its own trusted root.
        resource_buckets = recorded_resource_hashes(metadata)
        resource_roots = {"project": root, "home": Path.home()}
        registered = metadata.get("registered_commands", {})
        command_names = (
            set(self._collect_manifest_command_names(manifest))
            if manifest is not None and not skills_mode_active else set()
        )
        if isinstance(registered, dict):
            command_names.update(self._valid_name_list(registered.get("generic")))
        skill_names = (
            {self._skill_name_for_command(command["name"]) for command in manifest.commands}
            if manifest is not None and skills_mode_active else set()
        )
        skill_names.update(self._valid_name_list(metadata.get("registered_skills")))
        paths: set[Path] = set()
        if output_dir is not None:
            paths.update(output_dir / f"{name}.md" for name in command_names)
            paths.update(output_dir / name / "SKILL.md" for name in skill_names)
            if skills_mode_active and manifest is not None:
                # Resources this refresh will write: absent now, owned if it fails.
                from . import ValidationError
                from ._skill_resources import resolve_skill_resources

                for command in manifest.commands:
                    if not command.get("resources"):
                        continue
                    try:
                        resources = resolve_skill_resources(source, command["resources"])
                    except ValidationError:
                        continue  # The render itself reports an invalid declaration.
                    skill = self._skill_name_for_command(command["name"])
                    paths.update(output_dir / skill / resource for resource in resources)
        trusted: Dict[Path, Path] = {path: root for path in paths}
        resource_paths: set[Path] = set()
        for bucket, bucket_root in resource_roots.items():
            for relative in resource_buckets.get(bucket, {}):
                if not isinstance(relative, str):
                    continue
                name = Path(relative)
                if not name.is_absolute() and ".." not in name.parts:
                    trusted.setdefault(bucket_root / name, bucket_root)
                    resource_paths.add(bucket_root / name)
        for relative in hashes:
            if not isinstance(relative, str):
                continue
            name = Path(relative)
            if not name.is_absolute() and ".." not in name.parts:
                trusted.setdefault(root / name, root)
        snapshot: Dict[Path, tuple[bytes | None, str | None, Path, int | None]] = {}
        for path, path_root in trusted.items():
            try:
                _validate_safe_shared_directory(path_root, path.parent)
            except (OSError, ValueError):
                # An unsafe candidate is not owned; do not block the other layout.
                continue
            if not path.exists() and not path.is_symlink():
                anchor = path.parent
                while not anchor.exists() and not anchor.is_symlink():
                    anchor = anchor.parent
                snapshot[path] = (None, None, anchor, None)
                continue
            if not path.is_file():
                continue
            if path.is_symlink() and not path.resolve().is_relative_to(source):
                continue
            content = path.read_bytes()
            relative = path.relative_to(root).as_posix() if path_root == root else None
            # Resource removal deletes recorded files even when modified.
            if path in resource_paths or (
                relative is not None
                and hashes.get(relative) == hashlib.sha256(content).hexdigest()
            ):
                snapshot[path] = (
                    content, os.readlink(path) if path.is_symlink() else None, path.parent,
                    stat.S_IMODE(path.stat().st_mode),
                )
        return snapshot

    def _restore_generic_refresh_artifacts(
        self, snapshot: Dict[Path, tuple[bytes | None, str | None, Path, int | None]],
        extension_id: str,
    ) -> None:
        """Restore prior owned files and remove only outputs absent before refresh."""
        from ..shared_infra import (
            _ensure_safe_shared_directory,
            _validate_safe_shared_directory,
            _write_shared_bytes,
        )
        from ..integrations._file_changes import changing_file, unlink, write_bytes

        project = self.project_root.resolve()
        source = (self.extensions_dir / extension_id).resolve()
        errors = []
        # Deepest paths first so a parent directory is empty when its turn comes.
        for path, (content, link, anchor, mode) in sorted(
            snapshot.items(), key=lambda item: len(item[0].parts), reverse=True,
        ):
            try:
                # Home-scoped resources were snapshotted against the home root.
                root = project if path.is_relative_to(project) else Path.home()
                _validate_safe_shared_directory(root, path.parent)
                if path.is_symlink():
                    if content is None or not path.resolve().is_relative_to(source):
                        raise ValueError("unexpected symlink at output path")
                    if os.readlink(path) == link:
                        continue
                    unlink(path)
                elif path.exists() and not path.is_file():
                    raise ValueError("output path is no longer a file")
                elif content is not None and link is None and path.is_file():
                    if path.read_bytes() == content:
                        # Same bytes, but a failed attempt may have changed the mode.
                        if mode is not None and stat.S_IMODE(path.stat().st_mode) != mode:
                            with changing_file(path):
                                path.chmod(mode)
                        continue
                if content is None:
                    if path.is_file():
                        unlink(path)
                    # Directories created below the anchor, deepest first.
                    for directory in path.parents:
                        if directory == anchor or not directory.is_relative_to(anchor):
                            break
                        try:
                            directory.rmdir()
                        except OSError:
                            break
                else:
                    _ensure_safe_shared_directory(root, path.parent)
                    if link is not None:
                        if path.is_file():
                            unlink(path)
                        with changing_file(path):
                            path.symlink_to(link)
                    elif mode is None:
                        write_bytes(path, content)
                    else:
                        # Created with the saved mode, so private bytes are never
                        # on disk under a wider one.
                        _write_shared_bytes(root, path, content, mode=mode)
            except (OSError, ValueError) as exc:
                errors.append(f"{path}: {exc}")
        if errors:
            raise ExtensionError("Could not restore generic artifacts: " + "; ".join(errors))

    def _generic_reinstall_resource_only_dir(
        self, target: Path, previous: dict,
    ) -> bool:
        """Accept only recorded resource leaves and their parents in a skill dir."""
        from ..shared_infra import _validate_safe_shared_directory

        root = self.project_root.resolve()
        try:
            _validate_safe_shared_directory(root, target)
            if target.is_symlink() or not target.is_dir():
                return False
            records = previous.get("project", {})
            if not isinstance(records, dict):
                return False
            allowed = set()
            for key in records:
                if not isinstance(key, str) or "\\" in key:
                    continue
                path = Path(key)
                if path.is_absolute() or ".." in path.parts or path.as_posix() != key:
                    continue
                candidate = root / path
                if (
                    candidate.is_relative_to(target)
                    and candidate != target
                    and (candidate.is_symlink() or candidate.is_file())
                ):
                    allowed.add(candidate)
            for child in target.rglob("*"):
                if child == target / "SKILL.md":
                    continue
                if child.is_symlink():
                    if child in allowed:
                        continue
                    return False
                if child.is_dir():
                    if not any(path.is_relative_to(child) for path in allowed):
                        return False
                elif not child.is_file() or child not in allowed:
                    return False
            return True
        except (ValueError, OSError):
            return False

    def _generic_owned_names(
        self, metadata: Dict[str, Any], names: List[str], *,
        skills: bool, extension_id: str,
    ) -> List[str]:
        """Keep customized or untracked generic artifacts out of cleanup."""
        from ..integrations.generic import registration_directory
        from ..shared_infra import _validate_safe_shared_directory

        hashes = metadata.get("generic_artifact_hashes", {})
        if not isinstance(hashes, dict):
            return []
        output_dir = registration_directory(self.project_root)
        root = self.project_root.resolve()
        owned = []
        for name in names:
            path = output_dir / name / "SKILL.md" if skills else output_dir / f"{name}.md"
            try:
                _validate_safe_shared_directory(root, path.parent)
            except (OSError, ValueError):
                continue
            if not path.is_file():
                continue
            if path.stat().st_nlink > 1:
                continue
            if path.is_symlink() and not path.resolve().is_relative_to(
                (self.extensions_dir / extension_id).resolve()
            ):
                continue
            relative = path.relative_to(root).as_posix()
            if hashes.get(relative) == hashlib.sha256(path.read_bytes()).hexdigest():
                owned.append(name)
        return owned

    def _complete_generic_refresh(
        self,
        extension_id: str,
        metadata: Dict[str, Any],
        expected: List[str],
        registered: List[str],
        *,
        skills: bool,
    ) -> List[str]:
        """Require each invocation to be newly written or still hash-owned."""
        missing = sorted(set(expected) - set(registered))
        retained = (
            self._generic_owned_names(
                metadata, missing, skills=skills, extension_id=extension_id
            )
            if missing else []
        )
        absent = sorted(set(missing) - set(retained))
        if absent:
            raise ExtensionError(
                f"Missing invocation artifacts for '{extension_id}': {', '.join(absent)}"
            )
        return list(dict.fromkeys(registered + retained))

    def _remove_generic_artifact_paths(
        self, extension_id: str, metadata: Dict[str, Any], *, skills: bool = True
    ) -> None:
        """Clean recorded generic paths even after the configured directory moves."""
        from ..shared_infra import _validate_safe_shared_directory
        from ..integrations._file_changes import unlink, write_bytes

        manifest = self.get_extension(extension_id)
        registered = metadata.get("registered_commands", {})
        command_names = set(
            self._valid_name_list(registered.get("generic", []))
        ) if isinstance(registered, dict) else set()
        skill_names = set(self._valid_name_list(metadata.get("registered_skills", [])))
        if manifest is not None:
            command_names.update(
                name
                for command in manifest.commands
                for name in [command["name"], *(command.get("aliases") or [])]
            )
            skill_names.update(
                self._skill_name_for_command(command["name"])
                for command in manifest.commands
            )
        hashes = metadata.get("generic_artifact_hashes", {})
        if not isinstance(hashes, dict):
            return
        root = self.project_root.resolve()
        source = (self.extensions_dir / extension_id).resolve()
        for relative, expected in hashes.items():
            if not isinstance(relative, str) or not isinstance(expected, str):
                continue
            name = Path(relative)
            if name.is_absolute() or ".." in name.parts:
                continue
            skill_output = (
                name.name == "SKILL.md" and name.parent.name in skill_names
            )
            if skill_output and not skills:
                continue
            if not skill_output and name.name not in {
                f"{command}.md" for command in command_names
            }:
                continue
            path = root / name
            try:
                _validate_safe_shared_directory(root, path.parent)
            except (OSError, ValueError):
                continue
            if not path.is_file():
                continue
            if path.is_symlink() and not path.resolve().is_relative_to(source):
                continue
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                if path.is_symlink():
                    unlink(path)
                    write_bytes(path, content)
                continue
            unlink(path)
            if skill_output:
                try:
                    path.parent.rmdir()
                except OSError:
                    pass

    def _unregister_extension_skills(
        self,
        skill_names: List[str],
        extension_id: str,
        skills_dir: Optional[Path] = None,
        generic_hashes: Optional[Dict[str, str]] = None,
    ) -> List[Path]:
        """Remove SKILL.md directories for extension skills.

        Called during extension removal to clean up skill files that
        were created by ``_register_extension_skills()``.

        When *skills_dir* is omitted, project-local agent skill directories
        are scanned. Home-scoped outputs require explicit agent provenance:
        the legacy flat registry and ``metadata.source`` marker do not
        identify which project created a global skill.

        Args:
            skill_names: List of skill names to remove.
            extension_id: Extension ID used to verify ownership during
                fallback candidate scanning.
            skills_dir: Optional explicit skills directory to scope
                cleanup to. Useful when the caller needs to target a
                specific agent's skills directory regardless of the
                currently-active agent in init-options. When omitted,
                every configured agent's skills directory is scanned
                instead of resolving just the currently active one.

        Returns:
            The resolved skill directories whose ownership was verified and
            whose SKILL.md this call removed. A directory that still exists
            afterwards (it held user files, so only the SKILL.md was
            removed) is recorded through
            :meth:`_remember_retained_skill_dir`, so any later registration
            — a force reinstall, ``extension update``, or switching the
            integration away and back, even in another process — may
            recreate the skill beside the user's files.
        """
        from ..integrations._file_changes import unlink_in_directory
        from ..integrations._lifecycle import _journalled, lifecycle_owns_rollback
        from ._skill_resources import locate_skills_dir

        removed_owned: List[Path] = []
        project = Path(os.path.abspath(self.project_root))

        def retire(skill_subdir: Path) -> None:
            located = locate_skills_dir(self.project_root, skill_subdir)
            if located is None:
                return
            directory, root = located
            transaction = contextlib.nullcontext()
            if root == project and not lifecycle_owns_rollback():
                # Restore SKILL.md if recording its retained directory fails.
                transaction = _journalled(root, [], [], {"retained": False}, initial={})
            with transaction:
                removed, retained_stat = unlink_in_directory(directory / "SKILL.md", root=root)
                if removed:
                    if retained_stat is not None:
                        self._remember_retained_skill_dir(extension_id, skill_subdir, retained_stat)
                    removed_owned.append(skill_subdir)

        generic_roots = {
            Path(path).parent.parent
            for path in (generic_hashes or {})
            if isinstance(path, str) and path.endswith("/SKILL.md")
        }
        for skill_subdir in self._find_extension_skill_dirs(
            skill_names, extension_id, skills_dir=skills_dir
        ):
            skill_file = skill_subdir / "SKILL.md"
            if (
                generic_hashes is not None
                and skill_file.is_symlink()
                and not skill_file.resolve().is_relative_to(
                    (self.extensions_dir / extension_id).resolve()
                )
            ):
                continue
            if generic_hashes is not None and skill_file.is_relative_to(
                self.project_root.resolve()
            ):
                relative = skill_file.relative_to(self.project_root.resolve()).as_posix()
                if Path(relative).parent.parent in generic_roots:
                    if generic_hashes.get(relative) != hashlib.sha256(
                        skill_file.read_bytes()
                    ).hexdigest():
                        continue
                    retire(skill_subdir)
                    continue
            # Remove only the extension's own output. Ownership of the
            # directory is established through the SKILL.md provenance
            # marker alone, so every other file in it is the user's (notes,
            # extra references) and must survive removal (#5381) — the same
            # per-file discipline the generic branch above applies with its
            # hash check. The directory itself goes only once it is empty.
            retire(skill_subdir)
        return removed_owned

    # -- Retained skill directories -------------------------------------------
    #
    # Per-file removal (#5381) leaves a skill directory alive when the user's
    # own files are in it. The directory then has no SKILL.md, so it carries
    # no ownership marker, and registration would skip it as an unverifiable
    # pre-existing user directory. Removal verified the ownership, though, so
    # it records such a directory here, and registration consults the record
    # instead of weakening its guard. The record is a file rather than
    # manager state because the removal and the next registration can be
    # separate operations in separate processes (``extension update``,
    # switching the integration away and back) and can outlive the
    # extension's registry entry (``remove`` followed by ``install``).

    # Each extension has its own file. A rollback journal restores whole files,
    # so with a shared one another extension's later write would look like a
    # concurrent edit and block restoring this extension's record.

    def _retained_skill_dirs_file(self, extension_id: str) -> Path:
        return self.extensions_dir / f".retained-skill-dirs.{extension_id}.json"

    def _load_retained_skill_dirs(self, extension_id: str) -> Dict[str, List[int | str]]:
        """Read the record, tolerating a missing, unreadable, or malformed file."""
        from ..file_helper import FileHelper, FileHelperError

        try:
            name = self._retained_skill_dirs_file(extension_id).relative_to(self.project_root)
            with FileHelper(self.project_root) as files:
                data = json.loads(files.read_text(name))
        except (OSError, FileHelperError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {key: identity for key, identity in data.items() if self._valid_retained_record(identity)}

    @staticmethod
    def _valid_retained_record(identity: object) -> bool:
        if not isinstance(identity, list) or len(identity) not in (3, 6):
            return False
        if not all(type(value) is int for value in identity[:2]) or identity[1] <= 0:
            return False
        if len(identity) == 3:
            return type(identity[2]) is int and identity[2] > 0
        token, device, inode, ctime = identity[2:]
        return (
            isinstance(token, str)
            and re.fullmatch(r"[0-9a-f]{32}", token) is not None
            and all(type(value) is int for value in (device, inode, ctime))
            and inode > 0
            and ctime > 0
        )

    def _save_retained_skill_dirs(
        self, extension_id: str, data: Dict[str, List[int | str]], *, require_safe_destination: bool = False,
    ) -> None:
        from ..file_helper import FileHelper, SymlinkDeniedError
        from ..integrations._file_changes import changing_file
        from ..shared_infra import (
            SymlinkedSharedPathError,
            _ensure_safe_shared_destination,
            _ensure_safe_shared_directory,
            _write_shared_text,
        )

        root = self.project_root
        path = self._retained_skill_dirs_file(extension_id)
        try:
            if data:
                _ensure_safe_shared_directory(root, path.parent)
                _write_shared_text(root, path, json.dumps(data, indent=2, sort_keys=True) + "\n")
            else:
                _ensure_safe_shared_destination(root, path, parent_must_exist=False)
                if path.is_file():
                    with FileHelper(root) as files, changing_file(path, removal=True):
                        files.delete(path.relative_to(root))
        except (SymlinkedSharedPathError, SymlinkDeniedError):
            if require_safe_destination:
                raise

    @staticmethod
    def _retained_birth_time(entry: os.stat_result) -> int:
        stamp = getattr(entry, "st_birthtime_ns", 0)
        if stamp:
            return stamp
        return round(getattr(entry, "st_birthtime", 0) * 1_000_000_000)

    def _retained_skill_dir(self, skill_subdir: Path) -> tuple[str, os.stat_result] | None:
        """Identify a real project-local directory and its project-relative key."""
        from ..file_helper import FileHelper, FileHelperError
        from ._skill_resources import locate_skills_dir

        located = locate_skills_dir(self.project_root, skill_subdir)
        if located is None:
            return None
        directory, root = located
        if root != Path(os.path.abspath(self.project_root)):
            return None
        relative = directory.relative_to(root)
        try:
            with FileHelper(root) as files:
                entry = files.directory_stat(relative)
        except (OSError, FileHelperError):
            return None
        return (relative.as_posix(), entry) if entry.st_ino > 0 else None

    @staticmethod
    def _retained_marker_path(key: str, token: int | str) -> Path:
        return Path(key) / f".specify-retained-{token}"

    def _retained_marker_matches(self, marker: Path, identity: List[int | str]) -> bool:
        from ..file_helper import FileHelper, FileHelperError

        try:
            with FileHelper(self.project_root) as files:
                entry = files.file_stat(marker)
        except (OSError, FileHelperError):
            return False
        return identity == [entry.st_dev, entry.st_ino, entry.st_ctime_ns]

    def _retained_record_matches(
        self, key: str, entry: os.stat_result, record: List[int | str],
    ) -> bool:
        if record[:2] != [entry.st_dev, entry.st_ino]:
            return False
        if len(record) == 3:
            # Older ctime-only records do not authorize a directory without
            # birth time. They cannot establish its long-lived ownership.
            return record[2] == self._retained_birth_time(entry)
        return self._retained_marker_matches(self._retained_marker_path(key, record[2]), record[3:])

    def _remember_retained_skill_dir(
        self, extension_id: str, skill_subdir: Path, removed_from: os.stat_result
    ) -> None:
        from ..file_helper import FileHelper
        from ..integrations._file_changes import changing_file
        from ..shared_infra import _exclusive_project_lock

        if self._retained_skill_dir(skill_subdir) is None:
            return
        with _exclusive_project_lock(
            self.project_root, ".retained-skill-dirs.lock", context="retained skill records",
        ):
            directory = self._retained_skill_dir(skill_subdir)
            if directory is None:
                return
            key, entry = directory
            birth_time = self._retained_birth_time(entry)
            # ctime can corroborate the immediate handoff from removal, but
            # is unsuitable for a record that must survive directory edits.
            if not os.path.samestat(entry, removed_from) or (
                (birth_time or entry.st_ctime_ns)
                != (self._retained_birth_time(removed_from) or removed_from.st_ctime_ns)
            ):
                return
            entries = self._load_retained_skill_dirs(extension_id)
            old_record = entries.get(key)
            if old_record and self._retained_record_matches(key, entry, old_record):
                return

            record: List[int | str] = [entry.st_dev, entry.st_ino]
            if birth_time > 0:
                record.append(birth_time)
            else:
                token = secrets.token_hex(16)
                marker = self._retained_marker_path(key, token)
                # A private per-directory marker survives changes to sibling
                # entries. Its own identity prevents a copied marker from
                # authorizing an unrelated directory if its inode was reused.
                with FileHelper(self.project_root) as files:
                    with changing_file(self.project_root / marker):
                        files.create_bytes(marker, b"", mode=0o600)
                    marker_entry = files.file_stat(marker)
                record.extend((token, marker_entry.st_dev, marker_entry.st_ino, marker_entry.st_ctime_ns))
            entries[key] = record
            self._save_retained_skill_dirs(extension_id, entries, require_safe_destination=True)

    def _is_retained_skill_dir(self, extension_id: str, skill_subdir: Path) -> bool:
        directory = self._retained_skill_dir(skill_subdir)
        if directory is None:
            return False
        key, entry = directory
        record = self._load_retained_skill_dirs(extension_id).get(key)
        return record is not None and self._retained_record_matches(key, entry, record)

    def _forget_retained_skill_dir(
        self, extension_id: str, skill_subdir: Path
    ) -> None:
        if self._retained_skill_dir(skill_subdir) is None:
            return
        with self._retained_skill_dirs_lock():
            forgotten = self._drop_retained_record(extension_id, skill_subdir)
        self._retire_retained_markers(extension_id, [forgotten])

    def _retained_skill_dirs_lock(self):
        """Serialize record updates. The lock is not reentrant."""
        from ..shared_infra import _exclusive_project_lock

        return _exclusive_project_lock(
            self.project_root, ".retained-skill-dirs.lock", context="retained skill records",
        )

    def _drop_retained_record(
        self, extension_id: str, skill_subdir: Path
    ) -> tuple[Path, str, List[int | str]] | None:
        """Remove one record while the caller holds the lock, and return it."""
        directory = self._retained_skill_dir(skill_subdir)
        if directory is None:
            return None
        key, _ = directory
        entries = self._load_retained_skill_dirs(extension_id)
        record = entries.pop(key, None)
        if record is None:
            return None
        self._save_retained_skill_dirs(extension_id, entries)
        return skill_subdir, key, record

    def _retire_retained_markers(
        self, extension_id: str, forgotten: Iterable[tuple[Path, str, List[int | str]] | None],
    ) -> None:
        """Delete the markers of dropped records after the lock is released."""
        from ..integrations._lifecycle import after_lifecycle_commit

        for skill_subdir, key, record in filter(None, forgotten):
            if len(record) == 6:
                # Rollback can restore the record, but recreating a deleted
                # marker would change its identity and invalidate that record.
                after_lifecycle_commit(
                    functools.partial(self._delete_retained_marker, extension_id, skill_subdir, key, record)
                )

    def _delete_retained_marker(
        self, extension_id: str, skill_subdir: Path, key: str, record: List[int | str],
    ) -> None:
        import warnings

        from ..file_helper import FileHelper, FileHelperError
        from ..shared_infra import _exclusive_project_lock

        try:
            with _exclusive_project_lock(
                self.project_root, ".retained-skill-dirs.lock", context="retained skill records",
            ):
                if self._load_retained_skill_dirs(extension_id).get(key) == record:
                    # A later removal still needs this marker.
                    return
                directory = self._retained_skill_dir(skill_subdir)
                if directory is None or directory[0] != key or not self._retained_record_matches(
                    key, directory[1], record,
                ):
                    return
                with FileHelper(self.project_root) as files:
                    files.delete(self._retained_marker_path(key, record[2]))
        except FileNotFoundError:
            pass
        except (OSError, FileHelperError) as exc:
            warnings.warn(f"Could not remove retained skill marker for '{key}': {exc}", stacklevel=2)

    def _extension_owned_skill_names(
        self, skill_names: List[str], extension_id: str
    ) -> List[str]:
        """Return the subset of *skill_names* still marker-verified anywhere.

        ``registered_skills`` is a single flat list shared across every
        agent this extension has ever been activated under (skills are
        only ever rendered for the currently active agent, so there is no
        per-agent registry key to consult). A name can therefore still be
        globally owned by this extension even after it's removed from one
        particular agent's directory, if an earlier activation under a
        *different* agent left its own marker-verified mirror behind.

        This scans the same candidate directories (every configured
        agent's skills folder, deduped by shared path, plus the default
        skills directory) as the fallback branch of
        :meth:`_unregister_extension_skills`, but read-only: no directory
        is created and a name is only kept if at least one candidate
        directory contains a ``SKILL.md`` whose ``metadata.source`` field
        matches this exact extension (the same ownership marker
        :meth:`_register_extension_skills` writes), so an unrelated
        directory or user-created skill of the same name can't cause a
        false positive. Symlink/containment safety mirrors the existing
        fallback scan: each candidate path is resolved and the resulting
        skill subdirectory is required to stay within it before any file
        is read.
        """
        if not skill_names:
            return []

        from ..shared_infra import _validate_safe_shared_directory
        from ._skill_resources import skill_name_parts

        marker = f"extension:{extension_id}"
        owned: set = set()
        for (
            skills_candidate,
            trusted_root,
        ) in self._extension_skill_candidate_dirs().items():
            if len(owned) == len(skill_names):
                break  # every name already confirmed owned somewhere
            if not skills_candidate.is_dir():
                continue
            # Reject the candidate directory itself (any path component)
            # if it's a symlink escaping the project root, before probing
            # anything inside it. Resolving it and only checking children
            # relative to the already-resolved candidate (the previous
            # approach) would silently follow the symlink instead of
            # rejecting it, letting a marker-matching SKILL.md outside the
            # project be falsely attributed.
            try:
                _validate_safe_shared_directory(trusted_root, skills_candidate)
            except (ValueError, OSError):
                continue
            for skill_name in skill_names:
                if skill_name in owned:
                    continue
                name_parts = skill_name_parts(skill_name)
                if name_parts is None:
                    continue
                skill_subdir = skills_candidate.joinpath(*name_parts)
                # Validate every path component down to the skill's own
                # subdirectory, not just the already-validated candidate
                # parent: a per-skill child can itself be a symlink to
                # another directory whose resolved target still lands
                # inside this same candidate, which the previous
                # resolve()+relative_to() containment check alone would
                # not catch (#2948).
                try:
                    _validate_safe_shared_directory(trusted_root, skill_subdir)
                except (ValueError, OSError):
                    continue
                if not skill_subdir.is_dir():
                    continue
                skill_md = skill_subdir / "SKILL.md"
                if not skill_md.is_file():
                    continue
                try:
                    from ..agents import CommandRegistrar as _Registrar

                    raw = skill_md.read_text(encoding="utf-8")
                    fm, _ = _Registrar.parse_frontmatter(raw)
                    source = (
                        fm.get("metadata", {}).get("source", "")
                        if isinstance(fm, dict)
                        else ""
                    )
                except (OSError, UnicodeDecodeError, Exception):
                    continue
                if source == marker:
                    owned.add(skill_name)

        return [name for name in skill_names if name in owned]

    def check_compatibility(
        self, manifest: ExtensionManifest, speckit_version: str
    ) -> bool:
        """Check if extension is compatible with current spec-kit version.

        Args:
            manifest: Extension manifest
            speckit_version: Current spec-kit version

        Returns:
            True if compatible

        Raises:
            CompatibilityError: If extension is incompatible
        """
        required = manifest.requires_speckit_version

        # Parse version specifier (e.g., ">=0.1.0,<2.0.0")
        # Defense in depth: the manifest validator now rejects a non-string
        # requires.speckit_version, but this method is public and also reachable
        # with a hand-built manifest object. ``InvalidSpecifier`` alone does not
        # cover a non-string -- scalars raise TypeError from the constructor, and
        # a list/dict is iterable so it constructs here and only breaks inside
        # .contains(). Reject up front so this always reports a CompatibilityError.
        if not isinstance(required, str):
            raise CompatibilityError(
                "Invalid version specifier: expected a string, got "
                f"{type(required).__name__} ({required!r})"
            )
        try:
            SpecifierSet(required)  # Just to validate
        except InvalidSpecifier:
            raise CompatibilityError(f"Invalid version specifier: {required}")

        if not version_satisfies(speckit_version, required):
            raise CompatibilityError(
                f"Extension requires spec-kit {required}, "
                f"but {speckit_version} is installed.\n"
                f"Upgrade spec-kit with: {REINSTALL_COMMAND}"
            )

        return True

    def install_from_directory(
        self,
        source_dir: Path,
        speckit_version: str,
        register_commands: bool = True,
        priority: int = 10,
        link_commands: bool = False,
        force: bool = False,
        *,
        catalog_name: str | None = None,
    ) -> ExtensionManifest:
        """Install extension from a local directory.

        Args:
            source_dir: Path to extension directory
            speckit_version: Current spec-kit version
            register_commands: If True, register commands with AI agents
            priority: Resolution priority (lower = higher precedence, default 10)
            link_commands: If True, register rendered agent artifacts as
                symlinks to a dev cache when supported by the OS.
            force: If True and extension is already installed, remove it first
                   before proceeding with installation

        Returns:
            Installed extension manifest

        Raises:
            ValidationError: If manifest is invalid or priority is invalid
            CompatibilityError: If extension is incompatible
        """
        # Validate priority
        if priority < 1:
            raise ValidationError("Priority must be a positive integer (1 or higher)")

        # Load and validate manifest
        manifest_path = source_dir / "extension.yml"
        manifest = ExtensionManifest(manifest_path)

        # Check compatibility
        self.check_compatibility(manifest, speckit_version)

        # Preserve ownership across a force reinstall, whose removal precedes rendering.
        from ._skill_resources import recorded_resource_hashes

        previous_metadata = self.registry.get(manifest.id) or {}
        previous_resource_hashes = recorded_resource_hashes(previous_metadata)

        # Check if already installed
        if self.registry.is_installed(manifest.id):
            if not force:
                raise ExtensionError(
                    f"Extension '{manifest.id}' is already installed. "
                    f"Use 'specify extension remove {manifest.id}' first, "
                    f"or retry with --force to overwrite."
                )

        # Reject manifests that would shadow core commands or installed extensions.
        self._validate_install_conflicts(manifest)

        from .. import load_init_options

        active_options = load_init_options(self.project_root)
        generic_active = isinstance(active_options, dict) and active_options.get("ai") == "generic"
        if register_commands and manifest.commands:
            state, state_error = try_read_integration_json(self.project_root)
            if state_error is not None and generic_active:
                detail = (
                    f"integration state schema {state_error.schema} is newer than supported "
                    f"schema {INTEGRATION_STATE_SCHEMA}; upgrade Spec Kit"
                    if state_error.kind == "schema_too_new"
                    else state_error.detail or state_error.kind
                )
                raise ExtensionError(
                    "Cannot register extension commands: cannot read integration settings: "
                    f"{detail}"
                )
            generic_default = default_integration_key(state) == "generic" if state else False
            if state is not None and (generic_default or generic_active):
                if generic_default != generic_active:
                    raise ExtensionError(
                        "Cannot register generic extension commands: generic integration "
                        "and init options disagree"
                    )
                parsed_options = integration_setting(state, "generic").get("parsed_options")
                configured_skills = (
                    parsed_options.get("skills", False)
                    if isinstance(parsed_options, dict) else False
                )
                init_skills = active_options.get("ai_skills", False)
                if (
                    not isinstance(configured_skills, bool)
                    or not isinstance(init_skills, bool)
                    or configured_skills != init_skills
                ):
                    raise ExtensionError(
                        "Cannot register generic extension commands: generic integration "
                        "and init options disagree on skills mode"
                    )
        if register_commands and generic_active and manifest.commands:
            from ..integrations.generic import registration_directory

            try:
                output_dir = registration_directory(self.project_root)
            except (OSError, ValueError) as exc:
                raise ExtensionError(f"Cannot register generic extension commands: {exc}") from exc
            source_root = source_dir.resolve()
            for command in manifest.commands:
                source_file = (source_root / command["file"]).resolve()
                if not source_file.is_relative_to(source_root) or not source_file.is_file():
                    raise ExtensionError(
                        "Cannot register generic extension commands: missing source "
                        f"'{command['file']}'"
                    )
                try:
                    source_file.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise ExtensionError(
                        "Cannot register generic extension commands: unreadable source "
                        f"'{command['file']}': {exc}"
                    ) from exc
            skills = is_ai_skills_enabled(active_options)
            names = (
                {self._skill_name_for_command(command["name"]) for command in manifest.commands}
                if skills else self._collect_manifest_command_names(manifest)
            )
            owned = (
                set(self._generic_owned_names(
                    self.registry.get(manifest.id) or {}, list(names),
                    skills=skills, extension_id=manifest.id,
                ))
                if force and self.registry.is_installed(manifest.id) else set()
            )
            for name in sorted(names):
                target = output_dir / name if skills else output_dir / f"{name}.md"
                if not (target.exists() or target.is_symlink()):
                    continue
                if name in owned and (
                    not skills or self._generic_reinstall_resource_only_dir(
                        target, previous_resource_hashes,
                    )
                ):
                    continue
                raise ExtensionError(
                    "Cannot register generic extension commands: existing invocation "
                    f"artifact or directory '{target}' cannot be replaced safely"
                )

        # Refuse to install an extension from its own install destination — with
        # --force this would delete the source before copying it (issue #2990).
        dest_dir = self.extensions_dir / manifest.id
        try:
            same_location = source_dir.resolve(strict=False) == dest_dir.resolve(
                strict=False
            )
        except (OSError, RuntimeError):
            same_location = source_dir.absolute() == dest_dir.absolute()
        if same_location:
            raise ValidationError(
                f"Source path is the install destination for '{manifest.id}' "
                f"({dest_dir}). Refusing to proceed to avoid deleting the "
                f"extension. Install from a copy in a different location instead."
            )

        from ..integrations._file_changes import after_file_change, before_file_change, changing_file

        package_paths = (
            dest_dir, self.extensions_dir / ".backup" / manifest.id,
            self._rescue_staging_dir(manifest.id),
        )
        for package_path in package_paths:
            before_file_change(package_path, removal=True)

        # Load and validate .extensionignore before removing the old install or
        # reading/creating the rescue staging directory. The loader can raise
        # ValidationError (invalid UTF-8) or OSError; failing first keeps the
        # kept config authoritative in its documented location rather than
        # leaving a staging copy that a retry (after the user edits the kept
        # config) would reload and use to overwrite the newer bytes. Staging
        # left by an earlier destructive attempt is intentionally left intact.
        # Resources are resolved against what the copy will keep, so a missing
        # or ignored resource also fails before the old install is removed.
        from ._skill_resources import resolve_skill_resources

        ignore_fn = self._load_extensionignore(source_dir)
        for command in manifest.commands:
            if command.get("resources"):
                resolve_skill_resources(
                    source_dir, command["resources"], ignore=ignore_fn,
                )

        # Remove existing installation AFTER all validations pass so that a
        # validation failure doesn't leave the user with a half-uninstalled
        # extension (configs stranded in .backup/).
        did_remove = False
        if force and self.registry.is_installed(manifest.id):
            # Clear any stale backup from a previous remove so that only the
            # backup produced by the current remove() call is restored later.
            backup_config_dir = self.extensions_dir / ".backup" / manifest.id
            # Check is_symlink first: is_dir() follows symlinks so a
            # symlink-to-directory would pass, but rmtree() raises on them.
            try:
                if backup_config_dir.is_symlink():
                    backup_config_dir.unlink()
                elif backup_config_dir.is_dir():
                    shutil.rmtree(backup_config_dir)
                elif backup_config_dir.exists():
                    backup_config_dir.unlink()
                did_remove = self.remove(manifest.id)
            finally:
                after_file_change(dest_dir)
                after_file_change(backup_config_dir)

        # Rescue any config files left behind by a prior `remove --keep-config`.
        # When an extension is removed with --keep-config, it is no longer in
        # the registry but its config files remain in dest_dir.  A subsequent
        # plain (non-force) install would delete that directory unconditionally,
        # silently discarding the preserved config.  We read those files into
        # memory and also write a durable staging copy outside dest_dir so
        # that a partial rmtree, failed copytree, or partial restore cannot
        # permanently discard the user's original bytes on a retry.  The
        # staging dir is removed only after every config has been successfully
        # restored.
        stranded_configs: dict[str, tuple[bytes, int]] = {}
        rescue_staging_dir = self._rescue_staging_dir(manifest.id)
        # A staging directory is trusted only when this completion marker is
        # present.  The marker is written after every staged file is complete
        # and removed before the non-atomic cleanup, so a crash mid-staging or
        # mid-cleanup can never leave a partial directory that a retry mistakes
        # for a complete durable backup.
        rescue_complete_marker = rescue_staging_dir / ".rescue-complete"
        staging_is_complete = (
            rescue_staging_dir.is_dir()
            and not rescue_staging_dir.is_symlink()
            and rescue_complete_marker.is_file()
            and not rescue_complete_marker.is_symlink()
        )

        if staging_is_complete and not self.registry.is_installed(manifest.id):
            # A previous install attempt staged the configs but never
            # completed cleanly.  Reload from the durable backup so the
            # original bytes are used on retry rather than whatever
            # mixture of packaged defaults and partial restores remains
            # on disk.  Only load non-symlinked files whose names match
            # the two recognised config suffixes so a tampered staging
            # directory cannot inject arbitrary files.
            #
            # A complete staging directory proves only that staging finished,
            # not that dest_dir was ever modified: a crash after staging was
            # synced but before the rmtree below leaves the live kept config
            # intact. If the user then edits that live config before retrying,
            # blindly preferring the staged bytes would silently overwrite the
            # newer config. The staged and live copies are indistinguishable
            # in provenance from disk alone (a genuine post-crash edit vs. a
            # packaged default written by a partially-completed copytree), so
            # when a live config disagrees with its staged copy we must not
            # silently pick either — preserve both and abort, letting the user
            # resolve it. dest_dir is still untouched here, so raising is safe.
            def _recognized_config_names(
                directory: Path, *, follow_symlinks: bool = True
            ) -> set[str]:
                names: set[str] = set()
                if not directory.is_dir():
                    return names
                for entry in directory.iterdir():
                    if not entry.name.endswith(
                        ("-config.yml", "-config.local.yml")
                    ):
                        continue
                    if follow_symlinks:
                        if entry.is_file() and not entry.is_symlink():
                            names.add(entry.name)
                    else:
                        # Include symlinks without following them so that
                        # live-only symlinked configs are detected and
                        # preserved rather than silently deleted.
                        if entry.is_file() or entry.is_symlink():
                            names.add(entry.name)
                return names

            conflicting: set[str] = set()
            staged_names = _recognized_config_names(rescue_staging_dir)
            live_names = _recognized_config_names(
                dest_dir, follow_symlinks=False
            )

            def _matches_source_config_baseline(config_name: str) -> bool:
                source_file = source_dir / config_name
                live_file = dest_dir / config_name
                if source_file.is_symlink() or live_file.is_symlink():
                    return False
                if not source_file.is_file() or not live_file.is_file():
                    return False
                try:
                    source_stat = source_file.stat()
                    source_bytes = source_file.read_bytes()
                    live_stat = live_file.stat()
                    live_bytes = live_file.read_bytes()
                except OSError:
                    return False
                return live_bytes == source_bytes and stat.S_IMODE(
                    live_stat.st_mode
                ) == stat.S_IMODE(source_stat.st_mode)

            # A live-only config created after the interrupted attempt is not
            # enumerated by staging, so without this it would be silently
            # deleted by the rmtree below and its bytes lost. Live-only files
            # that still match the current package baseline are safe: they were
            # copied by the interrupted install and can be recreated on retry.
            # Only truly divergent live-only configs are conflicts.
            live_only = live_names - staged_names
            conflicting.update(
                name
                for name in live_only
                if not _matches_source_config_baseline(name)
            )
            # Load original permission bits from the sidecar JSON written by
            # the staging step.  Staged files are kept at mode 0o600 so that
            # rmtree always succeeds on Windows, so staged_stat.st_mode would
            # always be 0o600 and must not be used for mode comparisons or
            # restoration; the sidecar records the true original mode.
            rescue_modes_file = rescue_staging_dir / ".rescue-modes.json"
            _staged_modes: dict[str, int] = {}
            if rescue_modes_file.is_file() and not rescue_modes_file.is_symlink():
                try:
                    _loaded_modes = json.loads(rescue_modes_file.read_bytes())
                except (OSError, ValueError):
                    # Ignore unreadable/invalid sidecar metadata and fall back
                    # to each staged file's mode for compatibility.
                    pass
                else:
                    # json.loads() succeeds for any valid JSON document, so a
                    # sidecar containing e.g. `[]` or a string would otherwise
                    # crash later at _staged_modes.get() or stat.S_IMODE().
                    # Accept only a mapping of string filenames to integer modes
                    # (bool is rejected despite subclassing int); anything else
                    # falls back to each staged file's own mode.
                    if isinstance(_loaded_modes, dict) and all(
                        isinstance(name, str)
                        and isinstance(recorded_mode, int)
                        and not isinstance(recorded_mode, bool)
                        for name, recorded_mode in _loaded_modes.items()
                    ):
                        _staged_modes = _loaded_modes
            for staged_name in sorted(staged_names):
                staged_file = rescue_staging_dir / staged_name
                # A staged backup that cannot be read or stat'ed must not
                # crash the retry with a raw OSError: like an uncomparable
                # live config below, treat it as a conflict so both copies
                # are preserved and the user resolves it while dest_dir is
                # still untouched. Every sibling read in this path (live
                # twin, packaged baseline, mode sidecar) already catches
                # OSError.
                try:
                    staged_stat = staged_file.stat()
                    staged_bytes = staged_file.read_bytes()
                except OSError:
                    conflicting.add(staged_name)
                    continue
                # Prefer the sidecar-recorded mode; fall back to the staged
                # file's own mode for backwards-compat with staging dirs
                # written before the sidecar was introduced.
                staged_mode = _staged_modes.get(
                    staged_name, stat.S_IMODE(staged_stat.st_mode)
                )
                live_file = dest_dir / staged_name
                if live_file.is_symlink():
                    # A user may have replaced the live config with a symlink
                    # after the interrupted attempt. It cannot be compared by
                    # bytes/mode against the staged copy, and the rmtree below
                    # would silently delete this newer choice and restore the
                    # older staged file. Treat any live symlink as a conflict so
                    # both are preserved and the user resolves it.
                    conflicting.add(staged_name)
                elif live_file.is_file():
                    # A live config that cannot be read or stat'ed must not be
                    # treated as non-conflicting: the rmtree below would delete
                    # it and restore the stale staged copy. Abort while dest_dir
                    # is untouched so no newer or permission-restricted config is
                    # lost. Divergence also includes permission-only edits (for
                    # example tightening a secret-bearing config from 0644 to
                    # 0600), which byte equality alone would miss and then revert.
                    try:
                        live_stat = live_file.stat()
                        live_bytes = live_file.read_bytes()
                    except OSError:
                        conflicting.add(staged_name)
                    else:
                        if live_bytes != staged_bytes or stat.S_IMODE(
                            live_stat.st_mode
                        ) != staged_mode:
                            conflicting.add(staged_name)
                stranded_configs[staged_name] = (staged_bytes, staged_mode)
            if conflicting:
                # Split into two cases for accurate user guidance: files that
                # exist in both locations but have diverged, and files that
                # exist only in the live directory with no rescue-backup copy.
                both_diverged = conflicting - live_only
                live_only_conflict = conflicting & live_only
                msg_parts: list[str] = [
                    f"Preserved extension config conflict for '{manifest.id}':"
                ]
                if both_diverged:
                    names = ", ".join(sorted(both_diverged))
                    msg_parts.append(
                        f"The current config(s) ({names}) in {dest_dir} differ"
                        f" from their rescued backup in {rescue_staging_dir}."
                        " Both copies have been preserved."
                    )
                if live_only_conflict:
                    names = ", ".join(sorted(live_only_conflict))
                    msg_parts.append(
                        f"The config(s) ({names}) exist only in {dest_dir}"
                        f" with no counterpart in the rescued backup at"
                        f" {rescue_staging_dir}."
                    )
                msg_parts.append(
                    f"Reconcile {dest_dir} and {rescue_staging_dir} to the"
                    f" desired final state, delete {rescue_staging_dir},"
                    " then reinstall."
                )
                raise ValidationError(" ".join(msg_parts))
        elif (
            dest_dir.exists()
            and not self.registry.is_installed(manifest.id)
            and (
                self._has_keep_config_marker(dest_dir)
                or self._is_legacy_keep_config_leftover(dest_dir)
            )
        ):
            for cfg_file in (
                list(dest_dir.glob("*-config.yml"))
                + list(dest_dir.glob("*-config.local.yml"))
            ):
                if cfg_file.is_symlink():
                    # `remove --keep-config` preserves a symlinked config
                    # because Path.is_file() follows symlinks. Its bytes cannot
                    # be safely rescued (the target may live outside dest_dir),
                    # and the rmtree below would delete the link and silently
                    # discard the kept configuration. Reject the reinstall while
                    # dest_dir is untouched so the user resolves it rather than
                    # losing the linked config.
                    raise ValidationError(
                        "Preserved extension config for "
                        f"'{manifest.id}' is a symlink ({cfg_file.name}) in "
                        f"{dest_dir}, which cannot be safely rescued during "
                        "reinstall. Resolve manually — replace the symlink with "
                        "a regular file or remove it — then reinstall."
                    )
                if cfg_file.is_file():
                    # A kept config that cannot be read or stat'ed must not
                    # crash the reinstall with a raw OSError — and must not
                    # reach the rmtree below unrescued. Like the symlink
                    # guard above, reject while dest_dir is untouched so the
                    # preserved bytes are never lost.
                    try:
                        stranded_configs[cfg_file.name] = (
                            cfg_file.read_bytes(),
                            cfg_file.stat().st_mode,
                        )
                    except OSError as exc:
                        raise ValidationError(
                            "Preserved extension config for "
                            f"'{manifest.id}' cannot be read "
                            f"({cfg_file.name}) in {dest_dir}: {exc}. "
                            "Resolve manually — fix its permissions or "
                            "remove it — then reinstall."
                        ) from exc

        if stranded_configs and not staging_is_complete:
            # Write a durable backup outside dest_dir before any
            # destructive operation so the original bytes survive a
            # crash or partial failure at any later step.  The staging
            # dir is cleaned up only after every restore succeeds.
            #
            # Any pre-existing staging dir here lacks the completion marker
            # (staging_is_complete is False), so it is a stale partial from an
            # interrupted attempt — remove it first for a clean write.
            if rescue_staging_dir.is_symlink():
                rescue_staging_dir.unlink()
            elif rescue_staging_dir.is_dir():
                shutil.rmtree(rescue_staging_dir)
            elif rescue_staging_dir.exists():
                rescue_staging_dir.unlink()
            try:
                rescue_staging_dir.mkdir(parents=True, exist_ok=True)
                for filename, (content, mode) in stranded_configs.items():
                    staged = rescue_staging_dir / filename
                    # Create the staging file with mode 0600 before writing so
                    # the preserved bytes are never transiently readable by other
                    # local users, even on a umask that would produce 0644.
                    # O_BINARY (0 on POSIX) is required so Windows does not open
                    # the descriptor in text mode and translate the preserved
                    # bytes' "\n" into "\r\n" as they are written.
                    fd = os.open(
                        str(staged),
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                        0o600,
                    )
                    try:
                        # os.write() may write fewer bytes than requested, so
                        # loop until the whole buffer is on disk — a truncated
                        # "durable" backup would be trusted over the intact
                        # config on a retry and cause silent data loss.
                        view = memoryview(content)
                        written = 0
                        while written < len(view):
                            written += os.write(fd, view[written:])
                        # Do NOT chmod the staged file: setting a read-only
                        # mode (e.g. 0o444) makes the file undeletable on
                        # Windows and causes shutil.rmtree to fail during
                        # cleanup.  Original modes are recorded separately in
                        # .rescue-modes.json so they can be reapplied when the
                        # config is actually restored.
                        _fsync_fd(fd)
                    finally:
                        os.close(fd)
                # Persist the original permission bits in a sidecar JSON file
                # so a retry can correctly reapply them even though the staged
                # files themselves are kept at their creation mode (0o600).
                rescue_modes_file = rescue_staging_dir / ".rescue-modes.json"
                modes_payload = json.dumps(
                    {
                        filename: stat.S_IMODE(mode)
                        for filename, (_, mode) in stranded_configs.items()
                    },
                    sort_keys=True,
                ).encode()
                modes_fd = os.open(
                    str(rescue_modes_file),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    0o600,
                )
                try:
                    view = memoryview(modes_payload)
                    written = 0
                    while written < len(view):
                        written += os.write(modes_fd, view[written:])
                    _fsync_fd(modes_fd)
                finally:
                    os.close(modes_fd)
                # Flush the staging directory metadata before publishing the
                # completion marker so a crash cannot leave a visible marker with
                # only a subset of staged files.
                _fsync_directory(rescue_staging_dir)
                # Write the completion marker only after every staged file is
                # fully written so a retry trusts staging only when it is whole.
                marker_fd = os.open(
                    str(rescue_complete_marker),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
                try:
                    _fsync_fd(marker_fd)
                finally:
                    os.close(marker_fd)
                _fsync_directory(rescue_staging_dir)
                _fsync_directory(rescue_staging_dir.parent)
            except BaseException:
                # Durable staging failed (or was interrupted).  Continuing with
                # only the in-memory copy would reintroduce the permanent-loss
                # path this staging exists to close: the rmtree below could
                # delete the originals and a later restore failure would leave
                # no on-disk copy.  dest_dir is still untouched here, so clean
                # up the partial staging dir and abort the install instead of
                # proceeding destructively.
                shutil.rmtree(rescue_staging_dir, ignore_errors=True)
                raise
            finally:
                after_file_change(rescue_staging_dir)

        after_file_change(rescue_staging_dir)
        after_file_change(self.extensions_dir / ".backup" / manifest.id)

        # Install extension (dest_dir computed above during self-install guard)
        def _restore_stranded_config_file(
            target: Path, content: bytes, preserved_mode: int
        ) -> None:
            tmp_path: Path | None = None
            try:
                # A short fixed prefix, not f".{target.name}.": the preserved
                # config filename may itself already be near the filesystem's
                # per-component byte limit, and NamedTemporaryFile appends a
                # random suffix to the prefix — reusing the full name would push
                # the temp file past the limit and raise ENAMETOOLONG on every
                # retry. tempfile already guarantees collision avoidance.
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=target.parent,
                    prefix=".cfg-restore.",
                    delete=False,
                ) as tmp:
                    tmp_path = Path(tmp.name)
                    tmp.write(content)
                    tmp.flush()
                    _fsync_fd(tmp.fileno())
                try:
                    tmp_path.chmod(stat.S_IMODE(preserved_mode))
                except (NotImplementedError, OSError):
                    pass  # Best-effort; chmod may not be supported on all platforms.
                os.replace(tmp_path, target)
                try:
                    target_fd = os.open(str(target), os.O_RDONLY)
                except (AttributeError, OSError, NotImplementedError):
                    target_fd = None
                try:
                    if target_fd is not None:
                        _fsync_fd(target_fd)
                finally:
                    if target_fd is not None:
                        try:
                            os.close(target_fd)
                        except OSError:
                            pass  # best-effort close during cleanup; ignore errors
                _fsync_directory(target.parent)
            except BaseException:
                if tmp_path is not None and tmp_path.exists():
                    tmp_path.unlink()
                raise

        before_file_change(dest_dir, removal=True)
        try:
            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            try:
                shutil.copytree(source_dir, dest_dir, ignore=ignore_fn)
            except BaseException:
                # Restore rescued configs before completing this package mutation.
                if stranded_configs:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    for filename, (content, mode) in stranded_configs.items():
                        target = dest_dir / filename
                        _restore_stranded_config_file(target, content, mode)
                raise
            for filename, (content, mode) in stranded_configs.items():
                target = dest_dir / filename
                _restore_stranded_config_file(target, content, mode)
        finally:
            after_file_change(dest_dir)

        # NOTE: the durable staging backup is intentionally NOT cleaned up
        # here.  Command/skill/hook registration and the final registry.add()
        # below can still fail; if we discarded the backup and provenance now,
        # such a failure would leave the extension unregistered with no durable
        # rescue copy, so the next plain retry would skip rescue and overwrite
        # the restored user config with packaged defaults.  Cleanup is deferred
        # until after registry.add() succeeds (see post-commit cleanup below).

        def rollback_install_resources() -> None:
            from ._skill_resources import retire_skill_resources, written_resource_hashes

            # Retire exactly the files this attempt wrote, not records inherited
            # from a previous install.
            written_hashes = written_resource_hashes(
                self.project_root, resource_hashes, attempt_resource_writes,
            )
            skill_names = {
                self._skill_name_for_command(name)
                for command in manifest.commands
                for name in [command["name"], *(command.get("aliases") or [])]
            }
            retire_skill_resources(self.project_root, manifest.id, written_hashes, skill_names)

        def rollback_generic_registration() -> None:
            from ..shared_infra import _validate_safe_shared_directory

            rollback_install_resources()
            root = self.project_root.resolve()
            installed_root = dest_dir.resolve()
            for name in names:
                path = output_dir / name / "SKILL.md" if skills else output_dir / f"{name}.md"
                try:
                    _validate_safe_shared_directory(root, path.parent)
                except (OSError, ValueError):
                    continue
                if path.is_symlink():
                    if not path.resolve().is_relative_to(installed_root):
                        continue
                elif not path.is_file():
                    if skills and path.parent.is_dir():
                        try:
                            path.parent.rmdir()
                        except OSError:
                            pass
                    continue
                path.unlink()
                if skills:
                    try:
                        path.parent.rmdir()
                    except OSError:
                        pass

            preserved = set(stranded_configs)
            if did_remove:
                backup_dir = self.extensions_dir / ".backup" / manifest.id
                if backup_dir.is_dir() and not backup_dir.is_symlink():
                    for config_file in backup_dir.iterdir():
                        if (
                            config_file.is_file()
                            and not config_file.is_symlink()
                            and config_file.name.endswith(("-config.yml", "-config.local.yml"))
                        ):
                            shutil.copy2(config_file, dest_dir / config_file.name)
                            preserved.add(config_file.name)
            if preserved:
                for child in dest_dir.iterdir():
                    if child.name in preserved:
                        continue
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                (dest_dir / ".keep-config").write_text("", encoding="utf-8")
            else:
                shutil.rmtree(dest_dir)

        hooks_started = False
        registry_started = False
        from ._skill_resources import resolve_skill_resources, track_skill_resource_writes

        write_tracking = contextlib.ExitStack()
        attempt_resource_writes = write_tracking.enter_context(track_skill_resource_writes())
        try:
            # Register commands with AI agents (active integration only, #2948)
            resource_hashes = {} if did_remove else copy.deepcopy(previous_resource_hashes)

            for command in manifest.commands:
                if command.get("resources"):
                    resolve_skill_resources(dest_dir, command["resources"])
            registered_commands = {}
            if register_commands:
                registered_commands = self._register_commands_for_active_agent(
                    manifest, dest_dir, link_outputs=link_commands,
                    previous_resource_hashes=previous_resource_hashes,
                    resource_hashes=resource_hashes, overwrite_modified=force,
                )

            # Auto-register extension commands as agent skills when skills mode
            # was used during project initialisation (feature parity).
            registered_skills = self._register_extension_skills(
                manifest, dest_dir, link_outputs=link_commands,
                previous_resource_hashes=resource_hashes,
                resource_hashes=resource_hashes, overwrite_modified=force,
            )
            if register_commands and generic_active and manifest.commands:
                expected = set(names)
                actual = set(
                    registered_skills if skills else registered_commands.get("generic", [])
                )
                missing = expected - actual
                if missing:
                    raise ExtensionError(
                        "Cannot register generic extension commands: missing invocation "
                        f"artifacts for {', '.join(sorted(missing))}"
                    )
            generic_hashes = (
                self._generic_artifact_hashes(registered_commands, registered_skills)
                if generic_active else {}
            )

            # Register hooks and update installed list in extensions.yml
            hook_executor = HookExecutor(self.project_root)
            hooks_started = True
            hook_executor.register_hooks(manifest)

            # Restore config files from backup when --force triggered a removal.
            # Only restore *.yml config files to match what remove() backs up,
            # so unexpected artifacts in .backup/ are not resurrected.
            if did_remove:
                backup_config_dir = self.extensions_dir / ".backup" / manifest.id
                if backup_config_dir.is_symlink():
                    backup_config_dir.unlink()
                elif backup_config_dir.is_dir():
                    for cfg_file in backup_config_dir.iterdir():
                        if (
                            cfg_file.is_file()
                            and not cfg_file.is_symlink()
                            and (
                                cfg_file.name.endswith("-config.yml")
                                or cfg_file.name.endswith("-config.local.yml")
                            )
                        ):
                            with changing_file(dest_dir / cfg_file.name):
                                shutil.copy2(cfg_file, dest_dir / cfg_file.name)
                elif backup_config_dir.exists():
                    backup_config_dir.unlink()

            normalized_catalog_name = (
                catalog_name.strip() if isinstance(catalog_name, str) else ""
            )
            source = (
                {"kind": "catalog", "catalog": normalized_catalog_name}
                if normalized_catalog_name
                else "local"
            )
            registry_started = True
            registry_entry = {
                "version": manifest.version,
                "source": source,
                "manifest_hash": manifest.get_hash(),
                "enabled": True,
                "priority": priority,
                "registered_commands": registered_commands,
                "registered_skills": registered_skills,
            }
            if resource_hashes:
                registry_entry["skill_resource_hashes"] = resource_hashes
            if generic_active:
                registry_entry["generic_artifact_hashes"] = generic_hashes
            self.registry.add(manifest.id, registry_entry)
        except Exception as exc:
            # Any failed commit must retire outputs before the original error
            # is re-raised, including errors from hook serialization.
            if register_commands and generic_active and manifest.commands:
                rollback_errors = []
                if registry_started:
                    try:
                        self.registry.remove(manifest.id)
                    except Exception as error:
                        rollback_errors.append(f"registry: {error}")
                if hooks_started:
                    try:
                        hook_executor.unregister_hooks(manifest.id)
                    except Exception as error:
                        rollback_errors.append(f"hooks: {error}")
                try:
                    with changing_file(dest_dir, removal=True):
                        rollback_generic_registration()
                except Exception as error:
                    rollback_errors.append(f"artifacts: {error}")
                if rollback_errors:
                    raise ExtensionError(
                        f"Generic registration failed ({exc}); rollback failed: "
                        + "; ".join(rollback_errors)
                    ) from exc
            else:
                try:
                    rollback_install_resources()
                except Exception as error:
                    raise ExtensionError(
                        f"Extension registration failed ({exc}); resource rollback failed: {error}"
                    ) from exc
            raise
        finally:
            write_tracking.close()

        if did_remove:
            backup_config_dir = self.extensions_dir / ".backup" / manifest.id
            if backup_config_dir.is_dir() and not backup_config_dir.is_symlink():
                # Retain the backup until registry commit so failed force
                # reinstalls can still restore the user's configuration.
                try:
                    with changing_file(backup_config_dir, removal=True):
                        shutil.rmtree(backup_config_dir)
                except OSError as exc:
                    from .. import _print_cli_warning

                    _print_cli_warning(
                        "remove", "configuration backup", str(backup_config_dir),
                        exc, continuing="The extension was installed; the backup remains.",
                    )

        # Post-commit cleanup: the registry now records this extension as
        # installed, so the rescue guard (`not self.registry.is_installed`)
        # will never misread a leftover staging dir on a future run.  The
        # durable backup has therefore served its purpose and can be removed
        # best-effort — a cleanup failure must not fail an install that has
        # already committed successfully.
        if rescue_staging_dir.is_dir() and not rescue_staging_dir.is_symlink():
            # Remove the completion marker before the non-atomic rmtree so a
            # crash mid-cleanup cannot leave a staging dir that a retry would
            # wrongly trust as a complete durable backup.
            try:
                with changing_file(rescue_staging_dir, removal=True):
                    rescue_complete_marker.unlink(missing_ok=True)
                    _fsync_directory(rescue_staging_dir)
                    shutil.rmtree(rescue_staging_dir)
                _fsync_directory(rescue_staging_dir.parent)
            except OSError:
                pass  # Best-effort; install already committed to the registry.

        # Restore execute bits on shipped POSIX scripts. copytree here (and the
        # archive extraction in install_from_archive, which delegates here, does
        # not restore a stripped Unix mode, so a bundled *.sh would land non-executable
        # and a documented `.specify/extensions/<id>/scripts/...` invocation would fail
        # with "Permission denied". This is the single sink every install route funnels
        # through (extension add / update / bundle), so fixing it here covers them all.
        # No-op on Windows (helper returns early).
        #
        # Deliberately the whole-project call, not a scoped one. The helper's contract
        # is "make .specify scripts executable" — the same idempotent invariant that
        # init and migrate restore — so re-establishing it after an install is exactly
        # its job. A scoped variant would only spare re-walking already-correct files,
        # a handful of stats that are negligible beside the copy/extract this method just
        # did, and it would cost a per-caller scan-scope argument on an otherwise simple,
        # widely-used interface. The simpler call wins.
        from .. import ensure_executable_scripts
        ensure_executable_scripts(self.project_root)

        return manifest

    def install_from_archive(
        self,
        archive_path: Path,
        speckit_version: str,
        priority: int = 10,
        force: bool = False,
        *,
        archive_file: BinaryIO | None = None,
        source_name: str | None = None,
        content_type: str | None = None,
        catalog_name: str | None = None,
        expected_id: str | None = None,
        expected_version: str | None = None,
    ) -> ExtensionManifest:
        """Install an extension from a supported archive.

        Args:
            archive_path: Path to a .zip, .tar.gz, or .tgz archive
            speckit_version: Current spec-kit version
            priority: Resolution priority (lower = higher precedence, default 10)
            force: If True and extension is already installed, remove it first
                   before proceeding with installation
            archive_file: Already-open archive stream to consume instead of
                          reopening ``zip_path``

        Returns:
            Installed extension manifest

        Raises:
            ValidationError: If manifest is invalid or priority is invalid
            CompatibilityError: If extension is incompatible
        """
        # Validate priority early
        if priority < 1:
            raise ValidationError("Priority must be a positive integer (1 or higher)")

        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir)

            safe_extract_archive(
                archive_path,
                temp_path,
                archive_file=archive_file,
                source_name=source_name,
                content_type=content_type,
                error_type=ValidationError,
            )

            # Find extension directory (may be nested)
            extension_dir = temp_path
            manifest_path = extension_dir / "extension.yml"

            # Check if manifest is in a subdirectory
            if not manifest_path.exists():
                subdirs = [d for d in temp_path.iterdir() if d.is_dir()]
                if len(subdirs) == 1:
                    extension_dir = subdirs[0]
                    manifest_path = extension_dir / "extension.yml"

            if not manifest_path.exists():
                raise ValidationError("No extension.yml found in archive")

            if expected_id is not None or expected_version is not None:
                archive_manifest = ExtensionManifest(manifest_path)
                if expected_id is not None and archive_manifest.id != expected_id:
                    raise ValidationError(
                        f"Downloaded extension declares ID '{archive_manifest.id}', "
                        f"expected '{expected_id}'."
                    )
                if expected_version is not None:
                    try:
                        version_matches = pkg_version.Version(
                            archive_manifest.version
                        ) == pkg_version.Version(expected_version)
                    except pkg_version.InvalidVersion:
                        version_matches = False
                    if not version_matches:
                        raise ValidationError(
                            f"Downloaded extension '{archive_manifest.id}' declares version "
                            f"{archive_manifest.version}, expected {expected_version}."
                        )

            # Install from extracted directory
            return self.install_from_directory(
                extension_dir,
                speckit_version,
                priority=priority,
                force=force,
                catalog_name=catalog_name,
            )

    def _config_root_is_contained(self, specify_dir: Path) -> bool:
        """Report whether `.specify` is a real directory inside the project.

        Checked component by component so a symlink anywhere on the path is
        rejected before it becomes the containment root. A missing `.specify`
        is fine: scaffolding creates it under the project root.
        """
        try:
            root = self.project_root.resolve()
        except OSError:
            return False
        current = self.project_root
        for part in specify_dir.relative_to(self.project_root).parts:
            current = current / part
            if current.is_symlink():
                return False
            if not current.exists():
                return True
            try:
                if current.resolve().relative_to(root) is None:
                    return False
            except (OSError, ValueError):
                return False
        return current.is_dir()

    @staticmethod
    def _target_follows_preserved_convention(target_name: str) -> bool:
        """True when a scaffold target survives remove/backup/restore.

        Those paths only handle top-level ``*-config.yml`` and
        ``*-config.local.yml`` files, so anything nested or otherwise named is
        not preserved across an update.
        """
        if "/" in target_name or "\\" in target_name:
            return False
        return target_name.endswith("-config.yml") or target_name.endswith(
            "-config.local.yml"
        )

    def scaffold_config(self, extension_id: str) -> tuple[List[str], List[str], List[str]]:
        """Deploy config templates from an installed extension to the project.

        Reads the extension's manifest provides.config section and copies
        each config template to the project's .specify/ directory. Existing
        config files are never overwritten (user customizations are preserved).

        Args:
            extension_id: ID of the installed extension

        Returns:
            Tuple of (deployed, skipped_existing, failed) where each is a list
            of config file names.
        """
        ext_dir = self.extensions_dir / extension_id
        manifest_path = ext_dir / "extension.yml"
        if not manifest_path.exists():
            return [], [], []

        manifest = ExtensionManifest(manifest_path)
        deployed = []
        skipped_existing = []
        failed = []

        provides = manifest.data.get("provides", {})
        raw_config = provides.get("config", [])
        config_is_malformed = (
            "config" in provides
            and (
                not isinstance(raw_config, list)
                or not all(isinstance(entry, dict) for entry in raw_config)
            )
        )
        if config_is_malformed:
            return deployed, skipped_existing, ["provides.config"]

        ext_dir_resolved = ext_dir.resolve()
        # Config is deployed beneath the extension's own directory because that
        # is where it is read from: ConfigManager._get_project_config() loads
        # `.specify/extensions/<id>/<id>-config.yml`, and the bundled scripts
        # and READMEs use the same location. Writing to `.specify/<name>` put
        # the file somewhere nothing ever looks.
        config_dir = self.project_root / ".specify" / "extensions" / extension_id
        # Resolving that directory and trusting the result as the containment
        # root lets a symlinked component point outside the project: every
        # target would then satisfy relative_to and copy2 would write
        # externally. Refuse a symlinked component up front, matching the
        # project safe-write path in shared_infra.
        if not self._config_root_is_contained(config_dir):
            return deployed, skipped_existing, ["provides.config"]
        config_dir_resolved = config_dir.resolve()

        for config_entry in manifest.config:
            template_name = config_entry.get("template", "")
            target_name = config_entry.get("name", template_name)
            failure_name = target_name if isinstance(target_name, str) and target_name else "provides.config"
            if not isinstance(template_name, str) or not template_name:
                failed.append(failure_name)
                continue
            if not isinstance(target_name, str) or not target_name:
                failed.append(failure_name)
                continue
            # Only scaffold what removal actually preserves. remove(keep_config)
            # keeps top-level files ending in -config.yml / -config.local.yml and
            # rmtree's every subdirectory; the backup path globs the same
            # top-level pattern. A nested or differently-named target would be
            # silently destroyed by `extension add --force` and replaced with the
            # template default, losing the user's customization.
            if not self._target_follows_preserved_convention(target_name):
                failed.append(failure_name)
                continue

            template_candidate = ext_dir / template_name
            template_path = template_candidate.resolve()
            target_path = (config_dir / target_name).resolve()
            try:
                template_path.relative_to(ext_dir_resolved)
                target_path.relative_to(config_dir_resolved)
            except ValueError:
                failed.append(failure_name)
                continue

            if template_candidate.is_symlink() or not template_path.is_file():
                failed.append(failure_name)
                continue

            if target_path.exists():
                skipped_existing.append(target_name)
                continue

            try:
                # mkdir belongs inside the handler: a nested target like
                # foo/config.yml must land in `failed` when `.specify/foo` is a
                # file or cannot be created, not raise out of scaffolding after
                # `extension add` has already installed the extension.
                target_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(template_path, target_path)
            except OSError:
                failed.append(target_name)
                continue
            deployed.append(target_name)

        return deployed, skipped_existing, failed

    def install_from_zip(
        self,
        zip_path: Path,
        speckit_version: str,
        priority: int = 10,
        force: bool = False,
        *,
        archive_file: BinaryIO | None = None,
        source_name: str | None = None,
        content_type: str | None = None,
        catalog_name: str | None = None,
        expected_id: str | None = None,
        expected_version: str | None = None,
    ) -> ExtensionManifest:
        """Backward-compatible wrapper for archive installation."""
        return self.install_from_archive(
            zip_path,
            speckit_version,
            priority=priority,
            force=force,
            archive_file=archive_file,
            source_name=source_name,
            content_type=content_type,
            catalog_name=catalog_name,
            expected_id=expected_id,
            expected_version=expected_version,
        )

    def remove(self, extension_id: str, keep_config: bool = False) -> bool:
        """Remove an installed extension.

        Args:
            extension_id: Extension ID
            keep_config: If True, preserve config files (don't delete extension dir)

        Returns:
            True if extension was removed
        """
        if not self.registry.is_installed(extension_id):
            return False

        # Get registered commands and skills before removal
        metadata = self.registry.get(extension_id)
        registered_commands = (
            metadata.get("registered_commands", {}) if metadata else {}
        )
        raw_skills = metadata.get("registered_skills", []) if metadata else []
        # Normalize: must be a list of plain strings to avoid corrupted-registry errors
        if isinstance(raw_skills, list):
            registered_skills = [s for s in raw_skills if isinstance(s, str)]
        else:
            registered_skills = []

        extension_dir = self.extensions_dir / extension_id

        # Recorded locations remain authoritative even when a skills directory moves.
        from ._skill_resources import retire_skill_resources

        hashes = copy.deepcopy(metadata.get("skill_resource_hashes", {})) if metadata else {}
        if not isinstance(hashes, dict):
            hashes = {}
        # Unregister commands from all AI agents
        if registered_commands:
            safe_commands = dict(registered_commands)
            safe_commands.pop("generic", None)
            if safe_commands:
                CommandRegistrar(self.project_root, include_generic=False).unregister_commands(
                    safe_commands, self.project_root, extension_id=extension_id,
                    resource_hashes=hashes,
                )
        skill_names = set(registered_skills)
        manifest = self.get_extension(extension_id)
        if manifest is not None:
            skill_names.update(
                self._skill_name_for_command(name)
                for command in manifest.commands
                for name in [command["name"], *(command.get("aliases") or [])]
            )
        retire_skill_resources(
            self.project_root, extension_id, hashes, skill_names,
            extra_roots=self._historical_generic_roots(metadata or {}, skill_names),
        )
        if metadata:
            self._remove_generic_artifact_paths(extension_id, metadata)

        # Unregister agent skills
        self._unregister_extension_skills(
            registered_skills,
            extension_id,
            generic_hashes=metadata.get("generic_artifact_hashes") if metadata else None,
        )

        if keep_config:
            # Preserve config files, only remove non-config files
            if extension_dir.exists():
                for child in extension_dir.iterdir():
                    # Keep top-level *-config.yml and *-config.local.yml files
                    if child.is_file() and (
                        child.name.endswith("-config.yml")
                        or child.name.endswith("-config.local.yml")
                    ):
                        continue
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                # Write a provenance marker so install_from_directory can
                # distinguish this --keep-config leftover from a directory left
                # by a partially-failed install (which must not have its
                # packaged default configs treated as user-preserved data).
                # Content is intentionally empty — only presence matters.
                (extension_dir / ".keep-config").write_text("")
        else:
            # Backup config files before deleting
            if extension_dir.exists():
                # Use subdirectory per extension to avoid name accumulation
                # (e.g., jira-jira-config.yml on repeated remove/install cycles)
                backup_dir = self.extensions_dir / ".backup" / extension_id
                backup_dir.mkdir(parents=True, exist_ok=True)

                # Backup both primary and local override config files
                config_files = list(extension_dir.glob("*-config.yml")) + list(
                    extension_dir.glob("*-config.local.yml")
                )
                for config_file in config_files:
                    backup_path = backup_dir / config_file.name
                    shutil.copy2(config_file, backup_path)

            # Remove extension directory
            if extension_dir.exists():
                shutil.rmtree(extension_dir)

        # Unregister hooks
        hook_executor = HookExecutor(self.project_root)
        hook_executor.unregister_hooks(extension_id)

        # Update registry
        self.registry.remove(extension_id)

        return True

    def disable_generic_extension_artifacts(self, extension_id: str) -> None:
        """Disable and retire generic invocations without removing sources."""
        metadata = self.registry.get(extension_id)
        if not metadata:
            raise ExtensionError(f"Extension '{extension_id}' is not installed")

        registered = metadata.get("registered_commands", {})
        commands = self._valid_name_list(registered.get("generic")) if isinstance(registered, dict) else []
        skills = self._valid_name_list(metadata.get("registered_skills", []))
        hashes = metadata.get("generic_artifact_hashes", {})
        has_artifacts = bool(commands or skills or hashes)
        snapshot: Dict[Path, tuple[bytes | None, str | None, Path, int | None]] = {}
        updates: Dict[str, Any] = {"enabled": False}
        if has_artifacts:
            from ..integrations.generic import registration_directory

            directory = registration_directory(self.project_root)
            if isinstance(hashes, dict):
                for relative, expected in hashes.items():
                    if not isinstance(relative, str) or not isinstance(expected, str):
                        continue
                    name = Path(relative)
                    if name.is_absolute() or ".." in name.parts:
                        continue
                    path = self.project_root.resolve() / name
                    if path.parent.resolve().is_relative_to(self.project_root.resolve()) and path.is_file():
                        if path.is_symlink() and not path.resolve().is_relative_to(
                            (self.extensions_dir / extension_id).resolve()
                        ):
                            raise ExtensionError(
                                f"Cannot disable '{extension_id}': generic artifact {path} "
                                "was modified or is not owned; preserve it and remove it manually"
                            )
                        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                            raise ExtensionError(
                                f"Cannot disable '{extension_id}': generic artifact {path} "
                                "was modified or is not owned; preserve it and remove it manually"
                            )
            if not hashes:
                for names, is_skill in ((commands, False), (skills, True)):
                    for name in names:
                        path = directory / name / "SKILL.md" if is_skill else directory / f"{name}.md"
                        if path.exists() or path.is_symlink():
                            raise ExtensionError(
                                f"Cannot disable '{extension_id}': generic artifact {path} "
                                "was modified or is not owned; preserve it and remove it manually"
                            )
            snapshot = self._snapshot_generic_refresh_artifacts(
                extension_id, self.get_extension(extension_id), metadata,
                skills_mode_active=bool(skills),
            )

        registry_update_started = False
        try:
            if has_artifacts:
                from ._skill_resources import retire_skill_resources

                resource_hashes = copy.deepcopy(metadata.get("skill_resource_hashes", {}))
                if isinstance(resource_hashes, dict):
                    retire_skill_resources(
                        self.project_root, extension_id, resource_hashes, set(skills),
                        skills_dir=directory,
                        extra_roots=self._historical_generic_roots(metadata, skills),
                    )
                    updates["skill_resource_hashes"] = resource_hashes
                self._remove_generic_artifact_paths(extension_id, metadata)
                if skills:
                    self._unregister_extension_skills(
                        skills, extension_id, skills_dir=directory,
                        generic_hashes=metadata.get("generic_artifact_hashes", {}),
                    )
                new_commands = dict(registered) if isinstance(registered, dict) else {}
                new_commands.pop("generic", None)
                updates.update({
                    "registered_commands": new_commands,
                    "registered_skills": self._extension_owned_skill_names(skills, extension_id),
                    "generic_artifact_hashes": {},
                })
            registry_update_started = True
            self.registry.update(extension_id, updates)
        except Exception as exc:
            rollback_errors = []
            try:
                self._restore_generic_refresh_artifacts(snapshot, extension_id)
            except (OSError, ValueError, ExtensionError) as error:
                rollback_errors.append(f"artifacts: {error}")
            if registry_update_started:
                try:
                    self.registry.restore(extension_id, metadata)
                except Exception as error:
                    rollback_errors.append(f"registry: {error}")
            if rollback_errors:
                raise ExtensionError(
                    f"Cannot disable '{extension_id}': {exc}; "
                    f"rollback failed: {'; '.join(rollback_errors)}"
                ) from exc
            raise

    def _historical_generic_roots(
        self, metadata: Dict[str, Any], skill_names: Iterable[str]
    ) -> List[Path]:
        """Generic output directories recorded earlier, even after ``commands_dir`` moved."""
        from ._skill_resources import historical_skill_roots

        hashes = metadata.get("generic_artifact_hashes", {})
        return historical_skill_roots(
            self.project_root, hashes if isinstance(hashes, dict) else (), skill_names
        )

    @staticmethod
    def _valid_name_list(value: Any) -> List[str]:
        """Return string entries from a registry list, ignoring corrupt values."""
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    def unregister_agent_artifacts(
        self,
        agent_name: str,
        *,
        enabled_only: bool = False,
        commands_only: bool = False,
        preserve_modified: bool = False,
    ) -> None:
        """Remove extension files registered for a specific agent.

        Extension command files are tracked per agent in ``registered_commands``.
        Extension skills are scoped to the provided *agent_name*; they are removed
        from that agent's skills directory (resolved via its integration config)
        and the registry field is cleared.

        Set ``enabled_only=True`` when a caller is about to re-register enabled
        extensions and must preserve disabled extensions' existing artifacts and
        registry entries.

        Set ``commands_only=True`` for command-directory reconciliation where
        skill artifacts are outside the target agent's lifecycle and must not
        be touched.

        Set ``preserve_modified=True`` for an unforced integration switch to
        keep edited native skill resources and their hashes (#5366).

        Skips cleanup when *agent_name* is not a supported agent to avoid
        losing registry entries while leaving orphaned files on disk.
        """
        if not agent_name:
            return

        registrar = CommandRegistrar(self.project_root)
        if agent_name not in registrar.AGENT_CONFIGS:
            return

        # Resolve the skills directory for the specific agent so cleanup is
        # agent-scoped and does not depend on the currently-active agent in
        # init-options.  Use the same helper that extension install uses.
        from .. import _get_skills_dir as resolve_skills_dir

        agent_skills_dir = resolve_skills_dir(self.project_root, agent_name)

        for ext_id, metadata in self.registry.list().items():
            if enabled_only and not metadata.get("enabled", True):
                continue

            updates: Dict[str, Any] = {}
            resource_hashes = copy.deepcopy(metadata.get("skill_resource_hashes", {}))
            if not isinstance(resource_hashes, dict):
                resource_hashes = {}
            from ._skill_resources import retire_skill_resources

            registered = metadata.get("registered_commands", {})
            config = registrar.AGENT_CONFIGS[agent_name]
            if config.get("extension") == "/SKILL.md" and isinstance(registered, dict):
                skill_names = {
                    registrar._registrar._compute_output_name(agent_name, name, config)
                    for name in self._valid_name_list(registered.get(agent_name))
                }
                native_dir = registrar._registrar._resolve_agent_dir(
                    agent_name, config, self.project_root
                )
                retire_skill_resources(
                    self.project_root, ext_id, resource_hashes, skill_names,
                    skills_dir=native_dir,
                    preserve_modified=preserve_modified,
                )
            if not commands_only:
                owned_skills = set(self._valid_name_list(metadata.get("registered_skills", [])))
                retire_skill_resources(
                    self.project_root, ext_id, resource_hashes, owned_skills,
                    skills_dir=agent_skills_dir,
                    extra_roots=(
                        self._historical_generic_roots(metadata, owned_skills)
                        if agent_name == "generic" else ()
                    ),
                    preserve_modified=preserve_modified,
                )
            if resource_hashes != metadata.get("skill_resource_hashes", {}):
                updates["skill_resource_hashes"] = resource_hashes
            if agent_name == "generic":
                self._remove_generic_artifact_paths(
                    ext_id, metadata, skills=not commands_only
                )

            registered_commands = metadata.get("registered_commands", {})
            if (
                isinstance(registered_commands, dict)
                and agent_name in registered_commands
            ):
                command_names = self._valid_name_list(
                    registered_commands.get(agent_name)
                )
                if agent_name == "generic":
                    command_names = self._generic_owned_names(
                        metadata, command_names, skills=False, extension_id=ext_id
                    )
                if command_names:
                    registrar.unregister_commands(
                        {agent_name: command_names}, self.project_root
                    )

                new_registered = copy.deepcopy(registered_commands)
                new_registered.pop(agent_name, None)
                updates["registered_commands"] = new_registered

            registered_skills = self._valid_name_list(
                metadata.get("registered_skills", [])
            )
            if registered_skills and not commands_only:
                if agent_name == "generic":
                    registered_skills = self._generic_owned_names(
                        metadata, registered_skills, skills=True, extension_id=ext_id
                    )
                # Always pass the explicit, agent-scoped skills_dir — even
                # when it doesn't currently exist on disk. This method must
                # stay scoped to *this* agent only; omitting skills_dir (a
                # bare ``None``) tells _unregister_extension_skills "this is
                # a genuinely unscoped removal", which triggers its
                # all-configured-agents fallback scan — reserved for
                # ExtensionManager.remove()'s full project cleanup. If this
                # agent's directory doesn't exist, there is nothing under it
                # to clean up; the fast path below is a safe no-op in that
                # case (every candidate skill_subdir.is_dir() check fails).
                self._unregister_extension_skills(
                    registered_skills, ext_id, skills_dir=agent_skills_dir,
                    generic_hashes=(
                        metadata.get("generic_artifact_hashes")
                        if agent_name == "generic" else None
                    ),
                )

                # Only reconcile registry state when this agent's directory
                # actually exists. When it's absent, this agent never had
                # any of these skills mirrored under its own directory in
                # the first place, so there is nothing to conclude about
                # global ``registered_skills`` tracking from that absence —
                # other agents' directories may still legitimately hold
                # live mirrors for these same names (the flat list is
                # agent-agnostic). Recomputing "remaining" against an
                # absent directory would incorrectly conclude every name
                # was removed and drop them all from the registry, silently
                # orphaning any still-live mirrors under other agents'
                # directories from future cleanup/removal.
                #
                # When the directory does exist, _unregister_extension_skills
                # may intentionally skip deletion when ownership cannot be
                # verified (e.g., corrupted/missing SKILL.md or mismatching
                # metadata.source). A name no longer present under *this*
                # agent's directory isn't necessarily gone everywhere either
                # — registered_skills is a single flat list shared across
                # every agent this extension was ever activated under, so
                # an earlier activation under a different, still-active
                # agent may have left its own marker-verified mirror behind.
                # Recompute across every safe, supported skills directory
                # (the same helper used for the analogous toggle-cleanup
                # case) rather than just this one, or a still-existing
                # mirror elsewhere would be silently dropped from tracking
                # and orphaned on later removal (#2948).
                if agent_skills_dir.is_dir():
                    remaining_skills = self._extension_owned_skill_names(
                        registered_skills, ext_id
                    )
                    if remaining_skills != registered_skills:
                        updates["registered_skills"] = remaining_skills

            if updates:
                self.registry.update(ext_id, updates)

    @project_registration
    def _retire_legacy_flat_extension_commands(
        self,
        agent_name: str,
        command_names: List[str],
    ) -> List[Path]:
        """Remove old flat commands whose replacement skills were written."""
        from ..agents import CommandRegistrar
        from ..integrations import get_integration

        integration = get_integration(agent_name)
        legacy_dir = getattr(integration, "legacy_flat_command_dir", None)
        legacy_extension = getattr(
            integration, "legacy_flat_command_extension", None
        )
        if (
            not isinstance(legacy_dir, str)
            or not legacy_dir
            or not isinstance(legacy_extension, str)
            or not legacy_extension
        ):
            return []

        registrar = CommandRegistrar(self.project_root)
        agent_config = registrar.AGENT_CONFIGS.get(agent_name)
        if not agent_config or agent_config.get("extension") != "/SKILL.md":
            return []

        def safe_project_dir(relative: str) -> Optional[Path]:
            rel = Path(relative)
            if rel.is_absolute() or ".." in rel.parts:
                return None
            current = self.project_root
            for part in rel.parts:
                current /= part
                if current.is_symlink():
                    return None
            try:
                current.resolve().relative_to(self.project_root.resolve())
            except (OSError, ValueError):
                return None
            return current

        legacy_root = safe_project_dir(legacy_dir)
        skills_root = safe_project_dir(str(agent_config.get("dir", "")))
        if legacy_root is None or skills_root is None or not legacy_root.is_dir():
            return []

        removed: List[Path] = []
        for command_name in command_names:
            if (
                not isinstance(command_name, str)
                or not command_name
                or not registrar._is_safe_command_name(command_name)
            ):
                continue

            skill_name = registrar._compute_output_name(
                agent_name, command_name, agent_config
            )
            replacement = skills_root / skill_name / "SKILL.md"
            if replacement.is_symlink() or not replacement.is_file():
                continue

            legacy_file = legacy_root / f"{command_name}{legacy_extension}"
            if legacy_file.is_symlink() or legacy_file.is_file():
                legacy_file.unlink()
                removed.append(legacy_file)

        return removed

    def register_enabled_extensions_for_agent(
        self, agent_name: str, *, force: bool = False, overwrite_modified: bool = False,
    ) -> None:
        """Register installed, enabled extensions for ``agent_name``.

        Command-file registration is scoped to the explicit ``agent_name``
        argument. Since #2948, callers pass the active agent only (``use`` /
        ``switch`` activate the target first; ``upgrade`` calls it only for
        the active integration), so extension skill rendering — scoped to the
        active ``ai`` / ``ai_skills`` init-options — matches ``agent_name``.
        """
        if not agent_name:
            return

        from .. import load_init_options
        from ._skill_resources import (
            recorded_resource_hashes,
            retire_skill_resources,
            track_skill_resource_writes,
            written_resource_hashes,
        )

        registrar = CommandRegistrar(self.project_root)
        agent_config = registrar.AGENT_CONFIGS.get(agent_name)
        init_options = load_init_options(self.project_root)
        if not isinstance(init_options, dict):
            init_options = {}

        active_agent = init_options.get("ai")
        ai_skills_enabled = is_ai_skills_enabled(init_options)
        skills_mode_active = (
            active_agent == agent_name
            and ai_skills_enabled
            and bool(agent_config)
            and agent_config.get("extension") != "/SKILL.md"
        )
        # Mirror image of skills_mode_active: this agent is command-backed,
        # active, and currently in command mode. Used to detect a
        # skills -> command toggle for this same agent, where the skills
        # phase below returns empty (its directory no longer resolves) but
        # a previously-written extension SKILL.md is now stale (#2948).
        command_mode_active = (
            active_agent == agent_name
            and not ai_skills_enabled
            and bool(agent_config)
            and agent_config.get("extension") != "/SKILL.md"
        )
        agent_skills_dir = None
        if agent_config and agent_config.get("extension") != "/SKILL.md":
            from .. import _get_skills_dir as _resolve_agent_skills_dir

            agent_skills_dir = _resolve_agent_skills_dir(self.project_root, agent_name)

        for ext_id, metadata in self.registry.list().items():
            if not metadata.get("enabled", True):
                continue

            manifest = self.get_extension(ext_id)
            if manifest is None:
                continue

            ext_dir = self.extensions_dir / ext_id

            # Isolate per-extension failures: one extension that fails to
            # register (e.g. an OSError writing a command file) must not abort
            # registration of the remaining enabled extensions for this agent.
            generic_snapshot = None
            registry_update_started = False
            previous_resource_hashes: Dict[str, Dict[str, str]] = {}
            resource_hashes: Dict[str, Dict[str, str]] = {}
            write_tracking = contextlib.ExitStack()
            attempt_resource_writes = write_tracking.enter_context(
                track_skill_resource_writes()
            )
            try:
                if agent_name == "generic":
                    generic_snapshot = self._snapshot_generic_refresh_artifacts(
                        ext_id, manifest, metadata,
                        skills_mode_active=skills_mode_active,
                    )
                updates: Dict[str, Any] = {}
                previous_resource_hashes = recorded_resource_hashes(metadata)
                resource_hashes = copy.deepcopy(previous_resource_hashes)

                registered: List[str] = []
                registered_skills: List[str] = []
                # Set when a command -> skills toggle for this same agent
                # defers stale command-mode cleanup until the skills
                # replacement below confirms success (#2948).
                deferred_stale_commands: Optional[List[str]] = None

                if agent_config and not skills_mode_active:
                    registered = registrar.register_commands_for_agent(
                        agent_name, manifest, ext_dir, self.project_root,
                        previous_resource_hashes=previous_resource_hashes,
                        resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
                    )
                    if agent_name == "generic":
                        registered = self._complete_generic_refresh(
                            ext_id,
                            metadata,
                            list(self._collect_manifest_command_names(manifest)),
                            registered,
                            skills=False,
                        )
                    registered_commands = metadata.get("registered_commands", {})
                    if not isinstance(registered_commands, dict):
                        registered_commands = {}
                    new_registered = copy.deepcopy(registered_commands)
                    if registered:
                        new_registered[agent_name] = registered
                    else:
                        # Registration returned empty list (e.g., corrupted
                        # manifest pointing at missing command files).  Clear
                        # stale entry so later cleanup doesn't try to remove
                        # files that were never written.
                        new_registered.pop(agent_name, None)
                    if new_registered != registered_commands:
                        updates["registered_commands"] = new_registered
                elif agent_config and skills_mode_active:
                    # Toggled command -> skills for this same agent: the
                    # commands phase above is skipped. A command file this
                    # extension previously wrote for this agent while
                    # command mode was active is still on disk and still
                    # tracked, but it must NOT be removed yet — the skills
                    # phase below is an independently fallible replacement
                    # step, and deleting the old artifact before it
                    # succeeds would leave neither the old command file nor
                    # a new skill file if skills registration raises. The
                    # actual removal is deferred until after the skills
                    # phase below completes without raising (#2948).
                    registered_commands = metadata.get("registered_commands", {})
                    if isinstance(registered_commands, dict) and registered_commands.get(
                        agent_name
                    ):
                        deferred_stale_commands = self._valid_name_list(
                            registered_commands.get(agent_name)
                        )
                    else:
                        deferred_stale_commands = None
                else:
                    deferred_stale_commands = None

                # Extension *skills* are only ever rendered for the active agent:
                # `_register_extension_skills` resolves the skills dir and
                # frontmatter from init-options["ai"], ignoring ``agent_name``.
                # Running the skills pass for a non-active agent would re-render
                # the *active* agent's extension skills as a side effect,
                # resurrecting skill files the user deliberately deleted. Skip it
                # unless the target is the active agent (defense in depth: since
                # #2948 callers only pass the active agent anyway).
                if agent_name == active_agent:
                    try:
                        registered_skills = self._register_extension_skills(
                            manifest, ext_dir, force=force,
                            previous_resource_hashes=resource_hashes,
                            resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
                        )
                        if agent_name == "generic" and skills_mode_active:
                            registered_skills = self._complete_generic_refresh(
                                ext_id,
                                metadata,
                                [
                                    self._skill_name_for_command(cmd["name"])
                                    for cmd in manifest.commands
                                ],
                                registered_skills,
                                skills=True,
                            )
                    except Exception as skills_err:
                        # Skills are a companion artifact.  If command registration
                        # already succeeded, still persist it so later cleanup can
                        # find those command files.
                        if agent_name == "generic":
                            raise
                        from .. import _print_cli_warning

                        _print_cli_warning(
                            "register extension skills for",
                            "extension",
                            ext_id,
                            skills_err,
                            continuing=(
                                "Continuing with available registration results for this "
                                "extension and the remaining extensions."
                            ),
                        )
                    else:
                        if registered_skills:
                            existing_skills = self._valid_name_list(
                                metadata.get("registered_skills", [])
                            )
                            merged_skills = list(
                                dict.fromkeys(existing_skills + registered_skills)
                            )
                            updates["registered_skills"] = merged_skills
                        elif command_mode_active and agent_skills_dir is not None:
                            # Mirror image: toggled skills -> command for
                            # this same agent. _register_extension_skills
                            # returned empty because this agent's skills
                            # directory no longer resolves once ai_skills is
                            # off, but a SKILL.md this extension wrote while
                            # skills mode was active may still be tracked
                            # and still on disk. Remove it narrowly for this
                            # agent's directory only (#2948).
                            existing_skills = self._valid_name_list(
                                metadata.get("registered_skills", [])
                            )
                            owned_here = [
                                name
                                for name in existing_skills
                                if (agent_skills_dir / name).is_dir()
                            ]
                            # Only retire a skill mirror when the
                            # replacement command for the same logical
                            # command was actually written this call —
                            # `registered` (from register_commands_for_agent
                            # above) may be empty or a partial subset
                            # (missing source file, safety rejection,
                            # corrupted manifest), and removing a skill
                            # mirror whose command replacement never
                            # landed would leave neither artifact (#2948).
                            replaced_skill_names = {
                                HookExecutor._skill_name_from_command(cmd_name)
                                for cmd_name in (registered or [])
                            }
                            to_remove = [
                                name for name in owned_here
                                if name in replaced_skill_names
                            ]
                            if agent_name == "generic":
                                to_remove = self._generic_owned_names(
                                    metadata, to_remove, skills=True, extension_id=ext_id
                                )
                            if to_remove:
                                retire_skill_resources(
                                    self.project_root, ext_id, resource_hashes, set(to_remove),
                                    skills_dir=agent_skills_dir,
                                    extra_roots=(
                                        self._historical_generic_roots(metadata, to_remove)
                                        if agent_name == "generic" else ()
                                    ),
                                )
                                self._unregister_extension_skills(
                                    to_remove, ext_id, skills_dir=agent_skills_dir,
                                    generic_hashes=(
                                        metadata.get("generic_artifact_hashes")
                                        if agent_name == "generic" else None
                                    ),
                                )
                                # registered_skills is a single flat list
                                # shared across every agent this extension
                                # was ever activated under (unlike presets'
                                # per-agent dict), so a name removed from
                                # *this* agent's directory may still have a
                                # marker-verified mirror under a different,
                                # previously-active agent's directory.
                                # Recompute across every safe, supported
                                # skills directory rather than just this
                                # one, or a still-existing mirror elsewhere
                                # would be silently dropped from tracking
                                # and orphaned on later removal (#2948).
                                remaining = self._extension_owned_skill_names(
                                    existing_skills, ext_id
                                )
                                if remaining != existing_skills:
                                    updates["registered_skills"] = remaining

                        # The skills phase above completed without raising
                        # (this ``else:`` is only reached on success), so a
                        # deferred command -> skills toggle cleanup queued
                        # above is now safe to apply: the replacement skill
                        # registration is confirmed, so the stale
                        # command-mode artifact can finally be removed
                        # without risking a transient state where neither
                        # artifact exists. Only retire a stale command
                        # whose corresponding skill was actually returned
                        # this call — `registered_skills` may be empty or
                        # a partial subset (missing source file, safety
                        # rejection, corrupted manifest), and unregistering
                        # a command whose skill replacement never landed
                        # would leave neither artifact (#2948).
                        if deferred_stale_commands:
                            replaced_skill_names = set(registered_skills or [])
                            # Commands may carry aliases (CommandRegistrar.
                            # register_commands_for_agent() tracks and
                            # returns primary + alias names flattened
                            # together into one list), but
                            # _register_extension_skills() only ever
                            # renders/returns the *primary* command name's
                            # skill — running an alias's own name through
                            # _skill_name_from_command() never matches
                            # anything real, so an alias would stay
                            # tracked/on-disk forever even after its
                            # primary's skill replacement landed. Map each
                            # stale name back to its manifest command's
                            # primary so the whole primary+alias group is
                            # retired or kept together, based solely on
                            # whether the *primary*'s skill replacement
                            # actually landed (#2948).
                            alias_to_primary: Dict[str, str] = {}
                            for cmd_info in manifest.commands:
                                primary_name = cmd_info.get("name")
                                if not isinstance(primary_name, str):
                                    continue
                                for alias in cmd_info.get("aliases", []) or []:
                                    if isinstance(alias, str):
                                        alias_to_primary[alias] = primary_name

                            group_fully_replaced: Dict[str, bool] = {}
                            for cmd_name in deferred_stale_commands:
                                primary_name = alias_to_primary.get(cmd_name, cmd_name)
                                if primary_name in group_fully_replaced:
                                    continue
                                group_fully_replaced[primary_name] = (
                                    HookExecutor._skill_name_from_command(primary_name)
                                    in replaced_skill_names
                                )

                            fully_replaced = [
                                cmd_name for cmd_name in deferred_stale_commands
                                if group_fully_replaced.get(
                                    alias_to_primary.get(cmd_name, cmd_name), False
                                )
                            ]
                            if fully_replaced:
                                if agent_name == "generic":
                                    fully_replaced = self._generic_owned_names(
                                        metadata, fully_replaced, skills=False,
                                        extension_id=ext_id,
                                    )
                                registrar.unregister_commands(
                                    {agent_name: fully_replaced}, self.project_root
                                )
                                registered_commands = metadata.get(
                                    "registered_commands", {}
                                )
                                if isinstance(registered_commands, dict) and (
                                    registered_commands.get(agent_name)
                                ):
                                    new_registered = copy.deepcopy(registered_commands)
                                    remaining_commands = [
                                        c for c in new_registered[agent_name]
                                        if c not in fully_replaced
                                    ]
                                    if remaining_commands:
                                        new_registered[agent_name] = remaining_commands
                                    else:
                                        new_registered.pop(agent_name, None)
                                    if new_registered != registered_commands:
                                        updates["registered_commands"] = new_registered

                if registered:
                    self._retire_legacy_flat_extension_commands(
                        agent_name,
                        registered,
                    )

                if agent_name == "generic":
                    hashes = self._generic_artifact_hashes(
                        {"generic": registered} if registered else {},
                        registered_skills if agent_name == active_agent else [],
                        metadata.get("generic_artifact_hashes"),
                    )
                    if hashes != metadata.get("generic_artifact_hashes"):
                        updates["generic_artifact_hashes"] = hashes
                if resource_hashes != metadata.get("skill_resource_hashes", {}):
                    updates["skill_resource_hashes"] = resource_hashes
                if updates:
                    registry_update_started = True
                    self.registry.update(ext_id, updates)
            except Exception as ext_err:
                # Best-effort per extension: warn and move on so a single bad
                # extension cannot silently drop the others. See #2950.
                from .. import _print_cli_warning

                if generic_snapshot is None:
                    # No snapshot to restore: remove the resource copies this
                    # attempt created, or the next refresh would skip them as
                    # unowned and removal could never clean them up.
                    try:
                        retire_skill_resources(
                            self.project_root, ext_id,
                            written_resource_hashes(
                                self.project_root, resource_hashes,
                                attempt_resource_writes, previous=previous_resource_hashes,
                            ),
                            {
                                self._skill_name_for_command(name)
                                for command in manifest.commands
                                for name in [command["name"], *(command.get("aliases") or [])]
                            },
                        )
                    except Exception as error:
                        ext_err = ExtensionError(
                            f"{ext_err}; resource rollback failed: {error}"
                        )
                if generic_snapshot is not None:
                    rollback_errors = []
                    try:
                        self._restore_generic_refresh_artifacts(
                            generic_snapshot, ext_id
                        )
                    except (OSError, ValueError, ExtensionError) as error:
                        rollback_errors.append(f"artifacts: {error}")
                    if registry_update_started:
                        try:
                            self.registry.restore(ext_id, metadata)
                        except Exception as error:
                            rollback_errors.append(f"registry: {error}")
                    if rollback_errors:
                        ext_err = ExtensionError(
                            f"{ext_err}; rollback failed: {'; '.join(rollback_errors)}"
                        )
                _print_cli_warning(
                    "register extension artifacts for",
                    "extension",
                    ext_id,
                    ext_err,
                    continuing="Continuing with the remaining extensions.",
                )
                continue
            finally:
                write_tracking.close()

    def list_installed(self) -> List[Dict[str, Any]]:
        """List all installed extensions with metadata.

        Returns:
            List of extension metadata dictionaries
        """
        result = []

        for ext_id, metadata in self.registry.list().items():
            # Ensure metadata is a dictionary to avoid AttributeError when using .get()
            if not isinstance(metadata, dict):
                metadata = {}
            ext_dir = self.extensions_dir / ext_id
            manifest_path = ext_dir / "extension.yml"

            try:
                manifest = ExtensionManifest(manifest_path)
                author = manifest.data["extension"].get("author")
                hook_count = len(manifest.hooks)
                result.append(
                    {
                        "id": ext_id,
                        "name": manifest.name,
                        "version": metadata.get("version", "unknown"),
                        "description": manifest.description,
                        "enabled": metadata.get("enabled", True),
                        "priority": normalize_priority(metadata.get("priority")),
                        "installed_at": metadata.get("installed_at"),
                        "command_count": len(manifest.commands),
                        "hook_count": hook_count,
                        "_json_author": author if isinstance(author, str) and author else None,
                        "_json_source": metadata.get("source"),
                        "_json_provides": {
                            "commands": len(manifest.commands),
                            "templates": len(manifest.templates),
                            "scripts": len(manifest.scripts),
                            "hooks": hook_count,
                        },
                    }
                )
            except ValidationError:
                # Corrupted extension
                result.append(
                    {
                        "id": ext_id,
                        "name": ext_id,
                        "version": metadata.get("version", "unknown"),
                        "description": "⚠️ Corrupted extension",
                        "enabled": False,
                        "priority": normalize_priority(metadata.get("priority")),
                        "installed_at": metadata.get("installed_at"),
                        "command_count": 0,
                        "hook_count": 0,
                        "_json_author": None,
                        "_json_source": metadata.get("source"),
                        "_json_provides": {"commands": 0, "templates": 0, "scripts": 0, "hooks": 0},
                    }
                )

        return result

    def get_extension(self, extension_id: str) -> Optional[ExtensionManifest]:
        """Get manifest for an installed extension.

        Args:
            extension_id: Extension ID

        Returns:
            Extension manifest or None if not installed
        """
        if not self.registry.is_installed(extension_id):
            return None

        ext_dir = self.extensions_dir / extension_id
        manifest_path = ext_dir / "extension.yml"

        try:
            return ExtensionManifest(manifest_path)
        except ValidationError:
            return None


class CommandRegistrar:
    """Handles registration of extension commands with AI agents.

    This is a backward-compatible wrapper around the shared CommandRegistrar
    in agents.py. Extension-specific methods accept ExtensionManifest objects
    and delegate to the generic API.
    """

    # Re-export AGENT_CONFIGS at class level for direct attribute access
    from ..agents import CommandRegistrar as _AgentRegistrar

    AGENT_CONFIGS = _AgentRegistrar.AGENT_CONFIGS

    def __init__(self, project_root: Path | None = None, *, include_generic: bool = True):
        from ..agents import CommandRegistrar as _Registrar

        self._registrar = _Registrar(project_root, include_generic=include_generic)
        self.AGENT_CONFIGS = self._registrar.AGENT_CONFIGS

    # Delegate static/utility methods
    @staticmethod
    def parse_frontmatter(content: str) -> tuple[dict, str]:
        from ..agents import CommandRegistrar as _Registrar

        return _Registrar.parse_frontmatter(content)

    @staticmethod
    def render_frontmatter(fm: dict) -> str:
        from ..agents import CommandRegistrar as _Registrar

        return _Registrar.render_frontmatter(fm)

    @staticmethod
    def _write_copilot_prompt(project_root, cmd_name: str) -> None:
        from ..agents import CommandRegistrar as _Registrar

        _Registrar.write_copilot_prompt(project_root, cmd_name)

    def _render_markdown_command(self, frontmatter, body, ext_id):
        # Preserve extension-specific comment format for backward compatibility
        context_note = f"\n<!-- Extension: {ext_id} -->\n<!-- Config: .specify/extensions/{ext_id}/ -->\n"
        return (
            self._registrar.render_frontmatter(frontmatter) + "\n" + context_note + body
        )

    def _render_toml_command(self, frontmatter, body, ext_id):
        # Preserve extension-specific context comments for backward compatibility
        base = self._registrar.render_toml_command(frontmatter, body, ext_id)
        context_lines = (
            f"# Extension: {ext_id}\n# Config: .specify/extensions/{ext_id}/\n"
        )
        return base.rstrip("\n") + "\n" + context_lines

    def register_commands_for_agent(
        self,
        agent_name: str,
        manifest: ExtensionManifest,
        extension_dir: Path,
        project_root: Path,
        link_outputs: bool = False,
        *, previous_resource_hashes: Optional[dict] = None,
        resource_hashes: Optional[dict] = None,
        overwrite_modified: bool = False,
    ) -> List[str]:
        """Register extension commands for a specific agent."""
        if agent_name not in self.AGENT_CONFIGS:
            raise ExtensionError(f"Unsupported agent: {agent_name}")
        context_note = f"\n<!-- Extension: {manifest.id} -->\n<!-- Config: .specify/extensions/{manifest.id}/ -->\n"
        return self._registrar.register_commands(
            agent_name,
            manifest.commands,
            manifest.id,
            extension_dir,
            project_root,
            context_note=context_note,
            link_outputs=link_outputs,
            extension_id=manifest.id,
            author=manifest.data["extension"].get("author"),
            version=manifest.version,
            previous_resource_hashes=previous_resource_hashes,
            resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
        )

    def register_commands_for_all_agents(
        self,
        manifest: ExtensionManifest,
        extension_dir: Path,
        project_root: Path,
        link_outputs: bool = False,
        create_missing_active_skills_dir: bool = False,
        only_agent: Optional[str] = None,
        *, previous_resource_hashes: Optional[dict] = None,
        resource_hashes: Optional[dict] = None,
        overwrite_modified: bool = False,
    ) -> Dict[str, List[str]]:
        """Register extension commands for all detected agents."""
        context_note = f"\n<!-- Extension: {manifest.id} -->\n<!-- Config: .specify/extensions/{manifest.id}/ -->\n"
        return self._registrar.register_commands_for_all_agents(
            manifest.commands,
            manifest.id,
            extension_dir,
            project_root,
            context_note=context_note,
            link_outputs=link_outputs,
            create_missing_active_skills_dir=create_missing_active_skills_dir,
            only_agent=only_agent,
            extension_id=manifest.id,
            author=manifest.data["extension"].get("author"),
            version=manifest.version,
            previous_resource_hashes=previous_resource_hashes,
            resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
        )

    def unregister_commands(
        self, registered_commands: Dict[str, List[str]], project_root: Path,
        *, extension_id: Optional[str] = None, resource_hashes: Optional[dict] = None,
    ) -> None:
        """Remove previously registered command files from agent directories."""
        self._registrar.unregister_commands(
            registered_commands, project_root, extension_id=extension_id,
            resource_hashes=resource_hashes,
        )

    def register_commands_for_claude(
        self,
        manifest: ExtensionManifest,
        extension_dir: Path,
        project_root: Path,
        link_outputs: bool = False,
        *, previous_resource_hashes: Optional[dict] = None,
        resource_hashes: Optional[dict] = None,
        overwrite_modified: bool = False,
    ) -> List[str]:
        """Register extension commands for Claude Code agent."""
        return self.register_commands_for_agent(
            "claude", manifest, extension_dir, project_root, link_outputs=link_outputs,
            previous_resource_hashes=previous_resource_hashes,
            resource_hashes=resource_hashes, overwrite_modified=overwrite_modified,
        )


class ExtensionCatalog(CatalogStackBase):
    """Manages extension catalog fetching, caching, and searching."""

    DEFAULT_CATALOG_URL = (
        "https://raw.githubusercontent.com/github/spec-kit/main/extensions/catalog.json"
    )
    COMMUNITY_CATALOG_URL = "https://raw.githubusercontent.com/github/spec-kit/main/extensions/catalog.community.json"
    CACHE_DURATION = 3600  # 1 hour in seconds
    CONFIG_FILENAME = "extension-catalogs.yml"
    ENTRY_CLASS = CatalogEntry
    ERROR_TYPE = ValidationError
    VALIDATION_ERROR_TYPE = ValidationError

    def __init__(self, project_root: Path):
        """Initialize extension catalog manager.

        Args:
            project_root: Root directory of the spec-kit project
        """
        self.project_root = project_root
        self.extensions_dir = project_root / ".specify" / "extensions"
        self.cache_dir = self.extensions_dir / ".cache"
        self.cache_file = self.cache_dir / "catalog.json"
        self.cache_metadata_file = self.cache_dir / "catalog-metadata.json"

    def _make_request(self, url: str):
        """Build a urllib Request, adding auth headers when a provider matches.

        Delegates to :func:`specify_cli.authentication.http.build_request`.
        """
        from specify_cli.authentication.http import build_request

        return build_request(url)

    def _open_url(
        self,
        url: str,
        timeout: int = 10,
        extra_headers: Optional[Dict[str, str]] = None,
        redirect_validator=None,
    ):
        """Open a URL with provider-based auth, trying each configured provider.

        Delegates to :func:`specify_cli.authentication.http.open_url`.
        *redirect_validator*, when provided, is invoked as ``(old_url, new_url)``
        before EACH redirect hop so an HTTPS host guarantee can be enforced on
        every intermediate URL, not just the terminal one.
        """
        from specify_cli.authentication.http import open_url

        return open_url(
            url,
            timeout,
            extra_headers=extra_headers,
            redirect_validator=redirect_validator,
        )

    def _resolve_github_release_asset_api_url(
        self,
        download_url: str,
        timeout: int = 60,
    ) -> Optional[str]:
        """Resolve a GitHub release asset URL to its API asset URL.

        Delegates to the shared helper in
        :mod:`specify_cli.authentication.github_http`,
        passing the ``github`` provider hosts from ``auth.json`` so GitHub
        Enterprise Server release assets resolve via ``/api/v3``.
        """
        from specify_cli.authentication.github_http import resolve_github_release_asset_api_url
        from specify_cli.authentication.http import github_provider_hosts

        return resolve_github_release_asset_api_url(
            download_url,
            self._open_url,
            timeout=timeout,
            github_hosts=github_provider_hosts(),
        )

    def _validate_catalog_payload(self, catalog_data: Any, url: str) -> None:
        """Validate a parsed catalog payload's shape.

        Applied to both network-fetched and cache-loaded payloads so a
        once-poisoned cache (older spec-kit version, manual edit, upstream
        served a bad payload before the network-side guards were added)
        cannot re-crash ``_get_merged_extensions`` on subsequent calls.

        Checking only key presence would let a payload like
        ``{"extensions": []}`` or ``{"extensions": null}`` slip through
        here and then crash with ``AttributeError: 'list' object has no
        attribute 'items'`` deep inside ``_get_merged_extensions``. The
        sibling integration catalog reader already guards both the root
        object and the nested mapping (see ``integrations/catalog.py``);
        the extension catalog must stay consistent so a malformed payload
        surfaces as the user-facing ``Invalid catalog format`` error
        instead of a raw Python traceback.

        Args:
            catalog_data: Parsed JSON payload from the catalog source.
            url: Source URL — used in the error message so the user can
                tell which catalog in a multi-catalog stack is malformed.

        Raises:
            ExtensionError: If the payload's shape is invalid.
        """
        if not isinstance(catalog_data, dict):
            raise ExtensionError(
                f"Invalid catalog format from {url}: expected a JSON object"
            )
        if "schema_version" not in catalog_data or "extensions" not in catalog_data:
            raise ExtensionError(f"Invalid catalog format from {url}")
        if not isinstance(catalog_data.get("extensions"), dict):
            raise ExtensionError(
                f"Invalid catalog format from {url}: 'extensions' must be a JSON object"
            )

    def get_active_catalogs(self) -> List[CatalogEntry]:
        """Get the ordered list of active catalogs.

        Resolution order:
        1. SPECKIT_CATALOG_URL env var — single catalog replacing all defaults
        2. Project-level .specify/extension-catalogs.yml
        3. User-level ~/.specify/extension-catalogs.yml
        4. Built-in default stack (default + community)

        Returns:
            List of CatalogEntry objects sorted by priority (ascending)

        Raises:
            ValidationError: If a catalog URL is invalid
        """
        import sys

        # 1. SPECKIT_CATALOG_URL env var replaces all defaults for backward compat
        if env_value := os.environ.get("SPECKIT_CATALOG_URL"):
            catalog_url = env_value.strip()
            self._validate_catalog_url(catalog_url)
            if catalog_url != self.DEFAULT_CATALOG_URL:
                if not getattr(self, "_non_default_catalog_warning_shown", False):
                    print(
                        "Warning: Using non-default extension catalog. "
                        "Only use catalogs from sources you trust.",
                        file=sys.stderr,
                    )
                    self._non_default_catalog_warning_shown = True
            return [
                self._entry(
                    url=catalog_url,
                    name="custom",
                    priority=1,
                    install_allowed=True,
                    description="Custom catalog via SPECKIT_CATALOG_URL",
                )
            ]

        # 2. Project-level config overrides all defaults
        project_config_path = self.project_root / ".specify" / self.CONFIG_FILENAME
        catalogs = self._load_catalog_config(project_config_path)
        if catalogs is not None:
            return catalogs

        # 3. User-level config
        user_config_path = Path.home() / ".specify" / self.CONFIG_FILENAME
        catalogs = self._load_catalog_config(user_config_path)
        if catalogs is not None:
            return catalogs

        # 4. Built-in default stack
        return [
            self._entry(
                url=self.DEFAULT_CATALOG_URL,
                name="default",
                priority=1,
                install_allowed=True,
                description="Built-in catalog of installable extensions",
            ),
            self._entry(
                url=self.COMMUNITY_CATALOG_URL,
                name="community",
                priority=2,
                install_allowed=False,
                description="Community-contributed extensions (discovery only)",
            ),
        ]

    def get_catalog_url(self) -> str:
        """Get the primary catalog URL.

        Returns the URL of the highest-priority catalog. Kept for backward
        compatibility. Use get_active_catalogs() for full multi-catalog support.

        Returns:
            URL of the primary catalog

        Raises:
            ValidationError: If a catalog URL is invalid
        """
        active = self.get_active_catalogs()
        return active[0].url if active else self.DEFAULT_CATALOG_URL

    def _fetch_single_catalog(
        self, entry: CatalogEntry, force_refresh: bool = False
    ) -> Dict[str, Any]:
        """Fetch a single catalog with per-URL caching.

        For the DEFAULT_CATALOG_URL, uses legacy cache files (self.cache_file /
        self.cache_metadata_file) for backward compatibility. For all other URLs,
        uses URL-hash-based cache files in self.cache_dir.

        Args:
            entry: CatalogEntry describing the catalog to fetch
            force_refresh: If True, bypass cache

        Returns:
            Catalog data dictionary

        Raises:
            ExtensionError: If catalog cannot be fetched or has invalid format
        """
        import urllib.error

        # Determine cache file paths (backward compat for default catalog)
        if entry.url == self.DEFAULT_CATALOG_URL:
            cache_file = self.cache_file
            cache_meta_file = self.cache_metadata_file
            is_valid = not force_refresh and self.is_cache_valid()
        else:
            url_hash = hashlib.sha256(entry.url.encode()).hexdigest()[:16]
            cache_file = self.cache_dir / f"catalog-{url_hash}.json"
            cache_meta_file = self.cache_dir / f"catalog-{url_hash}-metadata.json"
            is_valid = False
            if not force_refresh and cache_file.exists() and cache_meta_file.exists():
                try:
                    metadata = json.loads(cache_meta_file.read_text(encoding="utf-8"))
                    cached_at = datetime.fromisoformat(metadata.get("cached_at", ""))
                    if cached_at.tzinfo is None:
                        cached_at = cached_at.replace(tzinfo=timezone.utc)
                    age = (datetime.now(timezone.utc) - cached_at).total_seconds()
                    is_valid = age < self.CACHE_DURATION
                except (
                    json.JSONDecodeError,
                    OSError,
                    UnicodeError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                ):
                    # Cache validity is best-effort: invalid/missing metadata
                    # fields, an unreadable metadata file (permissions / disk),
                    # a wrongly-encoded metadata file (written by a tool using
                    # the system locale codec), or a metadata payload that
                    # parses to a non-mapping like ``[]`` or ``"oops"`` (so
                    # ``metadata.get(...)`` raises ``AttributeError``) all
                    # degrade to "cache invalid" so the caller falls through
                    # to a network refetch instead of crashing.
                    pass

        # Use cache if valid. A previously-cached payload must clear the
        # same shape checks as a freshly-fetched one — otherwise a once-
        # poisoned cache (older spec-kit version, manual edit, upstream
        # served a bad payload before the network-side guards were added)
        # would re-crash on every invocation despite the cache being
        # "valid" by age. If validation fails on the cached read, fall
        # through to the network fetch path so the cache gets refreshed.
        if is_valid:
            try:
                cached_data = json.loads(cache_file.read_text(encoding="utf-8"))
                self._validate_catalog_payload(cached_data, entry.url)
                return cached_data
            except (json.JSONDecodeError, OSError, UnicodeError, ExtensionError):
                # Cache is best-effort: a JSON-decode failure, an OS-level
                # read failure (permissions / disk / handle limit), or a
                # text-encoding failure on a cache file written by an older
                # client all fall through to the network fetch path. Only
                # the network failure is surfaced to the caller.
                pass

        # Fetch from network
        try:
            # Validate EVERY redirect hop, not just the terminal URL. _open_url
            # follows redirects; _StripAuthOnRedirect drops auth on an HTTPS->HTTP
            # downgrade AND whenever the redirect leaves the configured trusted
            # hosts, but the payload itself is still fetched and trusted, and it
            # supplies each extension's download_url + sha256 (so a redirected
            # payload defeats sha256 verification). A terminal-only check also
            # misses an https -> http -> attacker-https chain. redirect_validator
            # runs before each hop; the final geturl() check is kept as a
            # belt-and-braces guard. Mirrors bundler/services/adapters.py.
            def _validate_redirect(_old_url: str, new_url: str) -> None:
                self._validate_catalog_url(new_url)

            with self._open_url(
                entry.url, timeout=10, redirect_validator=_validate_redirect
            ) as response:
                final_url = response.geturl()
                if final_url != entry.url:
                    self._validate_catalog_url(final_url)
                catalog_data = json.loads(
                    read_response_limited(
                        response,
                        max_bytes=MAX_JSON_CATALOG_BYTES,
                        error_type=ExtensionError,
                        label=f"extension catalog {entry.url}",
                    )
                )

            self._validate_catalog_payload(catalog_data, entry.url)

            # Save to cache. Both files are explicitly UTF-8 to match the
            # ``read_text(encoding="utf-8")`` on the read side and the
            # ``integrations/catalog.py`` precedent (see the cache write
            # helpers in ``CatalogCache`` there). Without this, platforms
            # whose default encoding isn't UTF-8 would write locale-encoded
            # bytes that the read path can't decode, forcing an unnecessary
            # network refetch on every invocation. The write itself is
            # best-effort, matching the read side: an unwritable cache dir
            # (read-only checkout, permissions) must not fail a fetch whose
            # payload was already fetched and validated.
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(
                    json.dumps(catalog_data, indent=2), encoding="utf-8"
                )
                cache_meta_file.write_text(
                    json.dumps(
                        {
                            "cached_at": datetime.now(timezone.utc).isoformat(),
                            "catalog_url": entry.url,
                        },
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass  # Cache is best-effort; proceed with fetched data

            return catalog_data

        except urllib.error.URLError as e:
            raise ExtensionError(f"Failed to fetch catalog from {entry.url}: {e}")
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise ExtensionError(f"Invalid JSON in catalog from {entry.url}: {e}")

    def _get_merged_extensions(
        self, force_refresh: bool = False
    ) -> List[Dict[str, Any]]:
        """Fetch and merge extensions from all active catalogs.

        Higher-priority (lower priority number) catalogs win on conflicts
        (same extension id in two catalogs). Each extension dict is annotated with:
          - _catalog_name: name of the source catalog
          - _install_allowed: whether installation is allowed from this catalog

        Catalogs that fail to fetch are skipped. Raises ExtensionError only if
        ALL catalogs fail.

        Args:
            force_refresh: If True, bypass all caches

        Returns:
            List of merged extension dicts

        Raises:
            ExtensionError: If all catalogs fail to fetch
        """
        import sys

        active_catalogs = self.get_active_catalogs()
        merged: Dict[str, Dict[str, Any]] = {}
        any_success = False

        for catalog_entry in active_catalogs:
            try:
                catalog_data = self._fetch_single_catalog(catalog_entry, force_refresh)
                any_success = True
            except ExtensionError as e:
                print(
                    f"Warning: Could not fetch catalog '{catalog_entry.name}': {e}",
                    file=sys.stderr,
                )
                continue

            for ext_id, ext_data in catalog_data.get("extensions", {}).items():
                # Per-entry guard: ``_fetch_single_catalog`` already validates
                # that ``catalog_data["extensions"]`` is a mapping, but it
                # does not (and should not) validate every entry shape there
                # — one malformed entry shouldn't poison an otherwise valid
                # catalog. Skip non-mapping entries here so a payload like
                # ``{"extensions": {"foo": [], "bar": {...}}}`` still merges
                # the valid entries without crashing on ``**ext_data``.
                # Mirrors ``integrations/catalog.py:245``.
                if not isinstance(ext_data, dict):
                    continue
                if ext_id not in merged:  # Higher-priority catalog wins
                    merged[ext_id] = {
                        **ext_data,
                        "id": ext_id,
                        "_catalog_name": catalog_entry.name,
                        "_install_allowed": catalog_entry.install_allowed,
                    }

        if not any_success and active_catalogs:
            raise ExtensionError("Failed to fetch any extension catalog")

        return list(merged.values())

    def is_cache_valid(self) -> bool:
        """Check if cached catalog is still valid.

        Returns ``False`` for any read/decoding failure on the metadata
        file (missing fields, malformed JSON, permissions / disk errors,
        wrong text encoding) so callers fall through to a network refetch
        instead of crashing. Treating cache validity as best-effort
        matches the contract used by the per-URL cache check below.

        Returns:
            True if cache exists and is within cache duration
        """
        if not self.cache_file.exists() or not self.cache_metadata_file.exists():
            return False

        try:
            metadata = json.loads(self.cache_metadata_file.read_text(encoding="utf-8"))
            cached_at = datetime.fromisoformat(metadata.get("cached_at", ""))
            if cached_at.tzinfo is None:
                cached_at = cached_at.replace(tzinfo=timezone.utc)
            age_seconds = (datetime.now(timezone.utc) - cached_at).total_seconds()
            return age_seconds < self.CACHE_DURATION
        except (
            json.JSONDecodeError,
            OSError,
            UnicodeError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            # ``AttributeError`` covers the case where the metadata file is
            # valid JSON but parses to a non-mapping (``[]``, ``"oops"``,
            # ``42``) so ``metadata.get(...)`` would otherwise crash. All
            # decode/shape failures degrade to "cache invalid" so the
            # caller falls through to a network refetch.
            return False

    def fetch_catalog(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Fetch extension catalog from URL or cache.

        Args:
            force_refresh: If True, bypass cache and fetch from network

        Returns:
            Catalog data dictionary

        Raises:
            ExtensionError: If catalog cannot be fetched
        """
        catalog_url = self.get_catalog_url()

        # Check the cache first unless ``force_refresh`` was requested,
        # then fall through to a network fetch. Match the
        # ``_fetch_single_catalog`` cache contract: a poisoned or
        # unreadable cache silently falls through to a network refetch
        # rather than crashing the caller. ``_validate_catalog_payload``
        # is reused here so a cache written by an older client
        # (pre-validation) is rejected and refreshed instead of returning
        # the stale malformed payload. ``is_cache_valid`` itself swallows
        # OSError/UnicodeError on the metadata read, so a cache-validity
        # check can't crash this method before the read-side fallback
        # runs.
        if not force_refresh and self.is_cache_valid():
            try:
                cached_data = json.loads(self.cache_file.read_text(encoding="utf-8"))
                self._validate_catalog_payload(cached_data, catalog_url)
                return cached_data
            except (json.JSONDecodeError, OSError, UnicodeError, ExtensionError):
                pass  # Fall through to network fetch

        try:
            import urllib.error

            # Same redirect hardening as _fetch_single_catalog: validate every
            # redirect hop AND the final URL so this legacy single-catalog path
            # is not vulnerable to an HTTPS->HTTP redirected payload either.
            def _validate_redirect(_old_url: str, new_url: str) -> None:
                self._validate_catalog_url(new_url)

            with self._open_url(
                catalog_url, timeout=10, redirect_validator=_validate_redirect
            ) as response:
                final_url = response.geturl()
                if final_url != catalog_url:
                    self._validate_catalog_url(final_url)
                catalog_data = json.loads(
                    read_response_limited(
                        response,
                        max_bytes=MAX_JSON_CATALOG_BYTES,
                        error_type=ExtensionError,
                        label=f"extension catalog {catalog_url}",
                    )
                )

            # Validate catalog structure. Reuses the same helper as
            # ``_fetch_single_catalog`` so all three branches (root type,
            # missing keys, nested-mapping type) stay consistent.
            self._validate_catalog_payload(catalog_data, catalog_url)

            # Save to cache. Explicit UTF-8 on both writes mirrors the
            # ``read_text(encoding="utf-8")`` on the read side and the
            # ``integrations/catalog.py`` precedent — otherwise platforms
            # whose default encoding isn't UTF-8 would write locale-encoded
            # bytes the read path can't decode, forcing an unnecessary
            # refetch on every invocation. Like the read side, the write
            # is best-effort: an unwritable cache dir must not abort a
            # fetch whose payload was already fetched and validated.
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                self.cache_file.write_text(
                    json.dumps(catalog_data, indent=2), encoding="utf-8"
                )

                # Save cache metadata
                metadata = {
                    "cached_at": datetime.now(timezone.utc).isoformat(),
                    "catalog_url": catalog_url,
                }
                self.cache_metadata_file.write_text(
                    json.dumps(metadata, indent=2), encoding="utf-8"
                )
            except OSError:
                pass  # Cache is best-effort; proceed with fetched data

            return catalog_data

        except urllib.error.URLError as e:
            raise ExtensionError(f"Failed to fetch catalog from {catalog_url}: {e}")
        except json.JSONDecodeError as e:
            raise ExtensionError(f"Invalid JSON in catalog: {e}")

    def search(
        self,
        query: Optional[str] = None,
        tag: Optional[str] = None,
        author: Optional[str] = None,
        verified_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Search catalog for extensions across all active catalogs.

        Args:
            query: Search query (searches name, description, tags)
            tag: Filter by specific tag
            author: Filter by author name
            verified_only: If True, show only verified extensions

        Returns:
            List of matching extension metadata, each annotated with
            ``_catalog_name`` and ``_install_allowed`` from its source catalog.
        """
        all_extensions = self._get_merged_extensions()

        results = []

        for ext_data in all_extensions:
            ext_id = ext_data["id"]

            # Apply filters
            if verified_only and not ext_data.get("verified", False):
                continue

            if author:
                author_val = ext_data.get("author", "")
                if not isinstance(author_val, str):
                    author_val = str(author_val) if author_val is not None else ""
                if author_val.lower() != author.lower():
                    continue

            if tag:
                raw_tags = ext_data.get("tags", [])
                tags_list = raw_tags if isinstance(raw_tags, list) else []
                if tag.lower() not in [
                    t.lower() for t in tags_list if isinstance(t, str)
                ]:
                    continue

            if query:
                # Search in name, description, and tags
                query_lower = query.lower()
                raw_tags = ext_data.get("tags", [])
                tags_list = raw_tags if isinstance(raw_tags, list) else []
                name_val = ext_data.get("name", "")
                desc_val = ext_data.get("description", "")
                searchable_text = " ".join(
                    [
                        str(name_val) if name_val else "",
                        str(desc_val) if desc_val else "",
                        ext_id,
                    ]
                    + [t for t in tags_list if isinstance(t, str)]
                ).lower()

                if query_lower not in searchable_text:
                    continue

            results.append(ext_data)

        return results

    def get_extension_info(
        self, extension_id: str, version: str | None = None
    ) -> Optional[Dict[str, Any]]:
        """Get detailed information about a specific extension.

        Searches all active catalogs in priority order.

        Args:
            extension_id: ID of the extension
            version: Exact catalog version, or ``None`` for the advertised current release

        Returns:
            Extension metadata (annotated with ``_catalog_name`` and
            ``_install_allowed``) or None if not found.
        """
        all_extensions = self._get_merged_extensions()
        for ext_data in all_extensions:
            if ext_data["id"] == extension_id:
                from ._catalog_versions import select_release

                return select_release(ext_data, version)
        return None

    def get_extension_versions(self, extension_id: str) -> list[str]:
        """List versions advertised by the winning catalog source."""
        from ._catalog_versions import available_versions

        for ext_data in self._get_merged_extensions():
            if ext_data["id"] == extension_id:
                return available_versions(ext_data)
        return []

    def download_extension(
        self, extension_id: str, target_dir: Optional[Path] = None
    ) -> Path:
        """Download an extension archive from a catalog.

        Args:
            extension_id: ID of the extension to download
            target_dir: Directory to save the archive

        Returns:
            Path to the downloaded archive

        Raises:
            ExtensionError: If extension not found or download fails
        """
        # Get extension info from catalog
        ext_info = self.get_extension_info(extension_id)
        if not ext_info:
            raise ExtensionError(f"Extension '{extension_id}' not found in catalog")

        return self.download_extension_info(ext_info, target_dir=target_dir)

    def download_extension_info(
        self, ext_info: Dict[str, Any], target_dir: Optional[Path] = None
    ) -> Path:
        """Download a selected release without looking up its ID again.

        Exact-version callers pass the already-selected record so a catalog
        change between lookup and download cannot substitute the current URL.
        """
        import urllib.error

        extension_id = ext_info["id"]
        if not ext_info.get("_install_allowed", True):
            raise ExtensionError(
                f"Extension '{extension_id}' is from a discovery-only catalog; "
                "installation is not allowed."
            )

        # Bundled extensions without a download URL must be installed locally
        if ext_info.get("bundled") and not ext_info.get("download_url"):
            raise ExtensionError(
                f"Extension '{extension_id}' is bundled with spec-kit and has no download URL. "
                f"It should be installed from the local package. "
                f"Try reinstalling: {REINSTALL_COMMAND}"
            )

        download_url = ext_info.get("download_url")
        if not download_url:
            raise ExtensionError(f"Extension '{extension_id}' has no download URL")
        if not isinstance(download_url, str):
            raise ExtensionError(
                f"Extension download URL is malformed: {download_url}"
            )

        # Validate download URL requires HTTPS (prevent man-in-the-middle attacks)
        from urllib.parse import urlparse

        # A malformed authority (e.g. an unterminated IPv6 bracket
        # "https://[::1") makes urlparse / hostname access raise ValueError.
        # The download_url comes from catalog payload data, so surface a clean
        # ExtensionError rather than leaking a raw ValueError past the command
        # handler (which only catches ExtensionError). Mirrors catalogs (#3435)
        # and workflows/catalog.py (#3484).
        try:
            parsed = urlparse(download_url)
            hostname = parsed.hostname
            parsed.port
        except ValueError:
            raise ExtensionError(
                f"Extension download URL is malformed: {download_url}"
            ) from None
        if not hostname:
            raise ExtensionError(
                f"Extension download URL is malformed: {download_url}"
            )
        if not is_https_or_localhost_http(download_url):
            raise ExtensionError(
                f"Extension download URL must use HTTPS: {download_url}"
            )

        # Determine target path
        if target_dir is None:
            target_dir = self.cache_dir / "downloads"
        target_dir = Path(target_dir)
        version = ext_info.get("version", "unknown")
        declared_format = archive_format_from_name(download_url)
        build_safe_download_path(
            target_dir,
            extension_id,
            version,
            error_type=ExtensionError,
            label="extension",
            suffix=archive_suffix(declared_format or "tar.gz"),
        )
        target_dir.mkdir(parents=True, exist_ok=True)

        original_download_url = download_url
        extra_headers = None
        resolved_download_url = self._resolve_github_release_asset_api_url(download_url)
        if resolved_download_url:
            download_url = resolved_download_url
            extra_headers = {"Accept": "application/octet-stream"}

        staging_path: Path | None = None
        try:
            with self._open_url(
                download_url, timeout=60, extra_headers=extra_headers
            ) as response:
                archive_data = read_response_limited(
                    response,
                    error_type=ExtensionError,
                    label=f"extension '{extension_id}' download",
                )
                final_url = (
                    response.geturl()
                    if hasattr(response, "geturl")
                    else download_url
                )
                content_type = (
                    response.getheader("Content-Type")
                    if hasattr(response, "getheader")
                    else None
                )

            verify_archive_sha256(
                archive_data, ext_info.get("sha256"), extension_id, ExtensionError
            )

            with tempfile.NamedTemporaryFile(
                prefix="extension-download-",
                suffix=".archive",
                dir=target_dir,
                delete=False,
            ) as staging_file:
                staging_path = Path(staging_file.name)
                staging_file.write(archive_data)
            archive_format = detect_archive_format(
                staging_path,
                source_name=(
                    final_url
                    if archive_format_from_name(final_url) is not None
                    else original_download_url
                ),
                content_type=content_type,
                error_type=ExtensionError,
            )
            archive_path = build_safe_download_path(
                target_dir,
                extension_id,
                version,
                error_type=ExtensionError,
                label="extension",
                suffix=archive_suffix(archive_format),
            )
            os.replace(staging_path, archive_path)
            staging_path = None
            return archive_path

        except urllib.error.URLError as e:
            raise ExtensionError(
                f"Failed to download extension from {download_url}: {e}"
            )
        except IOError as e:
            raise ExtensionError(f"Failed to save extension archive: {e}")
        finally:
            if staging_path is not None:
                staging_path.unlink(missing_ok=True)

    def clear_cache(self):
        """Clear the catalog cache (both legacy and URL-hash-based files)."""
        self.cache_file.unlink(missing_ok=True)
        self.cache_metadata_file.unlink(missing_ok=True)
        # Also clear any per-URL hash-based cache files
        if self.cache_dir.exists():
            for extra_cache in self.cache_dir.glob("catalog-*.json"):
                if extra_cache != self.cache_file:
                    extra_cache.unlink(missing_ok=True)
            for extra_meta in self.cache_dir.glob("catalog-*-metadata.json"):
                extra_meta.unlink(missing_ok=True)


class ConfigManager:
    """Manages layered configuration for extensions.

    Configuration layers (in order of precedence from lowest to highest):
    1. Defaults (from extension.yml)
    2. Project config (.specify/extensions/{ext-id}/{ext-id}-config.yml)
    3. Local config (.specify/extensions/{ext-id}/local-config.yml) - gitignored
    4. Environment variables (SPECKIT_{EXT_ID}_{KEY})
    """

    def __init__(self, project_root: Path, extension_id: str):
        """Initialize config manager for an extension.

        Args:
            project_root: Root directory of the spec-kit project
            extension_id: ID of the extension
        """
        self.project_root = project_root
        self.extension_id = extension_id
        self.extension_dir = project_root / ".specify" / "extensions" / extension_id

    def _load_yaml_config(self, file_path: Path) -> Dict[str, Any]:
        """Load configuration from YAML file.

        Args:
            file_path: Path to YAML file

        Returns:
            Configuration dictionary
        """
        if not file_path.exists():
            return {}

        try:
            data = yaml.safe_load(file_path.read_text(encoding="utf-8"))
            # Coerce a non-mapping root (list/scalar, or None for an empty
            # file) to {} so callers that iterate/merge the result — e.g.
            # _merge_configs' .items() — never crash. Mirrors the same
            # non-dict-root guard in get_project_config().
            return data if isinstance(data, dict) else {}
        except (yaml.YAMLError, OSError, UnicodeError):
            return {}

    def _get_extension_defaults(self) -> Dict[str, Any]:
        """Get default configuration from extension manifest.

        Reads the top-level ``defaults`` key documented in the extension
        template and API reference, and ``config.defaults`` used by the
        bundled git extension. When both are present they are merged, with
        ``config.defaults`` winning on conflicting keys.

        Returns:
            Default configuration dictionary
        """
        manifest_path = self.extension_dir / "extension.yml"
        if not manifest_path.exists():
            return {}

        manifest_data = self._load_yaml_config(manifest_path)
        top_level_defaults = manifest_data.get("defaults", {})
        if not isinstance(top_level_defaults, dict):
            top_level_defaults = {}
        # _load_yaml_config already coerces a non-mapping *root* to {}, but
        # extension.yml's top-level 'config' key is unvalidated by
        # ExtensionManifest (only 'provides.config' is checked there -- a
        # different field). A manifest author's ``config: []`` or
        # ``config: "oops"`` therefore reaches here as a dict whose 'config'
        # value is a list/str, and the unguarded chained .get() raised a bare
        # AttributeError ('list'/'str' object has no attribute 'get') instead
        # of degrading like every other malformed-shape config source in this
        # class. That crash was swallowed by should_execute_hook's blanket
        # except, so a hook's 'config.x is set' condition silently and
        # permanently evaluated to False for the extension -- mirroring the
        # 'jira-config.yml' non-mapping-root case TestConfigManagerNonMappingYaml
        # already covers for _get_project_config/_get_local_config, one level
        # deeper in the manifest's own 'config' section.
        config_section = manifest_data.get("config", {})
        if not isinstance(config_section, dict):
            return top_level_defaults
        defaults = config_section.get("defaults", {})
        if not isinstance(defaults, dict):
            return top_level_defaults
        return self._merge_configs(top_level_defaults, defaults)

    def _get_project_config(self) -> Dict[str, Any]:
        """Get project-level configuration.

        Returns:
            Project configuration dictionary
        """
        config_file = self.extension_dir / f"{self.extension_id}-config.yml"
        return self._load_yaml_config(config_file)

    def _get_local_config(self) -> Dict[str, Any]:
        """Get local configuration (gitignored, machine-specific).

        Returns:
            Local configuration dictionary
        """
        config_file = self.extension_dir / "local-config.yml"
        return self._load_yaml_config(config_file)

    def _sibling_extension_ids(self) -> list[str]:
        """Return IDs of other extensions installed alongside this one.

        Sourced from ``ExtensionRegistry`` (``.specify/extensions/.registry``)
        rather than a directory scan: ``ExtensionManager.remove(...,
        keep_config=True)`` deliberately preserves the extension directory
        while dropping the registry entry, so a directory scan would treat
        that config-only leftover as an installed sibling and keep silently
        absorbing its ``SPECKIT_<sibling>_*`` env vars into no one. The
        registry is the source of truth for "installed".

        Returns an empty list if the registry is missing or corrupted
        (fresh project, ad-hoc test harness) so ``_get_env_config`` degrades
        to its pre-fix behaviour rather than crashing. ``UnicodeError`` is
        kept alongside ``OSError`` as belt-and-braces: ``_load()`` now starts
        fresh on non-UTF-8 registry bytes itself, but catching it here too
        keeps this call site degrading gracefully rather than breaking *every*
        config read if that handling ever regresses.

        Used by ``_get_env_config`` to detect env vars whose remainder claims
        a longer, sibling-owned prefix (e.g. ``SPECKIT_GIT_HOOKS_URL`` is
        owned by ``git-hooks`` when it is co-installed with ``git``).
        """
        extensions_dir = self.project_root / ".specify" / "extensions"
        try:
            return list(ExtensionRegistry(extensions_dir).keys())
        except (OSError, UnicodeError):
            return []

    def _get_env_config(self) -> Dict[str, Any]:
        """Get configuration from environment variables.

        Environment variables follow the pattern:
        SPECKIT_{EXT_ID}_{SECTION}_{KEY}

        For example:
        - SPECKIT_JIRA_CONNECTION_URL
        - SPECKIT_JIRA_PROJECT_KEY

        Returns:
            Configuration dictionary from environment variables
        """
        import os

        env_config = {}
        ext_id_upper = self.extension_id.replace("-", "_").upper()
        prefix = f"SPECKIT_{ext_id_upper}_"

        # Cross-extension prefix collision: because ``_`` doubles as both the
        # separator between the extension ID and the config path *and* the
        # substitute for ``-`` inside an extension ID, an env var like
        # ``SPECKIT_GIT_HOOKS_URL`` begins with *both* the ``SPECKIT_GIT_``
        # prefix of the ``git`` extension and the ``SPECKIT_GIT_HOOKS_`` prefix
        # of a co-installed ``git-hooks`` extension. It logically belongs to
        # the extension whose normalized ID is the longer, more specific match
        # — otherwise config intended for one extension silently surfaces
        # inside another and can drive hooks that only inspect
        # ``config.<field> is set``. Build the list of sibling-owned
        # remainder-prefixes here so a later env var can be skipped if it
        # matches one.
        sibling_prefixes: list[str] = []
        for sibling_id in self._sibling_extension_ids():
            if sibling_id == self.extension_id:
                continue
            sib_upper = sibling_id.replace("-", "_").upper()
            # A sibling collides only when its normalized ID *extends* our own
            # (i.e. starts with ``<US>_``). ``git`` vs ``not-git`` is not a
            # collision; ``git`` vs ``git-hooks`` is.
            if sib_upper.startswith(ext_id_upper + "_"):
                # The portion of the env-var *remainder* the sibling claims,
                # including the trailing ``_`` so a shorter ID that shares a
                # non-boundary prefix cannot false-positive (e.g. sibling
                # ``hook`` would not eat env vars under key ``hooks``).
                sibling_prefixes.append(sib_upper[len(ext_id_upper) + 1 :] + "_")

        for key, value in os.environ.items():
            if not key.startswith(prefix):
                continue

            remainder = key[len(prefix) :]
            # Skip when a longer sibling ID claims this var — see the block
            # above. Keeps ``SPECKIT_GIT_HOOKS_URL`` out of the ``git``
            # extension's config when ``git-hooks`` is co-installed.
            if any(remainder.startswith(sp) for sp in sibling_prefixes):
                continue

            # Remove prefix and split into parts. Drop empty components from a
            # malformed name (e.g. ``SPECKIT_<EXT>_`` with no key, or
            # consecutive underscores ``SPECKIT_X__Y``) so we never create an
            # entry under an empty key.
            config_path = [p for p in remainder.lower().split("_") if p]
            if not config_path:
                continue

            # Build nested dict. Two env vars can collide on a prefix, e.g.
            # SPECKIT_X_CONNECTION=a and SPECKIT_X_CONNECTION_URL=b. Guard the
            # walk so a colliding scalar is replaced by a dict (deeper/more
            # specific vars win) instead of being indexed into — which raised
            # TypeError ('str' object does not support item assignment) — and
            # guard the leaf so a scalar processed after the nested var does
            # not clobber the nested dict. Order-independent: both insertion
            # orders yield {'connection': {'url': ...}}. Nested-wins mirrors
            # _merge_configs' dict-preserving semantics.
            current = env_config
            for part in config_path[:-1]:
                if not isinstance(current.get(part), dict):
                    current[part] = {}
                current = current[part]

            # Set the final value, unless a nested dict already occupies it.
            if not isinstance(current.get(config_path[-1]), dict):
                current[config_path[-1]] = value

        return env_config

    def _merge_configs(
        self, base: Dict[str, Any], override: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Recursively merge two configuration dictionaries.

        Args:
            base: Base configuration
            override: Configuration to merge on top

        Returns:
            Merged configuration
        """
        result = base.copy()

        for key, value in override.items():
            if (
                key in result
                and isinstance(result[key], dict)
                and isinstance(value, dict)
            ):
                # Recursive merge for nested dicts
                result[key] = self._merge_configs(result[key], value)
            else:
                # Override value
                result[key] = value

        return result

    def get_config(self) -> Dict[str, Any]:
        """Get final merged configuration for the extension.

        Merges configuration layers in order:
        defaults -> project -> local -> env

        Returns:
            Final merged configuration dictionary
        """
        # Start with defaults
        config = self._get_extension_defaults()

        # Merge project config
        config = self._merge_configs(config, self._get_project_config())

        # Merge local config
        config = self._merge_configs(config, self._get_local_config())

        # Merge environment config
        config = self._merge_configs(config, self._get_env_config())

        return config

    def get_value(self, key_path: str, default: Any = None) -> Any:
        """Get a specific configuration value by dot-notation path.

        Args:
            key_path: Dot-separated path to config value (e.g., "connection.url")
            default: Default value if key not found

        Returns:
            Configuration value or default

        Example:
            >>> config = ConfigManager(project_root, "jira")
            >>> url = config.get_value("connection.url")
            >>> timeout = config.get_value("connection.timeout", 30)
        """
        config = self.get_config()
        keys = key_path.split(".")

        current = config
        for key in keys:
            if not isinstance(current, dict) or key not in current:
                return default
            current = current[key]

        return current

    def has_value(self, key_path: str) -> bool:
        """Check if a configuration value exists.

        Args:
            key_path: Dot-separated path to config value

        Returns:
            True if value exists (even if None), False otherwise
        """
        config = self.get_config()
        keys = key_path.split(".")

        current = config
        for key in keys:
            if not isinstance(current, dict) or key not in current:
                return False
            current = current[key]

        return True


class HookExecutor:
    """Manages extension hook execution."""

    def __init__(self, project_root: Path):
        """Initialize hook executor.

        Args:
            project_root: Root directory of the spec-kit project
        """
        self.project_root = project_root
        self.extensions_dir = project_root / ".specify" / "extensions"
        self.config_file = project_root / ".specify" / "extensions.yml"
        self._init_options_cache: Optional[Dict[str, Any]] = None

    def _load_init_options(self) -> Dict[str, Any]:
        """Load persisted init options used to determine invocation style.

        Uses the shared helper from specify_cli and caches values per executor
        instance to avoid repeated filesystem reads during hook rendering.
        """
        if self._init_options_cache is None:
            from .. import load_init_options

            payload = load_init_options(self.project_root)
            self._init_options_cache = payload if isinstance(payload, dict) else {}
        return self._init_options_cache

    @staticmethod
    def _skill_name_from_command(command: Any) -> str:
        """Map a command id like speckit.plan to speckit-plan skill name."""
        if not isinstance(command, str):
            return ""
        command_id = command.strip()
        if not command_id.startswith("speckit."):
            return ""
        return f"speckit-{command_id[len('speckit.') :].replace('.', '-')}"

    def _render_hook_invocation(self, command: Any) -> str:
        """Render an agent-specific invocation string for a hook command."""
        if not isinstance(command, str):
            return ""

        command_id = command.strip()
        if not command_id:
            return ""

        init_options = self._load_init_options()
        selected_ai = init_options.get("ai")
        ai_skills_enabled = is_ai_skills_enabled(init_options)

        dollar_skill_mode = is_dollar_skills_agent(selected_ai, ai_skills_enabled)
        kimi_skill_mode = selected_ai == "kimi"
        cline_mode = selected_ai == "cline"
        forge_mode = selected_ai == "forge"
        junie_mode = selected_ai == "junie"

        skill_name = self._skill_name_from_command(command_id)
        if dollar_skill_mode and skill_name:
            return f"${skill_name}"
        if kimi_skill_mode and skill_name:
            return f"/skill:{skill_name}"
        if cline_mode:
            from ..integrations.cline import format_cline_command_name

            return f"/{format_cline_command_name(command_id)}"
        if forge_mode:
            from ..integrations.forge import format_forge_command_name

            return f"/{format_forge_command_name(command_id)}"
        if junie_mode:
            from ..integrations.junie import format_junie_command_name

            return f"/{format_junie_command_name(command_id)}"

        use_slash = is_slash_skills_agent(selected_ai, ai_skills_enabled)

        if skill_name and use_slash:
            return f"/{skill_name}"

        return f"/{command_id}"

    def get_project_config(self) -> Dict[str, Any]:
        """Load project-level extension configuration.

        Returns:
            Extension configuration dictionary
        """
        if not self.config_file.exists():
            return {
                "installed": [],
                "settings": {"auto_execute_hooks": True},
                "hooks": {},
            }

        try:
            result = yaml.safe_load(self.config_file.read_text(encoding="utf-8"))
            # Coerce non-dict root (including None for an empty file) to the
            # fully-normalized default so callers always get guaranteed fields.
            if not isinstance(result, dict):
                return {
                    "installed": [],
                    "settings": {"auto_execute_hooks": True},
                    "hooks": {},
                }
            # Normalize nested fields so read-only callers like get_hooks_for_event()
            # never see non-dict hooks or non-list installed (Feedback)
            if not isinstance(result.get("hooks"), dict):
                result["hooks"] = {}
            if not isinstance(result.get("installed"), list):
                result["installed"] = []
            if not isinstance(result.get("settings"), dict):
                result["settings"] = {"auto_execute_hooks": True}
            # Sanitize hook event values: coerce non-list values to [] and filter
            # non-dict items so get_hooks_for_event() can safely call .get() (Feedback)
            for event_key in list(result["hooks"]):
                event_val = result["hooks"][event_key]
                if not isinstance(event_val, list):
                    result["hooks"][event_key] = []
                else:
                    result["hooks"][event_key] = [
                        h for h in event_val if isinstance(h, dict)
                    ]
            return result
        except (yaml.YAMLError, OSError, UnicodeError):
            return {
                "installed": [],
                "settings": {"auto_execute_hooks": True},
                "hooks": {},
            }

    def save_project_config(self, config: Dict[str, Any]):
        """Save project-level extension configuration.

        Args:
            config: Configuration dictionary to save
        """
        from ..integrations._file_changes import write_text

        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        write_text(
            self.config_file,
            yaml.dump(
                config, default_flow_style=False, sort_keys=False, allow_unicode=True
            ),
            encoding="utf-8",
        )

    def register_extension(self, extension_id: str):
        """Add extension to the installed list in project config.

        Args:
            extension_id: ID of extension to register
        """
        config = self.get_project_config()

        # Ensure config is a dict (defensive)
        if not isinstance(config, dict):
            config = {}

        raw_installed = config.get("installed")
        sanitized = self._sanitize_installed_list(raw_installed, add_id=extension_id)

        if sanitized != raw_installed:
            config["installed"] = sanitized
            self.save_project_config(config)

    def unregister_extension(self, extension_id: str):
        """Remove extension from the installed list in project config.

        Args:
            extension_id: ID of extension to unregister
        """
        config = self.get_project_config()

        if not isinstance(config, dict):
            config = {}

        raw_installed = config.get("installed")
        sanitized = self._sanitize_installed_list(raw_installed, remove_id=extension_id)

        # Always persist if sanitized state differs from raw config (ensures normalization)
        if sanitized != raw_installed:
            config["installed"] = sanitized
            self.save_project_config(config)

    @staticmethod
    def _sanitize_installed_list(
        raw: object,
        *,
        add_id: str = "",
        remove_id: str = "",
    ) -> list:
        """Normalize, deduplicate, and optionally add/remove an extension id.

        Shared by register_extension() and unregister_extension() to prevent
        the two paths from drifting.

        Args:
            raw: The raw value from config["installed"] (may be non-list).
            add_id: If non-empty, ensure this id is present (plain-string fallback).
            remove_id: If non-empty, remove this id from the list.

        Returns:
            A sanitized, deduplicated, alphabetically-sorted list.
        """
        _VALID_ID = re.compile(r"^[a-z0-9-]+$")

        installed = raw if isinstance(raw, list) else []

        # Keep only entries whose resolved id is a non-empty string matching
        # the extension-id format (^[a-z0-9-]+$), same rule ExtensionManifest enforces.
        def _valid_entry(x: object) -> bool:
            if isinstance(x, str):
                return bool(_VALID_ID.match(x.strip()))
            if isinstance(x, dict):
                eid = x.get("id")
                return isinstance(eid, str) and bool(_VALID_ID.match(eid.strip()))
            return False

        valid = [x for x in installed if _valid_entry(x)]

        # Deduplicate by id: prefer dict (richer metadata) over plain string
        seen: dict = {}  # id -> entry (dict preferred over str)
        for x in valid:
            eid = x.strip() if isinstance(x, str) else x.get("id", "").strip()
            if eid not in seen or isinstance(x, dict):
                seen[eid] = x

        # Validate add_id against the same regex before inserting
        if add_id and _VALID_ID.match(add_id.strip()) and add_id not in seen:
            seen[add_id] = add_id

        if remove_id:
            seen.pop(remove_id, None)

        def _sort_key(x: object) -> str:
            return x if isinstance(x, str) else x.get("id", "")  # type: ignore[return-value]

        return sorted(seen.values(), key=_sort_key)

    def register_hooks(self, manifest: ExtensionManifest):
        """Register extension hooks in project config.

        Args:
            manifest: Extension manifest with hooks to register
        """
        # Always ensure the extension is in the installed list
        self.register_extension(manifest.id)

        config = self.get_project_config()

        # Ensure config is a dict (defensive)
        changed = False
        if not isinstance(config, dict):
            config = {}
            changed = True

        # Ensure hooks dict exists and is a mapping
        if "hooks" not in config or not isinstance(config["hooks"], dict):
            config["hooks"] = {}
            changed = True
        else:
            # Sanitize existing hook lists to prevent crashes in downstream code (Feedback)
            for h_name in list(config["hooks"].keys()):
                h_list = config["hooks"][h_name]
                if not isinstance(h_list, list):
                    config["hooks"][h_name] = []
                    changed = True
                else:
                    sanitized_h_list = [h for h in h_list if isinstance(h, dict)]
                    if len(sanitized_h_list) != len(h_list):
                        config["hooks"][h_name] = sanitized_h_list
                        changed = True

        # Purge this extension's entries from events the new manifest no longer
        # declares, so dropping an event on reinstall leaves no orphans.
        declared_events = set(manifest.hooks.keys())
        for h_name in list(config["hooks"].keys()):
            if h_name in declared_events:
                continue
            kept = [
                h
                for h in config["hooks"][h_name]
                if not (isinstance(h, dict) and h.get("extension") == manifest.id)
            ]
            if kept != config["hooks"][h_name]:
                config["hooks"][h_name] = kept
                changed = True

        # Register each hook
        for hook_name, hook_config in manifest.hooks.items():
            if hook_name not in config["hooks"] or not isinstance(
                config["hooks"][hook_name], list
            ):
                config["hooks"][hook_name] = []
                changed = True

            # Key by command to dedup within the manifest. Deleting before
            # re-insert moves a duplicate to the end so "last wins" also breaks ties.
            new_entries: Dict[str, Dict[str, Any]] = {}
            for entry in coerce_hook_entries(hook_config):
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command")
                if not command:
                    continue
                if command in new_entries:
                    del new_entries[command]
                new_entries[command] = {
                    "extension": manifest.id,
                    "command": command,
                    "enabled": True,
                    "optional": entry.get("optional", True),
                    "priority": normalize_priority(
                        entry.get("priority"), DEFAULT_HOOK_PRIORITY
                    ),
                    "prompt": entry.get("prompt", f"Execute {command}?"),
                    "description": entry.get("description", ""),
                    "condition": entry.get("condition"),
                }

            # Purge then re-add all of this extension's entries for the event.
            # A reinstall with a changed shape (single<->list or a shorter list)
            # then leaves no orphaned entries behind.
            original_list = config["hooks"][hook_name]
            deduped = [
                h
                for h in original_list
                if not (isinstance(h, dict) and h.get("extension") == manifest.id)
            ]
            deduped.extend(new_entries.values())
            if deduped != original_list:
                config["hooks"][hook_name] = deduped
                changed = True

        non_empty = {name: hooks for name, hooks in config["hooks"].items() if hooks}
        if non_empty != config["hooks"]:
            config["hooks"] = non_empty
            changed = True

        if changed:
            self.save_project_config(config)

    def unregister_hooks(self, extension_id: str):
        """Remove extension hooks from project config.

        Args:
            extension_id: ID of extension to unregister
        """
        # Always remove from installed list (Feedback from review)
        self.unregister_extension(extension_id)

        config = self.get_project_config()

        if not isinstance(config, dict):
            config = {}
            # We don't save yet, as there are no hooks to unregister,
            # but unregister_extension above might have already saved a normalized config.
            return

        if "hooks" not in config or not isinstance(config["hooks"], dict):
            return

        # Remove hooks for this extension
        for hook_name in list(config["hooks"].keys()):
            hook_list = config["hooks"][hook_name]
            if not isinstance(hook_list, list):
                config["hooks"][hook_name] = []
                continue
            config["hooks"][hook_name] = [
                h
                for h in hook_list
                if isinstance(h, dict) and h.get("extension") != extension_id
            ]

        # Clean up empty hook arrays
        config["hooks"] = {
            name: hooks for name, hooks in config["hooks"].items() if hooks
        }

        self.save_project_config(config)

    def get_hooks_for_event(self, event_name: str) -> List[Dict[str, Any]]:
        """Get all enabled hooks for a specific event, sorted by priority ascending.

        Lower ``priority`` runs first. Ties keep insertion order via a stable
        sort. Missing or corrupted on-disk priorities fall back to the default.

        Args:
            event_name: Name of the event (e.g., 'after_tasks')

        Returns:
            List of enabled hook configurations sorted by priority.
        """
        config = self.get_project_config()
        hooks = config.get("hooks", {}).get(event_name, [])

        # Filter to enabled hooks only
        enabled = [h for h in hooks if h.get("enabled", True)]
        return sorted(
            enabled,
            key=lambda h: normalize_priority(h.get("priority"), DEFAULT_HOOK_PRIORITY),
        )

    def should_execute_hook(self, hook: Dict[str, Any]) -> bool:
        """Determine if a hook should be executed based on its condition.

        Args:
            hook: Hook configuration

        Returns:
            True if hook should execute, False otherwise
        """
        condition = hook.get("condition")

        if not condition:
            return True

        # Parse and evaluate condition
        try:
            return self._evaluate_condition(condition, hook.get("extension"))
        except Exception:
            # If condition evaluation fails, default to not executing
            return False

    def _evaluate_condition(self, condition: str, extension_id: Optional[str]) -> bool:
        """Evaluate a hook condition expression.

        Supported condition patterns:
        - "config.key.path is set" - checks if config value exists
        - "config.key.path == 'value'" - checks if config equals value
        - "config.key.path != 'value'" - checks if config not equals value
        - "env.VAR_NAME is set" - checks if environment variable exists
        - "env.VAR_NAME == 'value'" - checks if env var equals value

        Args:
            condition: Condition expression string
            extension_id: Extension ID for config lookup

        Returns:
            True if condition is met, False otherwise
        """
        import os

        condition = condition.strip()

        # Pattern: "config.key.path is set"
        if match := re.match(
            r"config\.([a-z0-9_.]+)\s+is\s+set", condition, re.IGNORECASE
        ):
            key_path = match.group(1)
            if not extension_id:
                return False

            config_manager = ConfigManager(self.project_root, extension_id)
            return config_manager.has_value(key_path)

        # Pattern: "config.key.path == 'value'" or "config.key.path != 'value'"
        if match := re.match(
            r'config\.([a-z0-9_.]+)\s*(==|!=)\s*["\']([^"\']+)["\']',
            condition,
            re.IGNORECASE,
        ):
            key_path = match.group(1)
            operator = match.group(2)
            expected_value = match.group(3)

            if not extension_id:
                return False

            config_manager = ConfigManager(self.project_root, extension_id)
            actual_value = config_manager.get_value(key_path)

            # Normalize boolean values to lowercase for comparison
            # (YAML True/False vs condition strings 'true'/'false')
            if isinstance(actual_value, bool):
                normalized_value = "true" if actual_value else "false"
            else:
                normalized_value = str(actual_value)

            if operator == "==":
                return normalized_value == expected_value
            else:  # !=
                return normalized_value != expected_value

        # Pattern: "env.VAR_NAME is set"
        if match := re.match(r"env\.([A-Z0-9_]+)\s+is\s+set", condition, re.IGNORECASE):
            var_name = match.group(1).upper()
            return var_name in os.environ

        # Pattern: "env.VAR_NAME == 'value'" or "env.VAR_NAME != 'value'"
        if match := re.match(
            r'env\.([A-Z0-9_]+)\s*(==|!=)\s*["\']([^"\']+)["\']',
            condition,
            re.IGNORECASE,
        ):
            var_name = match.group(1).upper()
            operator = match.group(2)
            expected_value = match.group(3)

            actual_value = os.environ.get(var_name, "")

            if operator == "==":
                return actual_value == expected_value
            else:  # !=
                return actual_value != expected_value

        # Unknown condition format, default to False for safety
        return False

    def format_hook_message(self, event_name: str, hooks: List[Dict[str, Any]]) -> str:
        """Format hook execution message for display in command output.

        Args:
            event_name: Name of the event
            hooks: List of hooks to execute

        Returns:
            Formatted message string
        """
        if not hooks:
            return ""

        lines = ["\n## Extension Hooks\n"]
        lines.append(f"Hooks available for event '{event_name}':\n")

        for hook in hooks:
            extension = hook.get("extension")
            command = hook.get("command")
            invocation = self._render_hook_invocation(command)
            command_text = (
                command
                if isinstance(command, str) and command.strip()
                else "<missing command>"
            )
            display_invocation = invocation or (
                f"/{command_text}"
                if command_text != "<missing command>"
                else "/<missing command>"
            )
            optional = hook.get("optional", True)
            prompt = hook.get("prompt", "")
            description = hook.get("description", "")

            if optional:
                lines.append(f"\n**Optional Hook**: {extension}")
                lines.append(f"Command: `{display_invocation}`")
                if description:
                    lines.append(f"Description: {description}")
                lines.append(f"\nPrompt: {prompt}")
                lines.append(f"To execute: `{display_invocation}`")
            else:
                lines.append(f"\n**Automatic Hook**: {extension}")
                lines.append(f"Executing: `{display_invocation}`")
                lines.append(f"EXECUTE_COMMAND: {command_text}")
                lines.append(f"EXECUTE_COMMAND_INVOCATION: {display_invocation}")

        return "\n".join(lines)

    def check_hooks_for_event(self, event_name: str) -> Dict[str, Any]:
        """Check for hooks registered for a specific event.

        This method is designed to be called by AI agents after core commands complete.

        Args:
            event_name: Name of the event (e.g., 'after_spec', 'after_tasks')

        Returns:
            Dictionary with hook information:
            - has_hooks: bool - Whether hooks exist for this event
            - hooks: List[Dict] - List of hooks (with condition evaluation applied)
            - message: str - Formatted message for display
        """
        hooks = self.get_hooks_for_event(event_name)

        if not hooks:
            return {"has_hooks": False, "hooks": [], "message": ""}

        # Filter hooks by condition
        executable_hooks = []
        for hook in hooks:
            if self.should_execute_hook(hook):
                executable_hooks.append(hook)

        if not executable_hooks:
            return {
                "has_hooks": False,
                "hooks": [],
                "message": f"# No executable hooks for event '{event_name}' (conditions not met)",
            }

        return {
            "has_hooks": True,
            "hooks": executable_hooks,
            "message": self.format_hook_message(event_name, executable_hooks),
        }

    def execute_hook(self, hook: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a single hook command.

        Note: This returns information about how to execute the hook.
        The actual execution is delegated to the AI agent.

        Args:
            hook: Hook configuration

        Returns:
            Dictionary with execution information:
            - command: str - Command to execute
            - extension: str - Extension ID
            - optional: bool - Whether hook is optional
            - description: str - Hook description
        """
        return {
            "command": hook.get("command"),
            "invocation": self._render_hook_invocation(hook.get("command")),
            "extension": hook.get("extension"),
            "optional": hook.get("optional", True),
            "description": hook.get("description", ""),
            "prompt": hook.get("prompt", ""),
        }

    def enable_hooks(self, extension_id: str):
        """Enable all hooks for an extension.

        Args:
            extension_id: Extension ID
        """
        config = self.get_project_config()

        if "hooks" not in config:
            return

        # Enable all hooks for this extension
        for hook_name in config["hooks"]:
            for hook in config["hooks"][hook_name]:
                if hook.get("extension") == extension_id:
                    hook["enabled"] = True

        self.save_project_config(config)

    def disable_hooks(self, extension_id: str):
        """Disable all hooks for an extension.

        Args:
            extension_id: Extension ID
        """
        config = self.get_project_config()

        if "hooks" not in config:
            return

        # Disable all hooks for this extension
        for hook_name in config["hooks"]:
            for hook in config["hooks"][hook_name]:
                if hook.get("extension") == extension_id:
                    hook["enabled"] = False

        self.save_project_config(config)
