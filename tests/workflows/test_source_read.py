"""Retained source selection, owned imports and explicit logical-path escapes."""

import importlib
import importlib.resources as resources
import os
import sys

import pytest


from tests.workflows.subprocess_support import selected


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
        with pytest.raises(ValueError):
            resource / "bad:name"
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
