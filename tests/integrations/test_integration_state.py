"""Tests for integration state normalization helpers."""

import json

import pytest

from specify_cli._file_policy import project_files, save_project_options
from specify_cli.file_helper import FileHelper, FileHelperError, SymlinkDeniedError
from specify_cli import integration_state
from specify_cli.integration_state import (
    INTEGRATION_JSON,
    INTEGRATION_STATE_SCHEMA,
    IntegrationReadError,
    default_integration_key,
    integration_setting,
    normalize_integration_state,
    try_read_integration_json,
    try_read_integration_json_with_raw,
    write_integration_json,
)
from specify_cli.integrations._file_changes import file_change_observer


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
def test_state_readers_translate_constructor_contract_failure(tmp_path, monkeypatch, reader):
    def failed(*args, **kwargs):
        raise FileHelperError("root binding failed")

    monkeypatch.setattr(integration_state, "FileHelper", failed)
    *states, error = reader(tmp_path)
    assert all(state is None for state in states)
    assert error is not None and error.kind == "os"
    assert "root binding failed" in error.detail


@pytest.mark.parametrize("operation", ["read", "read-with-raw", "write"])
@pytest.mark.parametrize("failure", [False, True])
def test_managed_state_consumers_close_retained_helpers(tmp_path, monkeypatch, operation, failure):
    (tmp_path / ".specify").mkdir()
    (tmp_path / INTEGRATION_JSON).write_text('{"integration": "claude"}')
    captured = []

    def owner(*args, **kwargs):
        files = FileHelper(*args, **kwargs)
        captured.append(files)
        return files

    def denied(*args, **kwargs):
        raise PermissionError("managed state access denied")

    monkeypatch.setattr(integration_state, "FileHelper", owner)
    if failure:
        monkeypatch.setattr(FileHelper, "overwrite_text" if operation == "write" else "read_text", denied)
    retained_error = None
    if operation == "write":
        if failure:
            with pytest.raises(PermissionError, match="managed state access denied") as raised:
                write_integration_json(tmp_path, version="1", integration_key="claude")
            retained_error = raised.value
        else:
            write_integration_json(tmp_path, version="1", integration_key="claude")
    else:
        reader = try_read_integration_json if operation == "read" else try_read_integration_json_with_raw
        *states, retained_error = reader(tmp_path)
        if failure:
            assert all(state is None for state in states)
            assert retained_error is not None and retained_error.kind == "os"
        else:
            assert all(state is not None for state in states)
            assert retained_error is None
    assert len(captured) == 1
    assert not captured[0]._root_cleanup.alive
    if failure:
        assert retained_error is not None


def test_normalize_integration_state_strips_default_key_without_duplicates():
    state = normalize_integration_state(
        {
            "default_integration": " claude ",
            "integration": " claude ",
            "installed_integrations": ["claude"],
        }
    )

    assert state["integration"] == "claude"
    assert state["default_integration"] == "claude"
    assert state["installed_integrations"] == ["claude"]


def test_normalize_integration_state_strips_legacy_key_fallback():
    state = normalize_integration_state(
        {
            "integration": " codex ",
            "installed_integrations": [],
        }
    )

    assert state["integration"] == "codex"
    assert state["default_integration"] == "codex"
    assert state["installed_integrations"] == ["codex"]


def test_normalize_integration_state_preserves_newer_schema():
    state = normalize_integration_state(
        {
            "integration_state_schema": 99,
            "integration": "claude",
            "installed_integrations": ["claude"],
            "future_field": {"keep": True},
        }
    )

    assert state["integration_state_schema"] == 99
    assert state["future_field"] == {"keep": True}


def test_default_integration_key_strips_raw_state_values():
    assert default_integration_key({"default_integration": " claude "}) == "claude"
    assert default_integration_key({"integration": " codex "}) == "codex"


def test_integration_settings_strip_invoke_separator():
    setting = integration_setting(
        {
            "integration_settings": {
                "claude": {
                    "invoke_separator": " - ",
                }
            }
        },
        "claude",
    )

    assert setting["invoke_separator"] == "-"


def test_write_integration_json_strips_integration_key(tmp_path):
    write_integration_json(
        tmp_path,
        version="1.2.3",
        integration_key=" claude ",
        installed_integrations=["claude"],
    )

    state = json.loads((tmp_path / INTEGRATION_JSON).read_text(encoding="utf-8"))
    assert state["integration"] == "claude"
    assert state["default_integration"] == "claude"
    assert state["installed_integrations"] == ["claude"]


@pytest.fixture(params=[
    "external-file",
    "dangling-file",
    "contained-file",
    "cyclic-file",
    "external-directory",
    "dangling-directory",
    "contained-directory",
])
def linked_integration_state(tmp_path, request):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "integration.json").write_text('{"integration": "claude"}\n', encoding="utf-8")
    contained = project / "state"
    contained.mkdir()
    (contained / "integration.json").write_text('{"integration": "claude"}\n', encoding="utf-8")
    kind = request.param
    if kind.endswith("directory"):
        target = {
            "external-directory": outside,
            "dangling-directory": outside / "missing",
            "contained-directory": contained,
        }[kind]
        link = project / ".specify"
    else:
        (project / ".specify").mkdir()
        link = project / INTEGRATION_JSON
        target = {
            "external-file": outside / "integration.json",
            "dangling-file": outside / "missing.json",
            "contained-file": contained / "integration.json",
            "cyclic-file": link,
        }[kind]
    try:
        link.symlink_to(target, target_is_directory=kind.endswith("directory"))
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    return project, link, target, outside, contained


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
def test_read_integration_json_rejects_symlinks(linked_integration_state, reader):
    project, link, _, _, _ = linked_integration_state

    *states, error = reader(project)

    assert all(state is None for state in states)
    assert error is not None
    assert error.kind == "os"
    assert "symlink" in error.detail.lower()
    assert "Replace linked entries" in error.detail
    assert "allow_symlinks does not apply to integration state" in error.detail
    assert "explicitly allow symlinks" not in error.detail
    assert link.is_symlink()


def test_write_integration_json_rejects_symlinks_before_observer(linked_integration_state):
    project, link, _, outside, contained = linked_integration_state
    original_target = link.readlink()
    original = (outside / "integration.json").read_bytes()
    contained_original = (contained / "integration.json").read_bytes()
    changes = []
    token = file_change_observer.set(lambda *args: changes.append(args))
    try:
        with pytest.raises(SymlinkDeniedError, match="symlink") as exc_info:
            write_integration_json(project, version="1.2.3", integration_key="codex")
    finally:
        file_change_observer.reset(token)

    assert changes == []
    assert "Replace linked entries" in str(exc_info.value)
    assert "allow_symlinks does not apply to integration state" in str(exc_info.value)
    assert "explicitly allow symlinks" not in str(exc_info.value)
    assert link.is_symlink()
    assert link.readlink() == original_target
    assert (outside / "integration.json").read_bytes() == original
    assert (contained / "integration.json").read_bytes() == contained_original
    assert not (outside / "missing.json").exists()
    assert not (outside / "missing").exists()


@pytest.mark.parametrize("linked_integration_state", ["contained-file"], indirect=True)
def test_contained_state_link_is_denied_despite_symlink_opt_in(linked_integration_state):
    project, link, target, _, _ = linked_integration_state
    original = target.read_bytes()
    original_target = link.readlink()
    save_project_options(project, {"allow_symlinks": True})

    files = project_files(project)
    assert files.allow_symlinks is True
    assert files.read_bytes(INTEGRATION_JSON) == original

    for reader in (try_read_integration_json, try_read_integration_json_with_raw):
        *states, error = reader(project)
        assert all(state is None for state in states)
        assert error is not None
        assert error.kind == "os"
        assert "allow_symlinks does not apply to integration state" in error.detail

    with pytest.raises(SymlinkDeniedError, match="allow_symlinks does not apply"):
        write_integration_json(project, version="1.2.3", integration_key="codex")

    assert link.is_symlink()
    assert link.readlink() == original_target
    assert target.read_bytes() == original


def test_write_integration_json_preserves_observer_and_regular_file(tmp_path):
    destination = tmp_path / INTEGRATION_JSON
    destination.parent.mkdir()
    destination.write_text('{"integration": "claude"}\n', encoding="utf-8")
    original = destination.read_bytes()
    changes = []
    token = file_change_observer.set(
        lambda path, before, removal: changes.append((path, before, removal, path.read_bytes()))
    )
    try:
        write_integration_json(tmp_path, version="1.2.3", integration_key="codex")
    finally:
        file_change_observer.reset(token)

    assert changes == [
        (destination, True, False, original),
        (destination, False, False, destination.read_bytes()),
    ]
    state, raw, error = try_read_integration_json_with_raw(tmp_path)
    assert error is None
    assert state == raw
    assert state["integration"] == "codex"


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
def test_read_integration_json_missing_is_not_an_error(tmp_path, reader):
    assert all(value is None for value in reader(tmp_path))


def test_integration_state_accepts_trusted_root_alias(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(project, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    write_integration_json(alias, version="1.2.3", integration_key="claude")
    state, error = try_read_integration_json(alias)

    assert error is None
    assert state["integration"] == "claude"
    assert (project / INTEGRATION_JSON).is_file()


def test_with_integration_setting_recomputes_separator_from_retained_options():
    """Updating only script_type must not drop an options-dependent separator.

    Copilot resolves the command-ref separator to '.' when '--commands' is
    stored and '-' by default. A second call that changes only script_type
    (parsed_options=None, raw_options=None) retains the stored parsed_options,
    so invoke_separator must stay '.', not be recomputed from the None argument.
    """
    from specify_cli.integrations import get_integration
    from specify_cli.integration_runtime import with_integration_setting

    copilot = get_integration("copilot")

    settings = with_integration_setting(
        {}, "copilot", copilot, parsed_options={"commands": True}
    )
    assert settings["copilot"]["invoke_separator"] == "."

    settings2 = with_integration_setting(
        {"integration_settings": settings}, "copilot", copilot, script_type="ps"
    )
    # parsed_options are retained (only script_type changed) ...
    assert settings2["copilot"]["parsed_options"] == {"commands": True}
    assert settings2["copilot"]["script"] == "ps"
    # ... so the separator must reflect them, not the (None) argument.
    assert settings2["copilot"]["invoke_separator"] == "."


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
def test_read_integration_json_accepts_utf8_bom(tmp_path, reader):
    """A single leading UTF-8 BOM in .specify/integration.json must be accepted (#5591)."""
    from specify_cli.bundles.project import active_integration

    payload = {
        "version": "1.4.5",
        "integration_state_schema": 1,
        "integration": "claude",
        "default_integration": "claude",
        "installed_integrations": ["claude"],
    }
    state_file = tmp_path / INTEGRATION_JSON
    state_file.parent.mkdir(parents=True)
    state_file.write_bytes(b"\xef\xbb\xbf" + (json.dumps(payload) + "\n").encode("utf-8"))

    *states, error = reader(tmp_path)

    assert error is None
    assert states[0] is not None
    assert states[0]["integration"] == "claude"
    assert states[0]["default_integration"] == "claude"
    assert states[0]["installed_integrations"] == ["claude"]
    assert active_integration(tmp_path) == "claude"
    if len(states) == 2:
        assert states[1] == payload


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"\xef\xbb\xbf\xef\xbb\xbf{}",
        b"\xef\xbb\xbf",
        b"\xef\xbb\xbf{invalid",
    ],
    ids=["double-bom", "bom-only", "bom-malformed-json"],
)
def test_read_integration_json_rejects_invalid_bom_inputs(tmp_path, reader, raw_bytes):
    """Only one leading UTF-8 BOM before valid JSON is accepted."""
    state_file = tmp_path / INTEGRATION_JSON
    state_file.parent.mkdir(parents=True)
    state_file.write_bytes(raw_bytes)

    *states, error = reader(tmp_path)

    assert all(state is None for state in states)
    assert error is not None
    assert error.kind == "decode"


@pytest.mark.parametrize("reader", [try_read_integration_json, try_read_integration_json_with_raw])
def test_read_integration_json_bom_preserves_shape_and_schema_errors(tmp_path, reader):
    """Non-object and newer-schema checks still apply after stripping a leading BOM."""
    state_file = tmp_path / INTEGRATION_JSON
    state_file.parent.mkdir(parents=True)

    state_file.write_bytes(b"\xef\xbb\xbf[]\n")
    *states, error = reader(tmp_path)
    assert all(state is None for state in states)
    assert error is not None and error.kind == "not_object"

    state_file.write_bytes(
        b"\xef\xbb\xbf" + b'{"integration_state_schema": 99, "integration": "claude"}\n'
    )
    *states, error = reader(tmp_path)
    assert all(state is None for state in states)
    assert error is not None and error.kind == "schema_too_new" and error.schema == 99


def test_integration_read_error_formatting_across_all_kinds(tmp_path):
    """Centralized message, reason, detail, remedy, and summary cover every error kind."""
    custom_path = tmp_path / INTEGRATION_JSON

    decode_err = IntegrationReadError(kind="decode", detail="Expecting value: line 1")
    assert decode_err.detail_text() == "Expecting value: line 1"
    assert "invalid JSON" in decode_err.reason()
    assert decode_err.message(path=custom_path) == (
        f"{custom_path} contains invalid JSON or is not valid UTF-8."
    )
    assert "Detail: Expecting value: line 1" in decode_err.message(include_detail=True)
    assert decode_err.remedy() == f"Fix or delete {INTEGRATION_JSON}, then retry."
    assert decode_err.summary() == (
        f"{INTEGRATION_JSON} contains invalid JSON or is not valid UTF-8. "
        f"Detail: Expecting value: line 1. Fix or delete {INTEGRATION_JSON}, then retry."
    )

    not_obj_err = IntegrationReadError(kind="not_object", detail="list")
    assert not_obj_err.detail_text() == ""
    assert not_obj_err.reason() == "the integration state must contain a JSON object, got list"
    assert not_obj_err.message() == f"{INTEGRATION_JSON} must contain a JSON object, got list."
    assert not_obj_err.message(include_detail=True) == not_obj_err.message()
    assert not_obj_err.remedy() == f"Fix or delete {INTEGRATION_JSON}, then retry."
    assert not_obj_err.summary() == (
        f"{INTEGRATION_JSON} must contain a JSON object, got list. "
        f"Fix or delete {INTEGRATION_JSON}, then retry."
    )
    assert "non-object" in IntegrationReadError(kind="not_object").message()

    os_err = IntegrationReadError(kind="os", detail="Permission denied.")
    assert os_err.detail_text() == "Permission denied."
    assert os_err.reason() == "the integration state cannot be read"
    assert os_err.message(path=custom_path) == f"Could not read {custom_path}."
    assert os_err.message(include_detail=True) == (
        f"Could not read {INTEGRATION_JSON}. Detail: Permission denied."
    )
    assert "permissions" in os_err.remedy().lower()
    assert "delete" not in os_err.remedy().lower()
    assert os_err.summary().endswith(os_err.remedy())
    assert ".." not in os_err.summary()

    schema_err = IntegrationReadError(kind="schema_too_new", schema=99)
    assert schema_err.detail_text() == ""
    assert f"unsupported schema 99 (supported schema: {INTEGRATION_STATE_SCHEMA})" in schema_err.reason()
    assert schema_err.message(path=custom_path) == (
        f"{custom_path} uses unsupported schema 99 (supported schema: {INTEGRATION_STATE_SCHEMA})."
    )
    assert "upgrade Spec Kit" in schema_err.remedy()
    assert "delete" not in schema_err.remedy().lower()
    assert "fix" not in schema_err.remedy().lower()
    assert "upgrade Spec Kit" in schema_err.summary()
    assert "delete" not in schema_err.summary().lower()

    schema_none_err = IntegrationReadError(kind="schema_too_new")
    assert f"supported schema: {INTEGRATION_STATE_SCHEMA}" in schema_none_err.reason()
    assert f"supported schema: {INTEGRATION_STATE_SCHEMA}" in schema_none_err.message()
    assert "upgrade Spec Kit" in schema_none_err.remedy()
    assert "delete" not in schema_none_err.remedy().lower()

    unknown_err = IntegrationReadError(kind="unexpected_kind", detail="boom")
    assert unknown_err.detail_text() == "boom"
    assert unknown_err.reason() == "the integration state cannot be read"
    assert unknown_err.message() == f"Could not inspect {INTEGRATION_JSON}."
    assert unknown_err.message(include_detail=True) == (
        f"Could not inspect {INTEGRATION_JSON}. Detail: boom"
    )
    assert unknown_err.remedy() == f"Inspect {INTEGRATION_JSON}, then retry."
    assert "delete" not in unknown_err.remedy().lower()
    assert unknown_err.summary() == (
        f"Could not inspect {INTEGRATION_JSON}. Detail: boom. "
        f"Inspect {INTEGRATION_JSON}, then retry."
    )
