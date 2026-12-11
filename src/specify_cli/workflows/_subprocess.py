"""Private workflow worker protocol and invocation-scoped process supervision.

Only the controller's Execution writes durable progress. A worker transition
blocks until that writer has validated and checkpointed it.
"""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from copy import deepcopy
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import posixpath
import queue
import signal
import struct
import subprocess
import sys
import sysconfig
import threading
import time
import uuid

from specify_cli.integrations import _capture

MAX_FRAME = 16 * 1024 * 1024
KINDS = frozenset(
    {
        "start",
        "ready",
        "transition",
        "ack",
        "finalize",
        "result",
        "exception",
        "interrupt",
        "system_exit",
        "cancel",
    }
)
_scope = ContextVar("isolated_workflow_scope", default=None)
_active_lock = threading.RLock()
_active = {}
_cancelling = {}
_dependency_paths = (
    None  # Set by stdlib bootstrap inside workers, carried into nested workers.
)


class ProtocolError(RuntimeError):
    """The isolated workflow did not obey its controller contract."""


class IsolationDeadlineExceeded(Exception):
    """Only the controller isolation deadline, never a callback timeout."""


class RemoteWorkflowError(RuntimeError):
    """An ordinary exception raised beyond the process boundary."""


class RemoteWorkflowBaseError(BaseException):
    """A non-interrupt, non-SystemExit BaseException from the worker."""


@contextmanager
def execution_scope(scope):
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def cancel_captures():
    """Preserve capture cancellation and include this Execution's workers."""
    with cancel_workers(_scope.get()), _capture.cancel_captures():
        yield


@contextmanager
def cancel_workers(scope):
    with _active_lock:
        _cancelling[scope] = _cancelling.get(scope, 0) + 1
        workers = list(_active.get(scope, ()))
    try:
        for worker in workers:
            worker.cancel()
        yield
    finally:
        deadline = time.monotonic() + 2
        for worker in workers:
            worker.wait_exit(deadline)
            worker.kill()
        with _active_lock:
            _cancelling[scope] -= 1
            if not _cancelling[scope]:
                del _cancelling[scope]


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ProtocolError("Duplicate JSON key")
        value[key] = item
    return value


def _constant(value):
    raise ProtocolError("Non-finite JSON number")


def encode(message):
    from .composition import require_json

    require_json(message)
    data = json.dumps(
        message, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
    if not 0 < len(data) <= MAX_FRAME:
        raise ProtocolError("Invalid frame length (maximum 16 MiB)")
    return struct.pack("!I", len(data)) + data


def decode(data):
    from .composition import require_json

    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant
        )
        require_json(value)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProtocolError(f"Invalid protocol JSON: {exc}") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"version", "kind", "identity", "revision", "payload"}
        or type(value["version"]) is not int
        or value["version"] != 1
        or not isinstance(value["kind"], str)
        or value["kind"] not in KINDS
        or type(value["revision"]) is not int
        or value["revision"] < 0
        or not isinstance(value["payload"], dict)
    ):
        raise ProtocolError("Invalid protocol envelope")
    identity = value["identity"]
    if (
        not isinstance(identity, dict)
        or set(identity) != {"run_id", "position", "nonce"}
        or not all(
            isinstance(identity[k], str) and identity[k] for k in ("run_id", "nonce")
        )
        or not isinstance(identity["position"], list)
        or any(type(i) is not int or i < 0 for i in identity["position"])
    ):
        raise ProtocolError("Invalid invocation identity")
    return value


def envelope(kind, identity, revision=0, **payload):
    return {
        "version": 1,
        "kind": kind,
        "identity": identity,
        "revision": revision,
        "payload": payload,
    }


def _available(pipe):
    if os.name != "nt":
        import select

        poller = select.poll()
        poller.register(pipe, select.POLLIN)
        return bool(poller.poll(50))
    import ctypes
    import msvcrt
    from ctypes import wintypes

    count = wintypes.DWORD()
    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    peek.argtypes = (
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    )
    peek.restype = wintypes.BOOL
    if not peek(
        msvcrt.get_osfhandle(pipe.fileno()), None, 0, None, ctypes.byref(count), None
    ):
        return True  # Broken pipe: read observes EOF.
    return count.value > 0


class Channel:
    """Polled reader and bounded asynchronous writes; no unbounded teardown join."""

    def __init__(self, incoming, outgoing, *, on_eof=None):
        from specify_cli._file_handles import _duplicate_pipe

        self.stop = threading.Event()
        self.messages = queue.Queue(maxsize=2)
        self.writes = queue.Queue(maxsize=1)
        self.on_eof = on_eof
        self.read_thread = threading.Thread(target=self._read, daemon=True)
        self.write_thread = threading.Thread(target=self._write, daemon=True)
        self.ownership_lock = threading.Lock()
        self.claimed = set()
        with ExitStack() as originals, ExitStack() as acquired:
            originals.callback(incoming.close)
            originals.callback(outgoing.close)
            self.incoming = acquired.enter_context(_duplicate_pipe(incoming, "rb"))
            self.outgoing = acquired.enter_context(_duplicate_pipe(outgoing, "wb"))
            # The original wrappers cannot close a thread's independent fd.
            originals.close()
            try:
                for thread in (self.read_thread, self.write_thread):
                    thread.start()
            except BaseException:
                self.stop.set()
                # A successfully started thread is its descriptor's sole closer.
                acquired.pop_all()
                with self.ownership_lock:
                    for pipe in (self.incoming, self.outgoing):
                        if id(pipe) not in self.claimed:
                            pipe.close()
                raise
            acquired.pop_all()  # Ownership transferred, not abandoned.

    def _exact(self, size, *, header=False):
        result = bytearray()
        while len(result) < size:
            if self.stop.is_set():
                raise EOFError("Control closed")
            if not _available(self.incoming):
                self.stop.wait(0.05)
                continue
            chunk = os.read(self.incoming.fileno(), min(size - len(result), 65536))
            if not chunk:
                if header and not result:
                    raise EOFError("Control EOF")
                raise ProtocolError("Truncated control frame")
            result.extend(chunk)
        return bytes(result)

    def _put(self, value):
        while not self.stop.is_set():
            try:
                self.messages.put(value, timeout=0.05)
                return
            except queue.Full:
                pass

    def _claim(self, pipe):
        with self.ownership_lock:
            if pipe.closed:
                return False
            self.claimed.add(id(pipe))
            return True

    def _read(self):
        if not self._claim(self.incoming):
            return
        try:
            while not self.stop.is_set():
                (length,) = struct.unpack("!I", self._exact(4, header=True))
                if not 0 < length <= MAX_FRAME:
                    raise ProtocolError("Invalid frame length (maximum 16 MiB)")
                self._put(decode(self._exact(length)))
        except BaseException as exc:
            self._put(exc)
            if self.on_eof is not None and not self.stop.is_set():
                self.on_eof()
        finally:
            self.incoming.close()

    def _write(self):
        if not self._claim(self.outgoing):
            return
        try:
            self._write_frames()
        finally:
            self.outgoing.close()

    def _write_frames(self):
        while not self.stop.is_set():
            try:
                data, done, outcome = self.writes.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                while data:
                    count = os.write(self.outgoing.fileno(), data)
                    if count <= 0:
                        raise ProtocolError("Control write made no progress")
                    data = data[count:]
            except BaseException as exc:
                outcome.append(exc)
            finally:
                done.set()

    def send(self, message, check=lambda: None):
        data, done, outcome = encode(message), threading.Event(), []
        while True:
            check()
            if self.stop.is_set():
                raise EOFError("Control closed")
            try:
                self.writes.put((data, done, outcome), timeout=0.05)
                break
            except queue.Full:
                pass
        while not done.wait(0.05):
            check()
            if self.stop.is_set():
                raise EOFError("Control closed")
        if outcome:
            raise ProtocolError(f"Control write failed: {outcome[0]}") from outcome[0]

    def receive(self, check=lambda: None):
        while True:
            check()
            try:
                value = self.messages.get(timeout=0.05)
            except queue.Empty:
                if self.stop.is_set():
                    raise EOFError("Control closed")
                continue
            if isinstance(value, BaseException):
                raise value
            return value

    def close(self, *, deadline=None):
        self.stop.set()
        deadline = time.monotonic() + 1 if deadline is None else deadline
        for reader in (self.read_thread, self.write_thread):
            reader.join(max(0, deadline - time.monotonic()))
        return not self.read_thread.is_alive() and not self.write_thread.is_alive()


class Supervisor:
    """Own one new group/job, including cancellation concurrent with launch."""

    def __init__(self, scope):
        self.scope, self.proc, self.job, self.channel = scope, None, None, None
        self.closed = False
        self.cancelled = threading.Event()
        self.lock = threading.RLock()
        self.sink = sys.stderr
        self.relay_error = None
        self.drained = False
        self.reader_stop = threading.Event()
        self.reader = None
        self.diagnostic = None
        self.diagnostic_claimed = False
        self.observed_exit = None
        self.roots = None
        self.launch_roots = ExitStack()
        with _active_lock:
            _active.setdefault(scope, set()).add(self)
            if scope in _cancelling:
                self.cancelled.set()

    def launch(self, args, root, env):
        with _capture._deferred_interrupt() as interrupted:
            with self.lock:
                if self.cancelled.is_set():
                    raise KeyboardInterrupt
                options = (
                    {
                        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                        | _capture._CREATE_SUSPENDED
                    }
                    if os.name == "nt"
                    else {"start_new_session": True}
                )
                if os.name != "nt" and not all(
                    hasattr(os, name)
                    for name in ("waitid", "WNOWAIT", "WEXITED", "WNOHANG", "P_PID")
                ):
                    raise OSError("Non-reaping process exit observation is unavailable")
                if self.roots is not None:
                    self.roots["project"].check_path()
                    handoff = {}
                    for role, owner in self.roots.items():
                        handoff[role + "_identity"] = owner.identity
                        if os.name == "nt":
                            import _winapi
                            process = _winapi.GetCurrentProcess()
                            handle = _winapi.DuplicateHandle(process, owner.handle, process, 0, True, _winapi.DUPLICATE_SAME_ACCESS)
                            self.launch_roots.callback(_winapi.CloseHandle, handle)
                        else:
                            handle = os.dup(owner.handle)
                            self.launch_roots.callback(os.close, handle)
                        handoff[role] = handle
                    if os.name == "nt":
                        startup = subprocess.STARTUPINFO()
                        startup.lpAttributeList = {"handle_list": [handoff["source"], handoff["project"]]}
                        options["startupinfo"] = startup
                        options["close_fds"] = True
                    else:
                        options["pass_fds"] = (handoff["source"], handoff["project"])
                    args = [*args, json.dumps(handoff)]
                self.proc = subprocess.Popen(
                    args,
                    cwd=root,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    **options,
                )
                self.launch_roots.close()
                if os.name == "nt":
                    try:
                        self.job = _capture._start_in_job(self.proc)
                    except BaseException:
                        self.kill()
                        raise
                self.channel = Channel(self.proc.stdout, self.proc.stdin)
                from specify_cli._file_handles import _duplicate_pipe

                try:
                    self.diagnostic = _duplicate_pipe(self.proc.stderr, "rb")
                    self.proc.stderr.close()
                    self.reader = threading.Thread(target=self._drain, daemon=True)
                    self.reader.start()
                except BaseException:
                    self.reader_stop.set()
                    # The lock prevents a new reader from claiming the pipe
                    # while setup releases an untransferred duplicate.
                    if self.diagnostic is not None and not self.diagnostic_claimed:
                        self.diagnostic.close()
                    if self.reader is not None and self.reader.ident is None:
                        self.reader = None
                    raise
            if interrupted:
                self.cancel()
                raise KeyboardInterrupt
        if self.cancelled.is_set():
            self.cancel()
            raise KeyboardInterrupt

    def _relay_text(self, text):
        while text:
            count = self.sink.write(text)
            if count is None or count <= 0:
                raise OSError("Workload relay made no progress")
            text = text[count:]
        self.sink.flush()

    def _drain(self):
        with self.lock:
            if self.diagnostic.closed:
                return
            self.diagnostic_claimed = True
        try:
            while not self.reader_stop.is_set():
                if not _available(self.diagnostic):
                    self.reader_stop.wait(0.05)
                    continue
                chunk = os.read(self.diagnostic.fileno(), 65536)
                if not chunk:
                    if hasattr(self, "decoder"):
                        self._relay_text(self.decoder.decode(b"", final=True))
                    self.drained = True
                    return
                binary = getattr(self.sink, "buffer", None)
                if binary is not None:
                    pending = memoryview(chunk)
                    while pending:
                        count = binary.write(pending)
                        if count is None or count <= 0:
                            raise OSError("Workload relay made no progress")
                        pending = pending[count:]
                    binary.flush()
                else:
                    # Incremental decoding preserves codepoints split across reads.
                    if not hasattr(self, "decoder"):
                        import codecs

                        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
                    self._relay_text(self.decoder.decode(chunk))
            # Stopping before EOF is an incomplete drain, never a successful result.
        except BaseException as exc:
            self.relay_error = exc
        finally:
            self.diagnostic.close()

    def exit_code(self):
        """Observe POSIX exit without releasing the leader's numeric identity."""
        with self.lock:
            if self.proc is None:
                return None
            if os.name == "nt" or self.closed:
                return self.proc.poll()
            if self.observed_exit is None:
                status = os.waitid(
                    os.P_PID, self.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
                )
                if status is not None:
                    self.observed_exit = (
                        status.si_status
                        if status.si_code == os.CLD_EXITED
                        else -status.si_status
                    )
            return self.observed_exit

    def wait_exit(self, deadline):
        while (
            self.proc is not None
            and self.exit_code() is None
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        return self.exit_code()

    def cancel(self):
        self.cancelled.set()
        # Writer-owned closure delivers cooperative EOF. A full write keeps its
        # fd until peer termination unwinds it; cancellation never closes it.
        with self.lock:
            if not self.closed and self.channel is not None:
                self.channel.stop.set()

    def kill(self):
        with self.lock:
            if self.proc is None or self.closed:
                return
            if self.job is not None:
                _capture._windows().TerminateJobObject(self.job, 1)
            elif os.name != "nt":
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
            if os.name == "nt":
                try:
                    self.proc.kill()
                except OSError:
                    pass

    def close(self, *, cancel=False):
        complete = True
        deadline = time.monotonic() + 5
        try:
            if self.proc is not None:
                if cancel:
                    self.cancel()
                    self.wait_exit(min(deadline, time.monotonic() + 2))
                    self.kill()
                exited = self.wait_exit(min(deadline, time.monotonic() + 2)) is not None
                if not exited:
                    self.kill()
                    complete = False
                from ._subprocess_processes import quiescent

                if not cancel and self.reader is not None:
                    self.reader.join(max(0, min(1, deadline - time.monotonic())))
                    complete &= self.drained and self.relay_error is None
                self.kill()
                try:
                    complete &= quiescent(self.proc.pid, self.job, deadline - 1)
                except (OSError, ValueError, TimeoutError):
                    complete = False
                # Preserve time for termination and final drain within one budget.
                drain_deadline = min(deadline - 1, time.monotonic() + 1)
                if self.channel is not None:
                    complete &= self.channel.close(deadline=drain_deadline)
                if self.reader is not None:
                    self.reader.join(max(0, drain_deadline - time.monotonic()))
                    if (
                        self.reader.is_alive()
                        or self.relay_error is not None
                        or not self.drained
                    ):
                        complete = False
                if not complete:
                    # Normal result + incomplete diagnostics still owns a live
                    # group/job. Terminate before releasing its identity.
                    self.kill()
                self.wait_exit(min(deadline, time.monotonic() + 1))
                self.reader_stop.set()
                # A borrowed sink cannot be unblocked by peer termination.
                # Give final drains one shared second, not all unused budget.
                final_drain = min(deadline, time.monotonic() + 1)
                if self.channel is not None:
                    complete &= self.channel.close(deadline=final_drain)
                if self.reader is not None:
                    self.reader.join(max(0, final_drain - time.monotonic()))
                    complete &= not self.reader.is_alive()
                # No group signal is permitted after this lock-protected release.
                with self.lock:
                    self.closed = True
                    try:
                        self.proc.wait(timeout=max(0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        complete = False
                # Untransferred Popen wrappers (partial construction) are ours.
                for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                    if pipe is not None and not pipe.closed:
                        pipe.close()
        finally:
            with self.lock:
                self.closed = True
                if self.job is not None:
                    _capture._windows().CloseHandle(self.job)
                    self.job = None
            self.launch_roots.close()
            with _active_lock:
                group = _active.get(self.scope)
                if group is not None:
                    group.discard(self)
                    if not group:
                        del _active[self.scope]
        return complete


class StructuralLookup:
    """Invocation-local source cache and checked position descent.

    Reporting identity and private input ownership are derived together. Sources
    are frozen strings; bindings may replace inputs but never those sources.
    """

    def __init__(self, boundary):
        self.boundary = boundary
        self.sources = {}

    def parsed(self, source):
        if source not in self.sources:
            import yaml

            self.sources[source] = yaml.safe_load(source)
        return self.sources[source]

    def steps(self, local, item):
        from ._execution import LOOP_TYPES

        node, kind = local.node, local.config.get("type")
        if kind == "workflow":
            return self.parsed(node["binding"]["definition"])["steps"]
        if kind == "fan-out":
            return [{"id": "item", **self.parsed(node["template"])}]
        child = node["children"][0 if kind in LOOP_TYPES else item]
        return self.parsed(child["source"])

    def child(self, local, item, index):
        from ._execution import Occurrence, loop_alias_for, qualified_id
        from .base import StepContext

        kind, node = local.config.get("type"), local.node
        children = node.get("children", [])
        if item >= len(children) or index >= len(children[item]["nodes"]):
            raise ProtocolError("Position outside child subtree")
        steps = self.steps(local, item)
        if index >= len(steps):
            raise ProtocolError("Position outside frozen source")
        config = {"id": f"step-{index}", **steps[index]}
        ancestry = (
            (*local.ancestry, node["binding"]["workflow"])
            if kind == "workflow"
            else local.ancestry
        )
        report = (
            (*local.path, "workflow")
            if kind == "workflow"
            else (*local.path, "item", item)
            if kind == "fan-out"
            else (*local.path, item)
        )
        alias = (
            (local.qualified, item)
            if kind == "fan-out"
            else loop_alias_for(kind, local.qualified, item)
        )
        return Occurrence(
            config,
            children[item]["nodes"][index],
            StepContext(),
            ancestry,
            (*report, index),
            False,
            qualified_id(config["id"], alias),
        )

    def resolve(self, position):
        if len(position) % 2 or any(type(i) is not int or i < 0 for i in position):
            raise ProtocolError("Invalid structural position")
        local, owner = self.boundary, None
        for offset in range(0, len(position), 2):
            item, index = position[offset : offset + 2]
            if local.config.get("type") == "workflow":
                if item != 0 or "binding" not in local.node:
                    raise ProtocolError("Position outside bound workflow")
                owner = local.node["binding"]
            local = self.child(local, item, index)
        return local, owner

    def descendants(self, local=None, position=(), start=0):
        local = self.boundary if local is None else local
        for item in range(start, len(local.node.get("children", []))):
            for index in range(len(local.node["children"][item]["nodes"])):
                child = self.child(local, item, index)
                here = (*position, item, index)
                yield here, child
                yield from self.descendants(child, here)


def structural_occurrences(boundary):
    """Enumerate once when building a worker's identity index, never per RPC."""
    yield (), boundary
    yield from StructuralLookup(boundary).descendants()


def startup_args():
    import specify_cli
    from specify_cli._file_handles import installation_directory_exists
    from ._subprocess_bootstrap import verify_packages

    filename = getattr(specify_cli, "__file__", None)
    if not isinstance(filename, str) or not Path(filename).is_absolute():
        raise ProtocolError("Startup requires absolute Specify package metadata")
    package = Path(filename).parent
    verify_packages(package)
    if (
        not installation_directory_exists(package)
        or not Path(sys.executable).is_absolute()
    ):
        raise ProtocolError(
            "Startup requires a directory-backed Specify and absolute interpreter"
        )
    dependencies = (
        list(_dependency_paths)
        if _dependency_paths is not None
        else list(
            dict.fromkeys(sysconfig.get_path(key) for key in ("purelib", "platlib"))
        )
    )
    if any(not path or not Path(path).is_absolute() for path in dependencies):
        raise ProtocolError(
            "Startup requires absolute interpreter dependency directories"
        )
    return [
        sys.executable,
        "-I",
        "-S",
        "-B",
        str(package / "workflows/_subprocess_bootstrap.py"),
        str(package.parent),
        json.dumps(dependencies),
    ]


def input_owner(boundary, position):
    """The enclosing private input mapping, distinct from a call's own inputs."""
    return StructuralLookup(boundary).resolve(position)[1]


def checked_input_update(boundary, position, inputs, *, resolved=None):
    from .composition import require_json

    owner = input_owner(boundary, position) if resolved is None else resolved[1]
    if owner is None:
        if inputs is not None:
            raise ProtocolError("Input update is outside a child scope")
        return None
    if not isinstance(inputs, dict):
        raise ProtocolError("Invalid private input update")
    require_json(inputs)
    # Steps already receive mutable private inputs in-process (retry gates
    # consume verdicts). Mirror that checkpointed mapping without rebinding or
    # re-resolving defaults/auto after a completed init.
    return owner, inputs


def validate_remote_transition(local, operation, changes, *, lookup=None):
    """A snapshot in a transition cannot rewrite acknowledged descendants."""
    from ._execution import check_sequence, guard_transition
    from dataclasses import replace

    lookup = StructuralLookup(local) if lookup is None else lookup
    node = local.node
    try:
        guard_transition(node, operation, changes)
    except ValueError as exc:
        raise ProtocolError(str(exc)) from exc
    if "children" not in changes:
        return
    children = changes["children"]
    if not isinstance(children, list):
        raise ProtocolError("Invalid transition children")
    old = node.get("children", [])
    if operation == "iterate":
        if len(children) != len(old) + 1 or children[:-1] != old:
            raise ProtocolError("Iteration rewrites acknowledged children")
        fresh = children[-1:]
    elif operation in {"expand", "bind"} and not old:
        fresh = children
    else:
        raise ProtocolError("Transition rewrites existing children")
    candidate = {**node, **changes}
    for child in fresh:
        if (
            not isinstance(child, dict)
            or not isinstance(child.get("nodes"), list)
            or any(n != {"phase": "ready"} for n in child["nodes"])
        ):
            raise ProtocolError("New children already contain progress")
    for index in range(len(children) - len(fresh), len(children)):
        child = children[index]
        from ._execution import shares_source

        if shares_source(local.config.get("type"), index):
            check_sequence(
                child, lookup.steps(replace(local, node=candidate), index), shared=True
            )
        else:
            check_sequence(child)


def raise_remote(message):
    kind, payload = message["kind"], message["payload"]
    if kind == "interrupt" and not payload:
        raise KeyboardInterrupt
    if (
        kind == "system_exit"
        and set(payload) == {"code"}
        and type(payload["code"]) in {int, str, type(None)}
    ):
        raise SystemExit(payload["code"])
    if (
        kind == "exception"
        and set(payload) == {"category", "type", "text"}
        and isinstance(payload["category"], str)
        and payload["category"] in {"exception", "base"}
        and isinstance(payload["type"], str)
        and len(payload["type"]) <= 256
        and isinstance(payload["text"], str)
        and len(payload["text"]) <= 4096
    ):
        error_class = (
            RemoteWorkflowError
            if payload["category"] == "exception"
            else RemoteWorkflowBaseError
        )
        raise error_class(f"{payload['type']}: {payload['text']}")
    raise ProtocolError("Invalid remote exception")


def _home_origin(value, *, windows=None):
    """Anchor the effective home before cwd changes, including nested launches."""
    windows = os.name == "nt" if windows is None else windows
    if windows:
        path = PureWindowsPath(value)
        if bool(path.drive) != bool(path.root):
            raise ProtocolError(
                "Ambiguous drive-relative or root-relative Windows home"
            )
    pathmod = ntpath if windows else posixpath
    # Keep lexical parents: normalizing '..' could erase a symlink component
    # that the existing home/trust checks must inspect.
    return value if pathmod.isabs(value) else pathmod.join(os.getcwd(), value)


def isolated_call(execution, occurrence, *, continuing):
    from .base import StepResult, StepStatus
    binding = occurrence.node["binding"]
    metadata = binding["execution"]
    held_roots = execution.owners.bind(occurrence.node, metadata)
    env = os.environ.copy()
    # Trust, auth and user catalog/config paths use Path.home(). Resolve its
    # platform fallback now; the execution project must not select their origin.
    # USERPROFILE takes precedence over HOMEDRIVE/HOMEPATH on Windows.
    env["USERPROFILE" if os.name == "nt" else "HOME"] = _home_origin(
        os.fspath(Path.home())
    )

    # Structural position within the durable root is distinct from reporting aliases.
    def find(seq, target, position=()):
        for i, node in enumerate(seq["nodes"]):
            if node is target:
                return (*position, i)
            for j, child in enumerate(node.get("children", [])):
                found = find(child, target, (*position, i, j))
                if found is not None:
                    return found
        return None

    position = find(execution.state.execution["sequence"], occurrence.node)
    if position is None:
        # Worker state includes its enclosing call as a one-node sequence too.
        raise ProtocolError("Call is outside the execution tree")
    identity = {
        "run_id": execution.state.run_id,
        "position": list(position),
        "nonce": uuid.uuid4().hex,
    }
    supervisor = Supervisor(execution)
    supervisor.roots = held_roots
    supervisor.metadata = metadata
    timeout = metadata["timeout"]
    deadline = None if timeout is None else time.monotonic() + timeout
    normal = False
    revision = 0
    finalized = False
    final_deadline = None
    lookup = StructuralLookup(occurrence)

    def check():
        if supervisor.cancelled.is_set():
            raise KeyboardInterrupt
        if supervisor.relay_error is not None:
            raise ProtocolError(
                f"Workload relay failed: {supervisor.relay_error}"
            ) from supervisor.relay_error
        if deadline is not None and time.monotonic() >= deadline:
            raise IsolationDeadlineExceeded("Isolated workflow timeout")
        if final_deadline is not None and time.monotonic() >= final_deadline:
            raise ProtocolError("Isolated workflow finalization deadline exceeded")

    for key in tuple(env):
        if key.upper() in {
            "SPECKIT_WORKFLOW_RUN_ID",
            "SPECKIT_WORKFLOW_DIR",
            "SPECKIT_PROJECT_ROOT",
            "SPECIFY_INIT_DIR",
        }:
            env.pop(key)
    if sys.dont_write_bytecode:
        # Keep the controller's no-bytecode preference for workload Python
        # subprocesses too; worker import selection remains owned by -I -S.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
    if binding["workflow_dir"] is not None:
        env["SPECKIT_WORKFLOW_DIR"] = binding["workflow_dir"]
    try:
        try:
            supervisor.launch(startup_args(), metadata["project_root"], env)
        except OSError as exc:
            error = f"Isolated workflow launch: {exc}"
            return StepResult(
                StepStatus.FAILED,
                output={
                    "workflow": binding["workflow"],
                    "status": "failed",
                    "error": error,
                },
                error=error,
            )
        channel = supervisor.channel
        channel.send(
            envelope(
                "start",
                identity,
                node=deepcopy(occurrence.node),
                config=occurrence.config,
                ancestry=list(occurrence.ancestry),
                path=list(occurrence.path),
                qualified=occurrence.qualified,
                is_resume=occurrence.context.is_resume,
                continuing=continuing,
                inside_fan_out=occurrence.context.inside_fan_out,
                rebind=execution.rebind,
                decision_inputs=sorted(
                    execution.call_decisions.get(id(occurrence.node), set())
                ),
            ),
            check,
        )
        message = channel.receive(check)
        if message != envelope("ready", identity):
            if (
                message["identity"] == identity
                and message["revision"] == 0
                and message["kind"] in {"exception", "interrupt", "system_exit"}
            ):
                raise_remote(message)
            raise ProtocolError("Invalid worker startup handshake")
        while True:
            message = channel.receive(check)
            if message["identity"] != identity:
                raise ProtocolError("Incorrect invocation identity")
            kind, payload = message["kind"], message["payload"]
            expected = revision + 1 if kind == "transition" else revision
            if message["revision"] != expected:
                raise ProtocolError("Stale or invalid transition revision")
            if kind == "transition" and not finalized:
                if (
                    set(payload)
                    != {
                        "position",
                        "operation",
                        "changes",
                        "publish",
                        "announce",
                        "inputs",
                    }
                    or not isinstance(payload["position"], list)
                    or any(type(i) is not int or i < 0 for i in payload["position"])
                    or not isinstance(payload["changes"], dict)
                    or type(payload["publish"]) is not bool
                    or type(payload["announce"]) is not bool
                ):
                    raise ProtocolError("Invalid transition fields")
                with execution.state._lock:
                    resolved = lookup.resolve(payload["position"])
                    local = resolved[0]
                    if local is None or (
                        not payload["position"]
                        and payload["operation"] not in {"outputs", "leave"}
                    ):
                        raise ProtocolError("Transition is outside the child subtree")
                    if not isinstance(payload["operation"], str) or payload[
                        "operation"
                    ] not in {
                        "begin",
                        "expand",
                        "bind",
                        "rebind",
                        "iterate",
                        "outputs",
                        "finish",
                        "settle",
                        "leave",
                    }:
                        raise ProtocolError("Unknown transition operation")
                    validate_remote_transition(
                        local, payload["operation"], payload["changes"], lookup=lookup
                    )
                    input_update = checked_input_update(
                        occurrence,
                        payload["position"],
                        payload["inputs"],
                        resolved=resolved,
                    )
                    execution.transition(
                        payload["operation"],
                        local,
                        payload["changes"],
                        publish=payload["publish"],
                        announce=payload["announce"],
                        input_update=input_update,
                    )
                revision += 1
                channel.send(envelope("ack", identity, revision), check)
                if local.node["phase"] == "done":
                    execution.owners.release(local.node)
            elif kind == "finalize" and not finalized and not payload:
                finalized = True
                final_deadline = min(deadline, time.monotonic() + 2) if deadline is not None else time.monotonic() + 2
                channel.send(envelope("ack", identity, revision), check)
            elif kind == "result" and finalized:
                if (
                    set(payload) != {"status", "output", "error"}
                    or not isinstance(payload["status"], str)
                    or payload["status"] not in {"completed", "failed", "paused"}
                    or not isinstance(payload["output"], dict)
                    or not isinstance(payload["error"], (str, type(None)))
                ):
                    raise ProtocolError("Invalid worker result")
                output = payload["output"]
                definition = __import__("yaml").safe_load(binding["definition"])
                allowed = {
                    "workflow",
                    "status",
                    "error",
                    "aborted",
                    *definition.get("outputs", {}),
                }
                if (
                    output.keys() - allowed
                    or output.get("workflow") != binding["workflow"]
                    or not isinstance(output.get("status"), str)
                    or output["status"]
                    not in {"completed", "failed", "paused", "aborted"}
                    or payload["status"]
                    != {"aborted": "failed"}.get(output["status"], output["status"])
                    or output.get("error") != payload["error"]
                    or (
                        "aborted" in output
                        and (
                            output["status"] != "aborted"
                            or output["aborted"] is not True
                        )
                    )
                    or (
                        output["status"] == "aborted"
                        and output.get("aborted") is not True
                    )
                    or (
                        payload["status"] == "completed"
                        and set(output)
                        != {"workflow", "status", *definition.get("outputs", {})}
                    )
                    or (
                        payload["status"] == "completed"
                        and occurrence.node["phase"] != "outputs"
                    )
                ):
                    raise ProtocolError("Invalid workflow result contract")
                from ._execution import durable_sequence_outcome

                outcome, error = durable_sequence_outcome(occurrence.node["children"][0])
                if occurrence.node["phase"] == "outputs" and outcome == "completed":
                    valid = output["status"] == "completed" and payload["error"] is None
                    valid |= output["status"] == "failed" and isinstance(payload["error"], str)
                else:
                    valid = outcome in {"failed", "paused", "aborted"} and output["status"] == outcome and payload["error"] == error
                if not valid:
                    raise ProtocolError("Worker result lacks matching durable progress")
                # Require EOF, no additional frame, and successful direct worker exit.
                try:
                    extra = channel.receive(check)
                except EOFError:
                    pass
                else:
                    raise ProtocolError(f"Trailing worker message: {extra['kind']}")
                exit_deadline = final_deadline
                while (
                    supervisor.exit_code() is None and time.monotonic() < exit_deadline
                ):
                    check()
                    time.sleep(0.02)
                if supervisor.exit_code() != 0:
                    raise ProtocolError("Worker exit was not successful")
                normal = True
                return StepResult(
                    StepStatus(payload["status"]), output=output, error=payload["error"]
                )
            elif kind in {"exception", "interrupt", "system_exit"} and not finalized:
                raise_remote(message)
            else:
                raise ProtocolError("Unexpected worker message")
    except IsolationDeadlineExceeded:
        return StepResult(
            StepStatus.FAILED,
            output={
                "workflow": binding["workflow"],
                "status": "failed",
                "error": "Isolated workflow timeout",
            },
            error="Isolated workflow timeout",
        )
    except EOFError as exc:
        raise ProtocolError(
            "Worker startup/control EOF before a complete result"
        ) from exc
    finally:
        pending_error = sys.exception()
        complete = supervisor.close(cancel=not normal)
        if supervisor.relay_error is not None:
            if pending_error is not None:
                pending_error.add_note(
                    f"Workload relay failed: {supervisor.relay_error}"
                )
            else:
                raise ProtocolError(
                    f"Workload relay failed: {supervisor.relay_error}"
                ) from supervisor.relay_error
        if not complete:
            if pending_error is not None:
                pending_error.add_note(
                    "Isolated workflow teardown unfinished within bounds"
                )
            else:
                raise ProtocolError(
                    "Isolated workflow teardown unfinished within bounds"
                )
