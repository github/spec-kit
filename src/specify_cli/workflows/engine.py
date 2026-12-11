"""Workflow engine — loads, validates, and executes workflow YAML definitions.

The engine is the orchestrator that:
- Parses workflow YAML definitions
- Validates step configurations and requirements
- Executes steps sequentially, dispatching to the correct step type
- Manages state persistence for resume capability
- Handles control flow (branching, loops, fan-out/fan-in)
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
import re
import tempfile
import threading
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .._file_handles import RunArtifacts, borrowed_text_writer
from ..integration_state import (
    default_integration_key,
    try_read_integration_json,
)
from ..integrations.base import DISPATCH_SETTINGS, dispatch_setting_value_error
from .base import RunStatus, StepContext


# -- Safe parsing ---------------------------------------------------------


def _safe_yaml_load(source: Any, label: str) -> Any:
    """``yaml.safe_load`` that reports every parse failure as ``ValueError``.

    Pathologically nested documents raise ``RecursionError``, which callers
    relying on the documented ``ValueError`` contract would not expect.
    """
    try:
        return yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {label}: {exc}") from exc
    except RecursionError:
        raise ValueError(f"Invalid YAML in {label}: nested too deeply") from None


def _safe_json_load(stream: Any, label: str) -> Any:
    """``json.load`` that reports excessive nesting as ``ValueError``.

    ``json.JSONDecodeError`` is already a ``ValueError`` and is left as is.
    """
    try:
        return json.loads(stream) if isinstance(stream, str) else json.load(stream)
    except RecursionError:
        raise ValueError(f"Invalid {label}: nested too deeply") from None


# -- Workflow Definition --------------------------------------------------


class WorkflowDefinition:
    """Parsed and validated workflow YAML definition."""

    def __init__(self, data: dict[str, Any], source_path: Path | None = None) -> None:
        self.data = data
        self.source_path = source_path

        workflow = data.get("workflow", {})
        # A present-but-non-mapping ``workflow:`` block (bare ``workflow:`` ->
        # None, or ``workflow: <str/list>``) would crash the following
        # ``workflow.get(...)`` calls with AttributeError, so construction fails
        # before any validation can run. Normalize the local to {} instead: the
        # header fields fall back to their defaults and ``validate_workflow``
        # (which reads those parsed attributes) reports the missing
        # ``workflow.id``/``workflow.name``. ``self.data`` is deliberately left
        # holding the raw value, since it is what gets written back out when a
        # definition is serialized. Mirrors the default_options guard below.
        if not isinstance(workflow, dict):
            workflow = {}
        self.id: str = workflow.get("id", "")
        self.name: str = workflow.get("name", "")
        self.version: str = workflow.get("version", "0.0.0")
        self.author: str = workflow.get("author", "")
        self.description: str = workflow.get("description", "")
        self.schema_version: str = data.get("schema_version", "1.0")

        # Defaults
        # Keep malformed values intact until ``validate_workflow`` can report
        # them. ``None`` remains the supported "no defaults" form for options
        # and retains its existing runtime representation as an empty mapping.
        self.default_integration: Any = workflow.get("integration")
        self.default_model: Any = workflow.get("model")
        self.default_reasoning_effort: Any = workflow.get("reasoning_effort")
        self.default_context_size: Any = workflow.get("context_size")
        raw_default_options = workflow.get("options")
        self.default_options: Any = (
            {} if raw_default_options is None else raw_default_options
        )

        # Advisory pre-conditions (spec-kit version / integrations a workflow
        # expects). Validated by ``validate_workflow`` (recognized keys only;
        # see ``_RECOGNIZED_REQUIRES_KEYS``) but NOT enforced at run time — they
        # are not a security boundary. In particular there is no
        # ``requires.permissions`` capability gate: shell steps always run with
        # the user's privileges.
        #
        # Holds the raw parsed value, so before ``validate_workflow`` runs it may
        # be a non-mapping (``None`` for a bare ``requires:``, a list for
        # ``requires: []``, etc.); typed ``Any`` rather than ``dict[str, Any]``
        # to avoid implying it is always a mapping at this point.
        self.requires: Any = data.get("requires", {})

        # Inputs
        self.inputs: dict[str, Any] = data.get("inputs", {})
        self.outputs: Any = data.get("outputs", {})

        # Steps
        self.steps: list[dict[str, Any]] = data.get("steps", [])

    @classmethod
    def from_yaml(cls, path: Path, *, _source=None) -> WorkflowDefinition:
        """Load a workflow definition from a YAML file."""
        if _source is not None:
            definition = cls.from_string(_source.read_text(path.relative_to(_source.path).parts))
            definition.source_path = path
            return definition
        with open(path, encoding="utf-8") as f:
            data = _safe_yaml_load(f, str(path))
        if not isinstance(data, dict):
            msg = f"Workflow YAML must be a mapping, got {type(data).__name__}."
            raise ValueError(msg)
        return cls(data, source_path=path)

    @classmethod
    def from_string(cls, content: str) -> WorkflowDefinition:
        """Load a workflow definition from a YAML string."""
        data = _safe_yaml_load(content, "workflow definition")
        if not isinstance(data, dict):
            msg = f"Workflow YAML must be a mapping, got {type(data).__name__}."
            raise ValueError(msg)
        return cls(data)


def workflow_dir_for(definition: WorkflowDefinition) -> str | None:
    """Return the resolved parent directory of a workflow definition's source."""
    if definition.source_path is None:
        return None
    return str(definition.source_path.resolve().parent)


# -- Workflow Validation --------------------------------------------------

# ID format: lowercase alphanumeric with hyphens
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$|^[a-z0-9]$")
_WORKFLOW_VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+")


def _is_valid_workflow_version(value: object) -> bool:
    return (
        isinstance(value, str)
        and _WORKFLOW_VERSION_PATTERN.fullmatch(value) is not None
    )


# Keys accepted under a workflow's ``requires`` block: the advisory
# pre-conditions documented for workflows (``speckit_version`` and
# ``integrations``). This is the *workflow* schema only — the bundle manifest's
# ``requires`` (see ``bundler/models/manifest.py``) is a separate schema that
# also carries ``tools``/``mcp``; those are not workflow ``requires`` keys.
# Any other key — notably ``permissions`` — is rejected by ``validate_workflow``
# so it is never mistaken for an enforced runtime control.
_RECOGNIZED_REQUIRES_KEYS = frozenset({"speckit_version", "integrations"})


# Valid step types (matching STEP_REGISTRY keys)
def _get_valid_step_types() -> set[str]:
    """Return valid step types from the registry, with a built-in fallback."""
    from . import STEP_REGISTRY
    if STEP_REGISTRY:
        return set(STEP_REGISTRY.keys())
    return {
        "command", "shell", "prompt", "gate", "if", "init", "slot",
        "switch", "while", "do-while", "fan-out", "fan-in", "workflow",
    }


def _dispatch_default_errors(definition: WorkflowDefinition) -> list[str]:
    """Return validation errors for workflow defaults inherited by dispatch steps."""
    errors: list[str] = []

    if (
        definition.default_integration is not None
        and not isinstance(definition.default_integration, str)
    ):
        errors.append(
            "'workflow.integration' must be a string or null, got "
            f"{type(definition.default_integration).__name__} "
            f"({definition.default_integration!r})."
        )

    if (
        definition.default_model is not None
        and not isinstance(definition.default_model, str)
    ):
        errors.append(
            "'workflow.model' must be a string or null, got "
            f"{type(definition.default_model).__name__} "
            f"({definition.default_model!r})."
        )

    if not isinstance(definition.default_options, dict):
        errors.append(
            "'workflow.options' must be a mapping or null, got "
            f"{type(definition.default_options).__name__} "
            f"({definition.default_options!r})."
        )

    # ``null`` and ``""`` leave a dispatch setting unset, and the step checks an
    # expression once it is resolved. An error reports only a malformed value's
    # type and length.
    for name in DISPATCH_SETTINGS:
        value = getattr(definition, f"default_{name}")
        if value is None or value == "" or (isinstance(value, str) and "{{" in value):
            continue
        problem = dispatch_setting_value_error(f"workflow.{name}", value)
        if problem is not None:
            errors.append(problem)

    return errors


def validate_workflow(
    definition: WorkflowDefinition, *, _allow_missing_steps=False, _structural_only=False
) -> list[str]:
    """Validate a workflow definition and return a list of error messages.

    An empty list means the workflow is valid.
    """
    from .composition import validate_outputs

    errors: list[str] = validate_outputs(definition.outputs)

    # -- Schema version ---------------------------------------------------
    # str() so an unquoted ``schema_version: 1.0`` (YAML float) is accepted —
    # rejecting it would print "Unsupported schema_version 1.0. Expected '1.0'."
    if str(definition.schema_version) != "1.0":
        errors.append(
            f"Unsupported schema_version {definition.schema_version!r}. "
            f"Expected '1.0'."
        )

    # -- Top-level fields -------------------------------------------------
    # YAML parses unquoted scalars like ``id: 123`` or ``version: 1.0`` as
    # int/float; check types before regex/string operations so authoring
    # mistakes surface as validation errors instead of tracebacks. Only
    # ``None``/empty-string count as missing so falsey non-strings
    # (``id: 0``, ``name: false``) still get the typed error.
    if definition.id is None or definition.id == "":
        errors.append("Workflow is missing 'workflow.id'.")
    elif not isinstance(definition.id, str):
        errors.append(
            f"'workflow.id' must be a string, got "
            f"{type(definition.id).__name__} ({definition.id!r})."
        )
    elif not _ID_PATTERN.fullmatch(definition.id):
        errors.append(
            f"Workflow ID {definition.id!r} must be lowercase alphanumeric "
            f"with hyphens."
        )

    if definition.name is None or definition.name == "":
        errors.append("Workflow is missing 'workflow.name'.")
    elif not isinstance(definition.name, str):
        errors.append(
            f"'workflow.name' must be a string, got "
            f"{type(definition.name).__name__} ({definition.name!r})."
        )

    if definition.version is None or definition.version == "":
        errors.append("Workflow is missing 'workflow.version'.")
    elif not isinstance(definition.version, str):
        errors.append(
            f"'workflow.version' must be a string, got "
            f"{type(definition.version).__name__} ({definition.version!r}) — "
            f'quote it in YAML (version: "1.0.0").'
        )
    elif not _is_valid_workflow_version(definition.version):
        errors.append(
            f"Workflow version {definition.version!r} is not valid "
            f"semantic versioning (expected X.Y.Z)."
        )

    # Workflow-level dispatch defaults are inherited by command and prompt
    # steps. Validate their shapes before an invalid value reaches dispatch, or
    # (for options) is silently normalized away during construction.
    errors.extend(_dispatch_default_errors(definition))

    # -- Inputs -----------------------------------------------------------
    if not isinstance(definition.inputs, dict):
        errors.append("'inputs' must be a mapping (or omitted).")
    else:
        for input_name, input_def in definition.inputs.items():
            if not isinstance(input_def, dict):
                errors.append(f"Input {input_name!r} must be a mapping.")
                continue
            input_type = input_def.get("type")
            if input_type and input_type not in ("string", "number", "boolean"):
                errors.append(
                    f"Input {input_name!r} has invalid type {input_type!r}. "
                    f"Must be 'string', 'number', or 'boolean'."
                )

            # ``enum`` must be a list. Checked here — not only via the
            # ``_coerce_input`` call below — because that call is reached only
            # when a ``default`` is present, and the ``integration: auto`` case
            # strips ``enum`` before coercing; a scalar/string ``enum`` on an
            # input with no default (or the auto-integration default) would
            # otherwise slip through here and then crash ``_resolve_inputs`` with
            # a raw ``TypeError`` at run time. ``None`` means "no enum".
            enum_values = input_def.get("enum")
            if enum_values is not None and not isinstance(enum_values, list):
                errors.append(
                    f"Input {input_name!r} has invalid 'enum': must be a list, "
                    f"got {type(enum_values).__name__}."
                )

            # Validate the default eagerly so authoring mistakes (e.g. a
            # default not in the declared enum, or a non-numeric default for
            # a number input) surface at install/validation time instead of
            # at workflow-execution time. ``"auto"`` for the integration
            # input is a runtime-resolved sentinel, so only the
            # enum-membership check is exempted for that exact case — the
            # declared type is still enforced (e.g. ``type: number`` paired
            # with ``default: "auto"`` is still rejected).
            enum_is_valid = enum_values is None or isinstance(enum_values, list)
            if "default" in input_def:
                default_value = input_def["default"]
                is_auto_integration = (
                    input_name == "integration" and default_value == "auto"
                )
                # Strip ``enum`` from the definition handed to ``_coerce_input``
                # when either:
                #   * this is the auto-integration sentinel (enum-membership is
                #     a runtime concern, exempted for ``"auto"``), or
                #   * the ``enum`` is malformed (non-list) and already reported
                #     above — leaving it in would make ``_coerce_input`` re-raise
                #     the same enum-shape error re-framed as an "invalid default"
                #     (a confusing duplicate).
                # Removing *only* ``enum`` (rather than skipping the check
                # entirely) preserves the default's type validation: a
                # ``type: string`` input with ``default: 5, enum: 5`` still
                # reports the wrong-typed default alongside the enum error,
                # instead of hiding it.
                strip_enum = is_auto_integration or not enum_is_valid
                validation_input_def: dict[str, Any] = input_def
                if strip_enum and "enum" in input_def:
                    validation_input_def = {
                        key: value
                        for key, value in input_def.items()
                        if key != "enum"
                    }
                try:
                    WorkflowEngine._coerce_input(
                        input_name, default_value, validation_input_def
                    )
                except ValueError as exc:
                    errors.append(
                        f"Input {input_name!r} has invalid default: {exc}"
                    )

    # -- Requires ---------------------------------------------------------
    # ``requires`` declares advisory pre-conditions (the spec-kit version and
    # integrations a workflow expects). Only a fixed set of keys is recognized;
    # reject anything else so authoring typos surface here instead of being
    # silently ignored at runtime. In particular ``requires.permissions`` is
    # rejected explicitly: it reads like a runtime capability gate, but no such
    # gate exists — a ``shell`` step always runs with the user's privileges, so
    # declaring it would give a false sense of sandboxing.
    #
    # Mirror ``inputs`` validation: an omitted block defaults to ``{}`` and is
    # valid, but any present-but-non-mapping value — ``requires:`` (YAML null),
    # ``requires: []`` or ``requires: ''`` — is an authoring error and must
    # surface here rather than be silently ignored at runtime.
    if not isinstance(definition.requires, dict):
        errors.append("'requires' must be a mapping (or omitted).")
    else:
        for key in definition.requires:
            if key == "permissions":
                errors.append(
                    "'requires.permissions' is not a recognized or "
                    "enforced capability gate — shell steps always run "
                    "with the user's privileges. Remove it and gate "
                    "sensitive steps with a 'gate' step instead."
                )
            elif key not in _RECOGNIZED_REQUIRES_KEYS:
                errors.append(
                    f"Unknown 'requires' key {key!r}. Recognized keys: "
                    f"{', '.join(sorted(_RECOGNIZED_REQUIRES_KEYS))}."
                )

    # -- Steps ------------------------------------------------------------
    if not isinstance(definition.steps, list):
        errors.append("'steps' must be a list.")
        return errors
    if not definition.steps:
        errors.append("Workflow has no steps defined.")

    seen_ids: set[str] = set()
    # ``input_defs`` maps declared workflow input names to their definitions —
    # used by ``_validate_steps`` to cross-reference gate ``verdict_input``
    # bindings (both that the name exists and that its ``enum`` permits the
    # reset sentinel). ``None`` means the inputs block itself is malformed
    # (already reported above); the cross-check is then disabled so one
    # authoring mistake does not cascade into N spurious "undeclared" errors.
    input_defs: dict[str, Any] | None = (
        dict(definition.inputs) if isinstance(definition.inputs, dict) else None
    )
    _validate_steps(
        definition.steps,
        seen_ids,
        errors,
        input_defs,
        allow_missing_steps=_allow_missing_steps,
        structural_only=_structural_only,
    )

    return errors


def _structural_step_validators():
    # Fixed language rules, independent of project registry overrides. These
    # validators inspect configuration only; no plugin implementation is loaded.
    from .step.do_while import DoWhileStep
    from .step.fan_in import FanInStep
    from .step.fan_out import FanOutStep
    from .step.gate import GateStep
    from .step.if_then import IfThenStep
    from .step.slot import SlotStep
    from .step.switch import SwitchStep
    from .step.while_loop import WhileStep
    from .step.workflow import WorkflowStep

    return {cls.type_key: cls() for cls in (
        DoWhileStep, FanInStep, FanOutStep, GateStep, IfThenStep,
        SlotStep, SwitchStep, WhileStep, WorkflowStep,
    )}


def _validate_steps(
    steps: list[dict[str, Any]],
    seen_ids: set[str],
    errors: list[str],
    input_defs: dict[str, Any] | None = None,
    inside_fan_out: bool = False,
    allow_missing_steps: bool = False,
    structural_only: bool = False,
) -> None:
    """Recursively validate a list of steps.

    ``input_defs`` maps declared workflow input names to their definitions (or
    is ``None`` when the inputs block is malformed). ``inside_fan_out`` is
    threaded through nested control-flow steps so gate verdict bindings can be
    rejected anywhere inside a fan-out template.
    """
    structural = _structural_step_validators()
    if not structural_only:
        from . import STEP_REGISTRY

    for step_config in steps:
        if not isinstance(step_config, dict):
            errors.append(f"Step must be a mapping, got {type(step_config).__name__}.")
            continue

        step_id = step_config.get("id")
        if step_id is None or step_id == "":
            errors.append("Step is missing 'id' field.")
            continue
        if not isinstance(step_id, str):
            errors.append(
                f"Step ID must be a string, got "
                f"{type(step_id).__name__} ({step_id!r})."
            )
            continue

        if ":" in step_id:
            errors.append(
                f"Step ID {step_id!r} contains ':' which is reserved "
                f"for engine-generated nested IDs (parentId:childId)."
            )

        if step_id in seen_ids:
            errors.append(f"Duplicate step ID {step_id!r}.")
        seen_ids.add(step_id)

        # Determine step type
        step_type = step_config.get("type", "command")
        if not isinstance(step_type, str):
            # Registry keys are strings. Checking an unhashable YAML value
            # (for example ``type: [shell]`` or a mapping) against the set
            # below raises a raw TypeError before validation can report the
            # authoring mistake. Guard every non-string shape first, matching
            # the typed validation already applied to workflow and step IDs.
            errors.append(
                f"Step {step_id!r}: 'type' must be a string, got "
                f"{type(step_type).__name__} ({step_type!r})."
            )
            continue
        if not step_type.strip():
            errors.append(f"Step {step_id!r}: 'type' must be a non-empty string.")
            continue
        if not structural_only and step_type not in _get_valid_step_types() and not allow_missing_steps:
            errors.append(
                f"Step {step_id!r} has invalid type {step_type!r}."
            )
            continue

        fixed = structural.get(step_type)
        structural_errors = fixed.validate(step_config) if fixed is not None else []
        errors.extend(structural_errors)
        if not structural_only:
            step_impl = STEP_REGISTRY.get(step_type)
            if step_impl is not None:
                errors.extend(
                    error for error in step_impl.validate(step_config)
                    if error not in structural_errors
                )

        if step_type == "slot" and inside_fan_out:
            errors.append(
                f"Slot step {step_id!r} is not supported inside fan-out "
                "templates because overlays cannot address runtime-multiplied "
                "templates."
            )

        # Validate optional `continue_on_error` field. The engine honours
        # this on any step that returns StepStatus.FAILED so the pipeline can route
        # around the failure via a downstream `if` or `switch` (or a
        # `gate` that surfaces the failure to the operator via message
        # interpolation). The field must be a literal boolean —
        # coercion from truthy strings is deliberately not supported so
        # authoring mistakes surface at validation time rather than
        # silently changing run semantics.
        if "continue_on_error" in step_config:
            coe = step_config["continue_on_error"]
            if not isinstance(coe, bool):
                errors.append(
                    f"Step {step_id!r}: 'continue_on_error' must be a "
                    f"boolean, got {type(coe).__name__}."
                )

        # Fan-in: every wait_for id must reference a step declared at or before
        # this point. An id not yet seen is either a typo (unknown step) or a
        # forward reference (the target runs after this fan-in, so its results
        # cannot exist yet) — both are wiring errors that previously surfaced as
        # a silent empty result + COMPLETED. A step that is declared but only
        # conditionally executed (e.g. inside an if/switch branch) is still
        # "seen" here, so a legitimately-empty result at runtime stays valid.
        if step_type == "fan-in":
            wait_for = step_config.get("wait_for")
            if isinstance(wait_for, list):
                for wid in wait_for:
                    if not isinstance(wid, str):
                        # A non-string entry (e.g. YAML `wait_for: [123]`) can
                        # never match a real step id, so the join is silently
                        # empty at runtime — surface it as a wiring error.
                        errors.append(
                            f"Fan-in step {step_id!r}: 'wait_for' entries must "
                            f"be step-id strings, got {type(wid).__name__} "
                            f"({wid!r})."
                        )
                    elif wid == step_id:
                        # The fan-in's own id is already in seen_ids by now, so
                        # a self-reference would pass the membership check below
                        # while still producing an empty join at runtime.
                        errors.append(
                            f"Fan-in step {step_id!r}: 'wait_for' references "
                            f"itself; a fan-in cannot wait for its own results."
                        )
                    elif wid not in seen_ids:
                        errors.append(
                            f"Fan-in step {step_id!r}: 'wait_for' references "
                            f"unknown or not-yet-declared step id {wid!r}."
                        )

        # Gate verdict_input: fan-out items cannot bind shared workflow inputs
        # as per-item verdicts. Outside fan-out, the binding must reference a
        # declared workflow input because ``_resolve_inputs`` drops undeclared
        # names at both initial run and resume. Only check a non-empty string;
        # malformed shapes are already reported by ``GateStep.validate()``.
        if step_type == "gate":
            verdict_input = step_config.get("verdict_input")
            if isinstance(verdict_input, str) and verdict_input:
                if inside_fan_out:
                    errors.append(
                        f"Gate step {step_id!r}: 'verdict_input' is not "
                        "supported inside fan-out templates."
                    )
                elif input_defs is not None and verdict_input not in input_defs:
                    errors.append(
                        f"Gate step {step_id!r}: 'verdict_input' references "
                        f"undeclared input {verdict_input!r}."
                    )
                elif input_defs is not None:
                    # ``on_reject: retry`` resets the bound input to "" before
                    # pausing, and every later resume re-resolves the persisted
                    # inputs through ``_coerce_input``. If the input declares an
                    # ``enum`` that omits "", that reset value is instantly
                    # illegal: the run pauses fine, but the next resume that
                    # supplies any input raises "value '' not in allowed
                    # values", and no verdict can be routed through the gate
                    # again. Require the enum to admit the sentinel so the
                    # retry cycle the field advertises is actually reachable.
                    verdict_def = input_defs.get(verdict_input)
                    enum_values = (
                        verdict_def.get("enum")
                        if isinstance(verdict_def, dict)
                        else None
                    )
                    if (
                        step_config.get("on_reject") == "retry"
                        and isinstance(enum_values, list)
                        and "" not in enum_values
                    ):
                        errors.append(
                            f"Gate step {step_id!r}: on_reject='retry' resets "
                            f"verdict input {verdict_input!r} to '' when the "
                            f"gate is rejected, but that input's 'enum' does "
                            f"not allow ''. Add '' to the enum or use "
                            f"on_reject='abort'/'skip'."
                        )

        # Recursively validate nested steps
        for nested_key in ("then", "else", "steps"):
            nested = step_config.get(nested_key)
            if isinstance(nested, list):
                _validate_steps(
                    nested,
                    seen_ids,
                    errors,
                    input_defs,
                    inside_fan_out=inside_fan_out,
                    allow_missing_steps=allow_missing_steps,
                    structural_only=structural_only,
                )

        # Validate switch cases
        cases = step_config.get("cases")
        if isinstance(cases, dict):
            for _case_key, case_steps in cases.items():
                if isinstance(case_steps, list):
                    _validate_steps(
                        case_steps,
                        seen_ids,
                        errors,
                        input_defs,
                        inside_fan_out=inside_fan_out,
                        allow_missing_steps=allow_missing_steps,
                        structural_only=structural_only,
                    )

        # Validate switch default
        default = step_config.get("default")
        if isinstance(default, list):
            _validate_steps(
                default,
                seen_ids,
                errors,
                input_defs,
                inside_fan_out=inside_fan_out,
                allow_missing_steps=allow_missing_steps,
                structural_only=structural_only,
            )

        # Validate fan-out nested step (template — not added to seen_ids
        # since the engine generates parentId:templateId:index at runtime)
        fan_step = step_config.get("step")
        if isinstance(fan_step, dict):
            fan_errors: list[str] = []
            _validate_steps(
                [fan_step],
                set(),
                fan_errors,
                input_defs,
                inside_fan_out=True,
                allow_missing_steps=allow_missing_steps,
                structural_only=structural_only,
            )
            errors.extend(fan_errors)


# -- Run State Persistence ------------------------------------------------


@dataclass(frozen=True, slots=True)
class _OwnedJSONWriteTarget:
    """Borrow one captured artifact owner without acquiring any resources."""

    owner: RunArtifacts
    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.owner, RunArtifacts):
            raise TypeError("JSON write target requires a run artifact owner")
        if not isinstance(self.name, str) or self.name not in ("state.json", "inputs.json"):
            raise ValueError("Invalid run JSON artifact name")


class RunState:
    """Manages workflow run state for persistence and resume."""

    # ``run_id`` is interpolated into a filesystem path (``runs/<run_id>``)
    # by both ``save()`` and ``load()``. Constrain it to a charset that
    # cannot contain path separators (``/`` ``\``), parent-directory
    # segments (``..``), or NULs — anything that could escape the
    # ``.specify/workflows/runs/`` directory or be mis-interpreted by the
    # filesystem. The first-character anchor blocks IDs that start with
    # ``-`` (which would be mistaken for a CLI flag in error messages
    # and shell completions).
    _RUN_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")

    @classmethod
    def _validate_run_id(cls, run_id: str) -> None:
        """Raise ``ValueError`` if ``run_id`` is not a safe path component.

        This is the single source of truth for what counts as a valid
        ``run_id``. ``__init__`` calls it to reject malformed IDs at
        construction time; ``load`` calls it *before* interpolating the
        ID into a path so a malicious value cannot probe or read files
        outside ``.specify/workflows/runs/<run_id>/``.
        """
        if not isinstance(run_id, str) or not cls._RUN_ID_PATTERN.fullmatch(run_id):
            raise ValueError(
                f"Invalid run_id {run_id!r}: must be alphanumeric with "
                "hyphens/underscores only (and must start with an "
                "alphanumeric character)."
            )

    @staticmethod
    def _validate_installed_origin(
        installed_workflow_id: str | None,
        installed_registry_root: str | None,
    ) -> None:
        """Validate persisted installed-workflow ownership metadata."""
        if installed_workflow_id is not None:
            if not isinstance(installed_workflow_id, str):
                raise ValueError(
                    "Invalid run state: 'installed_workflow_id' must be a "
                    f"string or null, got {type(installed_workflow_id).__name__}"
                )
            if not _ID_PATTERN.fullmatch(installed_workflow_id):
                raise ValueError(
                    "Invalid run state: 'installed_workflow_id' must be a "
                    "lowercase alphanumeric workflow ID with hyphens"
                )
        if installed_registry_root is not None:
            if not isinstance(installed_registry_root, str):
                raise ValueError(
                    "Invalid run state: 'installed_registry_root' must be a "
                    f"string or null, got {type(installed_registry_root).__name__}"
                )
            if not installed_registry_root or not Path(
                installed_registry_root
            ).is_absolute():
                raise ValueError(
                    "Invalid run state: 'installed_registry_root' must be "
                    "an absolute path or null"
                )
            if installed_workflow_id is None:
                raise ValueError(
                    "Invalid run state: 'installed_registry_root' requires "
                    "'installed_workflow_id'"
                )

    def __init__(
        self,
        run_id: str | None = None,
        workflow_id: str = "",
        project_root: Path | None = None,
        installed_workflow_id: str | None = None,
        installed_registry_root: str | None = None,
        installed_origin_tracked: bool = True,
    ) -> None:
        # ``run_id is None`` (omitted) → auto-generate. An explicit empty
        # string is *not* the same as "omitted" and must be validated like
        # any other caller-provided value — otherwise ``__init__("")``
        # would silently substitute a UUID while ``load("")`` rejects, and
        # the two entry points would diverge on the empty-string vector.
        if run_id is None:
            self.run_id = str(uuid.uuid4())[:8]
        else:
            self.run_id = run_id
        self._validate_run_id(self.run_id)
        self._validate_installed_origin(
            installed_workflow_id, installed_registry_root
        )
        self.workflow_id = workflow_id
        self.project_root = project_root or Path(".")
        # Identifies the installed workflow (if any) this run was started
        # from, and the project root that owns its registry — set by
        # execute() when the source was resolved to an installed ID (see
        # workflow_run's ownership mapping). None for a direct/non-installed
        # YAML source. ``installed_origin_tracked`` distinguishes those
        # explicit None values from legacy state files that predate both
        # fields, allowing the CLI to conservatively infer same-project
        # registry ownership before resuming.
        self.installed_workflow_id = installed_workflow_id
        self.installed_registry_root = installed_registry_root
        self.installed_origin_tracked = installed_origin_tracked
        self.status = RunStatus.CREATED
        self.current_step_index = 0
        self.current_step_id: str | None = None
        self.step_results: dict[str, dict[str, Any]] = {}
        self.execution: dict[str, Any] | None = None
        self._checkpoint_failed = False
        # The exception this process just recorded as the run's failure (never
        # persisted), so the CLI can tell it apart from an older failure.
        self._recorded_exception: BaseException | None = None
        # Guards step_results mutation and save() so a concurrent fan-out cannot
        # mutate the dict while save() is serializing it (which would raise
        # "dictionary changed size during iteration").
        self._lock = threading.RLock()
        # Reentrant so an execution transition can update views and call save()
        # under the same lock. Step implementations run outside that lock.
        # Serializes append_log's list append + log.jsonl write so concurrent
        # fan-out workers cannot interleave or corrupt log lines. append_log
        # takes _lock first to observe a checkpoint failure atomically, so the
        # order is always _lock -> _log_lock and the two cannot deadlock.
        self._log_lock = threading.Lock()
        self.inputs: dict[str, Any] = {}
        self.workflow_dir: str | None = None
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.updated_at = self.created_at
        self.log_entries: list[dict[str, Any]] = []
        self.error: str | None = None

    @property
    def runs_dir(self) -> Path:
        return self.project_root / ".specify" / "workflows" / "runs" / self.run_id

    @property
    def definition_path(self) -> Path:
        """Snapshot of the workflow definition the run was started with.

        Storage contract: ``resume`` and ``specify workflow definition`` both
        read this file, so its location and persisted shape must not change.
        """
        return self.runs_dir / "workflow.yml"

    def load_definition(self) -> WorkflowDefinition:
        """Load the definition persisted when this run started.

        Raises ``FileNotFoundError`` if no snapshot exists and ``ValueError``
        for invalid YAML or a non-mapping document. Never consults the
        installed workflow.
        """
        artifacts = getattr(self, "_artifacts", None)
        if artifacts is not None:
            path = artifacts.snapshot_path
            data = _safe_yaml_load(artifacts.read_snapshot(), str(path))
            if not isinstance(data, dict):
                raise ValueError(f"Workflow YAML {path} must be a mapping, got {type(data).__name__}.")
            return WorkflowDefinition(data, source_path=path)
        return WorkflowDefinition.from_yaml(self.definition_path)

    def load_workflow_scopes(
        self,
    ) -> list[tuple[list[str], str, WorkflowDefinition]]:
        """Bound workflow calls as ``(scope_path, workflow_id, definition)``.

        Returned in execution order, with the same ``scope_path`` and
        ``workflow_id`` that ``status`` reports. Empty when the run has no
        execution tree. Read-only: the tree is structurally validated but never
        cross-checked against the root workflow snapshot.
        Raises ``ValueError`` if the tree or a frozen definition is unusable.
        """
        tree = self.execution
        if tree is None:
            return []
        from ._execution import bound_scopes, validate_execution

        validate_execution(tree)
        scopes = []
        for path, binding, _ in bound_scopes(tree):
            scopes.append(
                (
                    path,
                    binding["workflow"],
                    WorkflowDefinition.from_string(binding["definition"]),
                )
            )
        return scopes

    def save(self) -> None:
        """Persist current state to disk.

        Held under the run lock and written atomically (temp file + ``os.replace``)
        so a concurrent fan-out can neither mutate ``step_results`` mid-serialization
        nor leave a reader observing a half-written file. Racing writers only
        contend to be last; they never corrupt.
        """
        runs_dir = self.runs_dir
        artifacts = getattr(self, "_artifacts", None)
        if artifacts is None:
            runs_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            if self._checkpoint_failed:
                from ._execution import CheckpointError

                raise CheckpointError("A previous checkpoint failed; reload the run")
            # Stamp updated_at inside the lock so the timestamp matches the
            # snapshot this thread serializes (concurrent savers don't race it).
            self.updated_at = datetime.now(timezone.utc).isoformat()
            state_data = {
                "run_id": self.run_id,
                "workflow_id": self.workflow_id,
                "installed_workflow_id": self.installed_workflow_id,
                "installed_registry_root": self.installed_registry_root,
                "status": self.status.value,
                "current_step_index": self.current_step_index,
                "current_step_id": self.current_step_id,
                "step_results": self.step_results,
                "workflow_dir": self.workflow_dir,
                "created_at": self.created_at,
                "updated_at": self.updated_at,
                "error": self.error,
                "inputs": self.inputs,
            }
            if self.execution is not None:
                state_data["execution"] = self.execution
            try:
                for name, data in (("state.json", state_data), ("inputs.json", {"inputs": self.inputs})):
                    target = runs_dir / name if artifacts is None else _OwnedJSONWriteTarget(artifacts, name)
                    self._atomic_write_json(target, data)
            except Exception as exc:
                # Only write failures poison the instance. A graceful interrupt
                # (KeyboardInterrupt) propagates unchanged: during step
                # execution, execute()/resume() pause the run and re-save from
                # memory. The setup save before execution is outside that
                # handler; an interrupt after it replaces state.json leaves the
                # run `running`.
                from ._execution import CheckpointError

                self._checkpoint_failed = True
                raise CheckpointError(str(exc)) from exc

    @staticmethod
    def _atomic_write_json(path: Path | _OwnedJSONWriteTarget, data: dict[str, Any]) -> None:
        """Write *data* as indented JSON to *path* atomically (temp + ``os.replace``)."""
        if isinstance(path, _OwnedJSONWriteTarget):
            path.owner.write_text(path.name, json.dumps(data, indent=2, ensure_ascii=False))
            return
        fd, tmp = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        try:
            try:
                # Keep non-ASCII text readable in these human-auditable records;
                # backslashreplace writes a lone surrogate as its JSON \u escape.
                with borrowed_text_writer(fd, errors="backslashreplace") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
            finally:
                # The wrapper only borrows fd, even if its construction fails.
                # Close once before replacement; never retry a numeric fd.
                os.close(fd)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @classmethod
    def load(cls, run_id: str, project_root: Path, *, _artifacts=None) -> RunState:
        """Load a run state from disk.

        Validates ``run_id`` against ``_RUN_ID_PATTERN`` *before* building
        the lookup path. Without this guard, a caller passing a value like
        ``../escape`` (e.g. via ``specify workflow resume`` CLI argument)
        would interpolate path-traversal segments into
        ``runs_dir`` below, letting ``state_path.exists()`` probe arbitrary
        paths and ``json.load`` read attacker-planted JSON from outside
        the project's ``runs/`` directory. ``__init__`` already runs this
        check on the stored ``state_data["run_id"]``, but that fires
        *after* the file lookup — too late to prevent the disclosure.
        Mirrors the precedent in ``agents._ensure_within_directory``.
        """
        cls._validate_run_id(run_id)
        runs_dir = project_root / ".specify" / "workflows" / "runs" / run_id
        state_path = runs_dir / "state.json"

        try:
            if _artifacts is None:
                from specify_cli._file_handles import read_run_text
                state_data = _safe_json_load(read_run_text(state_path), f"run state for {run_id}")
            else:
                state_data = _safe_json_load(_artifacts.read_text("state.json"), f"run state for {run_id}")
        except FileNotFoundError:
            msg = f"Run state not found: {state_path}"
            raise FileNotFoundError(msg)
        if not isinstance(state_data, dict):
            raise ValueError("Invalid run state: expected a JSON object")
        missing_fields = [
            field
            for field in ("run_id", "workflow_id", "status")
            if field not in state_data
        ]
        if missing_fields:
            raise ValueError(
                "Invalid run state: missing required field(s): "
                + ", ".join(missing_fields)
            )
        if state_data["run_id"] != run_id:
            raise ValueError(
                f"Invalid run state: stored run_id {state_data['run_id']!r} "
                f"does not match requested run_id {run_id!r}"
            )

        workflow_id = state_data["workflow_id"]
        if not isinstance(workflow_id, str) or not _ID_PATTERN.fullmatch(
            workflow_id
        ):
            raise ValueError(
                "Invalid run state: 'workflow_id' must be a lowercase "
                "alphanumeric workflow ID with hyphens"
            )

        has_installed_workflow_id = "installed_workflow_id" in state_data
        has_installed_registry_root = "installed_registry_root" in state_data
        if has_installed_workflow_id != has_installed_registry_root:
            raise ValueError(
                "Invalid run state: installed workflow origin fields must "
                "either both be present or both be absent"
            )

        installed_workflow_id = state_data.get("installed_workflow_id")
        installed_registry_root = state_data.get("installed_registry_root")

        step_results = state_data.get("step_results", {})
        if not isinstance(step_results, dict):
            raise ValueError(
                "Invalid run state: 'step_results' must be a JSON object"
            )
        for step_id, result in step_results.items():
            if not isinstance(result, dict):
                raise ValueError(
                    "Invalid run state: step_results record "
                    f"{step_id!r} must be a JSON object"
                )

        state = cls(
            run_id=state_data["run_id"],
            workflow_id=workflow_id,
            project_root=project_root,
            installed_workflow_id=installed_workflow_id,
            installed_registry_root=installed_registry_root,
            installed_origin_tracked=has_installed_workflow_id,
        )
        state._artifacts = _artifacts
        state.status = RunStatus(state_data["status"])

        # Validate the index shape before restoring it. The upper bound cannot
        # be checked until resume() loads the workflow definition and is handled
        # there. Reject bool explicitly because it subclasses int; otherwise a
        # malformed value could fail during slicing or resume from the wrong step.
        current_step_index = state_data.get("current_step_index", 0)
        if (
            isinstance(current_step_index, bool)
            or not isinstance(current_step_index, int)
            or current_step_index < 0
        ):
            raise ValueError(
                "Invalid run state: 'current_step_index' must be a "
                f"non-negative integer, got {current_step_index!r}"
            )
        state.current_step_index = current_step_index
        state.current_step_id = state_data.get("current_step_id")
        state.step_results = step_results
        state.workflow_dir = state_data.get("workflow_dir")
        state.created_at = state_data.get("created_at", "")
        state.updated_at = state_data.get("updated_at", "")
        state.error = state_data.get("error")
        state.execution = state_data.get("execution")
        if "execution" in state_data:
            from ._execution import validate_execution

            validate_execution(state.execution)
            from ._execution import promote_execution

            promote_execution(state.execution, loading=True)

        inputs_path = runs_dir / "inputs.json"
        if "inputs" not in state_data:
            try:
                if _artifacts is None:
                    from specify_cli._file_handles import read_run_text
                    inputs_data = _safe_json_load(read_run_text(inputs_path), f"run inputs for {run_id}")
                else:
                    inputs_data = _safe_json_load(_artifacts.read_text("inputs.json"), f"run inputs for {run_id}")
            except FileNotFoundError:
                inputs_data = {"inputs": {}}
            if not isinstance(inputs_data, dict):
                raise ValueError(
                    "Invalid run inputs: expected a JSON object"
                )
            inputs = inputs_data.get("inputs", {})
            if not isinstance(inputs, dict):
                raise ValueError(
                    "Invalid run inputs: 'inputs' must be a JSON object"
                )
            state.inputs = inputs

        if "inputs" in state_data:
            if not isinstance(state_data["inputs"], dict):
                raise ValueError("Invalid run inputs: 'inputs' must be a JSON object")
            state.inputs = state_data["inputs"]

        return state

    def append_log(self, entry: dict[str, Any]) -> None:
        """Append a log entry to the run log.

        Held under ``_log_lock`` so concurrent fan-out workers serialize their
        list append and ``log.jsonl`` write rather than interleaving lines.
        The checkpoint-failure check shares ``_lock`` with ``save()``, so no
        worker can log once any checkpoint of this run has failed.
        """
        entry["timestamp"] = datetime.now(timezone.utc).isoformat()
        runs_dir = self.runs_dir
        artifacts = getattr(self, "_artifacts", None)
        if artifacts is None:
            runs_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if self._checkpoint_failed:
                from ._execution import CheckpointError

                raise CheckpointError("A previous checkpoint failed; reload the run")
            with self._log_lock:
                if artifacts is not None:
                    artifacts.append_text("log.jsonl", json.dumps(entry, ensure_ascii=False) + "\n")
                    self.log_entries.append(entry)
                    return
                self.log_entries.append(entry)
                with open(
                    runs_dir / "log.jsonl",
                    "a",
                    encoding="utf-8",
                    errors="backslashreplace",
                ) as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# -- Workflow Engine ------------------------------------------------------


@dataclass
class _PreparedResume:
    """One invocation's loaded snapshot, valid only while its owners are live."""

    engine: WorkflowEngine
    state: RunState
    definition: WorkflowDefinition
    active: bool = True
    consumed: bool = False
    source: Any = None
    read_source: Any = None
    registry_source: Any = None
    registry_root: Path | None = None
    _pending_origin: tuple[str | None, bool] | None = None
    _continuation_ready: bool = False


def _capture_source_selector(project_root):
    """Remember parent traversal before ordinary bootstrap can create prefixes.

    Ordinary runs still trust aliases and may create their project. A lexical
    parent segment is different: bootstrap's normalization could erase an
    invalid earlier component. Only isolation consumes that refusal evidence;
    actual source ownership is acquired against the selected artifacts.
    """
    from .composition import CallError, _own_root

    selector = Path(project_root).absolute()
    if ".." not in selector.parts:
        return selector, None
    try:
        with _own_root(str(selector)):
            pass
    except CallError as exc:
        return selector, str(exc)
    return selector, None


@dataclass(frozen=True, slots=True)
class _DiagnosticView:
    """Detached reporting data, never an execution or filesystem capability."""

    run_id: str
    workflow_id: str
    status: str
    current_step_id: str | None
    current_step_index: int
    error: str | None
    step_results: dict
    execution: dict | None
    exception_id: int
    recorded_for_exception: bool


def _diagnostic_data(value):
    """Copy only plain data without invoking plugin copy/serialization hooks."""
    if type(value) in (str, int, float, bool, type(None)):
        return value
    if type(value) in (list, tuple):
        return [_diagnostic_data(item) for item in value]
    if type(value) is dict:
        return {_diagnostic_data(key): _diagnostic_data(item) for key, item in value.items()}
    raise TypeError("Unsupported workflow diagnostic data")


def _diagnostic_view(state, exc):
    """Project under the state lock, without I/O or retaining the exception.

    Reporting must not replace an escaping exception, even if its state cannot
    be projected. In particular, never deepcopy RunState or reopen artifacts.
    """
    if state is None:
        return None
    try:
        with state._lock:
            return _DiagnosticView(
                **_diagnostic_data({
                    "run_id": state.run_id,
                    "workflow_id": state.workflow_id,
                    "status": state.status.value,
                    "current_step_id": state.current_step_id,
                    "current_step_index": state.current_step_index,
                    "error": state.error,
                    "step_results": state.step_results,
                    "execution": state.execution,
                }),
                exception_id=id(exc),
                recorded_for_exception=state._recorded_exception is exc,
            )
    except BaseException:
        return None


@dataclass(slots=True)
class _DiagnosticCapture:
    view: _DiagnosticView | None = None

    def consume(self, exc):
        view, self.view = self.view, None
        return view if view is not None and view.exception_id == id(exc) else None


_diagnostic_capture: ContextVar[_DiagnosticCapture | None] = ContextVar(
    "workflow_diagnostic_capture", default=None
)


@contextmanager
def _capture_diagnostics():
    """One caller's single-use handoff, cleared even when its handler raises."""
    capture = _DiagnosticCapture()
    token = _diagnostic_capture.set(capture)
    try:
        yield capture
    finally:
        capture.view = None
        _diagnostic_capture.reset(token)


class WorkflowEngine:
    """Orchestrator that loads, validates, and executes workflow definitions."""

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or Path(".")
        self.on_step_start: Any = None  # Callable[[str, str], None] | None
        # Serializes on_step_start so a concurrent fan-out can't interleave the
        # callback's output (the CLI sets it to a console.print lambda). Uncontended
        # for sequential runs.
        self._callback_lock = threading.Lock()
        self._execution_state: ContextVar[RunState | None] = ContextVar(
            "workflow_execution_state", default=None
        )

    @contextmanager
    def _state_scope(self, state):
        """Borrow invocation authority in this thread and restore its caller."""
        token = self._execution_state.set(state)
        try:
            yield
        finally:
            self._execution_state.reset(token)

    def _execution_project_reader(self):
        reader = getattr(self, "_integration_reader", None)
        if reader is not None:
            return reader
        state = self._execution_state.get()
        return getattr(state, "_read_source", None) if state is not None else None

    def _load_integrations(self) -> None:
        from ..integrations import load_installed_integrations
        from ..integrations.installer import (
            IntegrationInstallError,
            unload_installed_integrations,
        )
        from specify_cli._file_handles import _OwnedDirectory
        from ._source_read import SourceDir

        try:
            with ExitStack() as reads:
                reader = self._execution_project_reader()
                if reader is None:
                    # Initial execution has no artifact owner yet. Preserve its
                    # trusted selector aliases and acquire read authority only.
                    try:
                        canonical = self.project_root.resolve(strict=True)
                    except FileNotFoundError:
                        unload_installed_integrations()
                        return
                    owner = reads.enter_context(_OwnedDirectory(canonical))
                    reader = reads.enter_context(
                        SourceDir.from_handle(owner.handle, owner.path)
                    )
                load_installed_integrations(reader.path, _reader=reader)
        except OSError as exc:
            raise IntegrationInstallError(f"Cannot load installed integrations: {exc}") from exc

    def load_workflow(self, source: str | Path, *, _source=None) -> WorkflowDefinition:
        """Load a workflow from an installed ID or a local YAML path.

        Parameters
        ----------
        source:
            Either a workflow ID (looked up in the installed workflows
            directory) or a path to a YAML file.

        Returns
        -------
        A parsed ``WorkflowDefinition`` (not yet validated; call
        ``validate_workflow()`` or ``engine.validate()`` separately).

        Raises
        ------
        FileNotFoundError:
            If the workflow file cannot be found.
        ValueError:
            If the workflow YAML is invalid.
        """
        from .overlay import WorkflowResolver

        path = Path(source).expanduser()

        # Try as a direct file path first
        if path.suffix.lower() in (".yml", ".yaml") and path.is_file():
            return WorkflowDefinition.from_yaml(path)

        # Try as an installed workflow ID, resolving any overlays.
        project_root = _source.path if _source is not None else self.project_root
        resolver = WorkflowResolver(project_root, **({"_source": _source} if _source is not None else {}))
        try:
            return resolver.resolve(str(source))
        except FileNotFoundError:
            # Fall back to the direct workflow.yml path so callers still get
            # the original error when the workflow id is not installed.
            pass

        # Legacy direct path check for workflows installed without registry entries.
        installed_path = (
            project_root / ".specify" / "workflows" / str(source) / "workflow.yml"
        )
        if _source is not None:
            try:
                return WorkflowDefinition.from_yaml(installed_path, _source=_source)
            except FileNotFoundError:
                pass
        elif installed_path.exists():
            return WorkflowDefinition.from_yaml(installed_path)

        msg = f"Workflow not found: {source}"
        raise FileNotFoundError(msg)

    def validate(self, definition: WorkflowDefinition) -> list[str]:
        """Validate a workflow definition."""
        return validate_workflow(definition)

    def _retain_source(self, state):
        """Tie strict source selection to this invocation's artifact object."""
        from specify_cli._file_handles import _directory_identity
        from ._source_read import SourceDir
        from .composition import CallError, _own_root

        with state._lock:
            if state._source_selector_error is not None:
                raise CallError(state._source_selector_error)
            reader = getattr(state, "_source_reader", None)
            if reader is None:
                artifacts = state._artifacts
                # A cached reservation is not proof of the current selector.
                # Keep the freshly checked object rather than reopening its path.
                owner = state._root_stack.enter_context(_own_root(
                    str(state._source_selector),
                    expected=_directory_identity(artifacts.project_handle),
                ))
                reader = state._root_stack.enter_context(SourceDir.from_handle(
                    owner.handle, owner.path,
                ))
                state._source_reader = reader
            return reader

    def _check_execution_handoff(self, state):
        """Reject observed replacement before handing off logical execution paths.

        Retained framework reads do not require this pathname consistency check.
        It does not protect later I/O; owned readers provide that authority.
        """
        from specify_cli._file_handles import _directory_identity
        from .composition import _own_root

        artifacts = state._artifacts
        with _own_root(
            str(artifacts.project_path),
            expected=_directory_identity(artifacts.project_handle),
        ):
            pass

    def execute(
        self,
        definition: WorkflowDefinition,
        inputs: dict[str, Any] | None = None,
        run_id: str | None = None,
        installed_workflow_id: str | None = None,
        installed_registry_root: Path | None = None,
    ) -> RunState:
        """Execute a workflow definition.

        Parameters
        ----------
        definition:
            The validated workflow definition.
        inputs:
            User-provided input values.
        run_id:
            Optional run ID (uses SPECKIT_WORKFLOW_RUN_ID when set, otherwise auto-generated).
        installed_workflow_id, installed_registry_root:
            When the run was started from an installed workflow (as opposed
            to a direct/non-installed YAML source), identifies it and its
            owning registry root so a later ``resume`` can re-check the
            registry's current disabled state before continuing — see
            ``workflow_resume``.

        Returns
        -------
        The final ``RunState`` after execution completes (or pauses).
        """
        capture = _diagnostic_capture.get()
        diagnostic_token = _diagnostic_capture.set(None)
        state = None
        try:
            with self._state_scope(None), ExitStack() as invocation:
                source_selector, selector_error = _capture_source_selector(self.project_root)
                self._load_integrations()
                dispatch_default_errors = _dispatch_default_errors(definition)
                if dispatch_default_errors:
                    raise ValueError(" ".join(dispatch_default_errors))

                from . import STEP_REGISTRY

                effective_run_id = run_id
                if effective_run_id is None:
                    env_run_id = os.environ.get("SPECKIT_WORKFLOW_RUN_ID", "").strip()
                    if env_run_id:
                        effective_run_id = env_run_id

                state = RunState(
                    run_id=effective_run_id,
                    workflow_id=definition.id,
                    project_root=self.project_root,
                    installed_workflow_id=installed_workflow_id,
                    installed_registry_root=(
                        str(installed_registry_root)
                        if installed_registry_root is not None
                        else None
                    ),
                )
                invocation.enter_context(self._state_scope(state))
                state._source_selector = source_selector
                state._source_selector_error = selector_error

                # Validate inputs before creating or replacing any run artifacts.
                resolved_inputs = self._resolve_inputs(definition, inputs or {})

                from ._execution import contains_isolation, new_execution
                from .composition import RootLeases
                from ._source_read import SourceDir

                has_isolation = contains_isolation(definition.steps)
                with ExitStack() as roots:
                    state._artifacts = roots.enter_context(RunArtifacts(
                        self.project_root, state.run_id, create=True,
                        bootstrap_project=not has_isolation,
                    ))
                    state._root_stack = roots
                    state._root_owners = roots.enter_context(RootLeases())
                    state._read_source = roots.enter_context(SourceDir.from_handle(
                        state._artifacts.project_handle, state._artifacts.project_path,
                    ))
                    if has_isolation:
                        self._retain_source(state)
                    # Persist the definition the run was started with. Storage contract
                    # (see RunState.definition_path): read by resume and by
                    # `specify workflow definition`; do not change location or content.
                    snapshot = yaml.safe_dump(definition.data, sort_keys=False, allow_unicode=True)
                    state._artifacts.write_snapshot(snapshot)

                    state.inputs = resolved_inputs
                    state._declared_inputs = (
                        set(definition.inputs) if isinstance(definition.inputs, dict) else set()
                    )
                    workflow_dir = workflow_dir_for(definition)
                    state.workflow_dir = workflow_dir
                    state.status = RunStatus.RUNNING
                    # Even an interruption before traversal must reject older readers
                    # that would otherwise run isolated calls in the source project.
                    if has_isolation:
                        state.execution = new_execution(definition.steps, 0, {})
                    state.save()

                    context = StepContext(
                        inputs=resolved_inputs,
                        default_integration=definition.default_integration,
                        default_model=definition.default_model,
                        default_options=definition.default_options,
                        project_root=str(self.project_root),
                        run_id=state.run_id,
                        workflow_dir=workflow_dir,
                        default_reasoning_effort=definition.default_reasoning_effort,
                        default_context_size=definition.default_context_size,
                    )

                    # Execute steps
                    try:
                        self._execute_steps(definition.steps, context, state, STEP_REGISTRY)
                    except KeyboardInterrupt:
                        state.status = RunStatus.PAUSED
                        state.append_log({"event": "workflow_interrupted"})
                        state.save()
                        return state
                    except Exception as exc:
                        if state._checkpoint_failed:
                            raise
                        state.status = RunStatus.FAILED
                        state.error = str(exc)
                        state._recorded_exception = exc
                        state.append_log({"event": "workflow_failed", "error": str(exc)})
                        state.save()
                        raise

                    if state.status == RunStatus.RUNNING:
                        state.status = RunStatus.COMPLETED
                    state.append_log({"event": "workflow_finished", "status": state.status.value})
                    state.save()
                    return state
        except BaseException as exc:
            # Invocation resources and worker scopes have already unwound.
            if capture is not None:
                capture.view = _diagnostic_view(state, exc)
            raise
        finally:
            _diagnostic_capture.reset(diagnostic_token)

    def resume(
        self,
        run_id: str,
        inputs: dict[str, Any] | None = None,
    ) -> RunState:
        """Resume a paused or failed workflow run.

        When ``inputs`` is provided, the values are merged over the run's
        persisted inputs and re-resolved through the same typed validation
        path used by :meth:`execute`, so the resumed step sees updated
        workflow inputs. Keys not supplied keep their persisted values; an
        empty/``None`` ``inputs`` leaves the run's inputs unchanged.
        """
        with self._prepare_resume(run_id) as prepared:
            self._load_integrations()
            return self._resume_prepared(prepared, inputs)

    @contextmanager
    def _prepare_resume(self, run_id: str) -> Iterator[_PreparedResume]:
        """Load and preflight once, retaining root owners through continuation.

        Both entrypoints use this before loading executable project packages or
        changing origin metadata. Refusal stays outside execution failure saves.
        """
        from specify_cli._file_handles import RunArtifacts

        from ._execution import (
            preflight_execution, contains_isolation, continuing_source_required,
            validate_execution,
        )
        from .composition import RootLeases
        from ._source_read import SourceDir

        capture = _diagnostic_capture.get()
        diagnostic_token = _diagnostic_capture.set(None)
        state = None
        try:
            with self._state_scope(None), ExitStack() as invocation:
                source_selector, selector_error = _capture_source_selector(self.project_root)
                RunState._validate_run_id(run_id)
                with RunArtifacts(self.project_root, run_id) as artifacts:
                    state = RunState.load(run_id, self.project_root, _artifacts=artifacts)
                    state._source_selector = source_selector
                    state._source_selector_error = selector_error
                    invocation.enter_context(self._state_scope(state))
                    if state.status not in (RunStatus.PAUSED, RunStatus.FAILED):
                        msg = f"Cannot resume run {run_id!r} with status {state.status.value!r}."
                        raise ValueError(msg)

                    # Historical roots are checked before fallback resolution or imports.
                    # Refusal remains outside the resume failure handler and writes nothing.
                    with (
                        preflight_execution(state.execution)
                        if state.execution is not None else RootLeases()
                    ) as owners, ExitStack() as reads:
                        reserved = set()
                        for roots in owners.calls.values():
                            for lease in roots.values():
                                if id(lease.owner) not in reserved:
                                    reserved.add(id(lease.owner))
                                    reads.callback(lease.borrow().close)
                        state._root_owners = owners
                        state._root_stack = reads
                        state._read_source = reads.enter_context(SourceDir.from_handle(
                            artifacts.project_handle, artifacts.project_path,
                        ))
                        if state.execution is not None and continuing_source_required(state.execution):
                            self._retain_source(state)

                        try:
                            definition = state.load_definition()
                        except FileNotFoundError:
                            # Ordinary fallback preserves trusted root aliases, but every
                            # project read still refers to the selected artifact project.
                            definition = self.load_workflow(state.workflow_id, _source=state._read_source)

                        if state.current_step_index >= len(definition.steps):
                            msg = (
                                "Invalid run state: 'current_step_index' "
                                f"({state.current_step_index}) is out of range for "
                                f"workflow {state.workflow_id!r} with {len(definition.steps)} "
                                "step(s)."
                            )
                            raise ValueError(msg)
                        if state.execution is not None:
                            validate_execution(
                                state.execution, workflow_steps=definition.steps,
                                current_step_index=state.current_step_index,
                            )
                        required = (
                            continuing_source_required(state.execution)
                            if state.execution is not None
                            else contains_isolation(definition.steps[state.current_step_index:])
                        )
                        if required:
                            self._retain_source(state)
                        prepared = _PreparedResume(
                            self, state, definition, source=getattr(state, "_source_reader", None),
                            read_source=state._read_source,
                        )
                        try:
                            yield prepared
                        finally:
                            prepared._continuation_ready = False
                            prepared.active = False
        except BaseException as exc:
            # Invocation resources and worker scopes have already unwound.
            if capture is not None:
                capture.view = _diagnostic_view(state, exc)
            raise
        finally:
            _diagnostic_capture.reset(diagnostic_token)

    def _resume_prepared(
        self, prepared: _PreparedResume, inputs: dict[str, Any] | None = None
    ) -> RunState:
        """Continue the exact prepared snapshot once, within its owning scope."""
        if prepared.engine is not self or not prepared.active or prepared.consumed:
            raise ValueError(
                "Resume preparation is closed, consumed or belongs to another engine"
            )
        prepared.consumed = True
        try:
            self._check_execution_handoff(prepared.state)
            if prepared._pending_origin is not None:
                state = prepared.state
                state.installed_workflow_id, state.installed_origin_tracked = (
                    prepared._pending_origin
                )
                try:
                    state.save()
                except OSError as exc:
                    from ._execution import CheckpointError

                    raise CheckpointError(str(exc)) from exc
            prepared._continuation_ready = True
            return self._continue_resume(prepared, inputs)
        finally:
            prepared._continuation_ready = False

    def _continue_resume(
        self, prepared: _PreparedResume, inputs: dict[str, Any] | None = None
    ) -> RunState:
        """Consume authority granted by this invocation's real resume handoff."""
        if (
            prepared.engine is not self
            or not prepared.active
            or not prepared.consumed
            or not prepared._continuation_ready
        ):
            raise ValueError(
                "Resume continuation is closed, consumed, unready or belongs to another engine"
            )
        prepared._continuation_ready = False
        state, definition = prepared.state, prepared.definition
        dispatch_default_errors = _dispatch_default_errors(definition)
        if dispatch_default_errors:
            raise ValueError(" ".join(dispatch_default_errors))

        state._declared_inputs = (
            set(definition.inputs) if isinstance(definition.inputs, dict) else set()
        )

        # Merge any newly-supplied inputs over the persisted ones and
        # re-validate through the same typing path as the initial run.
        if inputs:
            state.inputs = self._merge_inputs(definition, state.inputs, inputs)

        # Restore context
        context = StepContext(
            inputs=state.inputs,
            steps=state.step_results,
            default_integration=definition.default_integration,
            default_model=definition.default_model,
            default_options=definition.default_options,
            project_root=str(self.project_root),
            run_id=state.run_id,
            is_resume=True,
            workflow_dir=state.workflow_dir,
            default_reasoning_effort=definition.default_reasoning_effort,
            default_context_size=definition.default_context_size,
        )

        from . import STEP_REGISTRY

        # Resume from the current step — re-execute it so gates
        # can prompt interactively again.
        remaining_steps = definition.steps[state.current_step_index :]
        step_offset = state.current_step_index
        from ._execution import contains_isolation, new_execution

        if state.execution is None and contains_isolation(remaining_steps):
            state.execution = new_execution(remaining_steps, step_offset, context.steps)
        if state.execution is not None:
            from ._execution import promote_execution

            promote_execution(state.execution)
        state.error = None
        state.status = RunStatus.RUNNING
        state.save()

        try:
            self._execute_steps(
                remaining_steps, context, state, STEP_REGISTRY,
                step_offset=step_offset,
                rebind=bool(inputs),
            )
        except KeyboardInterrupt:
            state.status = RunStatus.PAUSED
            state.save()
            state.append_log({"event": "workflow_interrupted"})
            return state
        except Exception as exc:
            if state._checkpoint_failed:
                raise
            state.status = RunStatus.FAILED
            state.error = str(exc)
            state._recorded_exception = exc
            state.save()
            state.append_log({"event": "resume_failed", "error": str(exc)})
            raise

        if state.status == RunStatus.RUNNING:
            state.status = RunStatus.COMPLETED
        state.save()
        state.append_log({"event": "workflow_finished", "status": state.status.value})
        return state

    def _execute_steps(
        self,
        steps: list[dict[str, Any]],
        context: StepContext,
        state: RunState,
        registry: dict[str, Any],
        *,
        step_offset: int = 0,
        rebind: bool = False,
    ) -> None:
        """Execute or resume the persisted tree (legacy indices adapt once)."""
        from ._execution import Execution, active_step, new_execution
        from copy import deepcopy

        if state.execution is None:
            state.execution = new_execution(steps, step_offset, context.steps)
            state.save()
        context.steps = deepcopy(state.execution.get("initial", {}))
        tree = state.execution["sequence"]
        executor = Execution(self, state, registry, rebind=rebind)
        try:
            outcome, error = executor.run(
                tree, context, (state.workflow_id,), root=True
            )
        finally:
            active = active_step(state.execution)
            if active is not None:
                state.current_step_id = active[2]
        state.status = RunStatus.RUNNING if outcome == "completed" else RunStatus(outcome)
        state.error = error

    def _resolve_inputs(
        self,
        definition: WorkflowDefinition,
        provided: dict[str, Any],
    ) -> dict[str, Any]:
        """Resolve workflow inputs against definitions and provided values."""
        resolved: dict[str, Any] = {}
        # execute()/resume() accept UNVALIDATED definitions (load_workflow does
        # not validate). A non-mapping ``inputs:`` block (bare ``inputs:`` ->
        # None, or ``inputs: []``) is stored raw, so iterating ``.items()`` here
        # would crash the run with AttributeError. Treat a non-mapping inputs
        # block as "no inputs"; validate_workflow reports the malformed shape
        # via its own isinstance check.
        if not isinstance(definition.inputs, dict):
            return {}
        for name, input_def in definition.inputs.items():
            if not isinstance(input_def, dict):
                continue
            if name in provided:
                # Resolve sentinels for explicitly-provided values too: a
                # caller passing ``{"integration": "auto"}`` (which the
                # workflow prompt advertises as a valid value) must be
                # treated identically to omitting the input and letting the
                # default flow through, so dispatch never sees the literal
                # sentinel.
                value = self._resolve_default(name, provided[name])
            elif "default" in input_def:
                value = self._resolve_default(name, input_def["default"])
            elif input_def.get("required", False):
                msg = f"Required input {name!r} not provided."
                raise ValueError(msg)
            else:
                continue

            # When the ``integration`` default could not be resolved against
            # project state and falls back to the literal ``"auto"``
            # sentinel, strip ``enum`` from the input definition before
            # coercion so a workflow that lists specific integrations in
            # ``enum`` does not crash at runtime on the sentinel value.
            # NOTE: only enum-membership is skipped; ``_coerce_input``
            # still enforces the declared ``type`` against the filtered
            # definition (``string`` rejects non-strings, ``number`` rejects
            # bools and uncoercible values, ``boolean`` rejects non-bools),
            # so ill-typed values still fail fast here.
            #
            # ``execute()`` accepts unvalidated definitions, so a malformed
            # (non-list) ``enum`` can reach here. Only strip a *list* ``enum``:
            # a scalar/string ``enum`` must stay in the definition so
            # ``_coerce_input`` raises the clean shape ``ValueError`` instead of
            # being silently exempted by the ``auto`` membership skip (which
            # would otherwise let ``enum: 5`` resolve successfully).
            coerce_input_def = input_def
            if (
                name == "integration"
                and value == "auto"
                and isinstance(input_def.get("enum"), list)
            ):
                coerce_input_def = {
                    key: val
                    for key, val in input_def.items()
                    if key != "enum"
                }
            resolved[name] = self._coerce_input(name, value, coerce_input_def)
        return resolved

    def _merge_inputs(
        self,
        definition: WorkflowDefinition,
        previous: dict[str, Any],
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        """Resolve updates over an existing input snapshot."""
        return self._resolve_inputs(definition, {**previous, **updates})

    def _resolve_default(self, name: str, default: Any) -> Any:
        """Resolve special default sentinels against project state.

        For the ``integration`` input, ``"auto"`` resolves to the integration
        recorded in ``.specify/integration.json`` so workflows dispatch to the
        AI the project was actually initialized with, instead of a hardcoded
        value baked into the workflow YAML.
        """
        if name == "integration" and default == "auto":
            resolved = self._load_project_integration()
            if resolved is not None:
                return resolved
        return default

    def _load_project_integration(self) -> str | None:
        """Read the default integration key from ``.specify/integration.json``.

        Delegates parsing and schema validation to
        :func:`try_read_integration_json` — the same low-level helper used by
        the CLI — so the engine cannot drift from CLI behavior on the parse
        path. Returns ``None`` when the file is missing, malformed, or
        written by a newer CLI; callers fall back to the literal default.
        """
        reader = self._execution_project_reader()
        state, error = try_read_integration_json(
            reader.path if reader is not None else self.project_root,
            **({"_reader": reader} if reader is not None else {}),
        )
        if state is None or error is not None:
            return None
        return default_integration_key(state)

    @staticmethod
    def _coerce_input(
        name: str, value: Any, input_def: dict[str, Any]
    ) -> Any:
        """Coerce a provided input value to the declared type."""
        input_type = input_def.get("type", "string")
        enum_values = input_def.get("enum")

        # ``enum`` must be a list. A scalar (``enum: 5``, ``enum: true``) makes
        # the ``value not in enum_values`` membership test below raise a raw
        # ``TypeError`` ("argument of type 'int' is not ... iterable"), which
        # escapes ``validate_workflow``'s ``except ValueError`` and breaks its
        # "return errors, never raise" contract — and crashes ``_resolve_inputs``
        # outright at run time. A bare string is just as wrong: ``value in "abc"``
        # is a silent substring/character test, not enum membership. Require a
        # list so both forms fail fast with a clear message. ``None`` means "no
        # enum" and is left alone.
        if enum_values is not None and not isinstance(enum_values, list):
            msg = (
                f"Input {name!r} has invalid 'enum': must be a list, got "
                f"{type(enum_values).__name__}."
            )
            raise ValueError(msg)

        if input_type == "number":
            # Reject bools explicitly: ``bool`` is a subclass of ``int`` so
            # ``float(True)`` succeeds and would silently coerce a YAML
            # authoring mistake like ``type: number`` + ``default: true``
            # into ``1``. Fail fast instead.
            if isinstance(value, bool):
                msg = f"Input {name!r} expected a number, got {value!r}."
                raise ValueError(msg)
            try:
                # Preserve integers (including CLI strings) before float can
                # round identifiers or timestamps above 2**53.
                if isinstance(value, (str, int)):
                    try:
                        value = int(value)
                    except ValueError:
                        value = float(value)
                else:
                    value = float(value)
                if value == int(value):
                    value = int(value)
            except (ValueError, TypeError, OverflowError):
                # OverflowError: `int(value)` raises it for an infinite float
                # (e.g. a `default: .inf` authoring mistake), which would
                # otherwise escape validate_workflow's `except ValueError` and
                # break its "return errors, never raise" contract. Surface it as
                # the same clean "expected a number" error as NaN does.
                msg = f"Input {name!r} expected a number, got {value!r}."
                raise ValueError(msg) from None
        elif input_type == "boolean":
            if isinstance(value, str):
                if value.lower() in ("true", "1", "yes"):
                    value = True
                elif value.lower() in ("false", "0", "no"):
                    value = False
                else:
                    msg = f"Input {name!r} expected a boolean, got {value!r}."
                    raise ValueError(msg)
            elif not isinstance(value, bool):
                msg = f"Input {name!r} expected a boolean, got {value!r}."
                raise ValueError(msg)
        elif input_type == "string":
            # Without this, ``type: string`` accepts any Python value
            # (numbers, lists, dicts) because nothing else rejects it —
            # YAML ``default: 5`` would slip through. Require an actual
            # string so authoring mistakes fail at resolve time.
            if not isinstance(value, str):
                msg = f"Input {name!r} expected a string, got {value!r}."
                raise ValueError(msg)

        if enum_values is not None and value not in enum_values:
            msg = (
                f"Input {name!r} value {value!r} not in allowed "
                f"values: {enum_values}."
            )
            raise ValueError(msg)

        return value

    def list_runs(self) -> list[dict[str, Any]]:
        """List all workflow runs in the project."""
        runs_dir = self.project_root / ".specify" / "workflows" / "runs"
        if not runs_dir.exists():
            return []

        runs: list[dict[str, Any]] = []
        for run_dir in sorted(runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            state_path = run_dir / "state.json"
            if state_path.exists():
                try:
                    with open(state_path, encoding="utf-8") as f:
                        state_data = json.load(f)
                except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                    continue
                if not isinstance(state_data, dict) or "run_id" not in state_data:
                    continue
                runs.append(state_data)
        return runs


class WorkflowAbortError(Exception):
    """Raised when a workflow is aborted (e.g., gate rejection)."""
