"""A scripted stand-in for a coding agent CLI (installed as ``claude`` on PATH).

Spec Kit calls it exactly as it would call the real agent; it writes the
documents a real agent would write, deterministically, so the orchestrator's
handling of real ``specify`` workflow runs can be tested end to end.
"""

import json
import os
import re
import sys
from pathlib import Path

argv = sys.argv[1:]
prompt = argv[argv.index("-p") + 1] if "-p" in argv else " ".join(argv)
root = Path.cwd()
with open(root / ".agent-calls.jsonl", "a") as log:
    log.write(json.dumps({"prompt": prompt[:500]}) + "\n")


def active():
    data = json.loads((root / ".specify" / "feature.json").read_text())
    return root / data["feature_directory"]


if prompt.startswith("/speckit-specify "):
    text = prompt[len("/speckit-specify "):]
    slug = "-".join(re.findall(r"[a-z]+", text.lower())[:3])
    feature = root / "specs" / f"001-{slug}"
    (feature / "checklists").mkdir(parents=True, exist_ok=True)
    unclear = "[NEEDS CLARIFICATION: how do users sign in?]" if "sign in" in text else "Users sign in with email."
    (feature / "spec.md").write_text(
        f"# Feature Specification\n\n{text}\n\n## User Scenarios & Testing\n\nA user adds a todo.\n\n"
        f"## Requirements\n\n- **FR-001**: System MUST store todos.\n- **FR-002**: {unclear}\n")
    (feature / "checklists" / "requirements.md").write_text("# Checklist\n\n- [x] No implementation details\n")
    (root / ".specify" / "feature.json").write_text(json.dumps({"feature_directory": f"specs/001-{slug}"}))
elif prompt.startswith("/speckit-plan"):
    (active() / "plan.md").write_text("# Implementation Plan\n\nPython 3.12, SQLite.\n")
    (active() / "research.md").write_text("# Research\n\nSQLite is enough.\n")
elif prompt.startswith("/speckit-tasks"):
    (active() / "tasks.md").write_text(
        "# Tasks\n\n## Phase 1: Setup\n\n- [ ] T001 Create project structure in src/\n"
        "- [ ] T002 Add todo storage in src/store.py (depends on T001)\n")
elif prompt.startswith("A reviewer asked for changes"):
    docs = re.search(r"documents: (.*?)\. Revise", prompt, re.S).group(1).split()
    instructions = prompt.split("Reviewer instructions:", 1)[1].strip()
    for rel in docs:
        path = root / rel
        if path.is_file():
            text = re.sub(r"\[NEEDS CLARIFICATION:[^\]]*\]", instructions, path.read_text())
            if text == path.read_text():
                text += f"\n\nRevision: {instructions}\n"
            path.write_text(text)
print("ok")
sys.exit(int(os.environ.get("FAKE_AGENT_EXIT", "0")))
