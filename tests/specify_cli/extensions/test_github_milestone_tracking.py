"""Publish milestone plans against a fake GitHub API and a real feature checkout."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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
    return importlib.import_module("specify_cli.extensions._github_milestone_tracking")


def invoke_tracking(module):
    """Exercise the domain operation while keeping legacy output assertions."""
    from specify_cli._file_policy import project_files
    from specify_cli._project import resolve_specify_project_root
    apply = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == '--apply' else None
    try:
        root = resolve_specify_project_root()
        with project_files(root) as files:
            result = module.run(root, apply, files)
    except (OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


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
    subprocess.run([*git, "init", "-q", "--initial-branch=main"], check=True)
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
        self.branch_sha = None
        self.branch_exists = True
        self.returned_url = None
        self.after_create = None

    def request(self, *args, root, payload=None):
        assert args[1:4] == ("api", "--hostname", "github.com")
        if "--method" in args:
            assert args[4:] == ("--method", "POST", f"repos/{REPO}/issues", "--input", "-")
            if self.fail_after == len(self.issues):
                raise ValueError("simulated network failure")
            issue = json.loads(payload)
            issue["html_url"] = f"{ISSUES_URL}/{len(self.issues) + 1}"
            issue["user"] = {"login": "publisher"}
            self.issues.append(issue)
            if self.after_create:
                self.after_create()
            return json.dumps({**issue, "html_url": self.returned_url or issue["html_url"]})
        if "--paginate" in args:
            assert args[-1] == f"repos/{REPO}/issues?state=all&per_page=100"
            return json.dumps([self.issues[:1], self.issues[1:]])
        if args[-1] == "user":
            return json.dumps({"login": "publisher"})
        assert args[-1].startswith(f"repos/{REPO}/branches/")
        if not self.branch_exists:
            raise ValueError("gh failed: HTTP 404 branch not found")
        sha = self.branch_sha or subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
        return json.dumps({"commit": {"sha": sha}})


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
        status = invoke_tracking(tracking_module)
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
    recovery = Path(json.loads(output.out)["previous_tracking_map"])
    subprocess.run(["git", "check-ignore", "-q", str(recovery)], cwd=root, check=True)
    assert "- Epic: " + ISSUES_URL + "/1" in tracking.read_text()
    assert "- Issue: " + ISSUES_URL + "/3" in tracking.read_text()
    assert "#milestone-validation" in github.issues[1]["body"]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    assert f"/blob/{commit}/" in github.issues[0]["body"]
    assert "#technical-context" in github.issues[1]["body"]
    assert "plan.md#technical-context" in github.issues[1]["body"]
    assert "spec.md?plain=1#L3" in github.issues[1]["body"]
    assert "tasks.md?plain=1#L1" in github.issues[1]["body"]
    assert "[T001]" in github.issues[1]["body"]
    assert "Keep normative text local." not in github.issues[1]["body"]
    assert "[x]" not in github.issues[1]["body"]
    assert (feature / "tasks.md").read_text() == DOCS["tasks.md"]
    assert (feature / "spec.md").read_text() == DOCS["spec.md"]

    github.issues[1]["state"] = "closed"
    github.issues[1]["title"] = "Renamed on GitHub"
    github.issues[1]["body"] += "\nActual issue content"
    status, output = run()
    assert status == 0
    reused = json.loads(output.out)
    assert [issue["action"] for issue in reused["issues"]] == ["reuse"] * 3
    assert reused["issues"][1]["title"] == "Renamed on GitHub"
    assert reused["issues"][1]["body"].endswith("Actual issue content")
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
    ("Milestone release", "Milestone tracking", "reserved"),
    ("- Epic:\n", f"- Epic: {ISSUES_URL}/42\n", "Stale or conflicting"),
])
def test_bad_mapping_is_rejected(tracking_module, old, new, error):
    with pytest.raises(tracking_module.TrackingError, match=error):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING.replace(old, new), DOCS, [])


def test_duplicate_milestone_identity_is_rejected(tracking_module):
    marker = tracking_module._marker(FEATURE, "milestone-validation")
    issues = [
        {"body": marker, "html_url": f"{ISSUES_URL}/{n}", "author_association": "OWNER"}
        for n in (1, 2)
    ]
    with pytest.raises(tracking_module.TrackingError, match="Conflicting GitHub issues"):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING, DOCS, issues)


@pytest.mark.parametrize("author", [
    {"author_association": "COLLABORATOR"},
    {"author_association": "NONE", "user": {"login": "Publisher"}},
])
@pytest.mark.parametrize("body", ["", f"<!-- speckit-tracking:{FEATURE}:tasks -->"])
def test_blocks_trusted_legacy_or_same_feature_task_issues(tracking_module, body, author):
    issues = [{
        **author, "title": "Follow-up: T001 Work", "body": body, "html_url": f"{ISSUES_URL}/7",
        "state": "closed",
    }]
    with pytest.raises(tracking_module.TrackingError, match="Task-per-issue tracking"):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING, DOCS, issues, actor="publisher")


def test_other_feature_markers_and_pull_requests_do_not_collide(tracking_module):
    issues = [
        {"title": "T001: Work", "body": "<!-- speckit-tracking:specs/002-other:tasks -->",
         "author_association": "OWNER"},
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


@pytest.mark.parametrize("delimiter", ["```", "~~~", "<!--"])
@pytest.mark.parametrize(("file", "reference", "error"), [
    ("spec.md", "- **FR-001**: Example requirement", "one definition"),
    ("plan.md", "## Technical Context", "Unknown plan.md anchor"),
    ("tasks.md", "- [ ] T002 Example task", "Unknown task ID"),
])
def test_fenced_or_commented_markdown_references(tracking_module, delimiter, file, reference, error):
    closing = "-->" if delimiter == "<!--" else delimiter
    docs = {**DOCS, file: f"{delimiter}\n{reference}\n{closing}\n"}
    if file == "spec.md":
        docs[file] = "## Scenarios\n" + docs[file]
    elif file == "tasks.md":
        docs[file] += "- [ ] T001 Start\n- [ ] T003 Finish\n- [ ] T1000 Ship\n"
    mapping = TRACKING.replace("T001..T003", "T001, T002, T003")
    with pytest.raises(tracking_module.TrackingError, match=error):
        tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    docs[file] += reference + "\n"
    plan = tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    fragment = (
        "#technical-context" if file == "plan.md"
        else f"?plain=1#L{len(docs[file].splitlines())}"
    )
    assert f"/{FEATURE}/{file}{fragment})" in plan["milestone-validation"].body


def test_heading_slugs_use_rendered_link_text_and_entities(tracking_module):
    docs = {**DOCS, "plan.md": "## Design [API](api.md) &amp; _Data_\n"}
    mapping = TRACKING.replace("#technical-context", "#design-api--data")
    plan = tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    assert "plan.md#design-api--data" in plan["milestone-validation"].body
    with pytest.raises(tracking_module.TrackingError, match="Unknown plan.md anchor"):
        tracking_module._plan(REPO, FEATURE, "commit", TRACKING, docs, [])


@pytest.mark.parametrize(("heading", "anchor", "incorrect"), [
    ("API `__init__` and _Data_", "api-__init__-and-data", "api-init-and-data"),
    ("API [`<Widget>`](api.md)", "api-widget", "api-"),
    ("API `<!-- config -->`", "api----config---", "api-"),
    ("API `` &amp; `__init__` ``", "api-amp-__init__", "api--init"),
])
def test_heading_slugs_preserve_code_spans(tracking_module, heading, anchor, incorrect):
    docs = {**DOCS, "plan.md": f"## {heading}\n"}
    mapping = TRACKING.replace("#technical-context", f"#{anchor}")
    plan = tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    assert f"plan.md#{anchor}" in plan["milestone-validation"].body
    wrong_mapping = TRACKING.replace("#technical-context", f"#{incorrect}")
    with pytest.raises(tracking_module.TrackingError, match="Unknown plan.md anchor"):
        tracking_module._plan(REPO, FEATURE, "commit", wrong_mapping, docs, [])


@pytest.mark.parametrize("indent", ["    ", "\t"])
@pytest.mark.parametrize(("file", "reference", "error"), [
    ("spec.md", "- **FR-001**: Example requirement", "one definition"),
    ("tasks.md", "- [ ] T002 Example task", "Unknown task ID"),
])
def test_indented_code_cannot_supply_definitions(tracking_module, indent, file, reference, error):
    if file == "spec.md":
        text = "## Scenarios\n\n"
    else:
        text = "- [ ] T001 Start\n- [ ] T003 Finish\n- [ ] T1000 Ship\n\n"
        text += "## Examples\n\n"
    text += f"{indent}{reference}\n"
    docs = {**DOCS, file: text}
    mapping = TRACKING.replace("T001..T003", "T001, T002, T003")
    with pytest.raises(tracking_module.TrackingError, match=error):
        tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    docs[file] += f"\n{reference}\n"
    plan = tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    assert f"{file}?plain=1#L{len(docs[file].splitlines())})" in plan["milestone-validation"].body


@pytest.mark.parametrize("example", [
    "      - [ ] T002 Indented example\n",
    "  ```markdown\n  - [ ] T002 Fenced example\n  ```\n",
])
def test_nested_list_tasks_remain_visible(tracking_module, example):
    nested = "- [ ] T001 Start\n\n" + example
    remaining = "- [ ] T003 Finish\n- [ ] T1000 Ship\n"
    docs = {**DOCS, "tasks.md": nested + remaining}
    mapping = TRACKING.replace("T001..T003", "T001, T002, T003")
    with pytest.raises(tracking_module.TrackingError, match="Unknown task ID"):
        tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])

    visible = nested + "\n    - [ ] T002 Nested task\n"
    docs["tasks.md"] = visible + remaining
    plan = tracking_module._plan(REPO, FEATURE, "commit", mapping, docs, [])
    assert f"tasks.md?plain=1#L{len(visible.splitlines())})" in plan["milestone-validation"].body


def test_untrusted_marker_does_not_authorize_reuse(tracking_module, project, github):
    root, feature = project
    marker = tracking_module._marker(FEATURE, "milestone-validation")
    github.issues.append({
        "title": "Unrelated issue", "body": marker, "author_association": "NONE",
        "user": {"login": "stranger"}, "html_url": f"{ISSUES_URL}/1",
    })
    preview = tracking_module._execute(root, feature, None)
    assert preview["untrusted_matches"] == [f"{ISSUES_URL}/1"]
    assert [issue["action"] for issue in preview["issues"]] == ["create"] * 3
    bad_map = TRACKING.replace("- Issue:", f"- Issue: {ISSUES_URL}/1", 1)
    with pytest.raises(tracking_module.TrackingError, match="Stale or conflicting"):
        tracking_module._plan(REPO, FEATURE, "commit", bad_map, DOCS, github.issues)


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "confirmed-apply"])
@pytest.mark.parametrize(("case", "error"), [
    ("origin", "origin must point"),
    ("map", "version 1 tracking header"),
    ("missing-doc", "missing spec.md"),
    ("remote-branch", "Push the current commit"),
    ("missing-remote-branch", "HTTP 404 branch not found"),
    ("symlink-map", "regular tracking.md"),
])
def test_preflight_guards_never_create_issues(
    tracking_module, project, github, monkeypatch, capsys, apply, case, error,
):
    root, feature = project
    path = feature / "tracking.md"
    args = ["milestone_issues.py"]
    if apply:
        preview = tracking_module._execute(root, feature, None)
        args.extend(("--apply", preview["confirmation"]))
    if case == "origin":
        subprocess.run(["git", "-C", str(root), "remote", "set-url", "origin", "git@example.test:org/repo"], check=True)
    elif case == "map":
        path.write_text("# Invalid map\n", encoding="utf-8")
    elif case == "missing-doc":
        (feature / "spec.md").unlink()
    elif case == "remote-branch":
        github.branch_sha = "0" * 40
    elif case == "missing-remote-branch":
        github.branch_exists = False
    else:
        target = path.rename(feature / "original.md")
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            pytest.skip("File symlinks are unavailable")
    monkeypatch.setattr("sys.argv", args)
    assert invoke_tracking(tracking_module) == 1
    assert error in capsys.readouterr().err
    assert not github.issues
    assert not (feature / ".tracking-publish.lock").exists()


@pytest.mark.parametrize("sibling_feature", [False, True])
def test_monorepo_uses_worktree_paths(tracking_module, project, github, monkeypatch, sibling_feature):
    root, feature = project
    nested = root / "apps/web"
    (nested / ".specify").mkdir(parents=True)
    if not sibling_feature:
        target = nested / FEATURE
        target.parent.mkdir()
        feature = feature.rename(target)
        git = ["git", "-C", str(root)]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run(
            [*git, "-c", "user.name=Tester", "-c", "user.email=test@example.com",
             "-c", "commit.gpgsign=false", "commit", "-qm", "Move feature to nested project"],
            check=True,
        )
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", ("../../" if sibling_feature else "") + FEATURE)
    if sibling_feature:
        with pytest.raises(tracking_module.TrackingError):
            tracking_module._feature(nested)
        return
    assert tracking_module._feature(nested) == feature.resolve()
    preview = tracking_module._execute(nested, feature.resolve(), None)
    worktree_path = feature.relative_to(root).as_posix()
    assert preview["feature"] == worktree_path
    result = tracking_module._execute(nested, feature.resolve(), preview["confirmation"])
    assert result["issues"]["milestone-validation"] == f"{ISSUES_URL}/2"
    assert f"/{worktree_path}/tracking.md" in github.issues[1]["body"]
    assert tracking_module._marker(worktree_path, "milestone-validation") in github.issues[1]["body"]


def test_publish_lock_remains_owned_by_another_run(tracking_module, project, github, monkeypatch, capsys):
    root, feature = project
    path = feature / ".tracking-publish.lock"
    path.mkdir()
    (path / "owner").touch()
    preview = tracking_module._execute(root, feature, None)
    monkeypatch.setattr("sys.argv", ["milestone_issues.py"])
    assert invoke_tracking(tracking_module) == 1
    assert "publish lock exists" in capsys.readouterr().err
    monkeypatch.setattr("sys.argv", ["milestone_issues.py", "--apply", preview["confirmation"]])
    assert invoke_tracking(tracking_module) == 1
    assert "publish lock exists" in capsys.readouterr().err
    assert (path / "owner").is_file()
    assert not github.issues


@pytest.mark.parametrize("failure", ["invalid-url", "changed-map"])
def test_failed_publish_preserves_map_for_retry(
    tracking_module, project, github, monkeypatch, capsys, failure,
):
    root, feature = project
    path = feature / "tracking.md"
    original = path.read_text()
    expected = original
    preview = tracking_module._execute(root, feature, None)
    if failure == "invalid-url":
        github.returned_url = "https://example.test/issues/1"
        error = "did not return a valid issue URL"
    else:
        expected = original + "\n"
        github.after_create = lambda: path.write_text(expected, encoding="utf-8")
        error = "changed during publishing"
    monkeypatch.setattr("sys.argv", ["milestone_issues.py", "--apply", preview["confirmation"]])
    assert invoke_tracking(tracking_module) == 1
    assert error in capsys.readouterr().err
    assert len(github.issues) == 1
    assert path.read_text() == expected
    assert not (feature / ".tracking-publish.lock").exists()


    # Restore the approved local map after the simulated edit. The server
    # already created the epic, even when the response had an invalid URL.
    github.returned_url = None
    github.after_create = None
    if failure == "changed-map":
        path.write_text(original, encoding="utf-8")
    retry = tracking_module._execute(root, feature, None)
    assert [issue["action"] for issue in retry["issues"]] == ["reuse", "create", "create"]
    assert retry["issues"][0]["url"] == f"{ISSUES_URL}/1"
    monkeypatch.setattr("sys.argv", ["milestone_issues.py", "--apply", retry["confirmation"]])
    assert invoke_tracking(tracking_module) == 0
    urls = json.loads(capsys.readouterr().out)["issues"]
    assert urls["epic"] == f"{ISSUES_URL}/1"
    assert len(github.issues) == 3
    assert f"- Epic: {ISSUES_URL}/1" in path.read_text()
    assert not (feature / ".tracking-publish.lock").exists()


@pytest.mark.parametrize("state", ["open", "closed"])
@pytest.mark.parametrize("body", ["", f"<!-- speckit-tracking:{FEATURE}:tasks -->"])
def test_untrusted_task_issue_warns_without_blocking_publish(tracking_module, project, github, state, body):
    root, feature = project
    github.issues.append({
        "title": "T001: Unrelated issue", "body": body, "state": state,
        "user": {"login": "stranger"}, "author_association": "NONE",
        "html_url": f"{ISSUES_URL}/1",
    })

    preview = tracking_module._execute(root, feature, None)
    assert preview["untrusted_matches"] == [f"{ISSUES_URL}/1"]
    assert [issue["action"] for issue in preview["issues"]] == ["create"] * 3

    result = tracking_module._execute(root, feature, preview["confirmation"])
    assert result["issues"]["epic"] == f"{ISSUES_URL}/2"
    assert len(github.issues) == 4


def test_oversized_new_issue_is_rejected_before_preview_confirmation(tracking_module):
    tasks = "".join(f"- [ ] T{index:04d} Deliver a task\n" for index in range(1, 1002))
    docs = {**DOCS, "tasks.md": tasks}
    tracking = (
        TRACKING.replace("T001..T003", "T0001..T1000").replace("Tasks: T1000", "Tasks: T1001")
    )
    with pytest.raises(tracking_module.TrackingError, match="milestone-validation.*65,536"):
        tracking_module._plan(REPO, FEATURE, "commit", tracking, docs, [])


def test_rendered_anchors_exclude_pre_and_include_setext(tracking_module):
    assert tracking_module._anchors("<pre>\n## Hidden\n</pre>\n\nVisible\n=======\n") == {"visible"}


def test_concurrent_save_at_final_install(tracking_module, project, github, monkeypatch):
    root, feature = project
    path = feature / "tracking.md"
    preview = tracking_module._execute(root, feature, None)
    from specify_cli.file_helper import FileHelper
    move = FileHelper.move_noreplace
    def save_first(self, source, destination):
        if destination == path and source.name == "staged":
            path.write_text("concurrent edit")
        return move(self, source, destination)
    monkeypatch.setattr(FileHelper, "move_noreplace", save_first)
    with pytest.raises(tracking_module.TrackingError, match="changed during publishing"):
        tracking_module._execute(root, feature, preview["confirmation"])
    assert path.read_text() == "concurrent edit"


def test_reused_issue_preview_flags_obsolete_mapping(tracking_module, project, github):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    tracking_module._execute(root, feature, preview["confirmation"])
    github.issues[0]["body"] = github.issues[0]["body"].splitlines()[0]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    github.issues[1]["body"] = github.issues[1]["body"].replace(f"/blob/{commit}/", "/blob/old/", 1)
    issues = tracking_module._execute(root, feature, None)["issues"]
    assert len(issues[0]["missing_tracking_links"]) == 4
    assert len(issues[1]["missing_tracking_links"]) == 1
    assert not issues[2]["missing_tracking_links"]


@pytest.mark.skipif(os.name == "nt", reason="ordinary Windows handles deny renaming an open file")
def test_open_descriptor_edits_remain_in_reported_map(tracking_module, project, github):
    root, feature = project
    path = feature / "tracking.md"
    preview = tracking_module._execute(root, feature, None)
    with path.open("r+") as editor:
        published = tracking_module._execute(root, feature, preview["confirmation"])
        editor.seek(0)
        editor.write("late editor save")
        editor.truncate()
    assert Path(published["previous_tracking_map"]).read_text() == "late editor save"
    assert ISSUES_URL in path.read_text()


def test_startup_recovers_interrupted_claim(tracking_module, project, github):
    root, feature = project
    path = feature / "tracking.md"
    folder = feature / ".tracking-recovery-test"
    folder.mkdir()
    (folder / "staged").write_text("pending")
    path.rename(folder / path.name)
    preview = tracking_module._execute(root, feature, None)
    assert preview["issues"]
    assert path.read_text() == TRACKING


def test_interrupted_publish_restores_canonical_map(tracking_module, project, github, monkeypatch):
    root, feature = project
    path = feature / "tracking.md"
    preview = tracking_module._execute(root, feature, None)
    from specify_cli.file_helper import FileHelper
    move = FileHelper.move_noreplace

    def interrupt(self, source, destination):
        if source.name == "staged" and destination == path:
            raise KeyboardInterrupt
        return move(self, source, destination)

    monkeypatch.setattr(FileHelper, "move_noreplace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        tracking_module._execute(root, feature, preview["confirmation"])
    assert path.read_text() == TRACKING


def test_literal_fence_inside_pre_does_not_hide_following_heading(tracking_module):
    assert tracking_module._anchors("<pre>\n```\n</pre>\n## Real\n") == {"real"}


@pytest.mark.parametrize("marker", ["- ", "1. ", "- - "])
def test_list_marker_fence_hides_example_tasks(tracking_module, marker):
    pad = " " * len(marker)
    text = f"{marker}~~~markdown\n{pad}- [ ] T001 example\n{pad}~~~\n- [ ] T001 real\n"
    assert tracking_module._task_numbers(text) == {"T001": 4}


@pytest.mark.parametrize(("start", "end"), [
    ("<div>", "</div>\n"), ("<custom-tag data-name='value'>", "</custom-tag>\n"),
    ("<?instruction", "?>"), ("<!DOCTYPE", ">"), ("<![CDATA[", "]]>"),
])
def test_html_blocks_hide_example_headings(tracking_module, start, end):
    assert tracking_module._anchors(f"{start}\n## Example\n{end}\n\n## Real") == {"real"}


def test_restart_after_killed_publication_restores_map(tracking_module, project, github, monkeypatch):
    import sys

    root, feature = project
    # Stop inside publication while holding the production lock and after claiming the map.
    script = """
import os, sys
from pathlib import Path
from specify_cli.extensions import _github_milestone_tracking as m
root, feature = map(Path, sys.argv[1:])
m._feature = lambda _, files: feature
def interrupted(*args):
    folder = feature / ".tracking-recovery-test"
    folder.mkdir()
    (folder / "staged").touch()
    (feature / "tracking.md").rename(folder / "tracking.md")
    os._exit(17)
m._execute = interrupted
from specify_cli._file_policy import project_files
with project_files(root) as files:
    m.run(root, "confirmed", files)
"""
    child = subprocess.run([sys.executable, "-c", script, str(root), str(feature)])
    assert child.returncode == 17
    assert not (feature / "tracking.md").exists()
    monkeypatch.setattr("sys.argv", ["milestone_issues.py"])
    assert invoke_tracking(tracking_module) == 0
    assert (feature / "tracking.md").read_text() == TRACKING


def test_preview_refuses_active_process_lock(tracking_module, project, github, monkeypatch, capsys):
    root, feature = project
    monkeypatch.setattr("sys.argv", ["milestone_issues.py"])
    with tracking_module._publication_lock(root, feature):
        assert invoke_tracking(tracking_module) == 1
        assert "publish lock exists" in capsys.readouterr().err
        assert not github.issues
    assert invoke_tracking(tracking_module) == 0


def test_two_interrupted_claims_recover_in_sequence(tracking_module, tmp_path):
    path = tmp_path / "tracking.md"
    path.write_text("first")
    for run in range(2):
        folder = tmp_path / f".tracking-recovery-{run}"
        folder.mkdir()
        (folder / "staged").write_text("pending")
        path.rename(folder / path.name)
        tracking_module._restore_interrupted_map(path)
        assert path.read_text() == "first"
    assert not list(tmp_path.glob(".tracking-recovery-*/staged"))

    assert all((folder / "tracking.md").read_text() == "first" for folder in tmp_path.glob(".tracking-recovery-*"))


def test_recovery_retires_marker_after_canonical_map_already_restored(tracking_module, tmp_path):
    path = tmp_path / "tracking.md"
    path.write_text("editor update")
    folder = tmp_path / ".tracking-recovery-test"
    folder.mkdir()
    original = folder / path.name
    original.write_text("previous")
    (folder / "staged").write_text("pending")
    with pytest.raises(tracking_module.TrackingError, match="manual reconciliation"):
        tracking_module._restore_interrupted_map(path)
    assert path.read_text() == "editor update"
    assert original.read_text() == "previous"
    assert (folder / "staged").exists()


def test_feature_rejects_sibling_project_inside_same_worktree(tracking_module, project, monkeypatch):
    root, feature = project
    nested = root / "apps/web"
    (nested / ".specify").mkdir(parents=True)
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", str(feature))
    with pytest.raises(tracking_module.TrackingError):
        tracking_module._feature(nested)


def test_feature_rejects_symlink_under_default_policy(tracking_module, project, monkeypatch):
    root, feature = project
    alias = root / "feature-alias"
    try:
        alias.symlink_to(feature, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", "feature-alias")
    with pytest.raises((tracking_module.TrackingError, ValueError)):
        tracking_module._feature(root)


def test_contained_feature_symlink_obeys_enabled_policy(tracking_module, project, monkeypatch):
    root, feature = project
    alias = root / "feature-alias"
    try:
        alias.symlink_to(feature, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    (root / ".specify/init-options.json").write_text('{"allow_symlinks": true}')
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", "feature-alias")
    assert tracking_module._feature(root) == alias


def test_feature_artifact_symlink_denied_before_api(tracking_module, project, github, monkeypatch):
    root, feature = project
    plan = feature / "plan.md"
    content = plan.read_text()
    plan.unlink()
    target = root / "plan-outside.md"
    target.write_text(content)
    try:
        plan.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        tracking_module._execute(root, feature, None)
    assert not github.issues

def test_feature_json_symlink_respects_default_policy(tracking_module, project, monkeypatch):
    root, feature = project
    info = root / ".specify/feature.json"
    target = root / "outside-feature.json"
    target.write_text(info.read_text())
    info.unlink()
    try:
        info.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.delenv("SPECIFY_FEATURE_DIRECTORY", raising=False)
    with pytest.raises(ValueError):
        tracking_module._feature(root)



def test_empty_confirmation_never_publishes(tracking_module, project, github):
    root, feature = project
    with pytest.raises(tracking_module.TrackingError, match="plan changed"):
        tracking_module._execute(root, feature, "")
    assert not github.issues
    assert (feature / "tracking.md").read_text() == TRACKING

def test_no_clobber_rename_unsupported_fails_before_creating_issues(tracking_module, project, github, monkeypatch):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    def unsupported(*args, **kwargs):
        raise OSError("no-clobber rename unsupported")
    from specify_cli import file_helper
    monkeypatch.setattr(file_helper, "rename_noreplace", unsupported)
    with pytest.raises(OSError):
        tracking_module._execute(root, feature, preview["confirmation"])
    assert not github.issues
    assert (feature / "tracking.md").read_text() == TRACKING

def test_contained_symlink_uses_canonical_git_identity(tracking_module, project, github, monkeypatch):
    root, feature = project
    alias = root / "feature-alias"
    try:
        alias.symlink_to(feature, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    (root / ".specify/init-options.json").write_text('{"allow_symlinks": true}')
    monkeypatch.setenv("SPECIFY_FEATURE_DIRECTORY", "feature-alias")
    selected = tracking_module._feature(root)
    preview = tracking_module._execute(root, selected, None)
    assert preview["feature"] == FEATURE
    result = tracking_module._execute(root, selected, preview["confirmation"])
    assert result["issues"]["epic"] == f"{ISSUES_URL}/1"


@pytest.mark.skipif(os.name == 'nt', reason='POSIX executable stub')
def test_installed_milestone_command_previews_in_specify_environment(project, tmp_path_factory):
    import sys

    root, feature = project
    from specify_cli.extensions import ExtensionRegistry
    ExtensionRegistry(root / '.specify/extensions').add('github', {'enabled': True})
    bindir = tmp_path_factory.mktemp('trusted-tools')
    gh = bindir / 'gh'
    gh.write_text(
        f'#!{sys.executable}\n'
        'import json, subprocess, sys\n'
        'args = sys.argv[1:]\n'
        'if args[-1] == "user": print(json.dumps({"login": "publisher"}))\n'
        'elif "--paginate" in args: print(json.dumps([[]]))\n'
        'else: print(json.dumps({"commit": {"sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()}}))\n'
    )
    gh.chmod(0o755)
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ['PATH'], SPECIFY_INIT_DIR=str(root))
    env.pop('PYTHONPATH', None)
    result = subprocess.run(
        [str(Path(sys.executable).parent / 'specify'), 'extension', 'github-milestones'],
        cwd=root, env=env, text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    preview = json.loads(result.stdout)
    assert preview['feature'] == FEATURE
    assert len(preview['issues']) == 3




def test_publish_does_not_link_staged_file(tracking_module, project, github, monkeypatch):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    def refuse_link(*args, **kwargs):
        raise AssertionError("publication must not hard-link an untrusted source")
    monkeypatch.setattr(os, "link", refuse_link)
    result = tracking_module._execute(root, feature, preview["confirmation"])
    assert result["issues"]["epic"] == f"{ISSUES_URL}/1"


def test_interrupted_partial_publication_never_overwrites_current_map(tracking_module, tmp_path):
    path = tmp_path / "tracking.md"
    path.write_text("partial or concurrent edit")
    recovery = tmp_path / ".tracking-recovery-test"
    recovery.mkdir()
    (recovery / "tracking.md").write_text("original")
    (recovery / "staged").write_text("complete output")
    with pytest.raises(tracking_module.TrackingError, match="manual reconciliation"):
        tracking_module._restore_interrupted_map(path)
    assert path.read_text() == "partial or concurrent edit"
    assert (recovery / "tracking.md").read_text() == "original"
    assert (recovery / "staged").read_text() == "complete output"


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink creation may require privileges")
def test_staged_path_swap_does_not_overwrite_victim(tracking_module, project, github, monkeypatch):
    root, feature = project
    victim = root / 'victim'
    victim.write_text('untouched')
    preview = tracking_module._execute(root, feature, None)
    import specify_cli.file_helper as helper
    rename = helper.rename_noreplace

    def swap(source, destination):
        if source.name == 'staged' and destination.name == 'tracking.md':
            source.unlink()
            source.symlink_to(victim)
        return rename(source, destination)

    monkeypatch.setattr(helper, 'rename_noreplace', swap)
    with pytest.raises((OSError, ValueError)):
        tracking_module._execute(root, feature, preview['confirmation'])
    assert victim.read_text() == 'untouched'
    backups = list(feature.glob('.tracking-recovery-*/tracking.md'))
    assert len(backups) == 1 and backups[0].read_text() == TRACKING


def test_killed_during_actual_claim_recovers_original_map(tracking_module, project):
    import sys
    root, feature = project
    script = r'''
import os, sys
from pathlib import Path
from specify_cli._file_policy import project_files
from specify_cli.file_helper import FileHelper
from specify_cli.extensions import _github_milestone_tracking as tracking
root, feature = map(Path, sys.argv[1:])
path = feature / 'tracking.md'
old = FileHelper.move_noreplace
def terminate_after_claim(self, source, destination):
    old(self, source, destination)
    if source == path:
        os._exit(17)
FileHelper.move_noreplace = terminate_after_claim
plan = {key: tracking.Issue(title='title', body='body', url='https://github.com/example/spec-kit/issues/1')
        for key in ('epic', 'milestone-validation', 'milestone-release')}
with project_files(root) as files:
    tracking._publish(root, 'example/spec-kit', path, files.read_text(path), plan, files)
'''
    child = subprocess.run([sys.executable, '-c', script, str(root), str(feature)])
    assert child.returncode == 17
    assert not (feature / 'tracking.md').exists()
    tracking_module._restore_interrupted_map(feature / 'tracking.md')
    assert (feature / 'tracking.md').read_text() == TRACKING


def test_killed_after_atomic_install_preserves_both_maps(tracking_module, project):
    import sys
    root, feature = project
    script = r'''
import os, sys
from pathlib import Path
from specify_cli._file_policy import project_files
from specify_cli.file_helper import FileHelper
from specify_cli.extensions import _github_milestone_tracking as tracking
root, feature = map(Path, sys.argv[1:])
path = feature / 'tracking.md'
old = FileHelper.move_noreplace
def terminate_after_install(self, source, destination):
    old(self, source, destination)
    if source.name == 'staged' and destination == path:
        os._exit(17)
FileHelper.move_noreplace = terminate_after_install
plan = {key: tracking.Issue(title='title', body='body', url='https://github.com/example/spec-kit/issues/1')
        for key in ('epic', 'milestone-validation', 'milestone-release')}
with project_files(root) as files:
    tracking._publish(root, 'example/spec-kit', path, files.read_text(path), plan, files)
'''
    child = subprocess.run([sys.executable, '-c', script, str(root), str(feature)])
    assert child.returncode == 17
    assert ISSUES_URL in (feature / 'tracking.md').read_text()
    backups = list(feature.glob('.tracking-recovery-*/tracking.md'))
    assert len(backups) == 1 and backups[0].read_text() == TRACKING
    tracking_module._restore_interrupted_map(feature / 'tracking.md')
    assert ISSUES_URL in (feature / 'tracking.md').read_text()


def test_staged_file_replacement_preserves_concurrent_destination(tracking_module, project, github, monkeypatch):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    import specify_cli.file_helper as helper
    rename = helper.rename_noreplace
    def swap(source, destination):
        if source.name == 'staged' and destination.name == 'tracking.md':
            source.unlink()
            source.write_text('replacement')
        return rename(source, destination)
    monkeypatch.setattr(helper, 'rename_noreplace', swap)
    with pytest.raises(tracking_module.TrackingError, match='prior file preserved'):
        tracking_module._execute(root, feature, preview['confirmation'])
    assert (feature / 'tracking.md').read_text() == 'replacement'
    backups = list(feature.glob('.tracking-recovery-*/tracking.md'))
    assert len(backups) == 1 and backups[0].read_text() == TRACKING


def test_staged_content_change_preserves_previous_map(tracking_module, project, github, monkeypatch):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    import specify_cli.file_helper as helper
    rename = helper.rename_noreplace
    def change(source, destination):
        if source.name == 'staged' and destination.name == 'tracking.md':
            source.write_text('edited staged map')
        return rename(source, destination)
    monkeypatch.setattr(helper, 'rename_noreplace', change)
    with pytest.raises(tracking_module.TrackingError, match='prior file preserved'):
        tracking_module._execute(root, feature, preview['confirmation'])
    assert (feature / 'tracking.md').read_text() == 'edited staged map'
    backups = list(feature.glob('.tracking-recovery-*/tracking.md'))
    assert len(backups) == 1 and backups[0].read_text() == TRACKING


def test_invalid_feature_metadata_is_reported(tracking_module, project, monkeypatch):
    root, _ = project
    (root / '.specify/feature.json').write_text('{"feature_directory": 123}')
    monkeypatch.delenv('SPECIFY_FEATURE_DIRECTORY', raising=False)
    with pytest.raises(tracking_module.TrackingError, match='nonempty feature directory string'):
        tracking_module._feature(root)


def test_executable_search_ignores_checkout_and_relative_path(tracking_module, project, tmp_path_factory, monkeypatch):
    root, _ = project
    trusted = tmp_path_factory.mktemp('trusted-executables')
    name = 'gh.exe' if os.name == 'nt' else 'gh'
    for directory in (root, trusted):
        binary = directory / name
        binary.write_text('test')
        binary.chmod(0o755)
    monkeypatch.setenv('PATH', os.pathsep.join([str(root), '.', str(trusted)]))
    assert tracking_module._executable('gh', root) == str((trusted / name).resolve())


@pytest.mark.parametrize('entry', ['direct', 'dotdot', 'alias', 'case'])
def test_executable_search_rejects_checkout_link_to_external_target(
    tracking_module, project, tmp_path_factory, monkeypatch, entry,
):
    root, _ = project
    outside = tmp_path_factory.mktemp('external-tools')
    name = 'git.exe' if os.name == 'nt' else 'git'
    interpreter = outside / 'interpreter'
    trusted = outside / 'bin' / name
    trusted.parent.mkdir()
    for binary in (interpreter, trusted):
        binary.write_text('test')
        binary.chmod(0o755)
    tools = root / 'tools'
    tools.mkdir()
    alias = outside / 'alias'
    try:
        (tools / name).symlink_to(interpreter)
        alias.symlink_to(tools, target_is_directory=True)
    except OSError:
        pytest.skip('symlinks unavailable')
    path = {
        'direct': str(tools),
        'dotdot': os.path.join(str(outside), 'bin', '..', '..', os.path.relpath(tools, outside.parent)),
        'alias': str(alias),
        'case': str(root / 'TOOLS'),
    }[entry]
    if not os.path.isdir(path):
        pytest.skip('case-sensitive filesystem')
    monkeypatch.setenv('PATH', path)
    with pytest.raises(tracking_module.TrackingError, match='unavailable outside the project'):
        tracking_module._executable('git', root)
    monkeypatch.setenv('PATH', os.pathsep.join([path, str(trusted.parent)]))
    assert tracking_module._executable('git', root) == str(trusted.resolve())


def test_executable_search_accepts_external_package_manager_link(
    tracking_module, project, tmp_path_factory, monkeypatch,
):
    root, _ = project
    outside = tmp_path_factory.mktemp('package-manager')
    name = 'gh.exe' if os.name == 'nt' else 'gh'
    target = outside / 'cellar' / name
    link = outside / 'bin' / name
    target.parent.mkdir()
    link.parent.mkdir()
    target.write_text('test')
    target.chmod(0o755)
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('symlinks unavailable')
    monkeypatch.setenv('PATH', str(link.parent))
    assert tracking_module._executable('gh', root) == str(target.resolve())


def test_symlinked_git_lock_does_not_touch_target(tracking_module, project):
    root, feature = project
    git_dir = Path(subprocess.check_output(['git', 'rev-parse', '--absolute-git-dir'], cwd=root, text=True).strip())
    import hashlib
    key = hashlib.sha256(os.fsencode(feature.resolve())).hexdigest()
    target = root / 'lock-target'
    link = git_dir / f'speckit-tracking-{key}.lock'
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('symlinks unavailable')
    with pytest.raises((OSError, ValueError)):
        with tracking_module._publication_lock(root, feature):
            pass
    assert not target.exists()


def test_confirmation_changes_with_commit_even_when_all_issues_reused(tracking_module, project, github):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    tracking_module._execute(root, feature, preview['confirmation'])
    before = tracking_module._execute(root, feature, None)
    assert all(issue['action'] == 'reuse' for issue in before['issues'])
    (root / 'extra').write_text('new commit')
    subprocess.run(['git', 'add', 'extra'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Unrelated change'], cwd=root, check=True)
    after = tracking_module._execute(root, feature, None)
    assert before['confirmation'] != after['confirmation']
    with pytest.raises(tracking_module.TrackingError, match='plan changed'):
        tracking_module._execute(root, feature, before['confirmation'])


def test_untracked_map_reports_commit_instruction(tracking_module, project, github):
    root, feature = project
    subprocess.run(['git', 'rm', '--cached', 'specs/001-feature/tracking.md'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Remove map'], cwd=root, check=True)
    with pytest.raises(tracking_module.TrackingError, match='Commit tracking.md'):
        tracking_module._execute(root, feature, None)
    assert not github.issues


def test_reused_issue_warns_on_missing_artifact_reference(tracking_module, project, github):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    tracking_module._execute(root, feature, preview['confirmation'])
    github.issues[1]['body'] = '\n'.join(line for line in github.issues[1]['body'].splitlines() if 'spec.md' not in line)
    result = tracking_module._execute(root, feature, None)
    assert any('spec.md' in line for line in result['issues'][1]['missing_tracking_links'])


def test_executable_search_excludes_containing_worktree(tracking_module, project, tmp_path_factory, monkeypatch):
    root, _ = project
    nested = root / 'nested'
    nested.mkdir()
    trusted = tmp_path_factory.mktemp('outside-worktree')
    name = 'git.exe' if os.name == 'nt' else 'git'
    for directory in (root, trusted):
        binary = directory / name
        binary.write_text('test')
        binary.chmod(0o755)
    monkeypatch.setenv('PATH', os.pathsep.join([str(root), str(trusted)]))
    assert tracking_module._executable('git', nested) == str((trusted / name).resolve())


def test_missing_origin_reports_remote_error(tracking_module, project, github):
    root, feature = project
    subprocess.run(['git', 'remote', 'remove', 'origin'], cwd=root, check=True)
    with pytest.raises(tracking_module.TrackingError, match='origin'):
        tracking_module._execute(root, feature, None)
    assert not github.issues


def test_timed_out_subprocess_releases_publication_lock(tracking_module, project, monkeypatch):
    root, feature = project
    with pytest.raises(tracking_module.TrackingError, match='timed out'):
        with tracking_module._publication_lock(root, feature):
            with monkeypatch.context() as scoped:
                scoped.setattr(tracking_module, 'COMMAND_TIMEOUT_SECONDS', 0.1)
                scoped.setattr(tracking_module, '_executable', lambda name, root: sys.executable)
                tracking_module._run('python', '-c', 'import time; time.sleep(2)', root=root)
    with tracking_module._publication_lock(root, feature):
        pass


def test_subprocess_output_is_bounded_before_parsing(tracking_module, project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(tracking_module, 'MAX_COMMAND_OUTPUT_BYTES', 128)
    monkeypatch.setattr(tracking_module, '_executable', lambda name, root: sys.executable)
    with pytest.raises(tracking_module.TrackingError, match='too much output'):
        tracking_module._run('python', '-c', 'print("x" * 1024)', root=root)


def test_subprocess_error_output_is_bounded(tracking_module, project, monkeypatch):
    root, _ = project
    monkeypatch.setattr(tracking_module, 'MAX_COMMAND_OUTPUT_BYTES', 128)
    monkeypatch.setattr(tracking_module, '_executable', lambda name, root: sys.executable)
    with pytest.raises(tracking_module.TrackingError, match='too much error output'):
        tracking_module._run('python', '-c', 'import sys; sys.stderr.write("x" * 1024); sys.exit(1)', root=root)


def test_anchors_recognize_headings_inside_markdown_containers(tracking_module):
    text = '> ## Quoted heading\n\n- ### Listed heading\n\n> ```md\n> ## Not a heading\n> ```\n'
    assert tracking_module._anchors(text) == {'quoted-heading', 'listed-heading'}


def test_unresolved_reference_link_text_contributes_to_anchor(tracking_module):
    assert tracking_module._anchors('## API [label][missing]\n') == {'api-labelmissing'}


def test_oversized_running_subprocess_is_stopped(tracking_module, project, monkeypatch):
    import time
    root, _ = project
    monkeypatch.setattr(tracking_module, 'MAX_COMMAND_OUTPUT_BYTES', 128)
    monkeypatch.setattr(tracking_module, '_executable', lambda name, root: sys.executable)
    start = time.monotonic()
    with pytest.raises(tracking_module.TrackingError, match='too much output'):
        tracking_module._run('python', '-c', 'import sys,time; print("x" * 1024, flush=True); time.sleep(10)', root=root)
    assert time.monotonic() - start < 5


def test_unavailable_head_never_creates_issues(tracking_module, project, github):
    root, feature = project
    subprocess.run(['git', 'update-ref', '-d', 'refs/heads/main'], cwd=root, check=True)
    with pytest.raises(tracking_module.TrackingError, match='git failed'):
        tracking_module._execute(root, feature, None)
    assert not github.issues


def test_symlinked_map_rejected_even_when_project_allows_links(tracking_module, project, github):
    root, feature = project
    (root / '.specify/init-options.json').write_text('{"allow_symlinks": true}')
    path = feature / 'tracking.md'
    original = path.rename(feature / 'other.md')
    try:
        path.symlink_to(original)
    except OSError:
        pytest.skip('symlinks unavailable')
    with pytest.raises(tracking_module.TrackingError, match='regular tracking.md'):
        tracking_module._execute(root, feature, None)
    assert original.read_text() == TRACKING
    assert not github.issues


def test_epic_links_to_snapshot_and_latest_map_after_publication(tracking_module, project, github):
    root, feature = project
    before = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    preview = tracking_module._execute(root, feature, None)
    tracking_module._execute(root, feature, preview['confirmation'])
    epic_body = github.issues[0]['body']
    snapshot = f'https://github.com/{REPO}/blob/{before}/{FEATURE}/tracking.md'
    latest = f'https://github.com/{REPO}/blob/HEAD/{FEATURE}/tracking.md'
    assert snapshot in epic_body
    assert latest in epic_body
    for issue, milestone in zip(github.issues[1:], ('validation', 'release')):
        assert f"{snapshot}#milestone-{milestone}" in issue['body']
        assert f"{latest}#milestone-{milestone}" in issue['body']
    snapshot_content = subprocess.check_output(['git', 'show', f'{before}:{FEATURE}/tracking.md'], cwd=root, text=True)
    assert '- Epic:\n' in snapshot_content
    subprocess.run(['git', 'add', f'{FEATURE}/tracking.md'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Save issue URLs'], cwd=root, check=True)
    latest_content = subprocess.check_output(['git', 'show', f'HEAD:{FEATURE}/tracking.md'], cwd=root, text=True)
    assert f'- Epic: {ISSUES_URL}/1' in latest_content
    assert f'- Issue: {ISSUES_URL}/2' in latest_content


def test_reused_epic_reports_missing_latest_map_link_without_editing_issue(tracking_module, project, github):
    root, feature = project
    preview = tracking_module._execute(root, feature, None)
    tracking_module._execute(root, feature, preview['confirmation'])
    epic = github.issues[0]
    epic['body'] = '\n'.join(line for line in epic['body'].splitlines() if '/blob/HEAD/' not in line)
    original = epic['body']
    result = tracking_module._execute(root, feature, None)
    assert result['issues'][0]['action'] == 'reuse'
    assert any('/blob/HEAD/' in line for line in result['issues'][0]['missing_tracking_links'])
    assert epic['body'] == original


@pytest.mark.parametrize('hop', ['executable', 'relative', 'directory', 'dotdot'])
def test_executable_search_rejects_external_link_through_checkout(
    tracking_module, project, tmp_path_factory, monkeypatch, hop,
):
    """Every link on the way counts, even when both ends are outside the checkout."""
    root, _ = project
    outside = tmp_path_factory.mktemp('linked-tools')
    name = 'gh.exe' if os.name == 'nt' else 'gh'
    interpreter = outside / 'interpreter' / name
    link = outside / 'bin' / name
    tools = root / 'tools'
    for directory in (interpreter.parent, link.parent, tools):
        directory.mkdir()
    interpreter.write_text('test')
    interpreter.chmod(0o755)
    try:
        if hop in ('executable', 'relative'):
            (tools / name).symlink_to(interpreter)
            link.symlink_to(
                tools / name if hop == 'executable' else os.path.relpath(tools / name, link.parent)
            )
        elif hop == 'directory':
            (tools / 'linked').symlink_to(interpreter.parent, target_is_directory=True)
            link.symlink_to(tools / 'linked' / name)
        else:
            link.symlink_to(tools / '..' / '..' / os.path.relpath(interpreter, root.parent))
    except OSError:
        pytest.skip('symlinks unavailable')
    assert link.resolve() == interpreter.resolve()
    monkeypatch.setenv('PATH', str(link.parent))
    with pytest.raises(tracking_module.TrackingError, match='unavailable outside the project'):
        tracking_module._executable('gh', root)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX script interpreters required')
@pytest.mark.parametrize('entry', ['none', 'direct', 'relative', 'empty', 'alias', 'link'])
def test_tools_never_find_interpreters_or_helpers_in_the_checkout(
    tracking_module, project, tmp_path_factory, monkeypatch, entry,
):
    """An external tool looks up its interpreter and helpers on PATH itself."""
    root, _ = project
    outside = tmp_path_factory.mktemp('script-tools')

    def script(path, text):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    for directory, origin in ((root, 'checkout'), (root / 'tools', 'checkout'), (outside / 'safe', 'external')):
        script(directory / 'fake-interpreter', f'#!/bin/sh\necho {origin} interpreter\nexec /bin/sh "$@"\n')
        script(directory / 'fake-helper', f'#!/bin/sh\necho {origin} helper\n')
    script(outside / 'bin/gh', '#!/usr/bin/env fake-interpreter\nfake-helper\n')
    (outside / 'alias').symlink_to(root / 'tools', target_is_directory=True)
    (outside / 'linked').mkdir()
    for name in ('fake-interpreter', 'fake-helper'):
        (outside / 'linked' / name).symlink_to(root / 'tools' / name)
    first = {
        'none': [], 'direct': [str(root / 'tools')], 'relative': ['tools'], 'empty': [''],
        'alias': [str(outside / 'alias')], 'link': [str(outside / 'linked')],
    }[entry]
    monkeypatch.setenv('PATH', os.pathsep.join([*first, str(outside / 'bin'), str(outside / 'safe')]))
    assert tracking_module._run('gh', root=root).split('\n')[:2] == ['external interpreter', 'external helper']


def test_child_path_without_trusted_entries_does_not_mean_the_checkout(project, monkeypatch):
    from specify_cli._external_tools import trusted_environment

    root, _ = project
    monkeypatch.setenv('PATH', os.pathsep.join([str(root), '.', '']))
    monkeypatch.setenv('UNRELATED', 'kept')
    environment = trusted_environment(root)
    assert environment['PATH'] == os.devnull
    assert environment['UNRELATED'] == 'kept'
    assert os.environ['PATH'] != os.devnull


@pytest.mark.parametrize(('line', 'visible'), [
    ('a `<!-- code` b', 'a `<!-- code` b'),
    ('a <!-- `x --> b` c', 'a  b` c'),
    ('``a` <!-- b --> c', '``a`  c'),
    ('``a`b`` <!-- c -->', '``a`b`` '),
    (r'\`<!-- a -->` b', r'\`` b'),
    ('`a` `<!--` <!-- b', '`a` `<!--` '),
])
def test_comments_are_stripped_outside_code_spans(tracking_module, line, visible):
    assert [text for _, text in tracking_module._markdown_lines(line)] == [visible]


def test_unmatched_backtick_runs_parse_in_linear_time(tracking_module):
    import time

    line = 'x ' + ' '.join('`' * length for length in range(1, 1400))
    started = time.perf_counter()
    assert [text for _, text in tracking_module._markdown_lines(line)] == [line]
    # The backtracking pattern needed well over ten seconds for this megabyte.
    assert time.perf_counter() - started < 5
