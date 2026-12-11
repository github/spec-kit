"""Imports and anchored resource reads for explicitly owned synthetic names."""

from __future__ import annotations

from contextlib import contextmanager
import importlib.abc
import importlib.machinery
import importlib.resources
import importlib.util
import os
from pathlib import Path
import sys
import threading
import tokenize
import io

from ._source_read import _descriptor_exhausted, components, filesystem_components


class _Namespace:
    def __init__(self, name, source):
        self.name = name
        self.path = source.path
        self.dirs = {(): source.detach()}
        self.lock = threading.RLock()
        self.closed = False

    def directory(self, parts, *, filesystem=False):
        parts = (filesystem_components if filesystem else components)(parts)
        with self.lock:
            if self.closed:
                raise ImportError("Source namespace is closed")
            prefix = ()
            for name in parts:
                child = (*prefix, name)
                if child not in self.dirs:
                    self.dirs[child] = (
                        self.dirs[prefix].child(name, filesystem=True)
                        if filesystem
                        else self.dirs[prefix].child(name)
                    )
                prefix = child
            return self.dirs[parts].fork()

    def close(self):
        with self.lock:
            self.closed = True
            for directory in reversed(list(self.dirs.values())):
                directory.close()
            self.dirs.clear()


class Resource(importlib.resources.abc.Traversable):
    def __init__(self, namespace, parts=()):
        self.namespace, self.parts = namespace, filesystem_components(parts)

    @property
    def name(self):
        return self.parts[-1] if self.parts else self.namespace.path.name

    @property
    def path(self):
        return self.namespace.path.joinpath(*self.parts)

    def __fspath__(self):
        return os.fspath(self.path)

    def _kind(self):
        try:
            if not self.parts:
                with self.namespace.directory((), filesystem=True) as directory:
                    return directory.kind()
            with self.namespace.directory(
                self.parts[:-1], filesystem=True
            ) as directory:
                return directory.leaf_kind(self.parts[-1])
        except (FileNotFoundError, NotADirectoryError) as exc:
            if _descriptor_exhausted(exc):
                raise
            return None

    def is_dir(self):
        return self._kind() == "directory"

    def is_file(self):
        return self._kind() == "file"

    def iterdir(self):
        with self.namespace.directory(self.parts, filesystem=True) as directory:
            names = directory.entries()
        return iter(self.joinpath(name) for name in names)

    def joinpath(self, *descendants):
        parts = self.parts
        for descendant in descendants:
            expression = str(descendant)
            if os.name == "nt":
                # Traversable accepts both native Windows separators. Reject
                # rooted/drive/device expressions before dropping empty parts.
                expression = expression.replace("\\", "/")
                if ":" in expression:
                    raise ValueError(f"Invalid resource join: {descendant!r}")
            if expression.startswith("/") or "\x00" in expression:
                raise ValueError(f"Invalid resource join: {descendant!r}")
            segments = expression.split("/")
            if ".." in segments:
                raise ValueError(f"Invalid resource join: {descendant!r}")
            parts += filesystem_components(p for p in segments if p not in {"", "."})
        return Resource(self.namespace, parts)

    def open(self, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            # Explicit writes retain trusted logical-path semantics.
            return self.path.open(mode, *args, **kwargs)
        if mode not in {"r", "rt", "rb"}:
            raise ValueError(f"Invalid resource read mode: {mode!r}")
        if not self.parts:
            raise IsADirectoryError(self.path)
        stream = None
        try:
            with self.namespace.directory(self.parts[:-1], filesystem=True) as directory:
                stream = directory.open(self.parts[-1], mode, *args, filesystem=True, **kwargs)
            return stream
        except BaseException:
            if stream is not None:
                stream.close()
            raise

    def write_bytes(self, data):
        return self.path.write_bytes(data)

    def write_text(self, data, encoding=None, errors=None, newline=None):
        return self.path.write_text(
            data, encoding=encoding, errors=errors, newline=newline
        )


@importlib.resources.as_file.register(Resource)
@contextmanager
def _logical_resource_path(resource):
    """Path-returning APIs intentionally leave the anchored-read boundary."""
    yield resource.path


class _Resources(importlib.resources.abc.TraversableResources):
    def __init__(self, namespace, parts):
        self.namespace, self.parts = namespace, parts

    def files(self):
        return Resource(self.namespace, self.parts)

    def resource_path(self, resource):
        path = self.files().joinpath(resource).path
        if not path.is_file():
            raise FileNotFoundError(path)
        return str(path)


class _Loader(importlib.abc.Loader):
    def __init__(self, namespace, parts, filename, package, fullname):
        self.namespace, self.parts = namespace, parts
        self.filename, self.package = filename, package
        self.fullname = fullname

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        code = self.get_code(module.__spec__.name)
        if code is not None:
            exec(code, module.__dict__)

    def _check_name(self, fullname):
        if fullname != self.fullname:
            raise ImportError(f"Loader for {self.fullname!r} cannot load {fullname!r}")
        if self.namespace.closed:
            raise ImportError("Source namespace is closed")

    def _source_bytes(self, fullname):
        self._check_name(fullname)
        with self.namespace.directory(self.parts) as directory:
            return directory.read_bytes(self.filename) if self.filename is not None else None

    def get_code(self, fullname):
        source = self._source_bytes(fullname)
        return (
            compile(source, self.get_filename(fullname), "exec", dont_inherit=True)
            if source is not None else None
        )

    def get_source(self, fullname):
        source = self._source_bytes(fullname)
        if source is None:
            return None
        encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
        return source.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")

    def get_filename(self, fullname):
        self._check_name(fullname)
        return str(self.namespace.path.joinpath(
            *self.parts, *((self.filename,) if self.filename is not None else ())
        ))

    def is_package(self, fullname):
        self._check_name(fullname)
        return self.package

    def get_data(self, path):
        parts = Path(path).relative_to(self.namespace.path).parts
        filesystem_components(parts)
        with self.namespace.directory(parts[:-1], filesystem=True) as directory:
            return directory.read_bytes(parts[-1], filesystem=True)

    def get_resource_reader(self, fullname):
        return _Resources(self.namespace, self.parts) if self.package else None


class _NativeLoader(importlib.machinery.ExtensionFileLoader):
    """Standard OS loading; only framework resource reads remain anchored."""

    def __init__(self, fullname, path, namespace, parts, package):
        super().__init__(fullname, path)
        self.namespace, self.parts, self.package = namespace, parts, package

    get_data = _Loader.get_data
    get_resource_reader = _Loader.get_resource_reader


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self):
        self.lock = threading.RLock()
        self.namespaces = {}

    def find_spec(self, fullname, path=None, target=None):
        root = fullname.split(".", 1)[0]
        with self.lock:
            namespace = self.namespaces.get(root)
        if namespace is None:
            return None
        parts = tuple(fullname.split(".")[1:])
        try:
            native = False
            if not parts:
                package, directory_parts, filename = True, (), "__init__.py"
            else:
                suffixes = importlib.machinery.EXTENSION_SUFFIXES
                filename = None
                with namespace.directory(parts[:-1]) as directory:
                    is_directory = directory.kind(parts[-1]) == "directory"
                    if is_directory:
                        with namespace.directory(parts) as child:
                            for suffix in [*suffixes, ".py"]:
                                candidate = "__init__" + suffix
                                if child.kind(candidate) == "file":
                                    package, directory_parts, filename = (
                                        True,
                                        parts,
                                        candidate,
                                    )
                                    native = suffix != ".py"
                                    break
                    if filename is None:
                        for suffix in [*suffixes, ".py"]:
                            candidate = parts[-1] + suffix
                            if directory.kind(candidate) == "file":
                                package, directory_parts, filename = (
                                    False,
                                    parts[:-1],
                                    candidate,
                                )
                                native = suffix != ".py"
                                break
                    if filename is None:
                        if is_directory:
                            package, directory_parts = True, parts
                        else:
                            raise ModuleNotFoundError(
                                f"No anchored source for {fullname!r}", name=fullname
                            )
            if native:
                loader = _NativeLoader(
                    fullname,
                    str(namespace.path.joinpath(*directory_parts, filename)),
                    namespace,
                    directory_parts,
                    package,
                )
            else:
                loader = _Loader(namespace, directory_parts, filename, package, fullname)
            spec = importlib.util.spec_from_loader(fullname, loader, is_package=package)
            if filename is not None:
                spec.origin = str(namespace.path.joinpath(*directory_parts, filename))
                spec.has_location = True
            else:
                spec.origin = None
                spec.has_location = False
            if package:
                spec.submodule_search_locations = [
                    str(namespace.path.joinpath(*directory_parts))
                ]
            return spec
        except (OSError, ValueError) as exc:
            raise ImportError(
                f"Cannot load anchored source {fullname!r}: {exc}"
            ) from exc


_finder = _Finder()


def import_package(name, source):
    namespace = _Namespace(name, source)
    with _finder.lock:
        if name in _finder.namespaces:
            namespace.close()
            raise ImportError(f"Source namespace already owned: {name}")
        _finder.namespaces[name] = namespace
        if _finder not in sys.meta_path:
            sys.meta_path.insert(0, _finder)
    try:
        return __import__(name)
    except BaseException:
        from . import _drop_modules

        _drop_modules({name})
        raise


def drop_namespace(name):
    with _finder.lock:
        namespace = _finder.namespaces.pop(name, None)
        if not _finder.namespaces and _finder in sys.meta_path:
            sys.meta_path.remove(_finder)
    if namespace is not None:
        namespace.close()
