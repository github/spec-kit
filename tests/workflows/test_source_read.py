"""Retained source selection, owned imports and explicit logical-path escapes."""

import importlib
import importlib.resources as resources
import os
import sys

import pytest


from tests.workflows.subprocess_support import selected


@pytest.mark.parametrize("entry", ["helper", "package"])
@pytest.mark.parametrize("encoding", ["latin-1", "utf-8-sig"])
def test_coder44_anchored_runpy_source_protocol(tmp_path, entry, encoding):
    import runpy
    from specify_cli.workflows import _import_package, _drop_modules

    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "value.py").write_text("VALUE = 7\n")
    (tmp_path / "asset").write_text("retained", encoding="utf-8")
    filename = "helper.py" if entry == "helper" else "__main__.py"
    source = ("# coding: " + ("latin-1" if encoding == "latin-1" else "utf-8") + "\n"
              "from .value import VALUE\nfrom importlib.resources import files\n"
              "RESULT = (VALUE, 'café', files(__package__).joinpath('asset').read_text())\n")
    (tmp_path / filename).write_bytes(source.encode(encoding))
    names = {"_coder44_normal", "_coder44_owned"}
    try:
        _import_package("_coder44_normal", tmp_path)
        with selected(tmp_path) as reader:
            _import_package("_coder44_owned", tmp_path, _source=reader)
        suffix = ".helper" if entry == "helper" else ""
        expected = runpy.run_module("_coder44_normal" + suffix)["RESULT"]
        actual = runpy.run_module("_coder44_owned" + suffix)["RESULT"]
        assert actual == expected == (7, "café", "retained")
        name = "_coder44_owned." + ("helper" if entry == "helper" else "__main__")
        spec = importlib.util.find_spec(name)
        assert spec.loader.get_source(name) == source
        assert spec.loader.get_filename(name) == str(tmp_path / filename)
        assert spec.loader.is_package(name) is False
        _drop_modules({"_coder44_owned"})
        with pytest.raises(ImportError, match="closed"):
            spec.loader.get_code(name)
    finally:
        _drop_modules(names)


@pytest.mark.parametrize("failure", ["syntax", "missing-main", "namespace"])
def test_coder44_loader_failure_contract(tmp_path, failure):
    import runpy
    from specify_cli.workflows import _import_package, _drop_modules

    (tmp_path / "__init__.py").write_text("")
    name = "_coder44_failure"
    if failure == "syntax":
        (tmp_path / "helper.py").write_text("invalid syntax !")
    elif failure == "namespace":
        (tmp_path / "namespace").mkdir()
    try:
        with selected(tmp_path) as reader:
            _import_package(name, tmp_path, _source=reader)
        if failure == "namespace":
            module = importlib.import_module(name + ".namespace")
            assert module.__loader__.get_code(module.__name__) is None
            assert module.__loader__.get_source(module.__name__) is None
        with pytest.raises(SyntaxError if failure == "syntax" else ImportError):
            runpy.run_module(name + (".helper" if failure == "syntax" else ".namespace" if failure == "namespace" else ""))
        assert not list(tmp_path.rglob("*.pyc"))
    finally:
        _drop_modules({name})


@pytest.mark.skipif(os.name == "nt", reason="POSIX source replacement; Windows pins source")
def test_coder44_runpy_retains_replaced_source(tmp_path):
    import runpy
    import shutil
    from specify_cli.workflows import _import_package, _drop_modules

    package = tmp_path / "package"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helper.py").write_text("from importlib.resources import files\nRESULT = files(__package__).joinpath('asset').read_text()\n")
    (package / "asset").write_text("retained")
    name = "_coder44_replaced"
    try:
        with selected(package) as reader:
            _import_package(name, package, _source=reader)
        package.rename(tmp_path / "retained")
        shutil.copytree(tmp_path / "retained", package)
        (package / "helper.py").write_text("raise AssertionError('replacement executed')")
        (package / "asset").write_text("replacement")
        assert runpy.run_module(name + ".helper")["RESULT"] == "retained"
        assert not list(tmp_path.rglob("*.pyc"))
    finally:
        _drop_modules({name})


@pytest.fixture
def streaming_resource(tmp_path):
    from specify_cli.workflows import _import_package, _drop_modules

    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "asset").write_bytes(b"header\r\ncaf\xe9\rtrailer\n" + b"x" * 2_000_000)
    name = "_speckit_streaming_resource"
    try:
        with selected(tmp_path) as source:
            module = _import_package(name, tmp_path, _source=source)
            yield resources.files(module) / "asset", tmp_path / "asset", source
    finally:
        _drop_modules({name})


def test_resource_open_streams_and_outlives_all_source_owners(streaming_resource, monkeypatch):
    from specify_cli.workflows import _drop_modules
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli import _file_handles as native

    asset, path, source = streaming_resource
    monkeypatch.setattr(native, "source_bytes", lambda *a: pytest.fail("eager native read"))
    monkeypatch.setattr(SourceDir, "read_bytes", lambda *a, **k: pytest.fail("eager source read"))
    with asset.open("rb", buffering=0) as first, asset.open("rb", 0) as second:
        assert first.tell() == second.tell() == 0
        assert os.fstat(first.fileno()).st_size == path.stat().st_size
        assert not os.get_inheritable(first.fileno())
        assert first.read(6) == b"header"
        assert second.tell() == 0
        source.close()
        _drop_modules({"_speckit_streaming_resource"})
        with pytest.raises(ImportError, match="closed"):
            asset.open("rb")
        assert second.read(6) == b"header"
        assert first.read(2) == b"\r\n"
    first.close()
    second.close()


@pytest.mark.parametrize("closing", [1, 2, 3])
def test_resource_stream_closed_when_acquisition_owner_exit_fails(streaming_resource, monkeypatch, closing):
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli import _file_handles as native

    asset, _, _ = streaming_resource
    acquire, close = native.source_open, SourceDir.close
    streams, exits = [], []

    def opened(*args, **kwargs):
        result = acquire(*args, **kwargs)
        streams.append(result)
        return result

    def failed_exit(reader):
        close(reader)
        if streams:
            exits.append(reader)
            if len(exits) == closing:
                raise OSError("acquisition owner close failure")

    monkeypatch.setattr(native, "source_open", opened)
    monkeypatch.setattr(SourceDir, "close", failed_exit)
    with pytest.raises(OSError, match="owner close failure"):
        asset.open("rb")
    assert streams and all(stream.closed for stream in streams)


def test_resource_stream_read_failure_closes_file(streaming_resource):
    asset, _, _ = streaming_resource
    stream = asset.open(encoding="utf-8")
    with pytest.raises(UnicodeDecodeError), stream:
        stream.read()
    assert stream.closed


@pytest.mark.parametrize("number", [24, 23])
def test_resource_stream_exhaustion_is_explicit(streaming_resource, monkeypatch, number):
    from specify_cli import _file_handles as native

    asset, _, _ = streaming_resource
    failure = OSError(number, "descriptor exhaustion")

    def exhausted(*args):
        raise failure

    monkeypatch.setattr(native, "_source_descriptor", exhausted)
    with pytest.raises(OSError) as error:
        asset.open("rb")
    assert error.value is failure


@pytest.mark.parametrize("link", ["leaf", "parent", "dangling"])
def test_resource_stream_rejects_native_links(streaming_resource, link):
    from tests.workflows.subprocess_support import symlink_or_skip

    asset, path, _ = streaming_resource
    root = path.parent
    target = root if link == "parent" else root / "missing" if link == "dangling" else path
    symlink_or_skip(root / "alias", target, directory=link == "parent")
    resource = resources.files(sys.modules["_speckit_streaming_resource"]) / "alias"
    if link == "parent":
        resource = resource / "asset"
    with pytest.raises(OSError):
        resource.open("rb")


def test_existing_resource_stream_survives_namespace_close_error(streaming_resource, monkeypatch):
    asset, _, source = streaming_resource
    stream = asset.open("rb", buffering=0)
    directory = asset.namespace.dirs[()]
    release = directory._shared.release

    def failed_release():
        release()
        raise OSError("namespace close failure")

    monkeypatch.setattr(directory._shared, "release", failed_release)
    source.close()
    with stream:
        with pytest.raises(OSError, match="namespace close failure"):
            asset.namespace.close()
        assert stream.read(6) == b"header"
        with pytest.raises(ImportError, match="closed"):
            asset.open("rb")


@pytest.mark.parametrize("mode,args,options", [
    ("rb", (), {}), ("rb", (0,), {}), ("rb", (32,), {}),
    ("rb", (), {"buffering": 0}), ("rb", (), {"buffering": 64}),
    ("r", (), {"encoding": "latin-1"}),
    ("rt", (64, "latin-1", "strict", ""), {}),
    ("r", (), {"buffering": 1, "encoding": "ascii", "errors": "replace", "newline": "\r"}),
    ("r", (), {"encoding": "ascii", "errors": "ignore", "newline": ""}),
])
def test_resource_open_matches_path_options(streaming_resource, mode, args, options):
    asset, path, _ = streaming_resource
    with path.open(mode, *args, **options) as expected, asset.open(mode, *args, **options) as actual:
        assert actual.read(40) == expected.read(40)
        actual.seek(0)
        expected.seek(0)
        assert actual.readline() == expected.readline()


@pytest.mark.parametrize("mode,args,options", [
    ("r", (0,), {}), ("rb", (), {"encoding": "utf-8"}),
    ("rb", (), {"errors": "strict"}), ("rb", (), {"newline": ""}),
    ("r", (), {"buffering": "bad"}), ("r", (), {"newline": "bad"}),
    ("r", (), {"encoding": "missing-codec"}),
    ("r", (), {"unexpected": True}), ("r", (32,), {"buffering": 64}),
])
def test_resource_open_rejects_invalid_path_options(streaming_resource, mode, args, options):
    asset, path, _ = streaming_resource
    with pytest.raises(Exception) as expected:
        path.open(mode, *args, **options)
    with pytest.raises(type(expected.value)):
        asset.open(mode, *args, **options)


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and descriptor-relative negative controls")
def test_resource_stream_refuses_links_fifo_and_traversal(streaming_resource):
    asset, path, _ = streaming_resource
    root = path.parent
    (root / "leaf-link").symlink_to(path)
    (root / "dangling").symlink_to(root / "absent")
    (root / "parent-link").symlink_to(root, target_is_directory=True)
    os.mkfifo(root / "fifo")
    base = resources.files(sys.modules["_speckit_streaming_resource"])
    for name in ("leaf-link", "dangling", "parent-link/asset", "fifo"):
        with pytest.raises(OSError):
            (base / name).open("rb")
    with pytest.raises(ValueError):
        asset.joinpath("../asset")


@pytest.mark.parametrize("contents,cause", [
    (b"{", ValueError), (b"[]", ValueError), (b"{}", ValueError),
    (b'{"workflows": []}', ValueError), (b"\xff", UnicodeError),
])
def test_selected_registry_rejects_corruption(tmp_path, contents, cause):
    from specify_cli.workflows.catalog import WorkflowRegistry

    registry = tmp_path / ".specify/workflows/workflow-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(contents)
    with selected(tmp_path) as source, pytest.raises(OSError, match="corrupted") as error:
        WorkflowRegistry(tmp_path, _source=source)
    assert str(registry) in str(error.value)
    assert isinstance(error.value.__cause__, cause)


@pytest.mark.parametrize("missing", ["file", "workflows", "specify", None])
def test_selected_registry_valid_and_genuine_absence(tmp_path, missing):
    from specify_cli.workflows.catalog import WorkflowRegistry

    if missing != "specify":
        (tmp_path / ".specify").mkdir()
    if missing not in {"specify", "workflows"}:
        (tmp_path / ".specify/workflows").mkdir()
    data = {"schema_version": "1.0", "workflows": {"child": {"enabled": True}}}
    if missing is None:
        import json
        (tmp_path / ".specify/workflows/workflow-registry.json").write_text(json.dumps(data))
    with selected(tmp_path) as source:
        assert WorkflowRegistry(tmp_path, _source=source).data == (
            data if missing is None else {"schema_version": "1.0", "workflows": {}}
        )


@pytest.mark.parametrize("link", ["specify", "workflows", "file", "dangling"])
def test_selected_registry_links_never_become_defaults(tmp_path, link):
    from specify_cli.workflows.catalog import WorkflowRegistry
    from tests.workflows.subprocess_support import symlink_or_skip

    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "registry").write_text('{"workflows": {}}')
    if link == "specify":
        symlink_or_skip(project / ".specify", outside, directory=True)
    else:
        (project / ".specify").mkdir()
        if link == "workflows":
            symlink_or_skip(project / ".specify/workflows", outside, directory=True)
        else:
            (project / ".specify/workflows").mkdir()
            symlink_or_skip(project / ".specify/workflows/workflow-registry.json",
                            outside / ("absent" if link == "dangling" else "registry"))
    with selected(project) as source, pytest.raises(OSError, match="Failed to read") as error:
        WorkflowRegistry(project, _source=source)
    assert isinstance(error.value.__cause__, OSError)


def test_selected_registry_read_denial_and_exclusive_sources(tmp_path, monkeypatch):
    from specify_cli import _file_handles as native
    from specify_cli.file_helper import FileHelper
    from specify_cli.workflows.catalog import WorkflowRegistry
    from specify_cli.workflows._source_read import SourceDir

    registry = tmp_path / ".specify/workflows/workflow-registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text('{"workflows": {}}')
    failure = PermissionError("registry denied")

    def deny(*args):
        raise failure

    with selected(tmp_path) as source, FileHelper(tmp_path) as files:
        monkeypatch.setattr(native, "source_bytes", deny)
        with pytest.raises(OSError, match="Failed to read") as error:
            WorkflowRegistry(tmp_path, _source=source)
        assert error.value.__cause__ is failure
        monkeypatch.setattr(SourceDir, "read_text", lambda *a: pytest.fail("read before exclusivity"))
        with pytest.raises(ValueError, match="only one"):
            WorkflowRegistry(tmp_path, read_files=files, _source=source)


@pytest.mark.parametrize("entry", [{"enabled": True}, {"enabled": False}, "corrupt", None])
def test_selected_registry_authorization_and_resolution(tmp_path, monkeypatch, entry):
    import io
    import json
    import typer
    from rich.console import Console
    from specify_cli.workflows._commands import _require_enabled_workflow
    from specify_cli.workflows.composition import resolve_target, CallError
    from specify_cli.workflows.overlay import WorkflowResolver
    from tests.workflows.test_composition_execution import definition, install

    install(tmp_path, definition("child", [{"id": "value", "type": "shell", "run": "echo valid"}]))
    path = tmp_path / ".specify/workflows/workflow-registry.json"
    path.write_text(json.dumps({"workflows": {} if entry is None else {"child": entry}}))
    out = Console(file=io.StringIO())
    with selected(tmp_path) as source:
        if entry == {"enabled": True}:
            assert _require_enabled_workflow(tmp_path, "child", out, _source=source)
            assert resolve_target(tmp_path, "child", (), _source=source).id == "child"
        else:
            monkeypatch.setattr(WorkflowResolver, "resolve", lambda *a, **k: pytest.fail("unauthorized target resolution"))
            if entry is None:
                assert _require_enabled_workflow(tmp_path, "child", out, _source=source) is False
            else:
                with pytest.raises(typer.Exit):
                    _require_enabled_workflow(tmp_path, "child", out, _source=source)
            with pytest.raises(CallError):
                resolve_target(tmp_path, "child", (), _source=source)


@pytest.mark.skipif(os.name == "nt", reason="POSIX replacement; Windows selection is pinned")
def test_selected_registry_replacement_cannot_authorize(tmp_path, monkeypatch):
    import io
    import typer
    from rich.console import Console
    from specify_cli.workflows._commands import _require_enabled_workflow
    from specify_cli.workflows.composition import resolve_target, CallError
    from specify_cli.workflows.overlay import WorkflowResolver
    from tests.workflows.test_composition_execution import definition, install

    root = tmp_path / "project"
    install(root, definition("child", []), enabled=False)
    with selected(root) as source:
        root.rename(tmp_path / "selected")
        install(root, definition("child", []), enabled=True)
        monkeypatch.setattr(WorkflowResolver, "resolve", lambda *a, **k: pytest.fail("replacement authorized"))
        with pytest.raises(typer.Exit):
            _require_enabled_workflow(root, "child", Console(file=io.StringIO()), _source=source)
        with pytest.raises(CallError, match="disabled"):
            resolve_target(root, "child", (), _source=source)


def test_resource_predicates_missing_ancestors_and_lifetime(tmp_path):
    from specify_cli.workflows._source_import import _Namespace, Resource

    (tmp_path / "file").write_text("value")
    (tmp_path / "directory").mkdir()
    with selected(tmp_path) as source:
        namespace = _Namespace("_resource_predicates", source)
    resource = Resource(namespace)
    try:
        assert (resource / "file").is_file()
        assert (resource / "directory").is_dir()
        for path in (resource / "missing", resource / "missing/leaf", resource / "file/leaf"):
            assert not path.is_file() and not path.is_dir()
            with pytest.raises((FileNotFoundError, NotADirectoryError)):
                path.read_bytes()
        if os.name == "nt":
            with pytest.raises(ValueError):
                resource / "bad:name"
        else:
            assert not (resource / "bad:name").is_file()
    finally:
        namespace.close()
    with pytest.raises(ImportError, match="closed"):
        resource.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory names")
@pytest.mark.parametrize("name", ["unrelated:entry", "unrelated\\entry"])
def test_retained_discovery_ignores_invalid_unrelated_names(projects, name):
    from specify_cli.workflows import load_custom_steps, STEP_REGISTRY
    from specify_cli.workflows.function import load_workflow_functions

    source, _ = projects
    for kind in ("steps", "functions"):
        path = source / ".specify/workflows" / kind / name
        path.mkdir()
        (path / "__init__.py").write_text("raise AssertionError('unrelated package imported')")
    with selected(source) as reader:
        assert load_custom_steps(source, _source=reader) == ["boundary-probe"]
        assert "boundary-probe" in STEP_REGISTRY
        assert load_workflow_functions(source, _source=reader) == ["boundary_suffix"]


def test_reads_selected_directory_and_rejects_closed_reader(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "value").write_bytes(b"old\r\nvalue")
    with selected(root) as reader:
        assert reader.read_text("value") == "old\nvalue"
        assert reader.entries() == ["value"]
        if os.name != "nt":
            root.rename(tmp_path / "old")
            root.mkdir()
            (root / "value").write_text("replacement")
        assert reader.read_bytes("value") == b"old\r\nvalue"
        with pytest.raises(FileNotFoundError):
            reader.read_bytes("absent")
    with pytest.raises(ValueError, match="closed"):
        reader.read_bytes("value")


@pytest.mark.parametrize(
    "parts", [("/tmp",), ("..",), ("x/y",), ("x\\y",), ("a:b",), ("\x00",)]
)
def test_source_component_refusal(tmp_path, parts):
    with selected(tmp_path) as reader, pytest.raises(ValueError):
        reader.read_bytes(parts)


def test_strict_read_bytes_preserves_positional_descend(tmp_path, monkeypatch):
    from specify_cli.workflows._source_read import SourceDir

    (tmp_path / "nested").mkdir()
    (tmp_path / "nested/value").write_bytes(b"strict")
    original = SourceDir.descend
    calls = []

    def descend(reader, parts):
        calls.append(parts)
        return original(reader, parts)

    monkeypatch.setattr(SourceDir, "descend", descend)
    with selected(tmp_path) as reader:
        assert reader.read_bytes(("nested", "value")) == b"strict"
    assert calls == [("nested",)]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/FIFO negative")
def test_source_refuses_links_and_nonregular_files_without_blocking(tmp_path):
    (tmp_path / "target").write_text("secret")
    (tmp_path / "link").symlink_to(tmp_path / "target")
    os.mkfifo(tmp_path / "fifo")
    with selected(tmp_path) as reader:
        for name in ("link", "fifo"):
            with pytest.raises(OSError):
                reader.read_bytes(name)


def test_owned_import_resources_writes_and_unload(tmp_path):
    from specify_cli.workflows import _import_package, _drop_modules
    from specify_cli.workflows._source_import import _finder

    root = tmp_path / "package"
    root.mkdir()
    (root / "__init__.py").write_text("from .nested.module import VALUE\n")
    (root / "nested").mkdir()
    # A namespace subdirectory is supported without __init__.py.
    (root / "nested/module.py").write_text("VALUE = 'original'\n")
    (root / "lazy.py").write_bytes(b"# coding: latin-1\nVALUE = 'caf\xe9'\n")
    (root / "asset.txt").write_text("original-resource")
    (root / "missing.pyc").write_bytes(b"poisoned bytecode")
    name = "_speckit_owned_source_test"
    paths = list(sys.meta_path)
    try:
        with selected(root) as reader:
            module = _import_package(name, root, _source=reader)
            assert module.VALUE == "original"
            assert module.__file__ == str(root / "__init__.py")
            asset = resources.files(module) / "asset.txt"
            assert asset.read_text() == "original-resource"
            # Original source writes survive normal namespace unload.
            with resources.as_file(asset) as path:
                assert path == root / "asset.txt"
                temporary = path.with_name("replacement.tmp")
                temporary.write_text("updated")
                temporary.replace(path)
            asset.write_text("written")
            with asset.open("r+") as stream:
                stream.write("updated")
            assert (root / "asset.txt").read_text() == "updated"
            (resources.files(module) / "created.txt").write_bytes(b"created")
            assert (root / "created.txt").read_bytes() == b"created"
            assert module.__loader__.get_resource_reader(name).resource_path(
                "asset.txt"
            ) == str(root / "asset.txt")
            if os.name != "nt":
                root.rename(tmp_path / "retained")
                root.mkdir()
                (root / "asset.txt").write_text("replacement")
                (root / "missing.py").write_text(
                    "raise AssertionError('replacement imported')"
                )
                assert asset.read_text() == "updated"
                # Explicit path APIs intentionally expose the logical replacement.
                with resources.as_file(asset) as path:
                    assert path.read_text() == "replacement"
            assert importlib.import_module(name + ".lazy").VALUE == "café"
            with pytest.raises((ImportError, ModuleNotFoundError)):
                importlib.import_module(name + ".missing")
            assert importlib.import_module("fractions").Fraction(1, 2).denominator == 2
            assert module.__loader__.get_data(str(root / "asset.txt")) == b"updated"
            with pytest.raises(ValueError):
                module.__loader__.get_data(str(root / "../escape"))
            _drop_modules({name})
            with pytest.raises(ImportError, match="closed"):
                asset.read_bytes()
    finally:
        _drop_modules({name})
    assert name not in _finder.namespaces
    assert sys.meta_path == paths


def test_anchored_resolver_supplies_base_without_reopen(tmp_path, monkeypatch):
    from specify_cli.workflows.overlay import WorkflowResolver
    from tests.workflows.test_composition_execution import definition, install

    install(
        tmp_path,
        definition(
            "child", [{"id": "selected", "type": "shell", "run": "echo selected"}]
        ),
    )
    with selected(tmp_path) as reader:
        resolver = WorkflowResolver(tmp_path, _source=reader)
        layers = resolver.collect_all_layers("child")
        (tmp_path / ".specify/workflows/child/workflow.yml").write_text(
            "invalid replacement"
        )
        from specify_cli.workflows.engine import WorkflowDefinition

        monkeypatch.setattr(
            WorkflowDefinition,
            "from_yaml",
            lambda *a, **k: pytest.fail("composer reopened base"),
        )
        value, _ = resolver._composer.compose(layers)
        assert value.steps[0]["id"] == "selected"


@pytest.mark.parametrize(
    "layout, expected",
    [
        (
            ["item/__init__.native0", "item/__init__.py", "item.native0"],
            "item/__init__.native0",
        ),
        (["item/__init__.py", "item.native0"], "item/__init__.py"),
        (["item/asset", "item.native1", "item.native0", "item.py"], "item.native0"),
        (["item/asset", "item.py"], "item.py"),
        (["item/asset"], None),
    ],
)
def test_native_discovery_precedence(tmp_path, monkeypatch, layout, expected):
    from importlib.machinery import ExtensionFileLoader
    from specify_cli.workflows import _import_package, _drop_modules
    from specify_cli.workflows._source_import import _finder, _NativeLoader

    # Portable discovery does not require a compiled fixture or OS loader.
    monkeypatch.setattr(
        importlib.machinery, "EXTENSION_SUFFIXES", [".native0", ".native1"]
    )
    (tmp_path / "__init__.py").write_text("")
    for filename in layout:
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    name = "_speckit_native_discovery"
    try:
        with selected(tmp_path) as reader:
            _import_package(name, tmp_path, _source=reader)
            spec = _finder.find_spec(name + ".item")
            assert spec.origin == (str(tmp_path / expected) if expected else None)
            if expected and ".native" in expected:
                assert isinstance(spec.loader, ExtensionFileLoader)
                assert _NativeLoader.create_module is ExtensionFileLoader.create_module
                assert _NativeLoader.exec_module is ExtensionFileLoader.exec_module
                assert spec.loader.get_filename(spec.name) == str(tmp_path / expected)
            if expected and "/" in expected or expected is None:
                assert spec.submodule_search_locations == [str(tmp_path / "item")]
            else:
                assert spec.submodule_search_locations is None
    finally:
        _drop_modules({name})


def test_native_resources_remain_anchored_and_unload_closes_readers(tmp_path):
    from importlib.machinery import EXTENSION_SUFFIXES
    from specify_cli.workflows import _import_package, _drop_modules
    from specify_cli.workflows._source_import import _finder

    root = tmp_path / "package"
    child = root / "native"
    child.mkdir(parents=True)
    (root / "__init__.py").write_text("")
    (child / ("__init__" + EXTENSION_SUFFIXES[0])).write_bytes(b"discovery only")
    (child / "asset").write_text("selected")
    name = "_speckit_native_resource"
    try:
        with selected(root) as reader:
            _import_package(name, root, _source=reader)
            spec = _finder.find_spec(name + ".native")
            asset = spec.loader.get_resource_reader(spec.name).files() / "asset"
        # Registered readers outlive the invocation owner.
        assert asset.read_text() == "selected"
        if os.name != "nt":
            root.rename(tmp_path / "retained")
            child.mkdir(parents=True)
            (child / "asset").write_text("replacement")
            assert asset.read_text() == "selected"
            assert spec.loader.get_data(str(child / "asset")) == b"selected"
        with resources.as_file(asset) as path:
            assert path == child / "asset"
            path.write_text("trusted write")
        assert (child / "asset").read_text() == "trusted write"
    finally:
        _drop_modules({name})
    with pytest.raises(ImportError, match="closed"):
        asset.read_bytes()
    assert not any(key == name or key.startswith(name + ".") for key in sys.modules)


def test_invalid_native_load_never_retries_python_source(tmp_path):
    from importlib.machinery import EXTENSION_SUFFIXES
    from specify_cli.workflows import _import_package, _drop_modules
    from specify_cli.workflows._source_import import _finder

    (tmp_path / "__init__.py").write_text("from . import broken\n")
    (tmp_path / ("broken" + EXTENSION_SUFFIXES[0])).write_bytes(b"invalid native image")
    (tmp_path / "broken.py").write_text("raise AssertionError('source fallback')\n")
    name = "_speckit_native_failure"
    with selected(tmp_path) as reader, pytest.raises(ImportError):
        _import_package(name, tmp_path, _source=reader)
    assert name not in _finder.namespaces
    assert not any(key == name or key.startswith(name + ".") for key in sys.modules)
    _drop_modules({name})


@pytest.mark.parametrize("kind", ["steps", "functions"])
def test_round2_rejected_scan_readers_are_bounded(projects, monkeypatch, kind):
    from specify_cli.workflows import load_custom_steps, _unload_custom_steps
    from specify_cli.workflows.function.loader import load_workflow_functions, _unload_custom_functions
    from specify_cli.workflows._source_read import SourceDir

    project, _ = projects
    root = project / ".specify/workflows" / kind
    for index in range(40):
        (root / f"a{index:03}").mkdir()
    original = SourceDir.child
    candidates = []
    peaks = []

    def child(reader, name):
        result = original(reader, name)
        if reader.path == root:
            candidates.append(result)
            peaks.append(sum(item._shared is not None for item in candidates))
        return result

    monkeypatch.setattr(SourceDir, "child", child)
    loader, unload = ((load_custom_steps, _unload_custom_steps) if kind == "steps"
                      else (load_workflow_functions, _unload_custom_functions))
    try:
        with selected(project) as source:
            assert loader(project, _source=source)
            assert all(item._shared is None for item in candidates)
        assert max(peaks) <= 2, peaks
    finally:
        unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number", [24, 23])
@pytest.mark.parametrize("where", ["child", "read_text", "detach"])
def test_round2_descriptor_exhaustion_is_fatal(projects, monkeypatch, kind, number, where):
    from specify_cli.workflows import load_custom_steps
    from specify_cli.workflows.function.loader import load_workflow_functions
    from specify_cli.workflows._source_read import SourceDir

    project, _ = projects
    original = getattr(SourceDir, where)

    def fail(reader, *args, **kwargs):
        if kind in reader.path.parts:
            raise OSError(number, "descriptor budget exhausted")
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(SourceDir, where, fail)
    loader = load_custom_steps if kind == "steps" else load_workflow_functions
    with selected(project) as source, pytest.raises((OSError, ImportError)):
        loader(project, _source=source)


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("chain", ["cause", "context"])
def test_round2_wrapped_import_exhaustion_is_fatal(projects, monkeypatch, kind, anchored, chain):
    import errno
    from contextlib import nullcontext
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions

    project, _ = projects
    module = steps if kind == "steps" else functions

    def fail(*args, **kwargs):
        underlying = OSError(errno.ENFILE, "system descriptor budget exhausted")
        error = ImportError("lazy source unavailable")
        if chain == "cause":
            error.__cause__ = underlying
        else:
            error.__context__ = underlying
        raise error

    monkeypatch.setattr(module, "_import_package", fail)
    loader = steps.load_custom_steps if kind == "steps" else functions.load_workflow_functions
    with selected(project) if anchored else nullcontext() as source:
        with pytest.raises(ImportError, match="lazy source"):
            loader(project, **({"_source": source} if anchored else {}))


def _round3_package(root, kind, name, *, code=None, export="owned_value"):
    import yaml

    package = root / ".specify/workflows" / kind / name
    package.mkdir(parents=True)
    if kind == "steps":
        manifest = {"step": {"type_key": export}}
        default = (
            "from specify_cli.workflows.base import StepBase, StepResult\n"
            f"class Owned(StepBase):\n    type_key = {export!r}\n"
            "    def execute(self, config, context):\n"
            "        from .lazy import value\n"
            "        from importlib.resources import files\n"
            "        return StepResult(output={'value': value + files(__package__).joinpath('asset').read_text()})\n"
        )
    else:
        manifest = {"id": name, "functions": [{"name": export, "handler": "value"}]}
        default = (
            "def value(input):\n"
            "    from .lazy import value\n"
            "    from importlib.resources import files\n"
            "    return value + files(__package__).joinpath('asset').read_text()\n"
        )
    (package / ("step.yml" if kind == "steps" else "function.yml")).write_text(yaml.safe_dump(manifest))
    (package / "__init__.py").write_text(default if code is None else code)
    (package / "lazy.py").write_text("value = 'selected-'\n")
    (package / "asset").write_text("resource")
    return package


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("rejection", ["missing", "nonregular", "manifest", "no-handler", "import", "registration"])
def test_round3_rejections_release_scans_and_success_owns_namespace(tmp_path, monkeypatch, kind, rejection):
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli.workflows._source_import import _finder
    from specify_cli.workflows.expressions.filters import FILTER_TABLE

    root = tmp_path / ".specify/workflows" / kind
    for index in range(20):
        package = _round3_package(tmp_path, kind, f"bad{index:02}", export=f"broken{index}")
        manifest = package / ("step.yml" if kind == "steps" else "function.yml")
        if rejection == "missing":
            manifest.rename(package / "absent.yml")
        elif rejection == "nonregular":
            (package / "__init__.py").rename(package / "entry.saved")
            (package / "__init__.py").mkdir()
        elif rejection == "manifest":
            manifest.write_text("invalid: [")
        elif rejection == "no-handler":
            (package / "__init__.py").write_text("unrelated = True\n")
        elif rejection == "import":
            (package / "__init__.py").write_text("raise ValueError('broken package')\n")
    _round3_package(tmp_path, kind, "zz-valid")
    module = steps if kind == "steps" else functions
    loader = steps.load_custom_steps if kind == "steps" else functions.load_workflow_functions
    unload = steps._unload_custom_steps if kind == "steps" else functions._unload_custom_functions
    scans, shared, detached = [], [], []
    child, detach = SourceDir.child, SourceDir.detach

    def opened(reader, name):
        result = child(reader, name)
        shared.append(result._shared)
        if reader.path == root:
            # Rejected manifest scans cannot accumulate. Valid function manifests
            # intentionally remain open until the collision pass completes.
            if rejection in {"missing", "nonregular", "manifest"} or kind == "steps":
                assert all(prior._shared is None for prior in scans)
            scans.append(result)
        return result

    def independent(reader):
        result = detach(reader)
        detached.append(result)
        shared.append(result._shared)
        return result

    monkeypatch.setattr(SourceDir, "child", opened)
    monkeypatch.setattr(SourceDir, "detach", independent)
    if rejection == "registration":
        attr = "_register_step" if kind == "steps" else "register_custom_filter"
        original = getattr(module, attr)

        def register(value, *args):
            name = value.type_key if kind == "steps" else value
            if name.startswith("broken"):
                raise ValueError("broken registration")
            return original(value, *args)

        monkeypatch.setattr(module, attr, register)
    try:
        with selected(tmp_path) as source:
            assert loader(tmp_path, _source=source) == ["owned_value"]
            assert all(reader._shared is None for reader in scans)
        assert any(reader._shared is not None for reader in detached)
        if kind == "steps":
            assert steps.STEP_REGISTRY["owned_value"].execute({}, None).output == {"value": "selected-resource"}
        else:
            assert FILTER_TABLE["owned_value"].function(None) == "selected-resource"
    finally:
        unload()
    assert all(reader._shared is None for reader in detached)
    assert all(directory.refs == 0 for directory in shared)
    assert not any(name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_")) for name in _finder.namespaces)


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("stage", ["import", "registration"])
@pytest.mark.parametrize("failure", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("reverse", [False, True])
def test_round3_loader_baseexception_unwinds(tmp_path, monkeypatch, kind, stage, failure, reverse):
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli.workflows.expressions.filters import FILTER_TABLE
    from specify_cli import _file_handles as native

    _round3_package(tmp_path, kind, "first")
    marker = tmp_path / "later-imported"
    _round3_package(tmp_path, kind, "later", export="later_value",
                    code=f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    owners = []
    original_child, original_detach = SourceDir.child, SourceDir.detach
    original_names = native.source_names
    enumerated = []

    def names(*args):
        result = original_names(*args)
        if set(result) == {"first", "later"}:
            result = sorted(result, reverse=reverse)
            enumerated.append(result)
        return result

    monkeypatch.setattr(native, "source_names", names)
    entries = SourceDir.entries

    def package_order(directory):
        result = entries(directory)
        # This fixture's abort invariant starts at 'first', regardless of the
        # underlying directory enumeration (deliberately reversed above).
        return sorted(result) if directory.path == tmp_path / ".specify/workflows" / kind else result

    monkeypatch.setattr(SourceDir, "entries", package_order)

    def child(*args):
        result = original_child(*args)
        owners.append(result._shared)
        return result

    def detach(*args):
        result = original_detach(*args)
        owners.append(result._shared)
        return result

    def fail(*args, **kwargs):
        raise failure("fixture interruption")

    monkeypatch.setattr(SourceDir, "child", child)
    monkeypatch.setattr(SourceDir, "detach", detach)
    module = steps if kind == "steps" else functions
    attr = "_import_package" if stage == "import" else "_register_step" if kind == "steps" else "register_custom_filter"
    monkeypatch.setattr(module, attr, fail)
    loader = steps.load_custom_steps if kind == "steps" else functions.load_workflow_functions
    with selected(tmp_path) as source, pytest.raises(failure):
        loader(tmp_path, _source=source)
    assert all(owner.refs == 0 for owner in owners)
    assert "owned_value" not in steps.STEP_REGISTRY and "owned_value" not in FILTER_TABLE
    assert not marker.exists()
    assert not any(name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_")) for name in sys.modules)
    assert enumerated == [["later", "first"] if reverse else ["first", "later"]]


def test_round3_function_collision_after_rejections_precedes_import(tmp_path, monkeypatch):
    from specify_cli.workflows.function.loader import load_workflow_functions
    from specify_cli.workflows.function import WorkflowFunctionError
    from specify_cli.workflows._source_read import SourceDir

    root = tmp_path / ".specify/workflows/functions"
    root.mkdir(parents=True)
    for index in range(30):
        (root / f"a{index}").mkdir()
    marker = tmp_path / "imported"
    for name in ("one", "two"):
        _round3_package(tmp_path, "functions", name,
                        code=f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    owners = []
    original = SourceDir.child

    def opened(*args):
        result = original(*args)
        owners.append(result._shared)
        return result

    monkeypatch.setattr(SourceDir, "child", opened)
    with selected(tmp_path) as source, pytest.raises(WorkflowFunctionError, match="collides"):
        load_workflow_functions(tmp_path, _source=source)
    assert not marker.exists()
    assert all(owner.refs == 0 for owner in owners)


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/absolute", "nul\x00leaf"])
@pytest.mark.parametrize("operation", ["leaf_kind", "read_leaf_text"])
def test_round3_filesystem_leaf_rejects_traversal(tmp_path, name, operation):
    with selected(tmp_path) as source, pytest.raises(ValueError, match="filesystem leaf"):
        getattr(source, operation)(name)


@pytest.mark.parametrize("name", ["a:b", "a\\b", "C:leaf", "C:\\leaf", "\\leaf", "file:stream"])
def test_round3_windows_leaf_spellings_are_rejected(tmp_path, monkeypatch, name):
    from types import SimpleNamespace
    from specify_cli.workflows import _source_read

    with selected(tmp_path) as source:
        monkeypatch.setattr(_source_read, "os", SimpleNamespace(name="nt"))
        for operation in (source.leaf_kind, source.read_leaf_text):
            with pytest.raises(ValueError, match="filesystem leaf"):
                operation(name)


@pytest.mark.parametrize("operation", ["leaf_kind", "read_leaf_text"])
def test_round3_leaf_permission_and_closed_errors(tmp_path, monkeypatch, operation):
    from specify_cli import _file_handles as native

    def denied(*args):
        raise PermissionError("leaf permission denied")

    with selected(tmp_path) as source:
        with monkeypatch.context() as patch:
            patch.setattr(native, "source_mode" if operation == "leaf_kind" else "source_bytes", denied)
            with pytest.raises(PermissionError, match="leaf permission"):
                getattr(source, operation)("leaf")
    with pytest.raises(ValueError, match="closed"):
        getattr(source, operation)("leaf")


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and FIFO leaves")
def test_round3_leaf_rejects_links_and_nonregular(tmp_path):
    (tmp_path / "file").write_text("content")
    (tmp_path / "link").symlink_to(tmp_path / "file")
    (tmp_path / "directory").mkdir()
    os.mkfifo(tmp_path / "fifo")
    with selected(tmp_path) as source:
        assert source.leaf_kind("directory") == "directory"
        assert source.leaf_kind("fifo") == "other"
        assert source.leaf_kind("absent") is None
        with pytest.raises(OSError):
            source.leaf_kind("link")
        for name in ("link", "directory", "fifo", "absent"):
            with pytest.raises(OSError):
                source.read_leaf_text(name)


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number", [23, 24])
def test_round3_real_import_chain_exhaustion_closes_namespace(tmp_path, monkeypatch, kind, number):
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli.workflows._source_import import _finder

    package = _round3_package(tmp_path, kind, "nested", code="from .nested import value\n")
    (package / "nested").mkdir()
    (package / "nested/__init__.py").write_text("value = 1\n")
    original = SourceDir.child

    def child(reader, name):
        if reader.path == package and name == "nested":
            raise OSError(number, "nested descriptor exhaustion")
        return original(reader, name)

    monkeypatch.setattr(SourceDir, "child", child)
    loader = steps.load_custom_steps if kind == "steps" else functions.load_workflow_functions
    with selected(tmp_path) as source, pytest.raises((OSError, ImportError)) as caught:
        loader(tmp_path, _source=source)
    assert steps._descriptor_exhausted(caught.value)
    assert not any(name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_")) for name in _finder.namespaces)


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number", [23, 24])
@pytest.mark.parametrize("stage", ["manifest", "registration"])
def test_round3_ordinary_discovery_exhaustion_is_fatal(tmp_path, monkeypatch, kind, number, stage):
    from pathlib import Path
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions

    _round3_package(tmp_path, kind, "valid")
    module = steps if kind == "steps" else functions
    if stage == "manifest":
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path.name in {"step.yml", "function.yml"}:
                raise OSError(number, "manifest descriptor exhaustion")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    else:
        def fail(*args, **kwargs):
            raise OSError(number, "registration descriptor exhaustion")

        monkeypatch.setattr(module, "_register_step" if kind == "steps" else "register_custom_filter", fail)
    loader = steps.load_custom_steps if kind == "steps" else functions.load_workflow_functions
    with pytest.raises(OSError) as caught:
        loader(tmp_path)
    assert caught.value.errno == number


def _round4_loader(kind):
    import specify_cli.workflows as steps
    from specify_cli.workflows.function import loader as functions

    return ((steps.load_custom_steps, steps._unload_custom_steps) if kind == "steps"
            else (functions.load_workflow_functions, functions._unload_custom_functions))


def _round4_exhaustion(number, wrapper):
    import errno

    error = OSError(number, "round4 descriptor exhaustion")
    if wrapper != "direct":
        outer = (FileNotFoundError(errno.ENOENT, "metadata wrapper") if wrapper.startswith("missing-")
                 else OSError(errno.EACCES, "metadata wrapper"))
        setattr(outer, "__" + wrapper.removeprefix("missing-") + "__", error)
        return outer
    return error


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number", [23, 24])
@pytest.mark.parametrize("where", [".specify", "workflows", "root", "package", "manifest", "init", "enumeration"])
@pytest.mark.parametrize("wrapper", ["direct", "cause", "context", "missing-cause", "missing-context"])
def test_round4_ordinary_metadata_exhaustion(tmp_path, monkeypatch, kind, number, where, wrapper):
    from pathlib import Path
    from specify_cli.workflows import _descriptor_exhausted

    package = _round3_package(tmp_path, kind, "valid")
    root = package.parent
    target = {".specify": tmp_path / ".specify", "workflows": root.parent,
              "root": root, "package": package,
              "manifest": package / ("step.yml" if kind == "steps" else "function.yml"),
              "init": package / "__init__.py", "enumeration": root}[where]
    loader, unload = _round4_loader(kind)
    original_stat, original_entries = Path.stat, Path.iterdir
    hits = []

    def metadata(path, *args, **kwargs):
        if where != "enumeration" and path == target:
            hits.append(path)
            raise _round4_exhaustion(number, wrapper)
        return original_stat(path, *args, **kwargs)

    def entries(path):
        if where == "enumeration" and path == target:
            # Fail during consumption, after a real candidate has been yielded.
            yield package
            hits.append(path)
            raise _round4_exhaustion(number, wrapper)
        else:
            yield from original_entries(path)

    with monkeypatch.context() as patch:
        # Reproduce Python3.14's OSError-suppressing predicates on borrowed3.13.
        # Both old predicates and the new explicit metadata boundary hit stat.
        for name in ("exists", "is_dir", "is_file", "is_symlink"):
            original = getattr(Path, name)

            def predicate(path, *args, _original=original, **kwargs):
                try:
                    return _original(path, *args, **kwargs)
                except OSError:
                    return False

            patch.setattr(Path, name, predicate)
        patch.setattr(Path, "stat", metadata)
        patch.setattr(Path, "iterdir", entries)
        try:
            with pytest.raises(OSError) as caught:
                loader(tmp_path)
            assert _descriptor_exhausted(caught.value)
            assert hits
        finally:
            unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number", [23, 24])
@pytest.mark.parametrize("where", [".specify", "workflows", "root", "package", "manifest", "init", "enumeration"])
@pytest.mark.parametrize("wrapper", ["direct", "cause", "context", "missing-cause", "missing-context"])
def test_round4_anchored_metadata_exhaustion(tmp_path, monkeypatch, kind, number, where, wrapper):
    from specify_cli.workflows import _descriptor_exhausted
    from specify_cli.workflows._source_read import SourceDir

    package = _round3_package(tmp_path, kind, "valid")
    root = package.parent
    target = {".specify": tmp_path / ".specify", "workflows": root.parent,
              "root": root, "package": package,
              "manifest": package / ("step.yml" if kind == "steps" else "function.yml"),
              "init": package / "__init__.py", "enumeration": root}[where]
    loader, unload = _round4_loader(kind)
    child, classify, entries = SourceDir.child, SourceDir.kind, SourceDir.entries
    hits = []

    def fail():
        hits.append(target)
        raise _round4_exhaustion(number, wrapper)

    def descend(reader, name):
        if where in {".specify", "workflows", "root"} and reader.path / name == target:
            fail()
        return child(reader, name)

    def kind_of(reader, name=()):
        if where in {"package", "manifest", "init"} and reader.path / name == target:
            fail()
        return classify(reader, name)

    def enumerate_names(reader):
        if where == "enumeration" and reader.path == target:
            yield package.name
            fail()
        else:
            yield from entries(reader)

    with selected(tmp_path) as source, monkeypatch.context() as patch:
        patch.setattr(SourceDir, "child", descend)
        patch.setattr(SourceDir, "kind", kind_of)
        patch.setattr(SourceDir, "entries", enumerate_names)
        try:
            with pytest.raises(OSError) as caught:
                loader(tmp_path, _source=source)
            assert _descriptor_exhausted(caught.value)
            assert hits
            assert source._shared.refs == 1
        finally:
            unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("where", ["package", "manifest", "init"])
@pytest.mark.parametrize("shape", ["missing", "nonregular", "symlink", "broken-link"])
def test_round4_discovery_candidate_tolerance(tmp_path, kind, anchored, where, shape):
    from contextlib import nullcontext
    from tests.workflows.subprocess_support import symlink_or_skip

    package = _round3_package(tmp_path, kind, "bad", export="round4_bad")
    _round3_package(tmp_path, kind, "valid", export="round4_good")
    target = {"package": package,
              "manifest": package / ("step.yml" if kind == "steps" else "function.yml"),
              "init": package / "__init__.py"}[where]
    moved = tmp_path / "retired-candidate"
    target.rename(moved)
    if shape == "nonregular":
        if where == "package":
            target.write_text("not a package")
        else:
            target.mkdir()
    elif shape in {"symlink", "broken-link"}:
        symlink_or_skip(target, moved if shape == "symlink" else tmp_path / "absent", directory=where == "package")
    loader, unload = _round4_loader(kind)
    try:
        with selected(tmp_path) if anchored else nullcontext() as source:
            if anchored and shape in {"symlink", "broken-link"}:
                # Anchored kind rejects links; candidate loading tolerates the
                # unrelated package error without admitting it into discovery.
                assert loader(tmp_path, _source=source) == ["round4_good"]
            else:
                assert loader(tmp_path, **({"_source": source} if anchored else {})) == ["round4_good"]
    finally:
        unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("shape", ["missing", "file", "prefix-file", "symlink", "broken-link"])
def test_round4_discovery_root_tolerance(tmp_path, kind, anchored, shape):
    from contextlib import nullcontext
    from specify_cli.workflows.function import WorkflowFunctionError
    from tests.workflows.subprocess_support import symlink_or_skip

    root = tmp_path / ".specify/workflows" / kind
    root.parent.mkdir(parents=True)
    if shape == "file":
        root.write_text("not a directory")
    elif shape == "prefix-file":
        root.parent.rename(tmp_path / "old-workflows")
        root.parent.write_text("not a prefix directory")
    elif shape in {"symlink", "broken-link"}:
        target = tmp_path / "outside"
        if shape == "symlink":
            target.mkdir()
        symlink_or_skip(root, target, directory=True)
    loader, unload = _round4_loader(kind)
    try:
        with selected(tmp_path) if anchored else nullcontext() as source:
            kwargs = {"_source": source} if anchored else {}
            if anchored and kind == "steps" and shape in {"symlink", "broken-link"}:
                # POSIX O_DIRECTORY|O_NOFOLLOW reports ENOTDIR, which this
                # loader skips. Other native link errors remain explicit.
                try:
                    with source.descend((".specify", "workflows", kind)):
                        pytest.fail("retained discovery followed a link")
                except NotADirectoryError:
                    assert loader(tmp_path, **kwargs) == []
                except OSError as exc:
                    with pytest.raises(type(exc)):
                        loader(tmp_path, **kwargs)
                return
            fails = (shape in {"symlink", "broken-link"} and (anchored or kind == "functions")) or (
                kind == "functions" and (shape == "file" or (shape == "prefix-file" and anchored))
            )
            if fails:
                with pytest.raises((OSError, WorkflowFunctionError)):
                    loader(tmp_path, **kwargs)
            else:
                assert loader(tmp_path, **kwargs) == []
    finally:
        unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("anchored", [False, True])
@pytest.mark.parametrize("where", ["root", "package", "manifest", "init", "read", "enumeration"])
def test_round4_unrelated_permission_policy(tmp_path, monkeypatch, kind, anchored, where):
    from pathlib import Path
    from contextlib import nullcontext
    from specify_cli.workflows._source_read import SourceDir

    package = _round3_package(tmp_path, kind, "valid")
    root = package.parent
    loader, unload = _round4_loader(kind)
    target = {"root": root, "package": package,
              "manifest": package / ("step.yml" if kind == "steps" else "function.yml"),
              "init": package / "__init__.py", "read": package, "enumeration": root}[where]
    owner = SourceDir if anchored else Path
    method = ("child" if where == "root" else "kind") if anchored else "stat"
    if where in {"read", "enumeration"}:
        method = "read_text" if where == "read" else "entries" if anchored else "iterdir"
    original = getattr(owner, method)
    hits = []

    def denied(item, *args, **kwargs):
        path = item.path if anchored else item
        probe = path / args[0] if anchored and method in {"child", "kind"} else path
        if (where == "read" and path == (package if anchored else package / ("step.yml" if kind == "steps" else "function.yml"))) or (where != "read" and probe == target):
            hits.append(True)
            raise PermissionError("round4 unrelated permission")
        return original(item, *args, **kwargs)

    with selected(tmp_path) if anchored else nullcontext() as source, monkeypatch.context() as patch:
        patch.setattr(owner, method, denied)
        try:
            kwargs = {"_source": source} if anchored else {}
            if where == "read" or (anchored and where in {"package", "manifest", "init"}):
                assert loader(tmp_path, **kwargs) == []
            else:
                with pytest.raises(PermissionError):
                    loader(tmp_path, **kwargs)
            assert hits
        finally:
            unload()


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("failure", ["missing", "not-directory", "bad-fd", "loop", "not-ready", "invalid-name", "unresolved-name", "invalid-path"])
def test_round4_ordinary_metadata_absence_policy(tmp_path, monkeypatch, kind, failure):
    import errno
    from pathlib import Path

    package = _round3_package(tmp_path, kind, "valid")
    target = package.parent
    errors = {"missing": errno.ENOENT, "not-directory": errno.ENOTDIR,
              "bad-fd": errno.EBADF, "loop": errno.ELOOP}
    if failure == "invalid-path":
        error = ValueError("invalid pathname")
    elif failure in errors:
        error = OSError(errors[failure], "ordinary metadata absence")
    else:
        error = OSError(errno.EINVAL, "Windows metadata absence")
        error.winerror = {"not-ready": 21, "invalid-name": 123, "unresolved-name": 1921}[failure]
    original = Path.stat
    hits = []

    def metadata(path, *args, **kwargs):
        if path == target:
            hits.append(True)
            raise error
        return original(path, *args, **kwargs)

    loader, unload = _round4_loader(kind)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", metadata)
        try:
            assert loader(tmp_path) == []
            assert hits
        finally:
            unload()


# Native injection is shared by the two production-loader regression modules.
_ROUND5_CHAINS = [(number, chain) for number in (23, 24)
                  for chain in ("direct", "cause", "context", "mixed", "cycle")]
_ROUND5_DISCOVERY = (".specify", "workflows", "root", "package-mode", "package-child", "manifest", "init")


def _round5_error(number, chain, wrapper=FileNotFoundError):
    import errno

    exhausted = OSError(number, "native descriptor exhaustion")
    if chain == "direct":
        return exhausted
    outer = wrapper(errno.ENOENT if wrapper is FileNotFoundError else errno.ENOTDIR, "native wrapper")
    if chain == "cause":
        outer.__cause__ = exhausted
    elif chain == "context":
        outer.__context__ = exhausted
        outer.__suppress_context__ = True
    else:
        middle = RuntimeError("intermediate wrapper")
        outer.__cause__ = middle
        middle.__context__ = exhausted
        if chain == "cycle":
            middle.__cause__ = outer
            exhausted.__context__ = middle
    return outer


def _round5_inject(monkeypatch, target, operation, error):
    """Fail below SourceDir, recording real native hits and child releases."""
    from specify_cli import _file_handles as native

    with selected(target.parent) as parent:
        identity = parent.identity
    mode, child = native.source_mode, native.source_child
    hits, opened, closed = [], [], []

    def probe(handle, name, method):
        if method == operation and name == target.name and native._directory_identity(handle) == identity:
            hits.append((method, name))
            raise error

    def source_mode(handle, name):
        probe(handle, name, "source_mode")
        return mode(handle, name)

    def source_child(handle, name):
        probe(handle, name, "source_child")
        fd, release = child(handle, name)
        token = object()
        opened.append(token)

        def close():
            closed.append(token)
            release()

        return fd, close

    monkeypatch.setattr(native, "source_mode", source_mode)
    monkeypatch.setattr(native, "source_child", source_child)
    return hits, opened, closed


def _round5_loader_failure(tmp_path, monkeypatch, kind, where, number, chain):
    from specify_cli.workflows._source_import import _finder

    package = _round3_package(tmp_path, kind, "native_boundary")
    target = {".specify": tmp_path / ".specify", "workflows": package.parent.parent,
              "root": package.parent, "package-mode": package, "package-child": package,
              "manifest": package / ("step.yml" if kind == "steps" else "function.yml"),
              "init": package / "__init__.py"}[where]
    operation = "source_child" if where in {".specify", "workflows", "root", "package-child"} else "source_mode"
    error = _round5_error(number, chain)
    cause, context = error.__cause__, error.__context__
    loader, unload = _round4_loader(kind)
    unload()
    namespaces = set(_finder.namespaces)
    modules = {name for name in sys.modules if name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_"))}
    with selected(tmp_path) as source, monkeypatch.context() as patch:
        hits, opened, closed = _round5_inject(patch, target, operation, error)
        try:
            try:
                with pytest.raises(OSError) as caught:
                    loader(tmp_path, _source=source)
                assert caught.value is error
                assert (error.__cause__, error.__context__) == (cause, context)
            finally:
                assert hits == [(operation, target.name)]
                assert source._shared.refs == 1
                assert len(opened) == len(closed) and set(opened) == set(closed)
                assert set(_finder.namespaces) == namespaces
                assert {name for name in sys.modules if name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_"))} == modules
        finally:
            unload()


@pytest.mark.parametrize("number,chain", _ROUND5_CHAINS)
@pytest.mark.parametrize("surface", ["leaf-file", "leaf-directory", "kind-file", "kind-directory", "kind-parent"])
def test_round5_native_source_classification(tmp_path, monkeypatch, number, chain, surface):
    (tmp_path / "directory").mkdir()
    (tmp_path / "file").write_text("content")
    (tmp_path / "directory/file").write_text("nested")
    target = tmp_path / ("file" if surface.endswith("file") else "directory")
    operation = "source_child" if surface == "kind-parent" else "source_mode"
    error = _round5_error(number, chain)
    cause, context = error.__cause__, error.__context__
    with selected(tmp_path) as source, monkeypatch.context() as patch:
        shared = source._shared
        hits, opened, closed = _round5_inject(patch, target, operation, error)
        try:
            with pytest.raises(OSError) as caught:
                if surface == "kind-parent":
                    source.kind(("directory", "file"))
                elif surface.startswith("leaf"):
                    source.leaf_kind(target.name)
                else:
                    source.kind(target.name)
            assert caught.value is error
            assert (error.__cause__, error.__context__) == (cause, context)
        finally:
            assert hits == [(operation, target.name)]
            assert shared.refs == 1
            assert len(opened) == len(closed) and set(opened) == set(closed)
    assert shared.refs == 0


@pytest.mark.parametrize("surface", ["leaf", "kind", "parent", "resource-file", "resource-dir"])
def test_round5_native_absence_cycles_and_permissions(tmp_path, monkeypatch, surface):
    import errno
    from specify_cli.workflows import _import_package, _drop_modules

    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "directory").mkdir()
    (tmp_path / "directory/file").write_text("content")
    name = "_round5_controls"
    with selected(tmp_path) as source:
        module = _import_package(name, tmp_path, _source=source)
        try:
            for wrapper in (FileNotFoundError, PermissionError):
                error = wrapper(errno.ENOENT if wrapper is FileNotFoundError else errno.EACCES, "ordinary failure")
                middle = RuntimeError("cycle without exhaustion")
                error.__cause__ = middle
                middle.__context__ = error
                operation = "source_child" if surface == "parent" else "source_mode"
                target = tmp_path / "directory"
                with monkeypatch.context() as patch:
                    hits, opened, closed = _round5_inject(patch, target, operation, error)
                    def classify():
                        if surface == "leaf":
                            return source.leaf_kind("directory")
                        if surface == "kind":
                            return source.kind("directory")
                        if surface == "parent":
                            return source.kind(("directory", "file"))
                        resource = resources.files(module) / "directory"
                        return resource.is_file() if surface == "resource-file" else resource.is_dir()
                    if wrapper is FileNotFoundError:
                        assert classify() is (False if surface.startswith("resource") else None)
                    else:
                        with pytest.raises(PermissionError) as caught:
                            classify()
                        assert caught.value is error
                    assert hits == [(operation, target.name)]
                    assert len(opened) == len(closed)
                    assert source._shared.refs == 1
            assert source.kind(()) == "directory"
        finally:
            _drop_modules({name})


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number,chain", _ROUND5_CHAINS)
@pytest.mark.parametrize("surface", ["file-mode", "directory-mode", "parent-child", "not-directory-mode", "not-directory-child"])
def test_round5_real_import_resources_failure_and_recovery(tmp_path, monkeypatch, kind, number, chain, surface):
    from specify_cli.workflows._source_import import _finder
    from specify_cli.workflows.expressions.filters import FILTER_TABLE
    from specify_cli.workflows import STEP_REGISTRY

    package = _round3_package(tmp_path, kind, "native_resources")
    # Exercise regular and namespace package imports before lazy resource use.
    (package / "regular").mkdir()
    (package / "regular/__init__.py").write_text("from .namespace.value import VALUE\n")
    (package / "regular/namespace").mkdir()
    (package / "regular/namespace/value.py").write_text("VALUE = 'ready'\n")
    init = package / "__init__.py"
    init.write_text("from .regular import VALUE\n" + init.read_text())
    (package / "data").mkdir()
    (package / "data/asset").write_text("nested resource")
    loader, unload = _round4_loader(kind)
    unload()
    before = set(_finder.namespaces)
    namespace = None
    try:
        with selected(tmp_path) as source:
            assert loader(tmp_path, _source=source) == ["owned_value"]
            assert source._shared.refs == 1
        names = set(_finder.namespaces) - before
        assert len(names) == 1
        name = names.pop()
        module = sys.modules[name]
        assert module.VALUE == "ready"
        assert name + ".regular.namespace.value" in sys.modules
        namespace = _finder.namespaces[name]
        root = resources.files(module)
        refs = {key: directory._shared.refs for key, directory in namespace.dirs.items()}
        target = package / ("data" if surface in {"directory-mode", "parent-child", "not-directory-child"} else "asset")
        resource = root / ("data/asset" if surface.endswith("child") else target.name)
        operation = "source_child" if surface.endswith("child") else "source_mode"
        error = _round5_error(number, chain, NotADirectoryError if surface.startswith("not-directory") else FileNotFoundError)
        cause, context = error.__cause__, error.__context__
        with monkeypatch.context() as patch:
            hits, opened, closed = _round5_inject(patch, target, operation, error)
            try:
                for predicate in (resource.is_file, resource.is_dir):
                    with pytest.raises(OSError) as caught:
                        predicate()
                    assert caught.value is error
                    assert (error.__cause__, error.__context__) == (cause, context)
            finally:
                assert hits  # Also required for the RED missing-exception result.
                assert len(opened) == len(closed)
                assert {key: directory._shared.refs for key, directory in namespace.dirs.items()} == refs
        assert len(hits) == 2
        assert (root / "asset").is_file()
        assert (root / "data").is_dir()
        for missing in (root / "missing", root / "missing/leaf", root / "asset/leaf"):
            assert not missing.is_file()
            assert not missing.is_dir()
            with pytest.raises((FileNotFoundError, NotADirectoryError)):
                missing.read_bytes()
        if kind == "steps":
            assert STEP_REGISTRY["owned_value"].execute({}, None).output == {"value": "selected-resource"}
        else:
            assert FILTER_TABLE["owned_value"].function(None) == "selected-resource"
        assert (root / "data/asset").read_text() == "nested resource"
    finally:
        owners = [directory._shared for directory in namespace.dirs.values()] if namespace else []
        unload()
        assert all(owner.refs == 0 for owner in owners)
        assert set(_finder.namespaces) == before
        if namespace:
            assert namespace.closed
            assert not any(key == name or key.startswith(name + ".") for key in sys.modules)
        assert "owned_value" not in (STEP_REGISTRY if kind == "steps" else FILTER_TABLE)


@pytest.mark.parametrize("kind", ["steps", "functions"])
@pytest.mark.parametrize("number,chain", _ROUND5_CHAINS)
@pytest.mark.parametrize("where", ["regular-init", "namespace-module", "namespace-child"])
def test_round5_native_relative_import_failure(tmp_path, monkeypatch, kind, number, chain, where):
    from specify_cli.workflows import _descriptor_exhausted, STEP_REGISTRY
    from specify_cli.workflows._source_import import _finder
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli.workflows.expressions.filters import FILTER_TABLE

    package = _round3_package(tmp_path, kind, "native_import", code="from .regular.namespace.value import VALUE\n")
    (package / "regular/namespace").mkdir(parents=True)
    (package / "regular/__init__.py").write_text("")
    (package / "regular/namespace/value.py").write_text("VALUE = 'ready'\n")
    target = package / {"regular-init": "regular/__init__.py", "namespace-module": "regular/namespace/value.py",
                        "namespace-child": "regular/namespace"}[where]
    operation = "source_child" if where.endswith("child") else "source_mode"
    error = _round5_error(number, chain)
    loader, unload = _round4_loader(kind)
    unload()
    namespaces = set(_finder.namespaces)
    modules = set(sys.modules)
    detached = []
    detach = SourceDir.detach

    def record_detach(reader):
        result = detach(reader)
        detached.append(result._shared)
        return result

    try:
        with selected(tmp_path) as source, monkeypatch.context() as patch:
            hits, opened, closed = _round5_inject(patch, target, operation, error)
            patch.setattr(SourceDir, "detach", record_detach)
            try:
                with pytest.raises((OSError, ImportError)) as caught:
                    loader(tmp_path, _source=source)
                assert _descriptor_exhausted(caught.value)
                current = caught.value
                # The finder's existing ImportError wrapper may intervene.
                while current is not error:
                    current = current.__cause__
                    assert current is not None
            finally:
                assert hits == [(operation, target.name)]
                assert source._shared.refs == 1
                assert len(opened) == len(closed) and set(opened) == set(closed)
                assert detached and all(shared.refs == 0 for shared in detached)
                assert set(_finder.namespaces) == namespaces
                assert not any(name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_")) for name in set(sys.modules) - modules)
                assert "owned_value" not in (STEP_REGISTRY if kind == "steps" else FILTER_TABLE)
    finally:
        unload()


def _round6_graph(error):
    """Snapshot both exception edges by identity, including suppressed cycles."""
    graph, pending = {}, [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in graph:
            continue
        graph[id(current)] = (
            type(current).__name__, getattr(current, "errno", None),
            id(current.__cause__), id(current.__context__), current.__suppress_context__,
        )
        pending.extend((current.__cause__, current.__context__))
    return graph


def _round6_inspection_package(tmp_path, monkeypatch, kind, stage, chain, surface, wrapper, valid):
    """Install real plugin code; the sink observes errors before failed-module cleanup."""
    import textwrap
    import types

    package = _round3_package(tmp_path, kind, "inspection")
    nested = package / "regular/namespace"
    nested.mkdir(parents=True)
    (package / "regular/__init__.py").write_text("", encoding="utf-8")
    (nested / "asset").write_text("selected-resource", encoding="utf-8")
    (nested / "data").mkdir()
    (nested / "data/asset").write_text("nested-resource", encoding="utf-8")
    resource = "data/asset" if surface == "ancestor" else "data" if surface == "directory" else "asset"
    predicate = "is_dir" if surface == "directory" else "is_file"
    events = {"reached": []}
    sink = types.ModuleType("_speckit_inspection_events")
    sink.events = events

    def capture(error):
        events["error"], events["graph"] = error, _round6_graph(error)

    events["capture"] = capture
    monkeypatch.setitem(sys.modules, sink.__name__, sink)
    (nested / "probe.py").write_text(textwrap.dedent(f'''\
        from importlib import resources
        from _speckit_inspection_events import events
        from specify_cli.workflows.function import WorkflowFunctionError

        def read():
            return resources.files(__package__).joinpath("asset").read_text()

        def probe(stage):
            events["reached"].append(stage)
            root = resources.files(__package__)
            events["resource"] = root
            events["owners"] = [directory._shared for directory in root.namespace.dirs.values()]
            events["origin"] = __file__
            try:
                try:
                    getattr(root.joinpath({resource!r}), {predicate!r})()
                    if {chain!r} == "plain":
                        raise TypeError("ordinary class error")
                    if {chain!r} == "ordinary-cycle":
                        error = TypeError("ordinary cycle")
                        error.__cause__ = error
                        raise error
                    return "owned_value"
                except OSError as native:
                    if {wrapper!r} in ("native", "missing"):
                        raise
                    error = {wrapper if wrapper not in ('native', 'missing') else 'TypeError'}("resource lookup wrapper")
                    if {chain!r} == "cause":
                        raise error from native
                    if {chain!r} == "context":
                        raise error
                    if {chain!r} == "suppressed":
                        raise error from None
                    if {chain!r} == "both":
                        raise error from LookupError("unrelated cause")
                    middle = ValueError("middle")
                    middle.__context__ = native
                    middle.__cause__ = error if {chain!r} == "cycle" else LookupError("unrelated middle cause")
                    raise error from middle
            except Exception as error:
                events["capture"](error)
                raise
        '''), encoding="utf-8")
    common = "from .regular.namespace.probe import probe, read\n"
    if kind == "functions":
        # The manifest from _round3_package names the missing 'value' export.
        code = common + "def __getattr__(name):\n    if name == 'value':\n        probe('export')\n        return lambda v: read()\n    raise AttributeError(name)\n"
    else:
        code = common + textwrap.dedent(f'''\
            from abc import ABCMeta
            from specify_cli.workflows.base import StepBase, StepResult

            class LookupMeta(ABCMeta):
                def __getattribute__(cls, name):
                    if name == "type_key" and {stage!r} == "class":
                        return probe("class")
                    return super().__getattribute__(name)

            class Key:
                def __eq__(self, other):
                    return probe("comparison") == other

            class ABroken(StepBase, metaclass=LookupMeta):
                type_key = Key() if {stage!r} == "comparison" else "owned_value"
                def __init__(self):
                    if {stage!r} == "constructor":
                        probe("constructor")
                def __getattribute__(self, name):
                    if name == "type_key" and {stage!r} == "instance":
                        return probe("instance")
                    return super().__getattribute__(name)
                def execute(self, config, context):
                    return StepResult(output={{"value": read()}})
            ''')
        if stage == "module":
            code += "def __dir__():\n    return ['Lookup']\ndef __getattr__(name):\n    if name == 'Lookup':\n        probe('module')\n        return ABroken\n    raise AttributeError(name)\n"
        if valid:
            code += "class ZValid(StepBase):\n    type_key = 'owned_value'\n    def execute(self, config, context):\n        return StepResult(output={'value': read()})\n"
    (package / "__init__.py").write_text(code, encoding="utf-8")
    target = nested / ("data" if surface in {"ancestor", "directory"} else "asset")
    return events, target


def _round6_inspection(tmp_path, monkeypatch, *, kind="steps", number=24, chain="cause",
                       surface="file", stage="class", wrapper="TypeError", fatal=True, valid=False):
    """Exercise discovery, exact error identity, and namespace/reader unwinding."""
    import errno
    import json
    from specify_cli.workflows import STEP_REGISTRY
    from specify_cli.workflows._source_import import _finder
    from specify_cli.workflows.expressions.filters import FILTER_TABLE
    from specify_cli.workflows.function import WorkflowFunctionError

    events, target = _round6_inspection_package(tmp_path, monkeypatch, kind, stage, chain, surface, wrapper, valid)
    operation = "source_child" if surface == "ancestor" else "source_mode"
    lower = None
    if number is not None:
        lower = (OSError(number, "native lookup failure") if wrapper == "native" or not fatal else
                 _round5_error(number, "cause", NotADirectoryError if surface == "ancestor" else FileNotFoundError))
    expected_type = {"TypeError": TypeError, "RuntimeError": RuntimeError,
                     "WorkflowFunctionError": WorkflowFunctionError,
                     "native": OSError, "missing": OSError}[wrapper]
    loader, unload = _round4_loader(kind)
    registry = STEP_REGISTRY if kind == "steps" else FILTER_TABLE
    unload()
    namespaces, modules = set(_finder.namespaces), set(sys.modules)
    try:
        with selected(tmp_path) as source:
            with monkeypatch.context() as patch:
                hits, opened, closed = _round5_inject(patch, target, operation, lower) if lower else ([], [], [])
                try:
                    if fatal:
                        with pytest.raises(expected_type) as caught:
                            loader(tmp_path, _source=source)
                        assert caught.value is events["error"]
                    else:
                        assert loader(tmp_path, _source=source) == (["owned_value"] if valid else [])
                        if valid:
                            assert type(STEP_REGISTRY["owned_value"]).__name__ == "ZValid"
                            assert STEP_REGISTRY["owned_value"].execute({}, None).output == {"value": "selected-resource"}
                finally:
                    # These checks also execute on RED's DID NOT RAISE path.
                    assert events["reached"] == [stage]
                    assert hits == ([(operation, target.name)] if lower else [])
                    assert _round6_graph(events["error"]) == events["graph"]
                    if lower:
                        assert id(lower) in events["graph"]
                    if fatal:
                        assert any(node[1] in (errno.EMFILE, errno.ENFILE) for node in events["graph"].values())
                    assert source._shared.refs == 1
                    if not valid:
                        assert len(opened) == len(closed) and set(opened) == set(closed)
                        assert set(_finder.namespaces) == namespaces
                        assert not any(name.startswith(("_speckit_custom_step_", "_speckit_workflow_function_")) for name in set(sys.modules) - modules)
                        assert "owned_value" not in registry
                        assert events["resource"].namespace.closed
                        assert all(owner.refs == 0 for owner in events["owners"])
                    (tmp_path / "inspection-proof.json").write_text(json.dumps({
                        "graph": events["graph"], "reached": events["reached"], "native_hits": hits,
                        "origin": events["origin"], "source_refs": source._shared.refs,
                        "native_opened": len(opened), "native_closed": len(closed),
                        "namespace_closed": events["resource"].namespace.closed,
                    }, indent=2), encoding="utf-8")
    finally:
        unload()
        if "resource" in events:
            assert events["resource"].namespace.closed
            assert all(owner.refs == 0 for owner in events["owners"])
            assert len(opened) == len(closed) and set(opened) == set(closed)
        assert set(_finder.namespaces) == namespaces
        assert "owned_value" not in registry


@pytest.mark.skipif(os.name == "nt", reason="POSIX filesystem resource names")
@pytest.mark.parametrize("name", ["colon:data", "back\\slash"])
def test_round8_resource_native_traversal(tmp_path, name):
    from specify_cli.workflows import _import_package, _drop_modules
    from specify_cli.workflows._source_import import _finder

    (tmp_path / "__init__.py").write_text("")
    (tmp_path / name).mkdir()
    (tmp_path / name / name).write_text("native")
    namespace = "_round8_resource"
    try:
        with selected(tmp_path) as reader:
            module = _import_package(namespace, tmp_path, _source=reader)
        root = resources.files(module)
        directory = root / name
        assert directory.is_dir()
        assert name in {p.name for p in root.iterdir()}
        leaf = root.joinpath(name + "/" + name)
        assert leaf.is_file() and leaf.read_bytes() == b"native"
        assert leaf.read_text() == "native"
        with leaf.open() as stream:
            assert stream.read() == "native"
        assert module.__loader__.get_data(str(tmp_path / name / name)) == b"native"
        # A resource-populated cache must not grant module-name authority.
        with pytest.raises(ValueError):
            _finder.namespaces[namespace].directory((name,))
        old = tmp_path.with_name(tmp_path.name + "-retained")
        tmp_path.rename(old)
        tmp_path.mkdir()
        assert leaf.read_bytes() == b"native"
    finally:
        _drop_modules({namespace})
    with pytest.raises(ImportError, match="closed"):
        leaf.read_bytes()


@pytest.mark.parametrize("surface", ["overlay", "base"])
@pytest.mark.parametrize("entry", ["collect", "resolve"])
def test_round8_anchored_context(tmp_path, surface, entry):
    from specify_cli.workflows.overlay.layer_sources import (
        BaseWorkflowSource, ProjectOverlaySource, OverlayLoadError,
    )
    from specify_cli.workflows.overlay.resolver import WorkflowResolver
    from tests.workflows.subprocess_support import symlink_or_skip

    base = tmp_path / ".specify/workflows/demo/workflow.yml"
    base.parent.mkdir(parents=True)
    base.write_text("workflow: {id: demo}\nsteps: []\n")
    path = base if surface == "base" else tmp_path / ".specify/workflows/overlays/demo/test.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "target"
    target.write_text("id: test\nextends: demo\nedits: []\n")
    if path == base:
        base.unlink()
    symlink_or_skip(path, target)
    with selected(tmp_path) as reader:
        source = (BaseWorkflowSource if surface == "base" else ProjectOverlaySource)(tmp_path, _source=reader)
        resolver = WorkflowResolver(tmp_path, _source=reader)
        with pytest.raises(OverlayLoadError) as caught:
            source.collect("demo") if entry == "collect" else resolver.resolve("demo")
        assert caught.value.path == path
        assert isinstance(caught.value.__cause__, OSError)


@pytest.mark.parametrize("method", ["descend", "entries", "leaf_kind", "read_leaf_text", "read_text"])
@pytest.mark.parametrize("number", [23, 24])
@pytest.mark.parametrize("wrapper", ["direct", "missing", "permission", "cycle", "context", "subclass"])
def test_round8_anchored_exhaustion(tmp_path, monkeypatch, method, number, wrapper):
    from specify_cli.workflows._source_read import SourceDir
    from specify_cli.workflows.overlay.resolver import WorkflowResolver

    base = tmp_path / ".specify/workflows/demo/workflow.yml"
    base.parent.mkdir(parents=True)
    base.write_text("workflow: {id: demo}\nsteps: []\n")
    overlay = tmp_path / ".specify/workflows/overlays/demo/test.yml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text("id: test\nextends: demo\nenabled: false\nedits: []\n")
    fatal = OSError(number, "exhausted")
    error = fatal
    if wrapper != "direct":
        error = (FileNotFoundError if wrapper == "missing" else PermissionError)("wrapped")
        error.__cause__ = fatal
        error.__suppress_context__ = True
        if wrapper == "cycle":
            fatal.__context__ = error
    if wrapper == "context":
        error.__cause__ = None
        error.__context__ = fatal
    elif wrapper == "subclass":
        error = FileNotFoundError(number, "exhausted subclass")
    original = getattr(SourceDir, method)

    def fail(*args, **kwargs):
        raise error
    with selected(tmp_path) as reader:
        with monkeypatch.context() as patch:
            patch.setattr(SourceDir, method, fail)
            with pytest.raises(OSError) as caught:
                WorkflowResolver(tmp_path, _source=reader).resolve("demo")
            assert caught.value is error
        assert getattr(SourceDir, method) is original
        assert WorkflowResolver(tmp_path, _source=reader).resolve("demo").id == "demo"


@pytest.mark.parametrize("parts", [("",), (".",), ("./helpers.py",), ("assets/",),
                                  ("assets//./value",), ("", "assets/", ".", "value")])
def test_redesign_resource_join_matches_normal_package(tmp_path, parts):
    from specify_cli.workflows import _import_package, _drop_modules

    (tmp_path / "__init__.py").write_text("")
    (tmp_path / "helpers.py").write_text("VALUE = 1\n")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/value").write_bytes(b"selected")
    names = {"_redesign_normal", "_redesign_owned"}
    try:
        normal = _import_package("_redesign_normal", tmp_path)
        with selected(tmp_path) as source:
            owned = _import_package("_redesign_owned", tmp_path, _source=source)
            actual = resources.files(owned).joinpath(*parts)
            expected = resources.files(normal).joinpath(*parts)
            assert actual.is_dir() == expected.is_dir()
            assert actual.is_file() == expected.is_file()
            if expected.is_file():
                with actual.open("rb", buffering=0) as stream:
                    assert stream.read(4) == expected.read_bytes()[:4]
            else:
                assert sorted(p.name for p in actual.iterdir()) == sorted(p.name for p in expected.iterdir())
    finally:
        _drop_modules(names)


@pytest.mark.parametrize("expression", ["/asset", "//asset", "../asset", "assets/../asset", "a\x00b"])
def test_redesign_resource_join_rejects_unsafe(streaming_resource, expression):
    asset, _, _ = streaming_resource
    with pytest.raises(ValueError):
        asset.joinpath(expression)


@pytest.mark.parametrize("expression", [r"C:asset", r"C:\asset", r"\asset", r"\\host\share\asset", r"\\?\C:\asset", r"assets\..\asset"])
def test_redesign_windows_resource_join_model(streaming_resource, monkeypatch, expression):
    from specify_cli.workflows import _source_import

    asset, _, _ = streaming_resource
    # Grammar model only; native Windows traversal is separate acceptance.
    with monkeypatch.context() as patch:
        patch.setattr(_source_import.os, "name", "nt")
        with pytest.raises(ValueError):
            asset.joinpath(expression)
