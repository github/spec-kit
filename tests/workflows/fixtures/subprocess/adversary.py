"""Stdlib-only dishonest peer for testing the production controller boundary."""

import json
import struct
import sys


def receive():
    (size,) = struct.unpack("!I", sys.stdin.buffer.read(4))
    return json.loads(sys.stdin.buffer.read(size))


def send(message):
    data = json.dumps(message).encode()
    sys.stdout.buffer.write(struct.pack("!I", len(data)) + data)
    sys.stdout.buffer.flush()


start = receive()
base = {
    "version": 1,
    "identity": start["identity"],
    "revision": 0,
    "payload": {},
    "kind": "ready",
}
send(base)
mode = sys.argv[1]
if mode in {"forged-failed", "forged-paused", "finalize-no-result", "result-no-eof"}:
    import os
    import time

    revision = 0
    if mode == "result-no-eof":
        for position, operation, changes in [
            ([0, 0], "begin", {}),
            ([0, 0], "finish", {"result": {"type": "boundary-probe", "output": {}, "status": "completed", "error": None}, "outcome": "completed", "error": None}),
            ([], "outputs", {}),
        ]:
            revision += 1
            send({**base, "kind": "transition", "revision": revision, "payload": {
                "position": position, "operation": operation, "changes": changes,
                "publish": False, "announce": False, "inputs": {} if position else None,
            }})
            receive()
    send({**base, "kind": "finalize", "revision": revision})
    receive()
    if mode == "finalize-no-result":
        time.sleep(10)
        sys.exit(0)
    status = mode.removeprefix("forged-") if mode.startswith("forged-") else "completed"
    send({**base, "kind": "result", "revision": revision, "payload": {
        "status": status, "error": None,
        "output": {"workflow": "child", "status": status},
    }})
    if mode == "result-no-eof" and os.fork() == 0:
        os.close(0)
        os.close(2)
        time.sleep(10)
        os._exit(0)
    sys.exit(0)
elif mode in {"boundary-inputs", "child-inputs", "rebind-definition", "rebind-root"}:
    from copy import deepcopy
    from pathlib import Path

    payload = {
        "position": [0, 0],
        "operation": "begin",
        "changes": {},
        "publish": False,
        "announce": True,
        "inputs": {},
    }
    if mode == "boundary-inputs":
        payload.update(position=[], operation="leave")
    elif mode == "child-inputs":
        payload["inputs"] = []
    else:
        binding = deepcopy(
            start["payload"]["node"]["children"][0]["nodes"][0]["binding"]
        )
        if mode == "rebind-definition":
            binding["definition"] += "\n# forged frozen definition\n"
        else:
            binding["execution"]["project_root"] += "-changed"
        payload.update(operation="rebind", changes={"binding": binding})
    send({**base, "revision": 1, "kind": "transition", "payload": payload})
    try:
        reply = receive()
    except (struct.error, ValueError):
        pass
    else:
        if reply["kind"] == "ack":
            Path(sys.argv[2]).touch()
elif mode == "first-bind-forged":
    from pathlib import Path

    changes = json.loads(sys.argv[3])
    send(
        {
            **base,
            "revision": 1,
            "kind": "transition",
            "payload": {
                "position": [0, 1],
                "operation": "bind",
                "changes": changes,
                "publish": False,
                "announce": False,
                "inputs": {"verdict": "forged"},
            },
        }
    )
    try:
        reply = receive()
    except (struct.error, ValueError):
        pass
    else:
        if reply["kind"] == "ack":
            Path(sys.argv[2]).touch()
elif mode.startswith("reattach-"):
    from copy import deepcopy
    from pathlib import Path

    _, operation, children_mode, mutation = mode.split("-")
    node = start["payload"]["node"]["children"][0]["nodes"][0]
    if operation == "bind":
        binding = deepcopy(node["binding"])
        if mutation == "definition":
            binding["definition"] += "\n# forged frozen definition\n"
        elif mutation == "root":
            binding["execution"]["project_root"] += "-forged"
        else:
            binding["execution"]["project_identity"] = {}
        changes = {"binding": binding}
    else:
        # A valid failure record makes the already expanded fan-out blocked.
        # Its frozen template/children remain authoritative on a retry.
        result = deepcopy(node["result"])
        result["status"] = "failed"
        send(
            {
                **base,
                "revision": 1,
                "kind": "transition",
                "payload": {
                    "position": [0, 0],
                    "operation": "finish",
                    "changes": {"result": result, "outcome": "failed", "error": None},
                    "publish": False,
                    "announce": False,
                    "inputs": deepcopy(start["payload"]["node"]["binding"]["inputs"]),
                },
            }
        )
        assert receive()["kind"] == "ack"
        base["revision"] = 1
        changes = {"template": node["template"] + "\n# forged template\n"}
    if children_mode != "omitted":
        changes["children"] = (
            [] if children_mode == "empty" else deepcopy(node["children"])
        )
    send(
        {
            **base,
            "revision": base["revision"] + 1,
            "kind": "transition",
            "payload": {
                "position": [0, 0],
                "operation": operation,
                "changes": changes,
                "publish": False,
                "announce": False,
                "inputs": {"verdict": "forged"},
            },
        }
    )
    try:
        reply = receive()
    except (struct.error, ValueError):
        pass
    else:
        if reply["kind"] == "ack":
            Path(sys.argv[2]).touch()
elif mode == "early-outputs":
    send(
        {
            **base,
            "revision": 1,
            "kind": "transition",
            "payload": {
                "position": [],
                "operation": "outputs",
                "changes": {},
                "publish": False,
                "announce": True,
                "inputs": None,
            },
        }
    )
elif mode == "final-only":
    send({**base, "kind": "finalize"})
    receive()
    send(
        {
            **base,
            "kind": "result",
            "payload": {
                "status": "completed",
                "error": None,
                "output": {"workflow": "child", "status": "completed"},
            },
        }
    )
else:
    payload = {
        "position": [0, 0],
        "operation": "begin",
        "changes": {},
        "publish": True,
        "announce": True,
        "inputs": {},
    }
    message = {**base, "revision": 1, "kind": "transition", "payload": payload}
    if mode == "escape":
        payload["position"] = [2, 0]
    elif mode == "outer-finish":
        payload["position"] = []
        payload["operation"] = "finish"
    elif mode == "stale":
        message["revision"] = 0
    elif mode == "nonce":
        message["identity"] = {**message["identity"], "nonce": "wrong"}
    elif mode == "unknown-envelope":
        message["extra"] = True
    elif mode == "invalid-fields":
        payload["changes"] = {"binding": {}}
    elif mode == "forged-progress":
        payload["operation"] = "expand"
        payload["changes"] = {
            "children": [{"source": "- id: forged", "nodes": [{"phase": "done"}]}]
        }
    send(message)
