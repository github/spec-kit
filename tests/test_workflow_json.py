"""Regression tests for strict, recursion-safe workflow JSON decoding (#5643)."""

from __future__ import annotations

import io
import json
import math
import sys
from unittest.mock import patch

import pytest

from specify_cli.workflows._json import safe_json_load, safe_json_loads
from specify_cli.workflows.base import StepContext, StepStatus
from specify_cli.workflows.engine import WorkflowEngine
from specify_cli.workflows.expressions import evaluate_expression
from specify_cli.workflows.step.github import _api as github_api
from specify_cli.workflows.step.shell import ShellStep


def _deeply_nested_json() -> str:
    depth = max(sys.getrecursionlimit() + 200, 10_000)
    return "[" * depth + "]" * depth


def test_from_json_filter_normalizes_recursion_error_to_value_error() -> None:
    ctx = StepContext(inputs={"payload": _deeply_nested_json()})
    with pytest.raises(ValueError, match="from_json: invalid JSON"):
        evaluate_expression("{{ inputs.payload | from_json }}", ctx)


def test_shell_step_output_format_json_handles_deeply_nested_stdout() -> None:
    step = ShellStep()
    result = step.execute(
        {
            "id": "deep_json",
            "run": f"{sys.executable} -c \"d = 10000; print('[' * d + ']' * d)\"",
            "output_format": "json",
        },
        StepContext(),
    )
    assert result.status == StepStatus.FAILED
    assert result.error is not None
    assert "not valid JSON" in result.error


def test_engine_list_runs_skips_deeply_nested_state_json(tmp_path) -> None:
    run_dir = tmp_path / ".specify" / "workflows" / "runs" / "20261215-bad"
    run_dir.mkdir(parents=True)
    (run_dir / "state.json").write_text(_deeply_nested_json(), encoding="utf-8")

    good_dir = tmp_path / ".specify" / "workflows" / "runs" / "20261215-good"
    good_dir.mkdir(parents=True)
    (good_dir / "state.json").write_text(
        json.dumps({"run_id": "20261215-good"}), encoding="utf-8"
    )

    engine = WorkflowEngine(project_root=tmp_path)
    runs = engine.list_runs()
    assert [r["run_id"] for r in runs] == ["20261215-good"]


def test_github_step_api_normalizes_deeply_nested_and_non_standard_json(
    tmp_path,
) -> None:
    with (
        patch(
            "specify_cli.workflows.step.github._run",
            return_value=_deeply_nested_json(),
        ),
        pytest.raises(ValueError, match="GitHub returned invalid JSON"),
    ):
        github_api(tmp_path, "repos/o/r/issues/1")

    with (
        patch("specify_cli.workflows.step.github._run", return_value='{"score": NaN}'),
        pytest.raises(ValueError, match="GitHub returned invalid JSON"),
    ):
        github_api(tmp_path, "repos/o/r/issues/1")


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_safe_json_helpers_reject_non_standard_constants(constant: str) -> None:
    payload = f'{{"v": {constant}}}'
    with pytest.raises(ValueError, match=f"Invalid JSON constant: {constant}"):
        safe_json_loads(payload)
    with pytest.raises(ValueError, match=f"Invalid JSON constant: {constant}"):
        safe_json_load(io.StringIO(payload))


def test_safe_json_helpers_normalize_recursion_error_with_label() -> None:
    deep = _deeply_nested_json()
    with pytest.raises(ValueError, match="Invalid run state: nested too deeply"):
        safe_json_loads(deep, label="run state")
    with pytest.raises(ValueError, match="Invalid run state: nested too deeply"):
        safe_json_load(io.StringIO(deep), label="run state")


def test_safe_json_helpers_forward_object_pairs_hook() -> None:
    seen: list[tuple[str, object]] = []

    def hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        seen.extend(pairs)
        return dict(pairs)

    assert safe_json_loads('{"a": 1}', object_pairs_hook=hook) == {"a": 1}
    assert safe_json_load(io.StringIO('{"b": 2}'), object_pairs_hook=hook) == {"b": 2}
    assert seen == [("a", 1), ("b", 2)]


def test_safe_json_helpers_allow_constants_when_strict_constants_false() -> None:
    parsed = safe_json_loads('{"v": NaN}', strict_constants=False)
    assert math.isnan(parsed["v"])
    streamed = safe_json_load(io.StringIO('{"v": Infinity}'), strict_constants=False)
    assert math.isinf(streamed["v"])
    with pytest.raises(ValueError, match="nested too deeply"):
        safe_json_loads(_deeply_nested_json(), strict_constants=False)
