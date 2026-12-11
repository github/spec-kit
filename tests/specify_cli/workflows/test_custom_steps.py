"""Runtime freshness tests for project-local custom workflow steps."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.workflows.test_source_read import _ROUND5_CHAINS, _ROUND5_DISCOVERY, _round5_loader_failure

from specify_cli.workflows import STEP_REGISTRY, load_custom_steps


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


def test_round2_step_root_file_is_absent(tmp_path):
    from tests.workflows.subprocess_support import selected

    root = tmp_path / ".specify/workflows"
    root.mkdir(parents=True)
    (root / "steps").write_text("not a directory")
    assert load_custom_steps(tmp_path) == []
    with selected(tmp_path) as source:
        assert load_custom_steps(tmp_path, _source=source) == []


def test_round3_duplicate_step_key_does_not_import(tmp_path):
    from specify_cli.workflows import _unload_custom_steps
    from tests.workflows.subprocess_support import selected

    _write_step(tmp_path, "valid")
    package = tmp_path / ".specify/workflows/steps/duplicate"
    package.mkdir()
    (package / "step.yml").write_text("step: {type_key: gate}\n")
    marker = tmp_path / "duplicate-imported"
    (package / "__init__.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    try:
        with selected(tmp_path) as source:
            assert load_custom_steps(tmp_path, _source=source) == ["custom"]
            assert not marker.exists()
    finally:
        _unload_custom_steps()

@pytest.mark.parametrize("number,chain", _ROUND5_CHAINS)
@pytest.mark.parametrize("where", _ROUND5_DISCOVERY)
def test_round5_native_step_discovery(tmp_path, monkeypatch, where, number, chain):
    _round5_loader_failure(tmp_path, monkeypatch, "steps", where, number, chain)


@pytest.mark.parametrize("number", [23, 24], ids=["ENFILE", "EMFILE"])
@pytest.mark.parametrize("chain,surface", [
    ("cause", "file"), ("context", "directory"), ("suppressed", "ancestor"),
    ("both", "file"), ("mixed", "directory"), ("cycle", "ancestor"),
])
def test_round6_class_lookup_exhaustion(tmp_path, monkeypatch, number, chain, surface):
    from tests.workflows.test_source_read import _round6_inspection

    _round6_inspection(tmp_path, monkeypatch, number=number, chain=chain, surface=surface)


@pytest.mark.parametrize("number", [23, 24], ids=["ENFILE", "EMFILE"])
@pytest.mark.parametrize("stage", ["comparison", "module", "constructor", "instance"])
def test_round6_inspection_boundaries(tmp_path, monkeypatch, number, stage):
    from tests.workflows.test_source_read import _round6_inspection

    _round6_inspection(tmp_path, monkeypatch, number=number, stage=stage)


@pytest.mark.parametrize("number", [23, 24], ids=["ENFILE", "EMFILE"])
@pytest.mark.parametrize("wrapper", ["native", "missing", "RuntimeError"])
def test_round6_alternative_lookup_errors(tmp_path, monkeypatch, number, wrapper):
    from tests.workflows.test_source_read import _round6_inspection

    _round6_inspection(tmp_path, monkeypatch, number=number, wrapper=wrapper)


@pytest.mark.parametrize("valid", [False, True], ids=["only-broken", "later-valid"])
@pytest.mark.parametrize("number,chain", [(None, "plain"), (13, "cause"), (1, "suppressed"), (None, "ordinary-cycle")])
def test_round6_ordinary_typeerror_skips_class(tmp_path, monkeypatch, valid, number, chain):
    from tests.workflows.test_source_read import _round6_inspection

    _round6_inspection(tmp_path, monkeypatch, number=number, chain=chain, fatal=False, valid=valid)
