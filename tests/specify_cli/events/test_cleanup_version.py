"""Versioned hook cleanup preserves native formats it cannot interpret."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from specify_cli import events


@pytest.fixture(params=["json-flat", "copilot-json"])
def native_config(request, tmp_path, monkeypatch):
    fmt = request.param
    config_file = (
        ".cursor/hooks.json" if fmt == "json-flat" else ".github/hooks/speckit.json"
    )
    integration = SimpleNamespace(
        key="cursor-agent" if fmt == "json-flat" else "copilot",
        events_format=fmt,
        events_config_file=config_file,
        CANONICAL_TO_NATIVE={"session_start": "sessionStart"},
    )
    path = tmp_path / config_file
    path.parent.mkdir(parents=True)
    manifest = MagicMock()
    monkeypatch.setattr(events, "_cleanup_shared_dispatcher", MagicMock())
    return integration, path, manifest


def cleanup(integration, root, manifest, entrypoint):
    if entrypoint == "empty-events":
        events.install_integration_events(integration, root, manifest, {}, force=True)
    else:
        events._remove_native_event_hooks(integration, root, manifest)


@pytest.mark.parametrize("entrypoint", ["empty-events", "remove"])
@pytest.mark.parametrize("version", [2, "1", True, False, 1.0, None, [], {}])
@pytest.mark.parametrize("user_content", [False, True])
def test_cleanup_preserves_unsupported_version(
    native_config, tmp_path, caplog, entrypoint, version, user_content
):
    integration, path, manifest = native_config
    data = {
        "version": version,
        "hooks": {"sessionStart": [{"command": "managed", "__speckit_event__": True}]},
    }
    if user_content:
        data["hooks"]["sessionStart"].append({"command": "user-owned"})
        data["hooks"]["futureEvent"] = {"unknown-format": "preserve"}
    original = (json.dumps(data, indent=4) + "\r\n").encode()
    path.write_bytes(original)

    cleanup(integration, tmp_path, manifest, entrypoint)

    assert path.exists()
    assert path.read_bytes() == original
    assert "Unsupported top-level 'version'" in caplog.text
    assert str(path) in caplog.text
    assert "manual cleanup" in caplog.text
    # A later forced teardown must not treat the preserved file as owned.
    manifest.remove.assert_called_once_with(integration.events_config_file)


@pytest.mark.parametrize("entrypoint", ["empty-events", "remove"])
@pytest.mark.parametrize("include_version", [False, True])
@pytest.mark.parametrize("user_content", [False, True])
def test_cleanup_supported_or_missing_version(
    native_config, tmp_path, caplog, entrypoint, include_version, user_content
):
    integration, path, manifest = native_config
    data = {
        "hooks": {"sessionStart": [{"command": "managed", "__speckit_event__": True}]},
    }
    if include_version:
        data["version"] = 1
    if user_content:
        data["hooks"]["sessionStart"].append({"command": "user-owned"})
        data["user-option"] = "keep"
    path.write_text(json.dumps(data), encoding="utf-8")

    cleanup(integration, tmp_path, manifest, entrypoint)

    if user_content:
        remaining = json.loads(path.read_text(encoding="utf-8"))
        assert remaining["hooks"] == {"sessionStart": [{"command": "user-owned"}]}
        assert remaining["user-option"] == "keep"
    else:
        assert not path.exists()
    assert "Unsupported top-level 'version'" not in caplog.text
    manifest.remove.assert_called_once_with(integration.events_config_file)


@pytest.mark.parametrize("entrypoint", ["empty-events", "remove"])
def test_unversioned_format_ignores_user_version(
    tmp_path, monkeypatch, caplog, entrypoint
):
    integration = SimpleNamespace(
        key="claude",
        events_format="json-nested",
        events_config_file=".claude/settings.json",
        CANONICAL_TO_NATIVE={"session_start": "SessionStart"},
    )
    path = tmp_path / integration.events_config_file
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "user-option": "keep",
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {"command": "managed", "__speckit_event__": True}
                            ],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(events, "_cleanup_shared_dispatcher", MagicMock())
    manifest = MagicMock()

    cleanup(integration, tmp_path, manifest, entrypoint)

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 2,
        "user-option": "keep",
    }
    assert "Unsupported top-level 'version'" not in caplog.text
    manifest.remove.assert_called_once_with(integration.events_config_file)
