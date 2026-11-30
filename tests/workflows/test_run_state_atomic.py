"""Atomic checkpoint ownership, including failures before a wrapper exists."""

import gc
import io
import json
import os
import stat

import pytest

from specify_cli.workflows import engine
from specify_cli.workflows.engine import RunState


@pytest.fixture
def owned_temp(monkeypatch):
    """Observe only the descriptor/name created by this production call."""
    original_create = engine.tempfile.mkstemp
    original_close = os.close
    record = {"closes": [], "wrappers": []}

    def create(**kwargs):
        fd, name = original_create(**kwargs)
        record.update(fd=fd, name=name, options=kwargs, identity=os.fstat(fd))
        return fd, name

    def close(fd):
        if fd == record.get("fd"):
            record["closes"].append(os.fstat(fd))
        return original_close(fd)

    monkeypatch.setattr(engine.tempfile, "mkstemp", create)
    monkeypatch.setattr(os, "close", close)
    yield record
    # A red run may leak this test-created fd. Measure first, then clean only
    # that same object; never close an integer that has been reused elsewhere.
    if "fd" in record:
        try:
            current = os.fstat(record["fd"])
        except OSError:
            pass
        else:
            if os.path.samestat(current, record["identity"]):
                original_close(record["fd"])


def assert_closed(record):
    with pytest.raises(OSError):
        os.fstat(record["fd"])


def assert_cleanup(path, record):
    assert_closed(record)
    assert len(record["closes"]) == 1
    assert os.path.samestat(record["closes"][0], record["identity"])
    assert not os.path.exists(record["name"])
    assert path.read_bytes() == b"original target\n"


@pytest.mark.parametrize(
    "partial", [False, True], ids=["before-return", "partial-io-open"]
)
def test_fdopen_failure_closes_owned_descriptor(
    tmp_path, monkeypatch, owned_temp, partial
):
    """This oracle imports only preexisting API, including on the red snapshot."""
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")

    def fail(fd, *args, **kwargs):
        if partial:
            # io.open creates FileIO before the text codec lookup fails.
            return io.open(
                fd,
                "w",
                encoding="spec-kit-missing-codec",
                closefd=kwargs.get("closefd", True),
            )
        raise OSError("wrapper construction failed")

    monkeypatch.setattr(os, "fdopen", fail)
    with pytest.raises((OSError, LookupError)):
        RunState._atomic_write_json(path, {"value": "new"})
    assert_cleanup(path, owned_temp)


def test_atomic_success_closes_before_replace(tmp_path, monkeypatch, owned_temp):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_open, original_replace = os.fdopen, os.replace
    data = {"value": "你好", "surrogate": "\udcff"}

    def wrap(*args, **kwargs):
        assert kwargs == {
            "encoding": "utf-8",
            "errors": "backslashreplace",
            "closefd": False,
        }
        stream = original_open(*args, **kwargs)
        owned_temp["wrappers"].append(stream)
        return stream

    def replace(source, destination):
        assert_closed(owned_temp)
        assert len(owned_temp["closes"]) == 1
        assert all(stream.closed for stream in owned_temp["wrappers"])
        with io.open(source, encoding="utf-8") as stream:
            assert json.load(stream) == data
        return original_replace(source, destination)

    monkeypatch.setattr(os, "fdopen", wrap)
    monkeypatch.setattr(os, "replace", replace)
    RunState._atomic_write_json(path, data)
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert "你好" in path.read_text(encoding="utf-8")
    assert b"\\udcff" in path.read_bytes()
    assert b'\n  "value"' in path.read_bytes().replace(b"\r\n", b"\n")
    assert owned_temp["options"] == {
        "dir": str(tmp_path),
        "prefix": ".state.json.",
        "suffix": ".tmp",
    }
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not os.path.exists(owned_temp["name"])
    assert_closed(owned_temp)


@pytest.mark.parametrize(
    "failure", ["serialize", "interrupt", "flush", "wrapper-close", "replace"]
)
def test_atomic_failure_keeps_target_and_releases_resources(
    tmp_path, monkeypatch, owned_temp, failure
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_open = os.fdopen
    replacements = []

    class Writer:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def write(self, text):
            return self.stream.write(text)

        def __exit__(self, *exc):
            try:
                if failure == "flush":
                    self.stream.flush()
                    raise OSError("injected flush failure")
            finally:
                self.stream.close()
            if failure == "wrapper-close":
                raise OSError("injected wrapper-close failure")

    def wrap(*args, **kwargs):
        stream = original_open(*args, **kwargs)
        owned_temp["wrappers"].append(stream)
        return Writer(stream)

    def dump(data, stream, **kwargs):
        stream.write('{"partial":')
        raise KeyboardInterrupt("interrupted")

    def replace(*args):
        replacements.append(args)
        assert_closed(owned_temp)
        raise OSError("injected replace failure")

    monkeypatch.setattr(os, "fdopen", wrap)
    monkeypatch.setattr(os, "replace", replace)
    if failure == "interrupt":
        monkeypatch.setattr(engine.json, "dump", dump)
    data = {"partial": object()} if failure == "serialize" else {"value": "new"}
    expected = KeyboardInterrupt if failure == "interrupt" else (OSError, TypeError)
    with pytest.raises(expected):
        RunState._atomic_write_json(path, data)
    assert_cleanup(path, owned_temp)
    assert all(stream.closed for stream in owned_temp["wrappers"])
    assert len(replacements) == (failure == "replace")
    # Keep wrappers alive across reuse of the old integer. Their finalizers
    # must not damage the sentinel, even after a writer failure.
    sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if sentinel != owned_temp["fd"]:
            os.dup2(sentinel, owned_temp["fd"])
        identity = os.fstat(owned_temp["fd"])
        owned_temp["wrappers"].clear()
        gc.collect()
        assert os.path.samestat(os.fstat(owned_temp["fd"]), identity)
    finally:
        if sentinel != owned_temp["fd"]:
            os.close(owned_temp["fd"])
        os.close(sentinel)


@pytest.mark.parametrize("serialization_failure", [False, True])
def test_raw_close_error_is_not_retried(
    tmp_path, monkeypatch, owned_temp, serialization_failure
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_close = os.close
    calls, sentinels = [], []

    def fail(fd):
        calls.append(fd)
        original_close(fd)
        sentinel = os.open(tmp_path / "sentinel", os.O_CREAT | os.O_RDWR, 0o600)
        sentinels.append(sentinel)
        if sentinel != fd:
            os.dup2(sentinel, fd)
        raise OSError("close reported failure after release")

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", fail)
        with pytest.raises(OSError, match="close reported failure") as error:
            RunState._atomic_write_json(
                path, {"value": object() if serialization_failure else "new"}
            )
    try:
        if serialization_failure:
            assert isinstance(error.value.__context__, TypeError)
        else:
            assert error.value.__context__ is None
        assert calls == [owned_temp["fd"]]
        assert os.path.samestat(os.fstat(owned_temp["fd"]), os.fstat(sentinels[0]))
        assert path.read_bytes() == b"original target\n"
        assert not os.path.exists(owned_temp["name"])
    finally:
        if sentinels[0] != owned_temp["fd"]:
            original_close(owned_temp["fd"])
        original_close(sentinels[0])


def test_mkstemp_failure_owns_nothing(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")

    def denied(**kwargs):
        raise OSError("creation denied")

    def unexpected(*args):
        pytest.fail("no descriptor or name was returned to clean up")

    with monkeypatch.context() as patch:
        patch.setattr(engine.tempfile, "mkstemp", denied)
        patch.setattr(os, "close", unexpected)
        patch.setattr(os, "unlink", unexpected)
        patch.setattr(os, "replace", unexpected)
        with pytest.raises(OSError, match="creation denied"):
            RunState._atomic_write_json(path, {})
    assert path.read_bytes() == b"original target\n"
    assert list(tmp_path.iterdir()) == [path]


def test_raw_close_denial_does_not_claim_descriptor_cleanup(
    tmp_path, monkeypatch, owned_temp
):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_close = os.close
    original_unlink = os.unlink
    calls, unlinks = [], []

    def denied(fd):
        calls.append(fd)
        raise OSError("close denied before release")

    def unlink(name):
        unlinks.append(name)
        return original_unlink(name)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "close", denied)
            patch.setattr(os, "unlink", unlink)
            with pytest.raises(OSError, match="close denied before release"):
                RunState._atomic_write_json(path, {})
        assert calls == [owned_temp["fd"]]
        assert os.path.samestat(os.fstat(owned_temp["fd"]), owned_temp["identity"])
        assert path.read_bytes() == b"original target\n"
        assert unlinks == [owned_temp["name"]]
    finally:
        original_close(owned_temp["fd"])
        # An OS may deny unlink while that descriptor is still live.
        if os.path.exists(owned_temp["name"]):
            original_unlink(owned_temp["name"])


def test_unlink_denial_preserves_initiating_error(tmp_path, monkeypatch, owned_temp):
    path = tmp_path / "state.json"
    path.write_bytes(b"original target\n")
    original_unlink = os.unlink

    def denied(*args):
        raise PermissionError("cleanup denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", denied)
        with pytest.raises(TypeError):
            RunState._atomic_write_json(path, {"partial": object()})
    assert_closed(owned_temp)
    assert path.read_bytes() == b"original target\n"
    assert os.path.exists(owned_temp["name"])
    original_unlink(owned_temp["name"])
