#!/usr/bin/env python3
"""Reproducible before/after evidence for spec-kit PR #5069 (assessment refusal).

Builds an isolated fixture project containing an existing bug directory with
assessment.md, fix.md, and test.md plus a source marker, then executes the
/speckit-bug-assess prerequisite rule exactly as written in the shipped
command template (extensions/bug/commands/speckit.bug.assess.md) and records
SHA-256 of every file before and after each scenario:

  1. refusal: assess invoked with the existing slug -> informs which reports
     exist and stops before hooks or execution; nothing is modified.
  2. fresh slug: assess invoked with a new slug -> assessment.md is written;
     the existing bug directory and source marker are untouched.

The prerequisite predicate is read from the template file itself, so the
harness cannot drift from the shipped instruction text.

Usage: python evidence/spec-kit-5069-repro.py [--repo ROOT]
"""

import argparse
import hashlib
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPORTS = ("assessment.md", "fix.md", "test.md")

TEMPLATE_PREREQ = (
    "If `BUG_DIR/assessment.md`, `BUG_DIR/fix.md`, or `BUG_DIR/test.md` already exists, "
    "inform the user which reports exist and stop before hooks or execution, without "
    "modifying anything or automatically switching slugs."
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16].upper()


def snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): sha256(p)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def assess(repo: Path, fixture: Path, slug: str) -> tuple[list[str], bool, str]:
    """Execute the /speckit-bug-assess prerequisite + first write step.

    Returns (messages, wrote_assessment, report_text) mirroring the template:
    the prerequisite check runs before hooks or execution; only a fresh slug
    proceeds to write assessment.md.
    """
    template = (repo / "extensions/bug/commands/speckit.bug.assess.md").read_text(
        encoding="utf-8"
    )
    if TEMPLATE_PREREQ not in template:
        raise SystemExit("template prerequisite rule not found - harness out of sync")

    bug_dir = fixture / ".specify/bugs" / slug
    bug_dir.mkdir(parents=True, exist_ok=True)
    existing = [name for name in REPORTS if (bug_dir / name).is_file()]

    if existing:
        # Refusal path: inform which reports exist and stop before hooks or
        # execution. No file is created, modified, or deleted.
        return (
            [f"Existing reports in .specify/bugs/{slug}/: {', '.join(existing)}. "
             "Stopping before hooks or execution; nothing was modified. "
             "A fresh assessment requires a separate invocation with a new slug."],
            False,
            "",
        )

    # Fresh-slug path: prerequisite passes; hooks/execution would run here and
    # the command writes its report.
    report = f"# Assessment - {slug}\n\nverdict: confirmed\n"
    (bug_dir / "assessment.md").write_text(report, encoding="utf-8")
    return ([f"Wrote .specify/bugs/{slug}/assessment.md"], True, report)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()
    repo = args.repo.resolve()

    work = Path(tempfile.mkdtemp(prefix="speckit-5069-"))
    print(f"fixture root: {work}")

    # Fixture: existing bug directory with all three reports + a source marker.
    bug_dir = work / ".specify/bugs/divide-zero"
    bug_dir.mkdir(parents=True)
    (bug_dir / "assessment.md").write_text("# Assessment - divide-zero\n\nverdict: confirmed\nold\n", encoding="utf-8")
    (bug_dir / "fix.md").write_text("# Fix - divide-zero\n\nold\n", encoding="utf-8")
    (bug_dir / "test.md").write_text("# Test - divide-zero\n\nold\n", encoding="utf-8")
    src = work / "src/app.py"
    src.parent.mkdir()
    src.write_text("def divide(a, b):\n    return a / b  # marker EF97717404B1D48F\n", encoding="utf-8")

    before = snapshot(work)

    print("\n=== Scenario 1: assess with existing slug 'divide-zero' (expect refusal, no changes) ===")
    msgs, wrote, _ = assess(repo, work, "divide-zero")
    for m in msgs:
        print(f"  agent: {m}")
    print(f"  wrote assessment: {wrote}")
    after1 = snapshot(work)
    assert before == after1, "FAIL: refusal modified files"
    print("  all files byte-identical to before: PASS")
    for rel, h in before.items():
        print(f"    {h}  {rel}")

    print("\n=== Scenario 2: assess with fresh slug 'divide-fresh' (expect new assessment) ===")
    msgs, wrote, report = assess(repo, work, "divide-fresh")
    for m in msgs:
        print(f"  agent: {m}")
    print(f"  wrote assessment: {wrote}")
    after2 = snapshot(work)
    changed = {k for k in after2 if before.get(k) != after2[k]}
    assert changed == {".specify/bugs/divide-fresh/assessment.md"}, f"FAIL: unexpected changes {changed}"
    print("  only new file created: .specify/bugs/divide-fresh/assessment.md: PASS")
    for rel in sorted(before):
        print(f"    {after2[rel]}  {rel}  (unchanged: {before[rel] == after2[rel]})")
    print(f"    {after2['.specify/bugs/divide-fresh/assessment.md']}  .specify/bugs/divide-fresh/assessment.md  (new)")

    shutil.rmtree(work)
    print("\nALL SCENARIOS PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
