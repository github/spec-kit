"""Typed workflow-call boundary; execution and persistence belong to the engine."""

from __future__ import annotations

from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
from typing import Any

from specify_cli._file_policy import ProjectPolicyError, own_nofollow_directory

from .base import StepContext
from .expressions import evaluate_expression

RESERVED_OUTPUT_NAMES = frozenset(
    {
        "workflow",
        "status",
        "error",
        "aborted",
        "integration",
        "model",
        "options",
        "input",
    }
)
MAX_COMPOSITION_DEPTH = 16


class CallError(ValueError):
    """A treatable violation of the workflow-call boundary."""


def require_json(value: Any) -> None:
    """Reject lossy/non-JSON values, including cycles, before checkpointing."""
    try:
        encoded = json.dumps(value, allow_nan=False)
        if json.loads(encoded) != value:
            raise ValueError("JSON encoding changes the value")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Value is not JSON-safe: {exc}") from exc


def validate_call(config: dict[str, Any]) -> list[str]:
    from .engine import _ID_PATTERN
    from .overlay.schema import _RESERVED_WORKFLOW_IDS

    errors = []
    target = config.get("workflow")
    if not isinstance(target, str):
        errors.append("'workflow' must be a string")
    elif "{{" not in target and (
        not _ID_PATTERN.fullmatch(target) or target in _RESERVED_WORKFLOW_IDS
    ):
        errors.append("'workflow' must be an exact, safe, non-reserved workflow ID")
    mapping = config.get("input", {})
    if not isinstance(mapping, dict) or any(not isinstance(k, str) for k in mapping):
        errors.append("'input' must be a mapping with string keys")
    else:
        try:
            require_json(mapping)
        except ValueError as exc:
            errors.append(str(exc))
    errors.extend(validate_execution_config(config))
    return errors


def validate_execution_config(config):
    """The execution boundary is opt-in and has no implicit launch defaults."""
    if "execution" not in config:
        return []
    value = config["execution"]
    if not isinstance(value, dict):
        return ["'execution' must be a mapping"]
    mode = value.get("mode")
    if not isinstance(mode, str) or mode not in {"in-process", "subprocess"}:
        return ["'execution.mode' must be literal 'in-process' or 'subprocess'"]
    if mode == "in-process":
        return (
            []
            if set(value) == {"mode"}
            else ["In-process execution accepts only 'mode'"]
        )
    errors = []
    if set(value) - {"mode", "project_root", "timeout"}:
        errors.append("Unknown subprocess execution keys")
    root = value.get("project_root")
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        errors.append("'execution.project_root' must be a nonempty NUL-free string")
    if "timeout" in value and not valid_timeout(value["timeout"]):
        errors.append("'execution.timeout' must be a finite positive number")
    return errors


def valid_timeout(value):
    try:
        return type(value) in {int, float} and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def _root_path(value, base=None):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise CallError("Execution root must resolve to a nonempty NUL-free string")
    path = Path(value)
    if os.name == "nt" and bool(path.drive) != bool(path.root):
        raise CallError("Execution root must not be drive-relative or root-relative")
    if not path.is_absolute():
        if base is None:
            raise CallError("Stored execution root must be absolute")
        path = Path(base).absolute() / path
    return path


def _own_root(value, base=None, expected=None):
    try:
        return own_nofollow_directory(_root_path(value, base), expected)
    except ProjectPolicyError as exc:
        raise CallError(f"Cannot use bound execution root: {exc}") from exc


def checked_root(value, base=None):
    """Compatibility spelling only; binding and launch retain owned references."""
    with _own_root(value, base) as owner:
        return str(owner.path)


def bind_execution(config, context, source_root, *, stack=None):
    value = config.get("execution", {"mode": "in-process"})
    if value["mode"] == "in-process":
        return None
    root = evaluate_expression(value["project_root"], context)
    with ExitStack() as acquired:
        source = acquired.enter_context(_own_root(os.fspath(source_root), os.getcwd()))
        project = acquired.enter_context(
            _own_root(root, context.project_root or os.getcwd())
        )
        result = {
            "mode": "subprocess",
            "source_root": str(source.path),
            "project_root": str(project.path),
            "timeout": value.get("timeout"),
            "source_identity": source.identity,
            "project_identity": project.identity,
        }
        if stack is not None:
            stack.enter_context(acquired.pop_all())
        return result


def check_bound_execution(value, *, paths=False, require_identity=False):
    """Structural inspection does not enroll or open historical roots."""
    from specify_cli._file_handles import _check_directory_identity

    basic = {"mode", "source_root", "project_root", "timeout"}
    identities = {"source_identity", "project_identity"}
    if (
        not isinstance(value, dict)
        or set(value) not in (basic, basic | identities)
        or value["mode"] != "subprocess"
        or (value["timeout"] is not None and not valid_timeout(value["timeout"]))
    ):
        raise CallError("Invalid bound execution metadata")
    if require_identity and not identities <= value.keys():
        raise CallError(
            "Unfinished historical isolated binding lacks root identity; cannot resume"
        )
    for role in ("source", "project"):
        _root_path(value[role + "_root"])
        if role + "_identity" in value:
            _check_directory_identity(value[role + "_identity"])
    if paths:
        with bound_roots(value):
            pass


def bound_roots(value):
    """Independently verify both roles; retain them through checkpoint/launch."""
    check_bound_execution(value, require_identity=True)
    acquired = ExitStack()
    try:
        roots = {}
        for role in ("source", "project"):
            owner = acquired.enter_context(
                _own_root(value[role + "_root"], expected=value[role + "_identity"])
            )
            if str(owner.path) != value[role + "_root"]:
                raise CallError("Bound execution root changed")
            roots[role] = owner
        # ExitStack supports explicit role lookup without serializing handles.
        acquired.roots = roots
        return acquired
    except BaseException:
        acquired.close()
        raise


def validate_runtime_call(config: dict[str, Any]) -> None:
    """Raise a call-boundary error for an invalid authored call shape."""
    errors = validate_call(config)
    if errors:
        raise CallError("; ".join(errors))


def validate_outputs(outputs: Any) -> list[str]:
    from .engine import _ID_PATTERN

    if not isinstance(outputs, dict):
        return ["'outputs' must be a mapping"]
    errors = []
    for name, entry in outputs.items():
        if not isinstance(name, str) or not _ID_PATTERN.fullmatch(name):
            errors.append(f"Output {name!r} must be a safe identifier")
        elif name in RESERVED_OUTPUT_NAMES:
            errors.append(f"Output {name!r} is reserved")
        if not isinstance(entry, dict) or set(entry) != {"value"}:
            errors.append(f"Output {name!r} must contain exactly 'value'")
        else:
            try:
                require_json(entry["value"])
            except ValueError as exc:
                errors.append(f"Output {name!r}: {exc}")
    return errors


def resolve_target(project_root: Path, target: Any, ancestry: tuple[str, ...], *, _source=None):
    from .catalog import WorkflowRegistry
    from .engine import _ID_PATTERN, validate_workflow
    from .overlay import WorkflowResolver
    from .overlay.schema import _RESERVED_WORKFLOW_IDS

    if _source is not None:
        project_root = _source.path

    try:
        if not isinstance(target, str) or not _ID_PATTERN.fullmatch(target):
            raise CallError("Workflow target must be an exact safe workflow ID")
        if target in _RESERVED_WORKFLOW_IDS:
            raise CallError(f"Workflow {target!r} is reserved")
        if target in ancestry:
            raise CallError(
                f"Workflow composition cycle: {' -> '.join((*ancestry, target))}"
            )
        if len(ancestry) > MAX_COMPOSITION_DEPTH:
            raise CallError(
                f"Workflow composition exceeds maximum depth {MAX_COMPOSITION_DEPTH}"
            )
        metadata = WorkflowRegistry(project_root, **({"_source": _source} if _source is not None else {})).get(target)
        if not isinstance(metadata, dict):
            raise CallError(f"Workflow {target!r} is not installed")
        if not metadata.get("enabled", True):
            raise CallError(f"Workflow {target!r} is disabled")
        definition = WorkflowResolver(project_root, **({"_source": _source} if _source is not None else {})).resolve(target)
        if definition.id != target:
            raise CallError(
                f"Workflow {target!r} resolves to mismatched ID {definition.id!r}"
            )
        errors = validate_workflow(definition)
        if errors:
            raise CallError(f"Invalid workflow {target!r}: {'; '.join(errors)}")
        return definition
    except CallError:
        raise
    except (OSError, ValueError) as exc:
        raise CallError(str(exc)) from exc


def bind_inputs(
    engine,
    definition,
    config: dict[str, Any],
    context: StepContext,
    previous: dict[str, Any] | None = None,
):
    mapping = config.get("input", {})
    if not isinstance(mapping, dict) or any(not isinstance(k, str) for k in mapping):
        raise CallError("'input' must be a mapping with string keys")
    provided = {
        key: evaluate_expression(value, context) for key, value in mapping.items()
    }
    try:
        require_json(provided)
        unknown = provided.keys() - definition.inputs.keys()
        if unknown:
            raise CallError(
                f"Undeclared inputs for workflow {definition.id!r}: {sorted(unknown)}"
            )
        resolved = (
            engine._resolve_inputs(definition, provided)
            if previous is None
            else engine._merge_inputs(definition, previous, provided)
        )
        require_json(resolved)
        return resolved
    except CallError:
        raise
    except (TypeError, ValueError, RecursionError) as exc:
        raise CallError(str(exc)) from exc


def evaluate_outputs(definition, context: StepContext) -> dict[str, Any]:
    errors = validate_outputs(definition.outputs)
    if errors:
        raise CallError("; ".join(errors))
    output = {
        name: evaluate_expression(entry["value"], context)
        for name, entry in definition.outputs.items()
    }
    try:
        require_json(output)
        return output
    except (TypeError, ValueError, RecursionError) as exc:
        raise CallError(str(exc)) from exc


def mapped_decision_inputs(config, reachable):
    """Names explicitly carried from resumable caller inputs into this scope."""
    from .expressions import _collect_leaves
    from .expressions.template import _find_block_close

    names = set()
    for name, value in config.get("input", {}).items():
        if not isinstance(value, str):
            continue
        start = value.find("{{")
        while start >= 0:
            end = _find_block_close(value, start)
            if end < 0:
                break
            leaves = _collect_leaves(value[start + 2 : end])
            if any(leaf == f"inputs.{key}" for key in reachable for leaf in leaves):
                names.add(name)
                break
            start = value.find("{{", end + 2)
    return names


def isolated_gate_error(config, declared, reachable, values, inside_fan_out):
    """An isolated gate cannot ask its DEVNULL stdin for a new decision."""
    verdict = config.get("verdict_input")
    resumable = isinstance(verdict, str) and verdict in reachable
    fixed = values.get(verdict) if isinstance(verdict, str) else None
    options = config.get("options", ["approve", "reject"])
    valid_options = (
        isinstance(options, list)
        and bool(options)
        and all(isinstance(o, str) for o in options)
    )
    choice = (
        next(
            (
                o.lower()
                for o in options
                if isinstance(fixed, str) and fixed != "" and o.lower() == fixed.lower()
            ),
            None,
        )
        if valid_options
        else None
    )
    fixed_can_finish = choice is not None and (
        choice not in {"reject", "abort"} or config.get("on_reject", "abort") != "retry"
    )
    if (
        inside_fan_out
        or not isinstance(verdict, str)
        or verdict not in declared
        or (not resumable and not fixed_can_finish)
    ):
        return (
            f"Unsupported isolated gate {config.get('id', '?')!r}: declare a verdict_input and map it "
            "from a root resume input through every workflow call; gates inside fan-out "
            "must be moved before or after the batch."
        )
    return None


def check_isolated_gates(
    steps, declared, reachable, values, inside_fan_out=False, nodes=None
):
    """Check authored decision paths before launch; runtime checks cover expansions."""
    for index, config in enumerate(steps):
        node = nodes[index] if nodes is not None else {}
        if node.get("phase") == "done":
            continue
        if config.get("type") == "gate":
            error = isolated_gate_error(
                config, declared, reachable, values, inside_fan_out
            )
            if error:
                raise CallError(error)
        if node.get("children"):
            # Saved branches are frozen. Runtime traversal checks their gates,
            # rather than rejecting unselected or already completed branches.
            continue
        for key in ("then", "else", "steps", "default"):
            if isinstance(config.get(key), list):
                check_isolated_gates(
                    config[key], declared, reachable, values, inside_fan_out
                )
        for branch in (
            config.get("cases", {}).values()
            if isinstance(config.get("cases"), dict)
            else ()
        ):
            if isinstance(branch, list):
                check_isolated_gates(
                    branch, declared, reachable, values, inside_fan_out
                )
        if isinstance(config.get("step"), dict):
            check_isolated_gates([config["step"]], declared, reachable, values, True)


class _RootLease:
    """One reference to a selected native root in an invocation table."""

    def __init__(self, table, key, owner):
        self.table, self.key, self.owner = table, key, owner

    def __getattr__(self, name):
        return getattr(self.owner, name)

    def borrow(self):
        with self.table.lock:
            if self.owner is None:
                raise ValueError("Root lease is closed")
            self.table.entries[self.key][1] += 1
            return _RootLease(self.table, self.key, self.owner)

    def close(self):
        with self.table.lock:
            if self.owner is not None:
                entry = self.table.entries[self.key]
                self.owner = None
                entry[1] -= 1
                if not entry[1]:
                    del self.table.entries[self.key]
                    entry[0].close()


class RootLeases:
    """Live occurrences and resume reservations, never completed-call history."""

    def __init__(self):
        import threading

        self.lock = threading.RLock()
        self.entries = {}
        self.calls = {}
        self.stack = ExitStack()
        self.closed = False

    def acquire(self, value, base=None, expected=None):
        path = _root_path(value, base)
        key = (str(path), json.dumps(expected, sort_keys=True))
        with self.lock:
            if self.closed:
                raise ValueError("Root reservations are closed")
            if expected is not None and key in self.entries:
                owner, count = self.entries[key]
                self.entries[key][1] = count + 1
                return _RootLease(self, key, owner)
            owner = _own_root(str(path), expected=expected)
            key = (str(owner.path), json.dumps(owner.identity, sort_keys=True))
            if key in self.entries:
                owner.close()
                owner = self.entries[key][0]
                self.entries[key][1] += 1
            else:
                self.entries[key] = [owner, 1]
            return _RootLease(self, key, owner)

    def bind(self, node, metadata):
        check_bound_execution(metadata, require_identity=True)
        with self.lock:
            existing = self.calls.get(id(node))
            if existing is not None:
                for role, lease in existing.items():
                    if (
                        str(lease.path) != metadata[role + "_root"]
                        or lease.identity != metadata[role + "_identity"]
                    ):
                        raise CallError("Bound execution root changed")
                return existing
            roots = {}
            try:
                for role in ("source", "project"):
                    roots[role] = self.acquire(
                        metadata[role + "_root"], expected=metadata[role + "_identity"]
                    )
                self.calls[id(node)] = roots
                return roots
            except BaseException:
                for lease in roots.values():
                    lease.close()
                raise

    def select(self, node, config, context, source_root, source_reader=None):
        value = config.get("execution", {"mode": "in-process"})
        if value["mode"] == "in-process":
            return None
        roots = {}
        try:
            roots["source"] = (
                source_reader.fork()
                if source_reader is not None
                else self.acquire(os.fspath(source_root), os.getcwd())
            )
            roots["project"] = self.acquire(
                evaluate_expression(value["project_root"], context),
                context.project_root or os.getcwd(),
            )
            metadata = {"mode": "subprocess", "timeout": value.get("timeout")}
            for role, lease in roots.items():
                metadata[role + "_root"] = str(lease.path)
                metadata[role + "_identity"] = lease.identity
            with self.lock:
                self.calls[id(node)] = roots
            return metadata
        except BaseException:
            for lease in roots.values():
                lease.close()
            raise

    def release(self, node):
        with self.lock:
            pending = [node]
            while pending:
                current = pending.pop()
                for lease in self.calls.pop(id(current), {}).values():
                    lease.close()
                for child in current.get("children", []):
                    pending.extend(child["nodes"])

    def close(self):
        with self.lock:
            self.closed = True
            for roots in self.calls.values():
                for lease in roots.values():
                    lease.close()
            self.calls.clear()
            self.stack.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
