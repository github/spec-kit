"""A fake build/deploy tool driven by tools/behaviour.json; it logs every call to tools/calls.jsonl."""

from __future__ import annotations

import sys
import textwrap

TOOL = textwrap.dedent('''
    import json, os, sys
    from pathlib import Path
    step = sys.argv[1]
    behaviour = json.loads(Path("tools/behaviour.json").read_text()) if Path("tools/behaviour.json").exists() else {}
    seen = {k: os.environ.get(k) for k in ("SDLC_ENV", "SDLC_VERSION", "SDLC_ARTIFACT", "SDLC_ROLLBACK_FROM",
                                           "SDLC_PREVIOUS_VERSION", "LOG_LEVEL", "DATABASE_URL")}
    seen["scoped"] = sorted(k for k in os.environ if k.startswith(("SDLC_PROD_", "SDLC_STAGING_", "SDLC_DEV_", "SDLC_TEST_")))
    with open("tools/calls.jsonl", "a") as fh:
        fh.write(json.dumps({"step": step, **seen}) + "\\n")
    if os.environ.get("DATABASE_URL"):
        print("connecting to", os.environ["DATABASE_URL"])
    if step == "build" and behaviour.get("write_artifact", True):
        Path("dist").mkdir(exist_ok=True)
        Path("dist/app.tar").write_text("app " + os.environ.get("SDLC_VERSION", "") + " " + os.environ.get("SDLC_BUILD_ID", ""))
    codes = behaviour.get(step, 0)
    if isinstance(codes, list):                     # successive calls take successive codes
        n = sum(1 for line in open("tools/calls.jsonl") if json.loads(line)["step"] == step)
        codes = codes[min(n, len(codes)) - 1]
    sys.exit(codes)
''')


def cmd(step: str) -> str:
    return f'"{sys.executable}" tools/tool.py {step}'


def env_block(**extra):
    return {"deploy": cmd("deploy"), "rollback": cmd("rollback"), "health": cmd("health"),
            "health_interval": 0, **extra}
