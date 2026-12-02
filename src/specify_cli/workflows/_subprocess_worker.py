"""Production worker: common Execution traversal with a synchronous transition sink."""

from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import yaml

from ._subprocess import (
    Channel,
    ProtocolError,
    cancel_captures,
    encode,
    envelope,
    execution_scope,
    StructuralLookup,
)


def run(incoming, outgoing, verify_packages, *, handoff=None):
    from . import STEP_REGISTRY, load_custom_steps
    from ._execution import Execution, Occurrence, check_node, check_sequence
    from .base import StepContext
    from ._source_read import SourceDir
    from specify_cli._file_handles import _directory_identity
    from .engine import WorkflowDefinition, WorkflowEngine, validate_workflow
    from .function import load_workflow_functions

    executor = None
    root_owners = ExitStack()
    finished = threading.Event()

    def lost_controller():
        # Independent of the workload thread, which may be blocked in a step.
        # Nested workers own separate groups; close their control first.
        if finished.is_set():
            return
        with execution_scope(executor), cancel_captures():
            pass
        os._exit(1)

    channel = Channel(incoming, outgoing, on_eof=lost_controller)
    identity = None
    revision = 0
    lock = threading.RLock()
    try:
        start = channel.receive()
        if start["kind"] != "start" or start["revision"] != 0:
            raise ProtocolError("Expected initial start frame")
        identity, payload = start["identity"], start["payload"]
        if (
            set(payload)
            != {
                "node",
                "config",
                "ancestry",
                "path",
                "qualified",
                "is_resume",
                "inside_fan_out",
                "rebind",
                "decision_inputs",
            }
            or not isinstance(payload["decision_inputs"], list)
            or any(not isinstance(name, str) for name in payload["decision_inputs"])
            or not isinstance(payload["config"], dict)
            or payload["config"].get("type") != "workflow"
            or not isinstance(payload["ancestry"], list)
            or not payload["ancestry"]
            or any(not isinstance(p, str) for p in payload["ancestry"])
            or not isinstance(payload["path"], list)
            or any(type(p) not in {int, str} for p in payload["path"])
            or not isinstance(payload["qualified"], str)
            or any(
                type(payload[k]) is not bool
                for k in ("is_resume", "inside_fan_out", "rebind")
            )
        ):
            raise ProtocolError("Invalid start payload")
        node = payload["node"]
        check_node(payload["config"], node)
        binding = node["binding"]
        metadata = binding["execution"]
        root, source = Path(metadata["project_root"]), Path(metadata["source_root"])
        if handoff is None:
            raise ProtocolError("Missing owned directory handoff")
        for role in ("source", "project"):
            if handoff[role + "_identity"] != metadata[role + "_identity"]:
                raise ProtocolError("Root handoff differs from start metadata")
            _directory_identity(handoff[role], metadata[role + "_identity"])
        if os.name == "nt":
            from specify_cli._file_handles import _windows_handle
            with _windows_handle(Path('.'), directory=True, traverse=True) as cwd:
                _directory_identity(cwd, metadata["project_identity"])
        else:
            from specify_cli._file_handles import _source_directory_flags
            cwd = os.open('.', _source_directory_flags())
            try:
                _directory_identity(cwd, metadata["project_identity"])
            finally:
                os.close(cwd)
        source_reader = root_owners.enter_context(SourceDir.from_handle(handoff["source"], source))
        definition = WorkflowDefinition(yaml.safe_load(binding["definition"]))
        check_sequence(node["children"][0], definition.steps, shared=True)
        load_custom_steps(source, **({"_source": source_reader} if source_reader is not None else {}))
        load_workflow_functions(source, **({"_source": source_reader} if source_reader is not None else {}))
        engine = WorkflowEngine(root)
        engine._load_integrations()
        errors = validate_workflow(
            definition, _allow_missing_steps=payload["is_resume"]
        )
        if errors:
            raise ProtocolError("Invalid frozen worker workflow: " + "; ".join(errors))
        verify_packages()
        state = SimpleNamespace(
            project_root=root,
            run_id=identity["run_id"],
            _lock=threading.RLock(),
            _checkpoint_failed=False,
            current_step_id=None,
            current_step_index=0,
            step_results={},
            execution={"sequence": {"nodes": [node]}},
            save=lambda: None,
            append_log=lambda entry: None,
        )
        context = StepContext(
            project_root=str(root),
            run_id=identity["run_id"],
            is_resume=payload["is_resume"],
            inside_fan_out=payload["inside_fan_out"],
        )
        boundary = Occurrence(
            payload["config"],
            node,
            context,
            tuple(payload["ancestry"]),
            tuple(payload["path"]),
            False,
            payload["qualified"],
        )

        lookup = StructuralLookup(boundary)
        positions = {id(node): ()}
        positions.update((id(local.node), pos) for pos, local in lookup.descendants())

        def ack():
            message = channel.receive()
            if message != envelope("ack", identity, revision):
                raise ProtocolError("Invalid checkpoint ACK")

        def transition(operation, occurrence, changes, publish, announce, input_update):
            nonlocal revision
            with lock:
                position = positions.get(id(occurrence.node))
                if position is None:
                    raise ProtocolError("Worker transition outside child subtree")
                owner = lookup.resolve(position)[1]
                inputs = (
                    input_update[1]
                    if input_update is not None
                    else owner["inputs"]
                    if owner is not None
                    else None
                )
                message = envelope(
                    "transition",
                    identity,
                    revision + 1,
                    position=list(position),
                    operation=operation,
                    changes=deepcopy(changes),
                    publish=publish,
                    announce=announce,
                    inputs=deepcopy(inputs),
                )
                encode(message)  # A rejected value has not consumed a revision.
                revision += 1
                channel.send(message)
                ack()
                if "children" in changes:
                    from dataclasses import replace

                    candidate = replace(occurrence, node={**occurrence.node, **changes})
                    start = len(occurrence.node.get("children", []))
                    positions.update(
                        (id(local.node), pos)
                        for pos, local in lookup.descendants(candidate, position, start)
                    )

        executor = Execution(
            engine,
            state,
            STEP_REGISTRY,
            rebind=payload["rebind"],
            transition_sink=transition,
            source_root=source,
            isolated=True,
            source_reader=source_reader,
        )
        executor.call_decisions[id(node)] = set(payload["decision_inputs"])
        channel.send(envelope("ready", identity))
        with execution_scope(executor):
            result = executor.bound_workflow(boundary, definition)
        with lock:
            channel.send(envelope("finalize", identity, revision))
            ack()
            channel.send(
                envelope(
                    "result",
                    identity,
                    revision,
                    status=result.status.value,
                    output=result.output,
                    error=result.error,
                )
            )
        finished.set()
    except BaseException as exc:
        if identity is not None:
            with lock:
                if isinstance(exc, KeyboardInterrupt):
                    message = envelope("interrupt", identity, revision)
                elif isinstance(exc, SystemExit):
                    code = exc.code
                    if type(code) not in {str, int, type(None)}:
                        message = envelope(
                            "exception",
                            identity,
                            revision,
                            category="base",
                            type="SystemExit",
                            text="Remote SystemExit code must be an int, string or null",
                        )
                    else:
                        message = envelope("system_exit", identity, revision, code=code)
                else:
                    message = envelope(
                        "exception",
                        identity,
                        revision,
                        category="exception" if isinstance(exc, Exception) else "base",
                        type=type(exc).__name__[:256],
                        text=str(exc)[:4096],
                    )
                try:
                    channel.send(message)
                except (OSError, EOFError, ProtocolError):
                    pass
        else:
            raise
        finished.set()
    finally:
        finished.set()
        with execution_scope(executor), cancel_captures():
            pass
        channel.close()
        if executor is not None:
            executor.root_stack.close()
        from . import _unload_custom_steps
        from .function.loader import _unload_custom_functions

        _unload_custom_steps()
        _unload_custom_functions()
        root_owners.close()
