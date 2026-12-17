"""Tests for ``specify workflow definition``."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
import yaml

from specify_cli.workflows.catalog import WorkflowRegistry
from tests.specify_cli.workflows import helpers
from tests.specify_cli.workflows.helpers import skip_unless_symlinks_supported


def _invoke(project_dir, args):
    from unittest.mock import patch

    from typer.testing import CliRunner

    from specify_cli import app

    with patch.object(Path, "cwd", return_value=project_dir):
        return CliRunner().invoke(app, args, catch_exceptions=False)


def _run(project_dir, text, name="root"):
    path = project_dir / f"{name}.yml"
    path.write_text(text, encoding="utf-8")
    result = _invoke(project_dir, ["workflow", "run", str(path), "--json"])
    return json.loads(result.stdout)


def _definition(project_dir, run_id, *extra):
    return _invoke(project_dir, ["workflow", "definition", run_id, "--json", *extra])


def _status(project_dir, run_id):
    return json.loads(
        _invoke(project_dir, ["workflow", "status", run_id, "--json"]).stdout
    )


def _install(project_dir, workflow_id, body):
    wf_dir = project_dir / ".specify" / "workflows" / workflow_id
    wf_dir.mkdir(parents=True, exist_ok=True)
    (wf_dir / "workflow.yml").write_text(body, encoding="utf-8")
    WorkflowRegistry(project_dir).add(workflow_id, {"enabled": True})


def _snapshot(project_dir, run_id) -> Path:
    return project_dir / ".specify" / "workflows" / "runs" / run_id / "workflow.yml"


def _assert_json_error(result, fragment):
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    error = json.loads(result.stderr)
    assert list(error) == ["error"]
    assert fragment in error["error"]


GATE_WF = """
schema_version: "1.0"
workflow:
  id: "gate-wf"
  name: "Gate WF"
  version: "1.0.0"
steps:
  - id: approve
    type: gate
    message: "Review"
    options: [approve, reject]
    on_reject: abort
  - id: after
    type: shell
    run: "echo done"
"""

CHILD = (
    "workflow: {id: child, name: Child}\n"
    "inputs:\n  verdict: {type: string, default: ''}\n"
    "steps:\n  - {id: review, type: gate, message: Review, verdict_input: verdict}\n"
)

PARENT = (
    "workflow: {id: parent, name: Parent}\n"
    "inputs:\n  verdict: {type: string, default: ''}\n"
    "steps:\n  - id: call\n    type: workflow\n    workflow: child\n"
    "    input: {verdict: '{{ inputs.verdict }}'}\n"
)


def _gate_scope(definition, scopes, gate):
    """Join rule from the contract: longest-prefix scope, then step_id."""
    path = gate.get("scope_path", [])
    best = None
    for scope in scopes:
        n = len(scope["scope_path"])
        if path[:n] == scope["scope_path"] and (best is None or n > len(best["scope_path"])):
            best = scope
    root = best["definition"] if best else definition
    path = path[len(best["scope_path"]) :] if best else path
    step_id = gate["step_id"]
    if step_id.count(":") >= 2:
        step_id = step_id.split(":")[-2]

    def walk(steps, in_template=False):
        for step in steps:
            yield step, in_template
            for key in ("then", "else", "steps", "default"):
                if isinstance(step.get(key), list):
                    yield from walk(step[key], in_template)
            for case in (step.get("cases") or {}).values():
                yield from walk(case, in_template)
            # A fan-out template is its own ID namespace: only enter it when
            # the gate's path runs through that fan-out step.
            template = step.get("step")
            if (
                step.get("type") == "fan-out"
                and step.get("id") in path
                and isinstance(template, dict)
            ):
                yield from walk([template], True)

    matches = [
        (step, in_template)
        for step, in_template in walk(root["steps"])
        if step.get("id") == step_id
    ]
    inside = [step for step, in_template in matches if in_template]
    return (inside or [step for step, _ in matches] or [None])[0]


class TestPositive:
    def test_metadata_and_gate_fields(self, project_dir):
        run = _run(project_dir, GATE_WF)
        result = _definition(project_dir, run["run_id"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        # 14. exactly the contracted envelope
        assert list(payload) == ["run_id", "definition", "workflow_scopes"]
        assert payload["run_id"] == run["run_id"]
        definition = payload["definition"]
        assert definition["schema_version"] == "1.0"
        assert definition["workflow"] == {
            "id": "gate-wf", "name": "Gate WF", "version": "1.0.0",
        }
        gate = definition["steps"][0]
        assert gate["message"] == "Review"
        assert gate["options"] == ["approve", "reject"]
        assert gate["on_reject"] == "abort"
        assert payload["workflow_scopes"] == []

    def test_nested_steps_preserved(self, project_dir):
        text = """
workflow: {id: nested, name: Nested}
steps:
  - {id: g, type: gate, message: first}
  - id: branch
    type: if
    condition: "{{ true }}"
    then: [{id: t1, type: shell, run: "echo t"}]
    else: [{id: e1, type: shell, run: "echo e"}]
  - id: pick
    type: switch
    expression: "{{ 'a' }}"
    cases:
      a: [{id: ca, type: shell, run: "echo a"}]
    default: [{id: dflt, type: shell, run: "echo d"}]
  - id: w
    type: while
    condition: "{{ false }}"
    max_iterations: 2
    steps: [{id: wbody, type: shell, run: "echo w"}]
  - id: dw
    type: do-while
    condition: "{{ false }}"
    max_iterations: 2
    steps: [{id: dwbody, type: shell, run: "echo dw"}]
  - id: fan
    type: fan-out
    items: "{{ ['a'] }}"
    step: {id: item, type: shell, run: "echo item"}
"""
        run = _run(project_dir, text)
        definition = json.loads(_definition(project_dir, run["run_id"]).stdout)["definition"]
        steps = {s["id"]: s for s in definition["steps"]}
        assert steps["branch"]["then"][0]["id"] == "t1"
        assert steps["branch"]["else"][0]["id"] == "e1"
        assert steps["pick"]["cases"]["a"][0]["id"] == "ca"
        assert steps["pick"]["default"][0]["id"] == "dflt"
        assert steps["w"]["steps"][0]["id"] == "wbody"
        assert steps["dw"]["steps"][0]["id"] == "dwbody"
        assert steps["fan"]["step"]["id"] == "item"

    def test_verbatim_no_defaults_and_unknown_keys_kept(self, project_dir):
        text = (
            "workflow: {id: bare, name: Bare}\n"
            "custom_key: {a: 1}\n"
            "requires: {speckit_version: '>=0.1.0'}\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)
        definition = json.loads(_definition(project_dir, run["run_id"]).stdout)["definition"]
        assert definition["steps"] == [{"id": "g", "type": "gate", "message": "hi"}]
        assert definition["custom_key"] == {"a": 1}
        assert definition["requires"] == {"speckit_version": ">=0.1.0"}
        assert "schema_version" not in definition

    def test_plain_json_dates_are_strings(self, project_dir):
        # An unknown top-level key is passed through verbatim (C3), so an
        # unquoted date reaches the JSON boundary as a datetime.date.
        text = (
            "workflow: {id: dated, name: Dated}\n"
            "released: 2026-01-01\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)
        snapshot = yaml.safe_load(_snapshot(project_dir, run["run_id"]).read_text())
        assert str(snapshot["released"]) == "2026-01-01"
        assert not isinstance(snapshot["released"], str)  # snapshot keeps YAML type
        result = _definition(project_dir, run["run_id"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["definition"]["released"] == "2026-01-01"

    def test_binary_values_are_replaced_by_a_size_placeholder(self, project_dir):
        # 64 KiB reused through 30 aliases would be ~10 MB of JSON if emitted
        # as a repr string, past the byte cap. The value stays in the run
        # snapshot; the command only reports that it is there.
        blob = base64.b64encode(b"\0" * 65536).decode()
        copies = ", ".join(["*blob"] * 30)
        text = (
            "workflow: {id: binary, name: Binary}\n"
            f'blob: &blob !!binary "{blob}"\n'
            f"copies: [{copies}]\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)

        result = _definition(project_dir, run["run_id"])

        assert result.exit_code == 0, result.stderr
        definition = json.loads(result.stdout)["definition"]
        assert definition["blob"] == "<binary: 65536 bytes>"
        assert definition["copies"] == ["<binary: 65536 bytes>"] * 30
        assert len(result.stdout) < 10_000

    def test_binary_mapping_keys_are_replaced_by_a_size_placeholder(
        self, project_dir
    ):
        # A binary key must not be stringified per alias visit: 200 aliases of
        # a 16 KiB key would retain millions of characters before the byte
        # budget runs.
        blob = base64.b64encode(b"\0" * 16384).decode()
        copies = ", ".join(["*shared"] * 200)
        text = (
            "workflow: {id: binary-key, name: Binary key}\n"
            f'shared: &shared {{? !!binary "{blob}" : 1}}\n'
            f"copies: [{copies}]\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)

        result = _definition(project_dir, run["run_id"])

        assert result.exit_code == 0, result.stderr
        definition = json.loads(result.stdout)["definition"]
        assert definition["shared"] == {"<binary: 16384 bytes>": 1}
        assert definition["copies"] == [{"<binary: 16384 bytes>": 1}] * 200
        assert len(result.stdout) < 50_000

    def test_sets_are_emitted_as_sorted_lists(self, project_dir):
        text = (
            "workflow: {id: sets, name: Sets}\n"
            "tags: !!set {b, a, c}\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)

        result = _definition(project_dir, run["run_id"])

        assert result.exit_code == 0, result.stderr
        assert json.loads(result.stdout)["definition"]["tags"] == ["a", "b", "c"]

    def test_plain_json_date_mapping_keys_are_strings(self, project_dir):
        text = (
            "workflow: {id: dated-key, name: Dated Key}\n"
            "steps:\n"
            "  - id: route\n"
            "    type: switch\n"
            "    expression: '{{ 1 }}'\n"
            "    cases:\n"
            "      2026-01-01: [{id: g, type: gate, message: hi}]\n"
        )
        run = _run(project_dir, text)
        result = _definition(project_dir, run["run_id"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["definition"]["steps"][0]["cases"] == {
            "2026-01-01": [{"id": "g", "type": "gate", "message": "hi"}],
        }

    @pytest.mark.parametrize("value", [".nan", ".inf"])
    def test_plain_json_non_finite_floats_are_strings(self, project_dir, value):
        text = (
            "workflow: {id: non-finite, name: Non Finite}\n"
            f"x: {value}\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)
        result = _definition(project_dir, run["run_id"])
        assert result.exit_code == 0, result.output

        def reject_constant(constant):
            raise ValueError(constant)

        assert json.loads(result.stdout, parse_constant=reject_constant)["definition"]["x"] == value[1:]

    def test_installed_workflow_modified_does_not_change_output(self, project_dir):
        _install(project_dir, "gate-wf", GATE_WF)
        run = json.loads(
            _invoke(project_dir, ["workflow", "run", "gate-wf", "--json"]).stdout
        )
        before = _definition(project_dir, run["run_id"]).stdout
        wf = project_dir / ".specify" / "workflows" / "gate-wf" / "workflow.yml"
        wf.write_text(
            GATE_WF.replace("approve\n    type", "renamed\n    type").replace(
                'message: "Review"', 'message: "Changed"'
            ),
            encoding="utf-8",
        )
        after = _definition(project_dir, run["run_id"])
        assert after.exit_code == 0
        assert after.stdout == before
        assert "Changed" not in after.stdout

    def test_installed_workflow_removed_still_returns_definition(self, project_dir):
        _install(project_dir, "gate-wf", GATE_WF)
        run = json.loads(
            _invoke(project_dir, ["workflow", "run", "gate-wf", "--json"]).stdout
        )
        removed = _invoke(project_dir, ["workflow", "remove", "gate-wf"])
        assert removed.exit_code == 0, removed.output
        result = _definition(project_dir, run["run_id"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["definition"]["workflow"]["id"] == "gate-wf"

    def test_overlay_applied(self, project_dir):
        _install(project_dir, "gate-wf", GATE_WF)
        helpers.write_overlay(
            project_dir, "gate-wf", "ov1", {
                "id": "ov1",
                "extends": "gate-wf",
                "priority": 10,
                "edits": [{
                    "operation": "insert_after",
                    "anchor": "approve",
                    "step": {"id": "added", "type": "shell", "run": "echo added"},
                }],
            },
        )
        run = json.loads(
            _invoke(project_dir, ["workflow", "run", "gate-wf", "--json"]).stdout
        )
        steps = json.loads(_definition(project_dir, run["run_id"]).stdout)["definition"]["steps"]
        assert [s["id"] for s in steps] == ["approve", "added", "after"]


class TestContract:
    def test_json_flag_required(self, project_dir):
        run = _run(project_dir, GATE_WF)
        for rid in (run["run_id"], "does-not-exist"):
            result = _invoke(project_dir, ["workflow", "definition", rid])
            assert result.exit_code == 2
            assert result.stdout == ""
            assert "--json" in result.stderr

    def test_json_usage_error_uses_json_contract(self, project_dir):
        result = _invoke(project_dir, ["workflow", "definition", "--json"])
        assert result.exit_code == 2
        assert result.stdout == ""
        assert list(json.loads(result.stderr)) == ["error"]


class TestComposition:
    def _call_run(self, project_dir, parent=PARENT):
        _install(project_dir, "child", CHILD)
        return _run(project_dir, parent, "parent")

    def test_budget_applies_per_definition_not_to_the_whole_response(
        self, project_dir, monkeypatch
    ):
        from specify_cli.workflows import _commands

        run = self._call_run(project_dir)
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)

        def nodes(value):
            if isinstance(value, dict):
                return 1 + sum(nodes(v) for v in value.values())
            if isinstance(value, list):
                return 1 + sum(nodes(v) for v in value)
            return 1

        sizes = [nodes(payload["definition"])] + [
            nodes(s["definition"]) for s in payload["workflow_scopes"]
        ]
        # Each definition fits the budget on its own; together they do not.
        budget = max(sizes)
        assert sum(sizes) > budget
        monkeypatch.setattr(_commands, "_MAX_JSON_NODES", budget)

        byte_sizes = [len(json.dumps(payload["definition"], indent=2))] + [
            len(json.dumps(s["definition"], indent=2))
            for s in payload["workflow_scopes"]
        ]
        byte_budget = max(byte_sizes)
        assert sum(byte_sizes) > byte_budget
        monkeypatch.setattr(_commands, "_MAX_JSON_BYTES", byte_budget)

        result = _definition(project_dir, run["run_id"])

        assert result.exit_code == 0, result.stderr
        assert json.loads(result.stdout) == payload

    def test_over_budget_single_definition_still_fails(self, project_dir, monkeypatch):
        from specify_cli.workflows import _commands

        run = self._call_run(project_dir)
        monkeypatch.setattr(_commands, "_MAX_JSON_NODES", 3)

        _assert_json_error(_definition(project_dir, run["run_id"]), "too large to represent")

    def test_bound_call_matches_status(self, project_dir):
        run = self._call_run(project_dir)
        assert run["status"] == "paused"
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        status = _status(project_dir, run["run_id"])
        # the root keeps the call step as authored; nothing is injected
        assert payload["definition"]["steps"] == [{
            "id": "call", "type": "workflow", "workflow": "child",
            "input": {"verdict": "{{ inputs.verdict }}"},
        }]
        [scope] = payload["workflow_scopes"]
        assert (scope["scope_path"], scope["workflow_id"]) == (
            status["workflow_scopes"][0]["scope_path"],
            status["workflow_scopes"][0]["workflow_id"],
        )
        assert scope["scope_path"] == ["call"]
        assert scope["definition"]["steps"][0]["message"] == "Review"
        gate = _gate_scope(payload["definition"], payload["workflow_scopes"], status["gate"])
        assert gate["id"] == "review"

    def test_nested_gate_join_uses_prefix_not_exact_match(self, project_dir):
        _install(
            project_dir, "child",
            "workflow: {id: child, name: Child}\n"
            "steps:\n"
            "  - id: wrap\n    type: if\n    condition: '{{ true }}'\n"
            "    then: [{id: review, type: gate, message: Review}]\n",
        )
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "steps:\n"
            "  - id: route\n    type: if\n    condition: '{{ true }}'\n"
            "    then: [{id: call, type: workflow, workflow: child}]\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        gate = _status(project_dir, run["run_id"])["gate"]
        assert gate["scope_path"] == ["route", "call", "wrap"]
        assert [s["scope_path"] for s in payload["workflow_scopes"]] == [["route", "call"]]
        found = _gate_scope(payload["definition"], payload["workflow_scopes"], gate)
        assert found["message"] == "Review"

    def test_gate_join_prefers_fan_out_template_over_colliding_root_id(
        self, project_dir
    ):
        # Fan-out templates have their own ID namespace, so a root step and a
        # template step may share an ID.
        text = (
            "workflow: {id: collide, name: Collide}\n"
            "steps:\n"
            "  - {id: g, type: shell, run: 'echo root'}\n"
            "  - id: fan\n    type: fan-out\n    items: \"{{ ['a'] }}\"\n"
            "    max_concurrency: 1\n"
            "    step: {id: g, type: gate, message: Review}\n"
        )
        run = _run(project_dir, text)
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        gate = _status(project_dir, run["run_id"])["gate"]
        assert (gate["step_id"], gate["scope_path"]) == ("fan:g:0", ["fan", "0"])

        found = _gate_scope(payload["definition"], payload["workflow_scopes"], gate)

        assert found["type"] == "gate"

    def test_root_gate_inside_if_has_no_scope(self, project_dir):
        text = (
            "workflow: {id: r, name: R}\n"
            "steps:\n  - id: route\n    type: if\n    condition: '{{ true }}'\n"
            "    then: [{id: g, type: gate, message: Hello}]\n"
        )
        run = _run(project_dir, text)
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        gate = _status(project_dir, run["run_id"])["gate"]
        assert gate["scope_path"] == ["route"]
        assert payload["workflow_scopes"] == []
        assert _gate_scope(payload["definition"], [], gate)["message"] == "Hello"

    def test_nested_calls_longest_prefix_wins(self, project_dir):
        _install(project_dir, "inner", CHILD.replace("id: child", "id: inner"))
        _install(
            project_dir, "outer",
            "workflow: {id: outer, name: Outer}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - id: inner\n    type: workflow\n    workflow: inner\n"
            "    input: {verdict: '{{ inputs.verdict }}'}\n",
        )
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - id: outer\n    type: workflow\n    workflow: outer\n"
            "    input: {verdict: '{{ inputs.verdict }}'}\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        assert [(s["scope_path"], s["workflow_id"]) for s in payload["workflow_scopes"]] == [
            (["outer"], "outer"), (["outer", "inner"], "inner"),
        ]
        gate = _status(project_dir, run["run_id"])["gate"]
        assert _gate_scope(
            payload["definition"], payload["workflow_scopes"], gate
        )["id"] == "review"

    def test_call_inside_loop_scope_path(self, project_dir):
        _install(project_dir, "child", CHILD)
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - id: loop\n    type: do-while\n    condition: '{{ false }}'\n"
            "    max_iterations: 1\n"
            "    steps:\n      - id: call\n        type: workflow\n        workflow: child\n"
            "        input: {verdict: '{{ inputs.verdict }}'}\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        assert [s["scope_path"] for s in payload["workflow_scopes"]] == [["loop", "0", "call"]]

    def test_response_budget_caps_repeated_near_limit_definitions(self):
        from specify_cli.workflows import _commands

        # Each definition is ~2 MiB: under the per-definition cap.
        definition = {"text": "x" * 2_000_000}
        response = _commands._ResponseBudget()
        converted = 0
        with pytest.raises(ValueError, match="the response exceeds"):
            for _ in range(100):
                _commands._plain_workflow_json(
                    definition, max_nodes=10**6, response=response
                )
                converted += 1
        assert 10 <= converted < 20

    def test_response_budget_allows_many_small_definitions(self):
        from specify_cli.workflows import _commands

        response = _commands._ResponseBudget()
        for _ in range(1000):
            _commands._plain_workflow_json(
                {"id": "child"}, max_nodes=10**6, response=response
            )

    def test_many_bound_calls_exceeding_response_budget_return_json_error(
        self, project_dir, monkeypatch
    ):
        from specify_cli.workflows import _commands

        _install(project_dir, "child", CHILD)
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "inputs:\n  verdict: {type: string, default: ''}\n"
            "steps:\n  - id: loop\n    type: do-while\n    condition: '{{ false }}'\n"
            "    max_iterations: 1\n"
            "    steps:\n"
            "      - {id: a, type: workflow, workflow: child, input: {verdict: x}}\n"
        )
        run = _run(project_dir, parent, "parent")
        ok = _definition(project_dir, run["run_id"])
        assert ok.exit_code == 0, ok.output
        assert len(json.loads(ok.stdout)["workflow_scopes"]) == 1

        # The root alone fits; root plus the bound child does not.
        monkeypatch.setattr(_commands, "_MAX_RESPONSE_BYTES", 600)
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "the response exceeds"
        )

    def test_callee_drift_frozen(self, project_dir):
        run = self._call_run(project_dir)
        before = _definition(project_dir, run["run_id"]).stdout
        child = project_dir / ".specify" / "workflows" / "child" / "workflow.yml"
        child.write_text(CHILD.replace("message: Review", "message: Changed"), encoding="utf-8")
        assert _definition(project_dir, run["run_id"]).stdout == before
        removed = _invoke(project_dir, ["workflow", "remove", "child"])
        assert removed.exit_code == 0, removed.output
        after = _definition(project_dir, run["run_id"])
        assert after.exit_code == 0, after.output
        assert after.stdout == before
        assert "Changed" not in after.stdout

    def test_unbound_call_is_absent(self, project_dir):
        _install(project_dir, "child", CHILD)
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "steps:\n"
            "  - {id: first, type: gate, message: Wait}\n"
            "  - {id: call, type: workflow, workflow: child}\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        assert payload["workflow_scopes"] == []
        assert payload["definition"]["steps"][1] == {
            "id": "call", "type": "workflow", "workflow": "child",
        }

    def test_failed_binding_is_absent(self, project_dir):
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "steps:\n  - {id: call, type: workflow, workflow: missing}\n"
        )
        run = _run(project_dir, parent, "parent")
        assert run["status"] == "failed"
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        assert payload["workflow_scopes"] == []
        assert payload["definition"]["steps"][0]["workflow"] == "missing"

    def test_same_call_bound_per_fan_out_item(self, project_dir):
        _install(
            project_dir,
            "child",
            "workflow: {id: child, name: Child}\n"
            "steps: [{id: noop, type: shell, run: 'true'}]\n",
        )
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "steps:\n  - id: fan\n    type: fan-out\n    items: \"{{ ['a', 'b'] }}\"\n"
            "    max_concurrency: 1\n"
            "    step: {id: call, type: workflow, workflow: child}\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        paths = [s["scope_path"] for s in payload["workflow_scopes"]]
        assert paths == [["fan", "0", "call"], ["fan", "1", "call"]]
        assert paths == [s["scope_path"] for s in _status(project_dir, run["run_id"])["workflow_scopes"]]

    def test_same_call_bound_per_loop_iteration(self, project_dir):
        _install(
            project_dir,
            "child",
            "workflow: {id: child, name: Child}\n"
            "steps: [{id: noop, type: shell, run: 'true'}]\n",
        )
        parent = (
            "workflow: {id: parent, name: Parent}\n"
            "steps:\n  - id: loop\n    type: do-while\n"
            "    condition: '{{ true }}'\n    max_iterations: 2\n"
            "    steps:\n      - {id: call, type: workflow, workflow: child}\n"
        )
        run = _run(project_dir, parent, "parent")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        paths = [s["scope_path"] for s in payload["workflow_scopes"]]
        assert paths == [["loop", "0", "call"], ["loop", "1", "call"]]
        assert paths == [s["scope_path"] for s in _status(project_dir, run["run_id"])["workflow_scopes"]]

    def test_overlaid_callee(self, project_dir):
        _install(project_dir, "child", CHILD)
        helpers.write_overlay(
            project_dir, "child", "ov1", {
                "id": "ov1", "extends": "child", "priority": 10,
                "edits": [{
                    "operation": "insert_before", "anchor": "review",
                    "step": {"id": "prep", "type": "shell", "run": "echo prep"},
                }],
            },
        )
        run = _run(project_dir, PARENT, "parent")
        [scope] = json.loads(_definition(project_dir, run["run_id"]).stdout)["workflow_scopes"]
        assert [s["id"] for s in scope["definition"]["steps"]] == ["prep", "review"]

    def test_legacy_run_without_execution_tree(self, project_dir):
        run = self._call_run(project_dir)
        state_path = project_dir / ".specify" / "workflows" / "runs" / run["run_id"] / "state.json"
        state = json.loads(state_path.read_text())
        state.pop("execution", None)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        payload = json.loads(_definition(project_dir, run["run_id"]).stdout)
        assert payload["workflow_scopes"] == []
        assert payload["definition"]["steps"][0]["id"] == "call"


class TestNegative:
    def test_unknown_run(self, project_dir):
        _assert_json_error(_definition(project_dir, "nope"), "Run not found: nope")

    def test_invalid_run_id(self, project_dir):
        _assert_json_error(_definition(project_dir, "../escape"), "Invalid run_id")

    def test_not_a_project(self, temp_dir):
        _assert_json_error(_definition(temp_dir, "x"), "Not a Spec Kit project")

    def test_symlinked_workflow_runs_storage(self, project_dir, tmp_path):
        skip_unless_symlinks_supported(tmp_path)
        runs_dir = project_dir / ".specify" / "workflows" / "runs"
        runs_dir.mkdir(parents=True)
        runs_dir.rmdir()
        runs_dir.symlink_to(tmp_path, target_is_directory=True)
        result = _definition(project_dir, "run")
        _assert_json_error(result, "Refusing to use symlinked .specify/workflows/runs path")

    def test_symlinked_run_directory_rejected(self, project_dir, tmp_path):
        skip_unless_symlinks_supported(tmp_path)
        run = _run(project_dir, GATE_WF)
        run_dir = project_dir / ".specify" / "workflows" / "runs" / run["run_id"]
        external_dir = tmp_path / "external-run"
        run_dir.rename(external_dir)
        (external_dir / "workflow.yml").write_text(
            GATE_WF.replace('message: "Review"', 'message: "External secret"'),
            encoding="utf-8",
        )
        run_dir.symlink_to(external_dir, target_is_directory=True)

        result = _definition(project_dir, run["run_id"])

        _assert_json_error(result, "Refusing to use symlinked workflow run path")
        assert "External secret" not in result.stderr

    def test_symlinked_snapshot_rejected(self, project_dir, tmp_path):
        skip_unless_symlinks_supported(tmp_path)
        run = _run(project_dir, GATE_WF)
        snapshot = _snapshot(project_dir, run["run_id"])
        external_snapshot = tmp_path / "external-workflow.yml"
        external_snapshot.write_text(
            GATE_WF.replace('message: "Review"', 'message: "External secret"'),
            encoding="utf-8",
        )
        snapshot.unlink()
        snapshot.symlink_to(external_snapshot)

        result = _definition(project_dir, run["run_id"])

        _assert_json_error(
            result,
            "Refusing to use symlinked workflow run artifact 'workflow.yml' path",
        )
        assert "External secret" not in result.stderr

    def test_invalid_specify_init_dir(self, project_dir, tmp_path, monkeypatch):
        invalid_root = tmp_path / "not-a-project"
        invalid_root.mkdir()
        monkeypatch.setenv("SPECIFY_INIT_DIR", str(invalid_root))
        result = _definition(project_dir, "run")
        _assert_json_error(
            result,
            f"SPECIFY_INIT_DIR is not a Spec Kit project (no .specify/ directory): {invalid_root}",
        )

    def test_missing_snapshot_does_not_fall_back(self, project_dir):
        _install(project_dir, "gate-wf", GATE_WF)
        run = json.loads(
            _invoke(project_dir, ["workflow", "run", "gate-wf", "--json"]).stdout
        )
        _snapshot(project_dir, run["run_id"]).unlink()
        result = _definition(project_dir, run["run_id"])
        _assert_json_error(result, "has no persisted workflow definition")
        assert "approve" not in result.stderr

    def test_recursive_yaml_alias_returns_json_error(self, project_dir):
        recursive_workflow = GATE_WF + "\nmetadata: &loop\n  self: *loop\n"
        run = _run(project_dir, recursive_workflow)

        result = _definition(project_dir, run["run_id"])

        _assert_json_error(result, "cannot represent recursive YAML aliases")

    def test_shared_alias_within_budget_emits_definition(self, project_dir):
        # A modest alias reused a few times is legitimate YAML; the node budget
        # must bound exponential DAGs without rejecting ordinary sharing.
        workflow = GATE_WF + (
            "shared: &shared {choice: approve}\n"
            "metadata: {a: *shared, b: *shared}\n"
        )
        run = _run(project_dir, workflow)

        result = _definition(project_dir, run["run_id"])

        assert result.exit_code == 0, result.stderr
        definition = json.loads(result.stdout)["definition"]
        assert definition["metadata"] == {
            "a": {"choice": "approve"},
            "b": {"choice": "approve"},
        }

    def test_exponential_alias_dag_returns_json_error(self, project_dir):
        # A non-recursive YAML alias DAG is linear on disk but expands
        # exponentially as JSON duplicates each shared reference. Cycle
        # detection alone lets it terminate, so the node budget must stop it
        # before it consumes unbounded CPU, memory, and stdout. Depth 20 is
        # ~1.6M nodes -- comfortably past the budget yet fast to reach.
        depth = 20
        lines = ["x0: &x0 [a]"]
        for i in range(1, depth):
            lines.append(f"x{i}: &x{i} [*x{i - 1}, *x{i - 1}]")
        lines.append(f"metadata: *x{depth - 1}")
        run = _run(project_dir, GATE_WF + "\n".join(lines) + "\n")

        result = _definition(project_dir, run["run_id"])

        _assert_json_error(result, "too large to represent")

    def test_emitter_rejects_excessive_nesting(self, capsys):
        # Not reachable through the CLI: YAML parsing fails before the emitter
        # recurses, and the node budget bounds alias chains. The emitter still
        # must honour the ValueError contract for any payload it is given.
        from specify_cli.workflows import _commands

        value: list = []
        for _ in range(5000):
            value = [value]

        with pytest.raises(ValueError, match="nested too deeply"):
            _commands._emit_workflow_json({"d": value})
        assert capsys.readouterr().out == ""

    def test_deeply_nested_snapshot_returns_json_error(self, project_dir):
        run = _run(project_dir, GATE_WF)
        _snapshot(project_dir, run["run_id"]).write_text(
            GATE_WF + "metadata: " + "[" * 5000 + "]" * 5000 + "\n",
            encoding="utf-8",
        )

        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Invalid workflow definition"
        )

    def test_deeply_nested_state_returns_json_error(self, project_dir):
        run = _run(project_dir, GATE_WF)
        state = (
            project_dir / ".specify" / "workflows" / "runs" / run["run_id"] / "state.json"
        )
        state.write_text("[" * 100000, encoding="utf-8")

        # Which decoder error surfaces (RecursionError or a decode error)
        # depends on the interpreter and platform, so only the run-scoped
        # message is part of the contract.
        _assert_json_error(
            _definition(project_dir, run["run_id"]),
            f"Invalid run state for {run['run_id']}",
        )

    def test_decoder_error_on_state_returns_run_scoped_json_error(self, project_dir):
        run = _run(project_dir, GATE_WF)
        state = (
            project_dir / ".specify" / "workflows" / "runs" / run["run_id"] / "state.json"
        )
        # Interpreters 3.13+ report pathological nesting as a decode error
        # rather than RecursionError; plain invalid JSON exercises that path.
        state.write_text("[", encoding="utf-8")

        _assert_json_error(
            _definition(project_dir, run["run_id"]),
            f"Invalid run state for {run['run_id']}",
        )

    @pytest.mark.parametrize(
        "make_scalar",
        [
            lambda: 10 ** 4000,
            lambda: "x" * 200_000,
        ],
        ids=["int", "str"],
    )
    def test_byte_budget_covers_every_scalar_type(self, make_scalar):
        from specify_cli.workflows import _commands

        big = make_scalar()
        payload = {"refs": [big] * 100_000}
        with pytest.raises(ValueError, match="exceeds 5242880 bytes"):
            _commands._plain_workflow_json(payload, max_nodes=10**6)

    def test_aliased_set_member_encoding_is_budgeted(self, monkeypatch):
        from specify_cli.workflows import _commands

        member = "x" * 65_536
        shared = {member}
        calls = 0
        real_dumps = json.dumps

        def counting_dumps(*args, **kwargs):
            nonlocal calls
            calls += 1
            return real_dumps(*args, **kwargs)

        monkeypatch.setattr(_commands.json, "dumps", counting_dumps)
        with pytest.raises(ValueError, match="exceeds 5242880 bytes"):
            _commands._plain_workflow_json(
                {"refs": [shared] * 2048}, max_nodes=10**6
            )
        # Aborts after ~80 members instead of encoding every alias visit.
        assert calls < 100

    def test_set_members_are_sorted_deterministically(self):
        from specify_cli.workflows import _commands

        assert _commands._plain_workflow_json({"b", "a", "c"}) == ["a", "b", "c"]

    def test_oversized_mapping_key_is_rejected(self):
        from specify_cli.workflows import _commands

        with pytest.raises(ValueError, match="mapping key exceeds 256"):
            _commands._plain_workflow_json({10 ** 4000: 1}, max_nodes=10**6)

        assert _commands._plain_workflow_json(
            {10 ** 100: 1}, max_nodes=10**6
        ) == {str(10 ** 100): 1}

    def test_aliased_large_integer_returns_json_error(self, project_dir):
        run = _run(project_dir, GATE_WF)
        big = "9" * 4000
        refs = ", ".join(["*n"] * 3000)
        _snapshot(project_dir, run["run_id"]).write_text(
            GATE_WF + f"metadata:\n  n: &n {big}\n  refs: [{refs}]\n",
            encoding="utf-8",
        )

        _assert_json_error(
            _definition(project_dir, run["run_id"]), "too large to represent"
        )

    def test_node_budget_is_opt_in(self, capsys):
        from specify_cli.workflows import _commands

        payload = {"runs": [{"run_id": str(i)} for i in range(60000)]}
        assert _commands._MAX_JSON_NODES < 2 * len(payload["runs"])

        _commands._emit_workflow_json(payload)

        assert len(json.loads(capsys.readouterr().out)["runs"]) == 60000
        with pytest.raises(ValueError, match="too large to represent"):
            _commands._emit_workflow_json(
                payload, max_nodes=_commands._MAX_JSON_NODES
            )

    def test_byte_budget_stops_repeated_large_scalar(self, capsys):
        # One 200 KB string referenced 50 times is ~10 MB of JSON, above the
        # 5 MiB cap, while the node count stays far below the node budget. Only
        # the byte budget can stop it.
        from specify_cli.workflows import _commands

        big = "x" * 200_000
        payload = {"big": big, "refs": [big] * 50}

        with pytest.raises(ValueError, match="exceeds 5242880 bytes"):
            _commands._emit_workflow_json(payload, max_nodes=_commands._MAX_JSON_NODES)
        assert capsys.readouterr().out == ""

        # A small definition with the same shape stays within the budget.
        _commands._emit_workflow_json(
            {"big": big[:1000], "refs": [big[:1000]] * 50},
            max_nodes=_commands._MAX_JSON_NODES,
        )
        assert len(json.loads(capsys.readouterr().out)["refs"]) == 50

    def test_byte_budget_counts_every_occurrence_of_a_large_set(self, capsys):
        # A set is not a plain string, so its members must be charged on every
        # occurrence too: 50 aliases of a 200 KB member is ~10 MB of JSON.
        from specify_cli.workflows import _commands

        big = "x" * 200_000

        with pytest.raises(ValueError, match="exceeds 5242880 bytes"):
            _commands._emit_workflow_json(
                {"refs": [{big}] * 50}, max_nodes=_commands._MAX_JSON_NODES
            )
        assert capsys.readouterr().out == ""

        _commands._emit_workflow_json(
            {"refs": [{big[:1000]}] * 50}, max_nodes=_commands._MAX_JSON_NODES
        )
        assert len(json.loads(capsys.readouterr().out)["refs"]) == 50

    def test_byte_budget_stops_nested_alias_indentation_expansion(self, project_dir):
        # A 150-level nested list referenced 150 times has ~34k nodes and almost
        # no string content, but indent=2 expands its brackets and whitespace
        # to ~9 MB of serialized JSON, above the 5 MiB per-definition cap.
        depth = 150
        lines = ["n0: &n0 []"]
        for i in range(1, depth):
            lines.append(f"n{i}: &n{i} [*n{i - 1}]")
        refs = ", ".join([f"*n{depth - 1}"] * 150)
        lines.append(f"metadata: [{refs}]")
        run = _run(project_dir, GATE_WF + "\n".join(lines) + "\n")

        result = _definition(project_dir, run["run_id"])

        _assert_json_error(result, "exceeds 5242880 bytes")

    def test_byte_budget_is_opt_in(self, capsys):
        from specify_cli.workflows import _commands

        big = "x" * 100_000

        _commands._emit_workflow_json({"refs": [{big}] * 60})

        assert len(json.loads(capsys.readouterr().out)["refs"]) == 60

    def test_node_budget_message_does_not_blame_aliases(self):
        # A large alias-free payload hits the budget too; the message must not
        # attribute that to YAML aliases.
        from specify_cli.workflows import _commands

        payload = {"runs": [{"run_id": str(i)} for i in range(60000)]}

        with pytest.raises(ValueError) as excinfo:
            _commands._emit_workflow_json(
                payload, max_nodes=_commands._MAX_JSON_NODES
            )

        message = str(excinfo.value)
        assert "too large to represent" in message
        assert "alias" not in message.lower()

    @pytest.mark.parametrize(
        "mapping",
        [
            "{1: a, '1': b}",
            "{on: a, 'true': b}",
            "{2026-01-01: a, '2026-01-01': b}",
        ],
    )
    def test_duplicate_canonical_mapping_keys_return_json_error(
        self, project_dir, mapping
    ):
        # Keys that differ in Python/YAML but collapse to one JSON property
        # name must fail loudly instead of emitting lossy duplicate keys.
        text = (
            "workflow: {id: dup, name: Dup}\n"
            f"custom_key: {mapping}\n"
            "steps:\n  - {id: g, type: gate, message: hi}\n"
        )
        run = _run(project_dir, text)
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "duplicate mapping key"
        )

    @pytest.mark.parametrize("content", [": : :\n  - [", "- a\n- b\n"])
    def test_corrupt_snapshot(self, project_dir, content):
        run = _run(project_dir, GATE_WF)
        _snapshot(project_dir, run["run_id"]).write_text(content, encoding="utf-8")
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Invalid workflow definition"
        )

    def _mutate_state(self, project_dir, run_id, mutate):
        path = project_dir / ".specify" / "workflows" / "runs" / run_id / "state.json"
        state = json.loads(path.read_text())
        mutate(state["execution"])
        path.write_text(json.dumps(state), encoding="utf-8")

    def test_unsupported_execution_version(self, project_dir):
        _install(project_dir, "child", CHILD)
        run = _run(project_dir, PARENT, "parent")
        self._mutate_state(project_dir, run["run_id"], lambda e: e.update(version=999))
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Unsupported execution version"
        )

    def test_malformed_execution_tree(self, project_dir):
        _install(project_dir, "child", CHILD)
        run = _run(project_dir, PARENT, "parent")
        self._mutate_state(project_dir, run["run_id"], lambda e: e.pop("sequence"))
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Invalid execution state"
        )

    def test_invalid_bound_callee_definition(self, project_dir):
        _install(project_dir, "child", CHILD)
        run = _run(project_dir, PARENT, "parent")

        def corrupt(execution):
            execution["sequence"]["nodes"][0]["binding"]["definition"] = "- a\n- b\n"

        self._mutate_state(project_dir, run["run_id"], corrupt)
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Invalid bound workflow definition"
        )

    def test_missing_bound_workflow_id_returns_json_error(self, project_dir):
        _install(project_dir, "child", CHILD)
        run = _run(project_dir, PARENT, "parent")

        def corrupt(execution):
            binding = execution["sequence"]["nodes"][0]["binding"]
            binding.pop("workflow", None)
            binding["definition"] = CHILD.replace("id: child, ", "")

        self._mutate_state(project_dir, run["run_id"], corrupt)
        _assert_json_error(
            _definition(project_dir, run["run_id"]), "Invalid bound workflow definition"
        )


class TestScopeSummaries:
    def test_status_scopes_use_a_single_tree_walk(self, project_dir, monkeypatch):
        # scope_summaries must not walk the execution tree once to index nodes
        # and again to find bound calls; every walk reparses nested sources.
        from specify_cli.workflows import _execution

        _install(project_dir, "child", CHILD)
        run = _run(project_dir, PARENT, "parent")
        state = json.loads(
            (
                project_dir / ".specify" / "workflows" / "runs" / run["run_id"] / "state.json"
            ).read_text()
        )
        tree = state["execution"]
        real_walk = _execution.walk_execution
        calls = []

        def counting_walk(seq, *args, **kwargs):
            # Recursive descent passes ``steps``; count only top-level walks
            # that start from the full tree (``active_step`` is a separate,
            # pruned walk).
            if "steps" not in kwargs and not kwargs.get("skip_done"):
                calls.append(1)
            return real_walk(seq, *args, **kwargs)

        monkeypatch.setattr(_execution, "walk_execution", counting_walk)

        summaries = _execution.scope_summaries(tree, state["status"])

        assert summaries
        assert len(calls) == 1
