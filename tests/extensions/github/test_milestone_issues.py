"""Publish milestone plans against a fake GitHub API and a real feature checkout."""

import importlib
import json
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "extensions/github/scripts/python"
TRACKING = """# Milestone tracking
<!-- speckit-tracking-version: 1 -->
- Epic:

## Milestone validation
- Outcome: Validate a feature
- Requirements: FR-001, #scenarios
- Design: #technical-context
- Tasks: T001..T003
- Issue:

## Milestone release
- Outcome: Ship the validated feature
- Requirements: FR-001
- Design: #technical-context
- Tasks: T1000
- Issue:
"""
DOCS = {
    "spec.md": "## Scenarios\n\n- **FR-001**: Keep normative text local.\n",
    "plan.md": "# Plan\n\n## Technical Context\n",
    "tasks.md": "- [x] T001 Write acceptance notes.\n"
                "- [ ] T002 Run validation.\n"
                "- [ ] T003 Check feedback.\n"
                "- [ ] T1000 Ship.\n",
}
REPO = "example/spec-kit"
FEATURE = "specs/001-feature"
ISSUES_URL = f"https://github.com/{REPO}/issues"


@pytest.fixture
def tracking_module(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("milestone_issues")


@pytest.fixture
def project(tmp_path, monkeypatch):
    feature = tmp_path / FEATURE
    feature.mkdir(parents=True)
    (tmp_path / ".specify").mkdir()
    (tmp_path / ".specify/feature.json").write_text(
        json.dumps({"feature_directory": FEATURE}), encoding="utf-8",
    )
    monkeypatch.setenv("SPECIFY_INIT_DIR", str(tmp_path))
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)
    for name, text in {**DOCS, "tracking.md": TRACKING}.items():
        (feature / name).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "remote", "add", "origin", f"git@github.com:{REPO}.git"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [*git, "-c", "user.name=Tester", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", "commit", "-qm", "Map feature"],
        check=True,
    )
    return tmp_path, feature


class FakeGitHub:
    def __init__(self):
        self.issues = []
        self.fail_after = None

    def request(self, *args, root, payload=None):
        assert args[1:4] == ("api", "--hostname", "github.com")
        if "--method" in args:
            assert args[4:] == ("--method", "POST", f"repos/{REPO}/issues", "--input", "-")
            if self.fail_after == len(self.issues):
                raise ValueError("simulated network failure")
            issue = json.loads(payload)
            issue["html_url"] = f"{ISSUES_URL}/{len(self.issues) + 1}"
            self.issues.append(issue)
            return json.dumps(issue)
        if "--paginate" in args:
            assert args[-1] == f"repos/{REPO}/issues?state=all&per_page=100"
            return json.dumps([self.issues[:1], self.issues[1:]])
        assert args[-1].startswith(f"repos/{REPO}/commits/")
        return "{}"


@pytest.fixture
def github(tracking_module, monkeypatch):
    api = FakeGitHub()
    original = tracking_module._run

    def run(*args, **kwargs):
        return api.request(*args, **kwargs) if args[0] == "gh" else original(*args, **kwargs)

    monkeypatch.setattr(tracking_module, "_run", run)
    return api


def test_preview_publish_and_reuse(tracking_module, project, github, monkeypatch, capsys):
    root, feature = project
    tracking = feature / "tracking.md"

    def run(*args):
        monkeypatch.setattr("sys.argv", ["milestone_issues.py", *args])
        status = tracking_module.main()
        return status, capsys.readouterr()

    status, output = run()
    assert status == 0
    preview = json.loads(output.out)
    assert preview["repository"] == REPO
    assert [issue["action"] for issue in preview["issues"]] == ["create"] * 3
    assert not github.issues
    assert tracking.read_text().splitlines() == TRACKING.splitlines()

    status, output = run("--apply", "incorrect-confirmation")
    assert status == 1
    assert "plan changed" in output.err
    assert not github.issues

    status, output = run("--apply", preview["confirmation"])
    assert status == 0
    assert json.loads(output.out)["issues"]["milestone-validation"] == f"{ISSUES_URL}/2"
    assert "- Epic: " + ISSUES_URL + "/1" in tracking.read_text()
    assert "- Issue: " + ISSUES_URL + "/3" in tracking.read_text()
    assert "#milestone-validation" in github.issues[1]["body"]
    assert "#technical-context" in github.issues[1]["body"]
    assert "[T001]" in github.issues[1]["body"]
    assert "Keep normative text local." not in github.issues[1]["body"]
    assert "[x]" not in github.issues[1]["body"]
    assert (feature / "tasks.md").read_text() == DOCS["tasks.md"]
    assert (feature / "spec.md").read_text() == DOCS["spec.md"]

    github.issues[1]["state"] = "closed"
    status, output = run()
    assert status == 0
    reused = json.loads(output.out)
    assert [issue["action"] for issue in reused["issues"]] == ["reuse"] * 3
    assert run("--apply", reused["confirmation"])[0] == 0
    assert len(github.issues) == 3
    assert not (feature / ".tracking-publish.lock").exists()


def test_retry_recovers_partially_published_issues(tracking_module, project, github):
    root, feature = project
    github.fail_after = 2
    preview = tracking_module._execute(root, feature, None)
    with pytest.raises(ValueError, match="network failure"):
        tracking_module._execute(root, feature, preview["confirmation"])
    assert (feature / "tracking.md").read_text().splitlines() == TRACKING.splitlines()

    github.fail_after = None
    retry = tracking_module._execute(root, feature, None)
    assert [issue["action"] for issue in retry["issues"]] == ["reuse", "reuse", "create"]
    result = tracking_module._execute(root, feature, retry["confirmation"])
    assert result["issues"]["milestone-release"] == f"{ISSUES_URL}/3"
    assert len(github.issues) == 3


@pytest.mark.parametrize(("old", "new", "error"), [
    ("FR-001, #scenarios", "FR-097", "one definition"),
    ("#technical-context", "#unknown", "Unknown plan.md anchor"),
    ("T001..T003", "T003..T001", "range is reversed"),
    ("T001..T003", "T001..T003, T002", "Overlapping task references"),
    ("Tasks: T1000", "Tasks: T002", "multiple milestones"),
    ("Milestone release", "Milestone validation", "duplicate milestone heading"),
    ("- Epic:\n", f"- Epic: {ISSUES_URL}/42\n", "Stale or conflicting"),
])
def test_bad_mapping_is_rejected(tracking_module, old, new, error):
    with pytest.raises(tracking_module.TrackingError, match=error):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING.replace(old, new), DOCS, [])


def test_duplicate_milestone_identity_is_rejected(tracking_module):
    marker = tracking_module._marker(FEATURE, "milestone-validation")
    issues = [{"body": marker, "html_url": f"{ISSUES_URL}/{n}"} for n in (1, 2)]
    with pytest.raises(tracking_module.TrackingError, match="Conflicting GitHub issues"):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING, DOCS, issues)


@pytest.mark.parametrize("body", ["", f"<!-- speckit-tracking:{FEATURE}:tasks -->"])
def test_blocks_legacy_or_same_feature_task_issues(tracking_module, body):
    issues = [{"title": "T001: Work", "body": body, "html_url": f"{ISSUES_URL}/7"}]
    with pytest.raises(tracking_module.TrackingError, match="Task-per-issue tracking"):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING, DOCS, issues)


def test_other_feature_markers_and_pull_requests_do_not_collide(tracking_module):
    issues = [
        {"title": "T001: Work", "body": "<!-- speckit-tracking:specs/002-other:tasks -->"},
        {"body": "<!-- speckit-tracking:specs/002-other:milestone-validation -->"},
        {"title": "T001: Work", "pull_request": {}},
    ]
    plan = tracking_module._plan(REPO, FEATURE, "commit", TRACKING, DOCS, issues)
    assert len(plan) == 3
    assert not any(issue.url for issue in plan.values())


def test_uncommitted_artifacts_are_rejected_before_publication(tracking_module, project, github):
    root, feature = project
    (feature / "tasks.md").write_text(DOCS["tasks.md"] + "- [ ] T004 extra\n")
    with pytest.raises(tracking_module.TrackingError, match="Commit changes to tasks.md"):
        tracking_module._execute(root, feature, None)
    assert not github.issues
