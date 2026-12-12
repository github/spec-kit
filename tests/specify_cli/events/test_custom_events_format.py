"""Tests for the generic ``events_format = "custom"`` delegation mechanism."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from specify_cli.events import (
    ADDITIONAL_CONTEXT_HANDLER,
    EVENTS_DISPATCHER_REL,
    EventRefreshError,
    InstalledEventHandler,
    context_delivery_error,
    install_integration_events,
    preflight_event_cleanup,
    preflight_integration_events,
    refresh_integration_events,
    remove_integration_events,
    resolve_events,
)
from specify_cli.integrations import INTEGRATION_REGISTRY
from specify_cli.integrations._helpers import (
    _preflight_cleanup_or_exit,
    _preflight_setup_or_exit,
)
from specify_cli.integrations.base import IntegrationBase
from specify_cli.integrations.manifest import IntegrationManifest


class _CustomEventsIntegration(IntegrationBase):
    """Minimal synthetic integration using ``events_format = "custom"``."""

    key = "synthetic-custom"
    config = {
        "name": "Synthetic Custom",
        "folder": ".synthetic/",
        "commands_subdir": "commands",
        "install_url": None,
        "requires_cli": False,
        "events": {
            "session_start": {"command": "speckit.custom.boot"},
            "stop": {"command": "speckit.custom.unsupported"},
        },
    }
    registrar_config = {"dir": ".synthetic/commands", "format": "markdown", "args": "$ARGUMENTS"}
    CANONICAL_TO_NATIVE = {"session_start": "native_session_start"}
    events_config_file = ".synthetic/events.ext"
    events_format = "custom"
    context_delivery_events = frozenset({"session_start"})

    def __init__(self) -> None:
        self.preflight_calls: list[tuple[Path, dict[str, Any], bool]] = []
        self.install_calls: list[tuple[Path, IntegrationManifest, dict[str, Any], bool]] = []
        self.remove_calls: list[tuple[Path, IntegrationManifest | None, bool, bool]] = []
        self.preflight_error: Exception | None = None
        self.preserve_on_remove: bool = False
        self.installed_handlers_result: dict[str, list[InstalledEventHandler]] | None = None

    def preflight_custom_events(
        self,
        project_root: Path,
        filtered: dict[str, list[dict[str, Any]]],
        *,
        force: bool = False,
    ) -> None:
        self.preflight_calls.append((project_root, filtered, force))
        if self.preflight_error is not None:
            raise self.preflight_error

    def install_custom_events(
        self,
        project_root: Path,
        manifest: IntegrationManifest,
        filtered: dict[str, list[dict[str, Any]]],
        *,
        force: bool = False,
    ) -> list[Path]:
        self.install_calls.append((project_root, manifest, filtered, force))
        target = project_root / self.events_config_file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("// custom events\n", encoding="utf-8")
        manifest.record_existing(self.events_config_file)
        return [target]

    def remove_custom_events(
        self,
        project_root: Path,
        manifest: IntegrationManifest | None,
        *,
        force: bool = False,
        check_only: bool = False,
    ) -> bool:
        self.remove_calls.append((project_root, manifest, force, check_only))
        if self.preserve_on_remove and not force:
            if not check_only and manifest is not None:
                manifest.remove(self.events_config_file)
            return True
        if check_only:
            return False
        target = project_root / self.events_config_file
        target.unlink(missing_ok=True)
        if manifest is not None:
            manifest.remove(self.events_config_file)
        return False

    def installed_event_handlers(
        self, project_root: Path
    ) -> dict[str, list[InstalledEventHandler]] | None:
        return self.installed_handlers_result


class _BareCustomEventsIntegration(IntegrationBase):
    """Custom integration missing all custom hook methods and handler reader."""

    key = "synthetic-bare-custom"
    config = {
        "name": "Synthetic Bare Custom",
        "folder": ".bare-custom/",
        "commands_subdir": "commands",
        "install_url": None,
        "requires_cli": False,
    }
    registrar_config = {"dir": ".bare-custom/commands", "format": "markdown", "args": "$ARGUMENTS"}
    CANONICAL_TO_NATIVE = {"session_start": "native_session_start"}
    events_config_file = ".bare-custom/events.ext"
    events_format = "custom"
    context_delivery_events = frozenset({"session_start"})


def _write_integration_state(project_root: Path, key: str) -> None:
    specify_dir = project_root / ".specify"
    specify_dir.mkdir(parents=True, exist_ok=True)
    (specify_dir / "integration.json").write_text(
        json.dumps({"default_integration": key, "installed_integrations": [key]}),
        encoding="utf-8",
    )


@pytest.fixture
def isolated_registry():
    """Restore derived agent caches after removing test-only integrations."""
    from specify_cli.integrations.installer import _refresh_configs

    with pytest.MonkeyPatch.context() as registry:
        yield registry
    _refresh_configs()


def test_preflight_integration_events_forwards_filtered_and_force(tmp_path, isolated_registry):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)

    resolved = preflight_integration_events(integration, tmp_path, None, force=True)

    assert "session_start" in resolved
    assert "stop" in resolved
    assert len(integration.preflight_calls) == 1
    root, filtered, force = integration.preflight_calls[0]
    assert root == tmp_path
    assert set(filtered.keys()) == {"session_start"}
    assert force is True


def test_preflight_integration_events_rejects_when_custom_preflight_raises(
    tmp_path, isolated_registry
):
    integration = _CustomEventsIntegration()
    integration.preflight_error = ValueError("custom event file was modified")
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)

    with pytest.raises(ValueError, match="custom event file was modified"):
        preflight_integration_events(integration, tmp_path, None, force=False)


def test_preflight_integration_events_allows_optional_preflight_hook(tmp_path, isolated_registry):
    integration = _BareCustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)

    resolved = preflight_integration_events(integration, tmp_path, None)
    assert "session_start" in resolved


def test_preflight_integration_events_empty_forwards_force_to_cleanup(
    tmp_path, isolated_registry
):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    _write_integration_state(tmp_path, integration.key)

    resolved = preflight_integration_events(
        integration, tmp_path, {"events": "false"}, force=True
    )

    assert resolved == {}
    assert integration.preflight_calls == []
    assert integration.remove_calls == [(tmp_path, None, True, True)]


def test_install_integration_events_delegates_without_forcing_partial_ownership(tmp_path):
    integration = _CustomEventsIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")
    events = {
        "session_start": [{"command": "speckit.custom.boot"}],
        "stop": [{"command": "speckit.custom.unsupported"}],
    }

    created = install_integration_events(integration, tmp_path, manifest, events, force=True)

    dispatcher_path = tmp_path / EVENTS_DISPATCHER_REL
    custom_path = tmp_path / integration.events_config_file
    assert created == [dispatcher_path, custom_path]
    assert dispatcher_path.is_file()
    assert custom_path.is_file()
    assert manifest.ownership_modes.get(EVENTS_DISPATCHER_REL) == "shared"
    assert manifest.ownership_modes.get(integration.events_config_file) != "partial"
    assert integration.events_config_file in manifest.files

    assert len(integration.install_calls) == 1
    root, passed_manifest, filtered, force = integration.install_calls[0]
    assert root == tmp_path
    assert passed_manifest is manifest
    assert set(filtered.keys()) == {"session_start"}
    assert force is True


def test_empty_install_and_remove_forward_force_and_check_only_even_when_file_missing(tmp_path):
    integration = _CustomEventsIntegration()
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")

    # Empty-event install_integration_events runs preflight (check_only=True) then cleanup (check_only=False)
    created = install_integration_events(integration, tmp_path, manifest, {}, force=True)
    assert created == []
    assert integration.remove_calls == [
        (tmp_path, manifest, True, True),
        (tmp_path, manifest, True, False),
    ]

    integration.remove_calls.clear()
    remove_integration_events(integration, tmp_path, manifest, force=False)
    assert integration.remove_calls == [
        (tmp_path, manifest, False, True),
        (tmp_path, manifest, False, False),
    ]


def test_missing_custom_install_and_remove_hooks_raise_type_error(tmp_path):
    integration = _BareCustomEventsIntegration()
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")

    with pytest.raises(TypeError, match="install_custom_events"):
        install_integration_events(
            integration,
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.custom.boot"}]},
        )

    with pytest.raises(TypeError, match="remove_custom_events"):
        preflight_event_cleanup(integration, tmp_path, manifest)

    with pytest.raises(TypeError, match="remove_custom_events"):
        install_integration_events(integration, tmp_path, manifest, {})

    with pytest.raises(TypeError, match="remove_custom_events"):
        remove_integration_events(integration, tmp_path, manifest)


def test_context_delivery_error_distinguishes_unreadable_custom_config_from_unimplemented(
    tmp_path, isolated_registry
):
    custom = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, custom.key, custom)
    _write_integration_state(tmp_path, custom.key)
    manifest = IntegrationManifest(custom.key, tmp_path, version="test")
    install_integration_events(
        custom,
        tmp_path,
        manifest,
        resolve_events(custom.key, custom.config, tmp_path, None),
    )

    # Override returns None -> actionable unreadable-config error
    custom.installed_handlers_result = None
    err = context_delivery_error(custom, tmp_path)
    assert err is not None
    assert f"the native events config {custom.events_config_file!r} could not be read" in err
    assert f"specify integration upgrade {custom.key}" in err

    # Override returns valid installed handler -> passes
    custom.installed_handlers_result = {
        "session_start": [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(custom, tmp_path) is None

    # Custom integration without installed_event_handlers override -> cannot report
    bare = _BareCustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, bare.key, bare)
    _write_integration_state(tmp_path, bare.key)
    bare_err = context_delivery_error(bare, tmp_path)
    assert bare_err is not None
    assert "the integration cannot report installed handlers" in bare_err


def test_helper_preflight_wrappers_forward_force(tmp_path, isolated_registry):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")

    _preflight_setup_or_exit(integration, tmp_path, None, "sh", "upgrade", force=True)
    assert len(integration.preflight_calls) == 1
    assert integration.preflight_calls[0][2] is True

    _preflight_cleanup_or_exit(integration, tmp_path, manifest, "uninstall", force=True)
    assert integration.remove_calls == [(tmp_path, manifest, True, True)]


def test_install_integration_events_runs_custom_preflight_before_writing_dispatcher(tmp_path):
    integration = _CustomEventsIntegration()
    integration.preflight_error = ValueError("custom event file was modified")
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")

    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    dispatcher.parent.mkdir(parents=True, exist_ok=True)
    sentinel = "# pre-existing dispatcher sentinel\n"
    dispatcher.write_text(sentinel, encoding="utf-8")

    with pytest.raises(ValueError, match="custom event file was modified"):
        install_integration_events(
            integration,
            tmp_path,
            manifest,
            {"session_start": [{"command": "speckit.custom.boot"}]},
            force=False,
        )

    assert dispatcher.read_text(encoding="utf-8") == sentinel
    assert integration.install_calls == []
    assert EVENTS_DISPATCHER_REL not in manifest.files


def test_refresh_integration_events_does_not_overwrite_dispatcher_when_custom_preflight_fails(
    tmp_path, isolated_registry
):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        {"session_start": [{"command": "speckit.custom.boot"}]},
    )
    manifest.save()

    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    sentinel = "# modified dispatcher sentinel\n"
    dispatcher.write_text(sentinel, encoding="utf-8")

    integration.install_calls.clear()
    integration.preflight_calls.clear()
    integration.preflight_error = ValueError("custom event file was modified")

    with pytest.raises(EventRefreshError, match="custom event file was modified"):
        refresh_integration_events(tmp_path)

    assert dispatcher.read_text(encoding="utf-8") == sentinel
    assert len(integration.preflight_calls) == 1
    assert integration.install_calls == []


def test_teardown_preserves_dispatcher_when_custom_remove_preserves_hook_file(
    tmp_path, isolated_registry
):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        {"session_start": [{"command": "speckit.custom.boot"}]},
    )
    manifest.save()

    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    custom_file = tmp_path / integration.events_config_file
    assert dispatcher.is_file()
    assert custom_file.is_file()
    assert EVENTS_DISPATCHER_REL in manifest.files

    integration.preserve_on_remove = True
    integration.teardown(tmp_path, manifest, force=False)

    assert EVENTS_DISPATCHER_REL not in manifest.files
    assert dispatcher.is_file()
    assert custom_file.is_file()


def test_empty_install_preserves_dispatcher_when_custom_remove_preserves_hook_file(
    tmp_path, isolated_registry
):
    integration = _CustomEventsIntegration()
    isolated_registry.setitem(INTEGRATION_REGISTRY, integration.key, integration)
    _write_integration_state(tmp_path, integration.key)
    manifest = IntegrationManifest(integration.key, tmp_path, version="test")
    install_integration_events(
        integration,
        tmp_path,
        manifest,
        {"session_start": [{"command": "speckit.custom.boot"}]},
    )
    manifest.save()

    dispatcher = tmp_path / EVENTS_DISPATCHER_REL
    custom_file = tmp_path / integration.events_config_file
    assert dispatcher.is_file()
    assert custom_file.is_file()
    assert EVENTS_DISPATCHER_REL in manifest.files

    integration.preserve_on_remove = True
    created = install_integration_events(integration, tmp_path, manifest, {}, force=False)
    assert created == []
    assert EVENTS_DISPATCHER_REL not in manifest.files
    assert dispatcher.is_file()

    # Subsequent manifest.uninstall must not delete the preserved dispatcher either.
    manifest.uninstall(tmp_path, force=False)
    assert dispatcher.is_file()
    assert custom_file.is_file()
