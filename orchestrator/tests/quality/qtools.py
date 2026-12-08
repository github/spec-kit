"""Shared helpers for the quality tests: a fake test tool driven by tools/plan.json."""

from __future__ import annotations

import sys
import textwrap

# A stand-in for pytest / a scanner: does whatever tools/plan.json says.
TOOL = textwrap.dedent('''
    import json, sys
    from pathlib import Path
    plan = json.loads(Path("tools/plan.json").read_text())
    mode, out = sys.argv[1], sys.argv[2]
    if plan.get("write", True):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        if mode == "junit":
            cases = "".join(
                f'<testcase classname="{c}" name="{n}" time="0.1">'
                + ({"failed": "<failure message=\\"assert 1 == 2\\">trace</failure>",
                    "error": "<error message=\\"boom\\"/>", "skipped": "<skipped/>"}.get(o, ""))
                + "</testcase>" for c, n, o in plan.get("cases", []))
            Path(out).write_text(f'<testsuites><testsuite name="s" tests="999">{cases}</testsuite></testsuites>')
        elif mode == "sarif":
            results = [{"ruleId": f["rule"], "level": f.get("level", "error"), "message": {"text": f["text"]},
                        "properties": ({"security-severity": f["score"]} if "score" in f else {}),
                        "locations": [{"physicalLocation": {"artifactLocation": {"uri": f.get("uri", "app.py")},
                                                            "region": {"startLine": f.get("line", 1)}}}]}
                       for f in plan.get("findings", [])]
            Path(out).write_text(json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "fake"}},
                                                                           "results": results}]}))
        if "coverage" in plan and len(sys.argv) > 3:
            Path(sys.argv[3]).write_text(f'<coverage line-rate="{plan["coverage"] / 100}"/>')
    sys.exit(plan.get("exit", 0))
''')


def tool_command(*args: str) -> str:
    return " ".join([f'"{sys.executable}"', "tools/tool.py", *args])


UNIT = {"kind": "unit", "stage": "unit_testing", "format": "junit", "report": "reports/unit.xml",
        "command": tool_command("junit", "reports/unit.xml")}
