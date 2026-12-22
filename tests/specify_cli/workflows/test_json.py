"""Regression tests for strict, recursion-safe workflow JSON decoding (#5643)."""

from __future__ import annotations

import io
import json
import math
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Self
from unittest.mock import patch

import pytest

from specify_cli.workflows._catalog_cache import read_cache_json, write_cache_json
from specify_cli.workflows._json import safe_json_load, safe_json_loads
from specify_cli.workflows.base import StepContext, StepStatus
from specify_cli.workflows.catalog._domain import (
    WorkflowCatalog,
    WorkflowCatalogEntry,
    WorkflowCatalogError,
    WorkflowRegistry,
)
from specify_cli.workflows.engine import WorkflowEngine
from specify_cli.workflows.expressions import evaluate_expression
from specify_cli.workflows.step.catalog._domain import (
    StepCatalog,
    StepCatalogEntry,
    StepCatalogError,
    StepRegistry,
)
from specify_cli.workflows.step.github import _api as github_api
from specify_cli.workflows.step.shell import ShellStep


class _FakeHTTPResponse:
    def __init__(self, payload: bytes, url: str) -> None:
        self._payload = payload
        self._url = url
        self._offset = 0

    def geturl(self) -> str:
        return self._url

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._payload[self._offset :]
            self._offset = len(self._payload)
            return chunk
        chunk = self._payload[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_from_json_filter_normalizes_recursion_error_to_value_error() -> None:
    ctx = StepContext(inputs={"payload": "[]"})
    with (
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(ValueError, match="from_json: invalid JSON"),
    ):
        evaluate_expression("{{ inputs.payload | from_json }}", ctx)


def test_shell_step_output_format_json_handles_recursion_error() -> None:
    step = ShellStep()
    cmd = (
        subprocess.list2cmdline([sys.executable, "-c", "print([])"])
        if os.name == "nt"
        else shlex.join([sys.executable, "-c", "print([])"])
    )
    with patch(
        "specify_cli.workflows._json.json.loads",
        side_effect=RecursionError("too deep"),
    ):
        result = step.execute(
            {
                "id": "deep_json",
                "run": cmd,
                "output_format": "json",
            },
            StepContext(),
        )
    assert result.status == StepStatus.FAILED
    assert result.error is not None
    assert "not valid JSON" in result.error


def test_engine_list_runs_skips_deeply_nested_state_json(tmp_path: Path) -> None:
    bad_dir = tmp_path / ".specify" / "workflows" / "runs" / "20261215-bad"
    bad_dir.mkdir(parents=True)
    bad_file = bad_dir / "state.json"
    bad_file.write_text('{"run_id": "20261215-bad"}', encoding="utf-8")

    good_dir = tmp_path / ".specify" / "workflows" / "runs" / "20261215-good"
    good_dir.mkdir(parents=True)
    (good_dir / "state.json").write_text(
        json.dumps({"run_id": "20261215-good"}), encoding="utf-8"
    )

    original_loads = json.loads

    def parse_json(raw: str, **kwargs: object) -> object:
        if "20261215-bad" in raw:
            raise RecursionError("too deep")
        return original_loads(raw, **kwargs)

    with patch("specify_cli.workflows._json.json.loads", side_effect=parse_json):
        engine = WorkflowEngine(project_root=tmp_path)
        runs = engine.list_runs()
    assert [r["run_id"] for r in runs] == ["20261215-good"]


def test_github_step_api_normalizes_recursion_error_and_non_standard_json(
    tmp_path: Path,
) -> None:
    with (
        patch("specify_cli.workflows.step.github._run", return_value="[]"),
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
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
    with (
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(ValueError, match="Invalid run state: nested too deeply"),
    ):
        safe_json_loads("[]", label="run state")

    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(ValueError, match="Invalid run state: nested too deeply"),
    ):
        safe_json_load(io.StringIO("[]"), label="run state")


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
    with (
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(ValueError, match="nested too deeply"),
    ):
        safe_json_loads("[]", strict_constants=False)


def test_package_registry_round_trips_persisted_nan_and_recovers_value_errors(
    tmp_path: Path,
) -> None:
    registry = StepRegistry(tmp_path)
    registry.add("demo-step", {"version": "1.0.0", "score": float("nan")})

    reloaded = StepRegistry(tmp_path)
    record = reloaded.get("demo-step")
    assert record is not None
    assert math.isnan(record["score"])

    with patch(
        "specify_cli.workflows._json.json.load",
        side_effect=RecursionError("too deep"),
    ):
        recovered = StepRegistry(tmp_path)
    assert recovered.list() == {}

    # Oversized JSON integers raise plain ValueError (not JSONDecodeError);
    # registry construction must still fall back to the default registry.
    registry.registry_path.write_text(
        f'{{"schema_version": "1.0", "steps": {{"big": {"9" * 5000}}}}}',
        encoding="utf-8",
    )
    recovered_int = StepRegistry(tmp_path)
    assert recovered_int.list() == {}


def test_workflow_registry_round_trips_persisted_nan_and_rejects_nesting_error(
    tmp_path: Path,
) -> None:
    registry = WorkflowRegistry(tmp_path)
    registry.add("demo-wf", {"version": "1.0.0", "description": float("nan")})

    reloaded = WorkflowRegistry(tmp_path)
    record = reloaded.get("demo-wf")
    assert record is not None
    assert math.isnan(record["description"])

    class _ReadFiles:
        def read_text(self, path: Path) -> str:
            return path.read_text(encoding="utf-8")

    reloaded_via_reader = WorkflowRegistry(tmp_path, read_files=_ReadFiles())
    reader_record = reloaded_via_reader.get("demo-wf")
    assert reader_record is not None
    assert math.isnan(reader_record["description"])

    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(OSError, match="corrupted"),
    ):
        WorkflowRegistry(tmp_path)


def test_catalog_cache_round_trips_persisted_infinity(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "catalog.json"
    write_cache_json(tmp_path, cache_file, {"metric": float("inf")})
    loaded = read_cache_json(tmp_path, cache_file)
    assert math.isinf(loaded["metric"])


def test_workflow_catalog_cache_recovery_and_remote_decode(
    tmp_path: Path,
) -> None:
    catalog = WorkflowCatalog(tmp_path)
    url = "https://example.com/workflow-catalog.json"
    entry = WorkflowCatalogEntry(url=url, name="test", priority=1, install_allowed=True)
    cache_file, meta_file = catalog._get_cache_paths(url)
    write_cache_json(tmp_path, meta_file, {"fetched_at": time.time()})
    write_cache_json(tmp_path, cache_file, {"workflows": {"cached": {}}})

    original_load = json.load

    def load_with_cache_recursion(stream: object, **kwargs: object) -> object:
        result = original_load(stream, **kwargs)
        if isinstance(result, dict) and "workflows" in result:
            raise RecursionError("too deep")
        return result

    # 1. Invalid fresh cache falls back to remote fetch.
    fresh_payload = json.dumps({"workflows": {"remote": {"version": "1.0.0"}}}).encode()
    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=load_with_cache_recursion,
        ),
        patch(
            "specify_cli.authentication.http.open_url",
            return_value=_FakeHTTPResponse(fresh_payload, url),
        ),
    ):
        fetched = catalog._fetch_single_catalog(entry)
    assert "remote" in fetched["workflows"]

    # 2. Stale-cache read failure propagates WorkflowCatalogError when remote fails.
    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=load_with_cache_recursion,
        ),
        patch(
            "specify_cli.authentication.http.open_url",
            side_effect=OSError("offline"),
        ),
        pytest.raises(WorkflowCatalogError, match="Failed to fetch catalog"),
    ):
        catalog._fetch_single_catalog(entry, force_refresh=True)

    # 3. Remote catalog preserves permissive constant decoding while normalizing RecursionError.
    cache_file.unlink()
    with patch(
        "specify_cli.authentication.http.open_url",
        return_value=_FakeHTTPResponse(b'{"workflows": {"meta": {"score": NaN}}}', url),
    ):
        permissive = catalog._fetch_single_catalog(entry, force_refresh=True)
    assert math.isnan(permissive["workflows"]["meta"]["score"])

    cache_file.unlink(missing_ok=True)
    with (
        patch(
            "specify_cli.authentication.http.open_url",
            return_value=_FakeHTTPResponse(b'{"workflows": {}}', url),
        ),
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(WorkflowCatalogError, match="nested too deeply"),
    ):
        catalog._fetch_single_catalog(entry, force_refresh=True)


def test_step_catalog_cache_recovery_and_remote_decode(tmp_path: Path) -> None:
    catalog = StepCatalog(tmp_path)
    url = "https://example.com/step-catalog.json"
    entry = StepCatalogEntry(url=url, name="test", priority=1, install_allowed=True)
    cache_file, meta_file = catalog._get_cache_paths(url)
    write_cache_json(tmp_path, meta_file, {"fetched_at": time.time()})
    write_cache_json(tmp_path, cache_file, {"steps": {"cached": {}}})

    original_load = json.load

    def load_with_cache_recursion(stream: object, **kwargs: object) -> object:
        result = original_load(stream, **kwargs)
        if isinstance(result, dict) and "steps" in result:
            raise RecursionError("too deep")
        return result

    # 1. Invalid fresh cache falls back to remote fetch.
    fresh_payload = json.dumps({"steps": {"remote": {"version": "1.0.0"}}}).encode()
    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=load_with_cache_recursion,
        ),
        patch(
            "specify_cli.authentication.http.open_url",
            return_value=_FakeHTTPResponse(fresh_payload, url),
        ),
    ):
        fetched = catalog._fetch_single_catalog(entry)
    assert "remote" in fetched["steps"]

    # 2. Stale-cache read failure propagates StepCatalogError when remote fails.
    with (
        patch(
            "specify_cli.workflows._json.json.load",
            side_effect=load_with_cache_recursion,
        ),
        patch(
            "specify_cli.authentication.http.open_url",
            side_effect=OSError("offline"),
        ),
        pytest.raises(StepCatalogError, match="Failed to fetch catalog"),
    ):
        catalog._fetch_single_catalog(entry, force_refresh=True)

    # 3. Remote catalog preserves permissive constant decoding while normalizing RecursionError.
    cache_file.unlink()
    with patch(
        "specify_cli.authentication.http.open_url",
        return_value=_FakeHTTPResponse(
            b'{"steps": {"meta": {"score": Infinity}}}', url
        ),
    ):
        permissive = catalog._fetch_single_catalog(entry, force_refresh=True)
    assert math.isinf(permissive["steps"]["meta"]["score"])

    cache_file.unlink(missing_ok=True)
    with (
        patch(
            "specify_cli.authentication.http.open_url",
            return_value=_FakeHTTPResponse(b'{"steps": {}}', url),
        ),
        patch(
            "specify_cli.workflows._json.json.loads",
            side_effect=RecursionError("too deep"),
        ),
        pytest.raises(StepCatalogError, match="nested too deeply"),
    ):
        catalog._fetch_single_catalog(entry, force_refresh=True)
