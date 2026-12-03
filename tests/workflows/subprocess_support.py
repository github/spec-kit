"""Shared helpers for isolated workflow regression suites."""

from contextlib import contextmanager
import errno
import pytest

from tests.workflows.test_composition_execution import call, definition, install

def isolated(root, target="child", **fields):
    return call(
        target, execution={"mode": "subprocess", "project_root": str(root)}, **fields
    )


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except NotImplementedError as exc:
        pytest.skip(f"Host cannot create symlinks: {exc}")
    except OSError as exc:
        if exc.errno in {
            errno.EPERM,
            errno.ENOSYS,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
        } or getattr(exc, "winerror", None) in {50, 1314}:
            pytest.skip(f"Host cannot create symlinks: {exc}")
        raise



def lifecycle_gate():
    return {
        "id": "gate",
        "type": "gate",
        "message": "Review",
        "verdict_input": "verdict",
    }


def lifecycle_child(source):
    install(
        source,
        definition(
            "child",
            [
                {"id": "before", "type": "boundary-probe", "effect": "before"},
                lifecycle_gate(),
                {"id": "after", "type": "boundary-probe", "effect": "after"},
            ],
            inputs={"verdict": {"type": "string", "default": ""}},
        ),
    )


def run_artifacts(state):
    return {p.name: p.read_bytes() for p in state.runs_dir.iterdir() if p.is_file()}


@contextmanager
def selected(path):
    from specify_cli.workflows.composition import RootLeases
    from specify_cli.workflows._source_read import SourceDir

    with RootLeases() as owners:
        lease = owners.acquire(str(path))
        try:
            with SourceDir.from_lease(lease) as reader:
                yield reader
        finally:
            lease.close()
    assert not owners.entries
