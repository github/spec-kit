"""Runtime freshness and failure handling for project-local workflow steps."""

from __future__ import annotations

import errno
import shutil
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

from specify_cli import workflows
from specify_cli.workflows import STEP_REGISTRY, load_custom_steps


@pytest.fixture(autouse=True)
def isolated_custom_steps():
    workflows._unload_custom_steps()
    builtins = dict(STEP_REGISTRY)
    try:
        yield
    finally:
        workflows._unload_custom_steps()
        assert STEP_REGISTRY == builtins


def _graph_links(root):
    """Snapshot identities/links, including cycles, without classifying them."""
    links = {}
    pending = [root]
    while pending:
        exc = pending.pop()
        if exc is None or id(exc) in links:
            continue
        links[id(exc)] = (exc, exc.__cause__, exc.__context__, exc.__suppress_context__)
        pending.extend((exc.__cause__, exc.__context__))
    return links


@pytest.fixture
def recorder(monkeypatch):
    record = ModuleType("_custom_step_test_recorder")

    def capture(exc, package):
        record.error = exc
        record.links = _graph_links(exc)
        record.traceback = exc.__traceback__
        record.package = package
        assert package in sys.modules
        assert package + ".helpers" in sys.modules

    record.capture = capture
    monkeypatch.setitem(sys.modules, record.__name__, record)
    return record


def _step_class(name, key, metaclass=""):
    return (
        f"class {name}(StepBase{metaclass}):\n"
        f"    type_key = {key!r}\n"
        "    def execute(self, config, context):\n"
        "        return StepResult()\n"
    )


def _write_failure(project, phase, body, *, fallback=False):
    """Write a discoverable package whose relative helper raises real errors."""
    step_dir = project / ".specify" / "workflows" / "steps" / "broken"
    step_dir.mkdir(parents=True)
    (step_dir / "step.yml").write_text("step:\n  type_key: broken\n", encoding="utf-8")
    (step_dir / "helpers.py").write_text(
        "import errno\nimport sys\nimport _custom_step_test_recorder as record\n\n"
        "def fail():\n    try:\n"
        + textwrap.indent(textwrap.dedent(body).strip(), "        ")
        + "\n    except Exception as exc:\n"
        "        record.capture(exc, __package__)\n"
        "        raise\n",
        encoding="utf-8",
    )
    source = (
        "from .helpers import fail\n"
        "from specify_cli.workflows.base import StepBase, StepResult\n"
    )
    if phase == "import":
        source += "fail()\n"
    else:
        source += (
            "class RejectingMeta(type(StepBase)):\n"
            "    def __getattribute__(cls, name):\n"
            "        if name == 'type_key':\n"
            "            fail()\n"
            "        return super().__getattribute__(name)\n"
        )
        source += _step_class("AReject", "broken", ", metaclass=RejectingMeta")
        if fallback:
            source += _step_class("ZValid", "broken")
    (step_dir / "__init__.py").write_text(source, encoding="utf-8")


def _assert_cleaned(record):
    assert "broken" not in STEP_REGISTRY
    assert not any(
        name == record.package or name.startswith(record.package + ".")
        for name in sys.modules
    )


def _assert_preserved(caught, record):
    assert caught.value is record.error
    assert _graph_links(caught.value) == record.links
    frames = []
    tb = caught.value.__traceback__
    while tb is not None:
        frames.append(tb)
        tb = tb.tb_next
    assert any(tb is record.traceback for tb in frames)
    # A bare re-raise retains one loader frame, even across both handlers.
    assert sum(tb.tb_frame.f_code is load_custom_steps.__code__ for tb in frames) == 1
    assert record.traceback.tb_frame.f_code.co_name == "fail"
    _assert_cleaned(record)


def _order_packages(monkeypatch, project, *names):
    steps_dir = project / ".specify" / "workflows" / "steps"
    original = Path.iterdir

    def iterdir(path):
        if path == steps_dir:
            return iter(steps_dir / name for name in names)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)


def _load_under_ambient(project, record, code, wrapper=False):
    try:
        try:
            raise OSError(code, "unrelated caller exhaustion")
        except OSError:
            if wrapper:
                raise TypeError("unrelated caller wrapper")
            raise
    except Exception as ambient:
        record.ambient = ambient
        return load_custom_steps(project)


def _write_step(project_root: Path, marker: str) -> None:
    step_dir = project_root / ".specify" / "workflows" / "steps" / "custom"
    step_dir.mkdir(parents=True)
    (step_dir / "step.yml").write_text(
        "step:\n  type_key: custom\n", encoding="utf-8"
    )
    (step_dir / "__init__.py").write_text(
        "from specify_cli.workflows.base import StepBase, StepResult\n\n"
        "class Custom(StepBase):\n"
        "    type_key = 'custom'\n"
        "    def execute(self, config, context):\n"
        f"        return StepResult(output={{'marker': {marker!r}}})\n",
        encoding="utf-8",
    )


def test_custom_steps_refresh_for_active_project(tmp_path):
    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    _write_step(project_a, "a")
    _write_step(project_b, "b")

    assert load_custom_steps(project_a) == ["custom"]
    assert STEP_REGISTRY["custom"].execute({}, None).output == {"marker": "a"}

    assert load_custom_steps(project_b) == ["custom"]
    assert STEP_REGISTRY["custom"].execute({}, None).output == {"marker": "b"}


def test_removed_custom_step_is_not_retained(tmp_path):
    project = tmp_path / "project"
    _write_step(project, "old")
    assert load_custom_steps(project) == ["custom"]

    step_dir = project / ".specify" / "workflows" / "steps" / "custom"
    shutil.rmtree(step_dir)

    assert load_custom_steps(project) == []
    assert "custom" not in STEP_REGISTRY


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=["EMFILE", "ENFILE"])
def test_direct_descriptor_exhaustion(tmp_path, recorder, code):
    _write_failure(tmp_path, "import", f"raise OSError({code}, 'descriptor budget')")
    try:
        with pytest.raises(OSError) as caught:
            load_custom_steps(tmp_path)
    finally:
        # Also verify the real package reached its intended failure on RED.
        assert isinstance(recorder.error, OSError) and recorder.error.errno == code
    assert caught.value.errno == code
    _assert_preserved(caught, recorder)


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=["EMFILE", "ENFILE"])
def test_metaclass_descriptor_exhaustion(tmp_path, recorder, code):
    _write_failure(tmp_path, "discovery", f"""
        try:
            raise OSError({code}, 'descriptor budget')
        except OSError as exhaustion:
            raise TypeError('type_key unavailable') from exhaustion
    """, fallback=True)
    try:
        with pytest.raises(TypeError) as caught:
            load_custom_steps(tmp_path)
    finally:
        assert isinstance(recorder.error, TypeError)
        assert recorder.error.__cause__.errno == code
    assert caught.value.__cause__.errno == code
    _assert_preserved(caught, recorder)


@pytest.mark.parametrize("phase", ["import", "discovery"])
@pytest.mark.parametrize(("body", "path", "suppressed"), [
    pytest.param("""
        try:
            raise OSError(errno.EMFILE, 'local')
        except OSError as exhaustion:
            raise TypeError('wrapper') from exhaustion
    """, ("__cause__",), True, id="cause"),
    pytest.param("""
        try:
            raise OSError(errno.ENFILE, 'local')
        except OSError:
            raise TypeError('wrapper')
    """, ("__context__",), False, id="context"),
    pytest.param("""
        try:
            raise OSError(errno.EMFILE, 'recovered but retained')
        except OSError:
            raise TypeError('wrapper') from None
    """, ("__context__",), True, id="suppressed-context"),
    pytest.param("""
        try:
            raise OSError(errno.ENFILE, 'local')
        except OSError:
            raise TypeError('wrapper') from ValueError('other branch')
    """, ("__context__",), True, id="both-context-exhausted"),
    pytest.param("""
        try:
            raise ValueError('other branch')
        except ValueError:
            raise TypeError('wrapper') from OSError(errno.EMFILE, 'local')
    """, ("__cause__",), True, id="both-cause-exhausted"),
    pytest.param("""
        class UnhashableError(TypeError):
            __hash__ = None
        root = UnhashableError('cycle root')
        link = RuntimeError('cycle link')
        root.__cause__ = link
        link.__context__ = root
        link.__cause__ = OSError(errno.ENFILE, 'local')
        raise root
    """, ("__cause__", "__cause__"), True, id="cycle"),
    pytest.param("""
        root = OSError(errno.EMFILE, 'deep local')
        for _ in range(1200):
            wrapper = TypeError('deep wrapper')
            wrapper.__cause__ = root
            root = wrapper
        raise root
    """, ("__cause__",) * 1200, True, id="deep"),
])
def test_descriptor_exception_graph(tmp_path, recorder, phase, body, path, suppressed, request):
    _write_failure(tmp_path, phase, body)
    with pytest.raises(TypeError) as caught:
        load_custom_steps(tmp_path)
    root = caught.value
    node = root
    for edge in path:
        node = getattr(node, edge)
    assert isinstance(node, OSError) and node.errno in (errno.EMFILE, errno.ENFILE)
    assert root.__suppress_context__ is suppressed
    case = request.node.callspec.id
    if "both-" in case:
        assert root.__cause__ is not root.__context__
        other = root.__cause__ if path == ("__context__",) else root.__context__
        assert isinstance(other, ValueError)
    if "cycle" in case:
        assert root.__cause__.__context__ is root
    _assert_preserved(caught, recorder)


@pytest.mark.parametrize("phase", ["import", "discovery"])
@pytest.mark.parametrize("body", [
    "raise RuntimeError('broken plugin')",
    "raise TypeError('broken plugin')",
    "raise OSError(errno.EACCES, 'permission denied')",
    "raise OSError(errno.ENOENT, 'missing file')",
    "raise OSError('too many open files')",
    "raise RuntimeError('too many open files')",
    """
        root = TypeError('cycle without exhaustion')
        link = RuntimeError('other node')
        root.__cause__ = link
        link.__context__ = root
        raise root
    """,
], ids=["runtime", "type", "EACCES", "ENOENT", "os-message", "runtime-message", "cycle"])
def test_ordinary_failures_remain_skippable(tmp_path, monkeypatch, recorder, phase, body):
    # Discovery's existing narrow catch skips TypeError; other errors reach
    # the outer handler and skip the package, as they did before this fix.
    _write_failure(tmp_path, phase, body, fallback=True)
    _write_step(tmp_path, "later healthy package")
    _order_packages(monkeypatch, tmp_path, "broken", "custom")
    loaded = load_custom_steps(tmp_path)
    fallback = phase == "discovery" and isinstance(recorder.error, TypeError)
    assert loaded == (["broken", "custom"] if fallback else ["custom"])
    assert STEP_REGISTRY["custom"].execute({}, None).output == {"marker": "later healthy package"}
    if fallback:
        assert type(STEP_REGISTRY["broken"]).__name__ == "ZValid"
    else:
        _assert_cleaned(recorder)


@pytest.mark.parametrize("phase", ["import", "discovery"])
@pytest.mark.parametrize("suppressed", [False, True], ids=["implicit", "suppressed"])
@pytest.mark.parametrize("wrapper", [False, True], ids=["ambient-direct", "ambient-wrapper"])
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=["EMFILE", "ENFILE"])
def test_unrelated_caller_exhaustion_is_ignored(tmp_path, recorder, phase, suppressed, wrapper, code):
    suffix = " from None" if suppressed else ""
    _write_failure(tmp_path, phase, "raise TypeError('ordinary broken plugin')" + suffix)
    assert _load_under_ambient(tmp_path, recorder, code, wrapper) == []
    assert recorder.error.__context__ is recorder.ambient
    assert recorder.error.__cause__ is None
    assert recorder.error.__suppress_context__ is suppressed
    if wrapper:
        assert recorder.ambient.__context__.errno == code
    else:
        assert recorder.ambient.errno == code
    _assert_cleaned(recorder)


@pytest.mark.parametrize("phase", ["import", "discovery"])
@pytest.mark.parametrize("wrapper", [False, True], ids=["ambient-direct", "ambient-wrapper"])
@pytest.mark.parametrize("link", ["local", "explicit"])
@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=["EMFILE", "ENFILE"])
def test_local_or_explicit_exhaustion_under_caller(tmp_path, recorder, phase, wrapper, link, code):
    body = (
        f"try:\n    raise OSError({code}, 'local')\n"
        "except OSError:\n    raise TypeError('local wrapper') from None"
        if link == "local" else "raise TypeError('explicit wrapper') from record.ambient"
    )
    _write_failure(tmp_path, phase, body)
    with pytest.raises(TypeError) as caught:
        _load_under_ambient(tmp_path, recorder, code, wrapper)
    if link == "local":
        assert caught.value.__context__.errno == code
        assert caught.value.__context__ is not recorder.ambient
        assert caught.value.__context__.__context__ is recorder.ambient
    else:
        assert caught.value.__cause__ is recorder.ambient
    _assert_preserved(caught, recorder)


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENFILE], ids=["EMFILE", "ENFILE"])
def test_caller_exception_as_caught_root_is_classified(tmp_path, recorder, code):
    _write_failure(tmp_path, "import", "raise record.ambient")
    with pytest.raises(OSError) as caught:
        _load_under_ambient(tmp_path, recorder, code)
    assert caught.value is recorder.ambient
    _assert_preserved(caught, recorder)


@pytest.mark.parametrize("phase", ["import", "discovery"])
def test_exhaustion_keeps_earlier_success_and_allows_recovery(tmp_path, monkeypatch, recorder, phase):
    _write_step(tmp_path, "earlier success")
    _write_failure(tmp_path, phase, """
        try:
            raise OSError(errno.EMFILE, 'local')
        except OSError as exhaustion:
            raise TypeError('wrapper') from exhaustion
    """)
    _order_packages(monkeypatch, tmp_path, "custom", "broken")
    with pytest.raises(TypeError) as caught:
        load_custom_steps(tmp_path)
    _assert_preserved(caught, recorder)
    assert STEP_REGISTRY["custom"].execute({}, None).output == {"marker": "earlier success"}
    earlier_module = type(STEP_REGISTRY["custom"]).__module__
    assert earlier_module in sys.modules
    recovered = tmp_path / "recovered"
    _write_step(recovered, "recovered")
    assert load_custom_steps(recovered) == ["custom"]
    assert STEP_REGISTRY["custom"].execute({}, None).output == {"marker": "recovered"}
    assert type(STEP_REGISTRY["custom"]).__module__ == earlier_module
    assert sys.modules[earlier_module].__file__.startswith(str(recovered))


def test_malformed_manifest_still_skipped(tmp_path):
    _write_step(tmp_path, "unused")
    manifest = tmp_path / ".specify" / "workflows" / "steps" / "custom" / "step.yml"
    manifest.write_text("step: [invalid", encoding="utf-8")
    assert load_custom_steps(tmp_path) == []
    assert "custom" not in STEP_REGISTRY
