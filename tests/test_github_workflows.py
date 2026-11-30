"""Static checks for repository GitHub Actions workflows."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.conftest import requires_bash

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
# Match both the dedicated-step form (`        uses: x@sha`) and the
# inline shorthand (`      - uses: x@sha`) used in catalog-assign.yml.
USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>\S+)", re.MULTILINE)
PINNED_SHA_RE = re.compile(r"@[0-9a-f]{40}$", re.IGNORECASE)
PUBLISH_WORKFLOW = WORKFLOWS_DIR / "publish-pypi.yml"
PUBLISH_VALIDATION_STEPS = (
    "Verify tag format",
    "Verify tag matches package version",
)
LINT_WORKFLOW = WORKFLOWS_DIR / "lint.yml"
FEATURE_ASSESS_WORKFLOW = WORKFLOWS_DIR / "feature-assess.md"
FEATURE_ASSESS_COMPILED_WORKFLOW = WORKFLOWS_DIR / "feature-assess.lock.yml"
FEATURE_ASSESS_LABELS = {
    "feature-go",
    "feature-needs-clarification",
    "feature-kill",
    "feature-invalid",
}
PR_ASSESS_LABELS = {
    "pr-description-aligned",
    "pr-description-needs-update",
    "pr-description-inconclusive",
}
ARCHIVE_SUBMISSION_WORKFLOWS = (
    (
        "bundle",
        "bundle-submission",
        "bundles/catalog.community.json",
        "docs/community/bundles.md",
        "Modify only `bundles/catalog.community.json`",
    ),
    (
        "extension",
        "extension-submission",
        "extensions/catalog.community.json",
        "docs/community/extensions.md",
        "Do not modify any other files",
    ),
    (
        "preset",
        "preset-submission",
        "presets/catalog.community.json",
        None,
        "Do not modify any other files",
    ),
)
COMMUNITY_SUBMISSION_WORKFLOWS = (
    *ARCHIVE_SUBMISSION_WORKFLOWS,
    (
        "workflow-step",
        "workflow-step-submission",
        "workflows/step-catalog.community.json",
        "docs/community/workflow-steps.md",
        "Edit only `workflows/step-catalog.community.json`",
    ),
)
REPOSITORY_OWNED_DRAFT_PR_EXEMPTION = (
    "This repository-owned gh-aw maintenance workflow does not perform the contributor "
    "open-PR count check or request confirmation. After successful validation and "
    "allowed catalog/docs file updates, emit the configured draft `create_pull_request` "
    "safe output regardless of the submitter's or filing account's open PR count."
)


def _publish_workflow_steps() -> dict[str, dict[str, object]]:
    workflow = yaml.safe_load(PUBLISH_WORKFLOW.read_text(encoding="utf-8"))
    return {step["name"]: step for step in workflow["jobs"]["build"]["steps"]}


def _run_publish_validation_step(
    step_name: str, tag: str, working_directory: Path
) -> subprocess.CompletedProcess[str]:
    step = _publish_workflow_steps()[step_name]
    env = os.environ.copy()
    env["TAG"] = tag
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env['PATH']}"
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        cwd=working_directory,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_project_version(working_directory: Path, version: str) -> None:
    (working_directory / "pyproject.toml").write_text(
        f'[project]\nversion = "{version}"\n', encoding="utf-8"
    )


def _create_pull_request_allowed_files(source_text: str) -> list[str]:
    create_pr_match = re.search(
        r"(?m)^  create-pull-request:\n(?P<body>(?:^    [^\n]*\n?)+)",
        source_text,
    )
    assert create_pr_match is not None

    allowed_files_match = re.search(
        r"(?m)^    allowed-files:\n(?P<files>(?:^      - [^\n]+\n?)+)",
        create_pr_match.group("body"),
    )
    assert allowed_files_match is not None

    return [
        line.strip().removeprefix("- ")
        for line in allowed_files_match.group("files").splitlines()
        if line.strip()
    ]


def _workflow_frontmatter(source_text: str) -> dict[str, object]:
    _, frontmatter, _ = source_text.split("---", maxsplit=2)
    return yaml.safe_load(frontmatter)


def _gh_aw_metadata(compiled_text: str) -> dict[str, object]:
    metadata_prefix = "# gh-aw-metadata: "
    first_line = compiled_text.splitlines()[0]
    assert first_line.startswith(metadata_prefix)
    return json.loads(first_line.removeprefix(metadata_prefix))


def _workflow_step(steps: list[dict[str, object]], name: str) -> dict[str, object]:
    return next(step for step in steps if step.get("name") == name)


def _agentic_workflow(name: str) -> tuple[str, str, dict, dict]:
    source_text = (WORKFLOWS_DIR / f"{name}.md").read_text(encoding="utf-8")
    compiled_text = (WORKFLOWS_DIR / f"{name}.lock.yml").read_text(encoding="utf-8")
    return (
        source_text,
        compiled_text,
        _workflow_frontmatter(source_text),
        yaml.safe_load(compiled_text),
    )


def _safe_output_config(compiled: dict) -> dict:
    step = _workflow_step(
        compiled["jobs"]["safe_outputs"]["steps"], "Process Safe Outputs"
    )
    return json.loads(step["env"]["GH_AW_SAFE_OUTPUTS_HANDLER_CONFIG"])


def _bundle_success_label_step(kind="bundle") -> dict:
    _, _, source, _ = _agentic_workflow(f"add-community-{kind}")
    return _workflow_step(
        source["jobs"]["conclusion"]["pre-steps"],
        f"Mark {'bundle' if kind == 'bundle' else 'step'} submission passed after PR creation",
    )


def test_bundle_success_labels_run_after_successful_pr_publication():
    _, _, _, compiled = _agentic_workflow("add-community-bundle")
    step = _bundle_success_label_step()
    conclusion = compiled["jobs"]["conclusion"]
    assert "safe_outputs" in conclusion["needs"]
    assert conclusion["permissions"]["issues"] == "write"
    assert step["if"] == (
        "needs.safe_outputs.result == 'success' && "
        "needs.safe_outputs.outputs.created_pr_number != ''"
    )
    assert _workflow_step(conclusion["steps"], step["name"]) == step
    assert compiled["jobs"]["safe_outputs"]["outputs"]["created_pr_number"] == (
        "${{ steps.process_safe_outputs.outputs.created_pr_number }}"
    )
    assert compiled["jobs"]["agent"]["permissions"]["issues"] == "read"


def _run_bundle_success_labels(result, pr_number, labels, fail_api="", kind="bundle"):
    step = _bundle_success_label_step(kind)
    harness = r"""
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const labels = new Set(input.labels);
const calls = [];
const context = {repo: {owner: 'test-owner', repo: 'test-repo'}, payload: {issue: {number: 22}}};
const record = (api, args) => {
  calls.push({api, args});
  if (api === input.fail_api) throw new Error(`API failure: ${api}`);
};
const github = {
  rest: {issues: {
    listLabelsOnIssue: 'listLabelsOnIssue',
    removeLabel: async args => { record('removeLabel', args); labels.delete(args.name); },
    addLabels: async args => { record('addLabels', args); args.labels.forEach(x => labels.add(x)); }
  }},
  paginate: async (api, args) => { record(api, args); return [...labels].map(name => ({name})); }
};
const needs = {safe_outputs: {result: input.result, outputs: {created_pr_number: input.pr_number}}};
const shouldRun = new Function('needs', `return ${input.condition}`)(needs);
(async () => {
  let error = null;
  try {
    if (shouldRun) {
      const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
      await new AsyncFunction('github', 'context', input.script)(github, context);
    }
  } catch (e) { error = e.message; }
  console.log(JSON.stringify({labels: [...labels].sort(), calls, error}));
})();
"""
    completed = subprocess.run(
        ["node", "-e", harness],
        input=json.dumps({
            "condition": step["if"], "script": step["with"]["script"],
            "result": result, "pr_number": pr_number, "labels": labels, "fail_api": fail_api,
        }),
        capture_output=True, text=True, check=True,
    )
    return json.loads(completed.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("kind", ["bundle", "workflow-step"])
@pytest.mark.parametrize("labels", [
    ["bundle-submission", "validation-failed"],
    ["bundle-submission", "validation-failed", "needs-info", "triaged"],
    ["bundle-submission", "validation-passed"],
])
def test_bundle_success_labels_correct_omitted_agent_updates(labels, kind):
    labels = [f"{kind}-submission" if label == "bundle-submission" else label for label in labels]
    result = _run_bundle_success_labels("success", "37", labels, kind=kind)
    assert result["error"] is None
    assert result["labels"] == sorted(
        (set(labels) - {"validation-failed", "needs-info"}) | {"validation-passed"}
    )
    assert result["calls"][-1]["api"] == "addLabels"
    assert result["calls"][-1]["args"]["labels"] == ["validation-passed"]
    for call in result["calls"]:
        assert call["args"]["owner"] == "test-owner"
        assert call["args"]["repo"] == "test-repo"
        assert call["args"]["issue_number"] == 22


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("kind", ["bundle", "workflow-step"])
@pytest.mark.parametrize(("status", "pr_number"), [
    ("success", ""), ("failure", ""), ("failure", "37"),
    ("cancelled", "37"), ("skipped", ""),
])
def test_bundle_success_labels_do_not_run_without_successful_publication(status, pr_number, kind):
    labels = [f"{kind}-submission", "validation-failed"]
    result = _run_bundle_success_labels(status, pr_number, labels, kind=kind)
    assert result == {"labels": sorted(labels), "calls": [], "error": None}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("kind", ["bundle", "workflow-step"])
@pytest.mark.parametrize("fail_api", ["listLabelsOnIssue", "removeLabel", "addLabels"])
def test_bundle_success_labels_surface_api_errors(fail_api, kind):
    result = _run_bundle_success_labels(
        "success", "37", [f"{kind}-submission", "validation-failed"], fail_api, kind
    )
    assert result["error"] == f"API failure: {fail_api}"
    assert result["calls"][-1]["api"] == fail_api
    assert "validation-passed" not in result["labels"]


@pytest.mark.parametrize("name", [
    "add-community-bundle", "add-community-extension", "add-community-preset",
    "bug-assess", "bug-fix", "bug-test", "feature-assess",
])
def test_agentic_workflow_labels_are_applied_not_suggested(name):
    source_text, compiled_text, source, compiled = _agentic_workflow(name)
    assert source["safe-outputs"]["add-labels"]["issue-intent"] is False
    assert _safe_output_config(compiled)["add_labels"]["issue_intent"] is False
    agent_config_step = _workflow_step(
        compiled["jobs"]["agent"]["steps"], "Generate Safe Outputs Config"
    )
    agent_config = json.loads(agent_config_step["env"]["GH_AW_SAFE_OUTPUTS_CONFIG"])
    assert agent_config["add_labels"]["issue_intent"] is False
    responsibilities = " ".join(
        source_text.split("## Label Responsibilities\n", 1)[1].split("\n## ", 1)[0].split()
    )
    assert "Applying the outcome labels is your responsibility" in responsibilities
    assert (
        "Use the `add_labels` safe output on source issue "
        "#${{ github.event.issue.number }}"
    ) in responsibilities
    assert "with plain strings in its `labels` array" in responsibilities
    assert (
        "Never emit label objects with `suggest: true` or suggestion-only output."
    ) in responsibilities
    assert f"{{{{#runtime-import .github/workflows/{name}.md}}}}" in compiled_text
    if name.startswith("add-community-"):
        assert 'For a Passed outcome, emit `labels: ["validation-passed"]`' in responsibilities
        assert 'for a Failed outcome, emit `labels: ["validation-failed"]`' in responsibilities
        assert (
            "this requirement does not turn environment blockers into submission failures."
        ) in responsibilities


def test_github_actions_are_pinned_to_full_commit_shas():
    unpinned_refs = []

    workflows = sorted(
        list(WORKFLOWS_DIR.glob("*.yml")) + list(WORKFLOWS_DIR.glob("*.yaml"))
    )
    assert workflows

    for workflow in workflows:
        workflow_text = workflow.read_text(encoding="utf-8")
        for match in USES_RE.finditer(workflow_text):
            uses_ref = match.group("ref")
            if uses_ref.startswith(("./", "../")):
                continue
            if PINNED_SHA_RE.search(uses_ref):
                continue
            unpinned_refs.append(f"{workflow.relative_to(REPO_ROOT)}: {uses_ref}")

    assert unpinned_refs == []


@pytest.mark.parametrize("event_name", ["push", "pull_request", "schedule", "workflow_dispatch"])
def test_pytest_matrix_limits_python_311_to_linux_unless_manually_dispatched(event_name):
    workflow = yaml.safe_load(
        (WORKFLOWS_DIR / "test.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert triggers["push"]["branches"] == ["main"]
    job = workflow["jobs"]["pytest"]
    matrix = job["strategy"]["matrix"]
    assert set(matrix) == {"os", "python-version", "exclude"}
    assert matrix["os"] == ["ubuntu-latest", "windows-latest", "macos-latest"]
    expression = re.fullmatch(
        r"\$\{\{ fromJSON\(\(github\.event_name == 'schedule' \|\| "
        r"github\.event_name == 'workflow_dispatch'\) "
        r"&& '([^']+)' \|\| '([^']+)'\) \}\}",
        matrix["python-version"],
    )
    assert expression is not None
    versions = json.loads(
        expression.group(1 if event_name in {"schedule", "workflow_dispatch"} else 2)
    )
    combinations = [(os_name, version) for os_name in matrix["os"] for version in versions]
    exclusion_expression = re.fullmatch(
        r"\$\{\{ fromJSON\(github\.event_name == 'workflow_dispatch' "
        r"&& '([^']+)' \|\| '([^']+)'\) \}\}",
        matrix["exclude"],
    )
    assert exclusion_expression is not None
    exclusions = json.loads(
        exclusion_expression.group(1 if event_name == "workflow_dispatch" else 2)
    )
    assert exclusions == (
        []
        if event_name == "workflow_dispatch"
        else [
            {"os": "windows-latest", "python-version": "3.11"},
            {"os": "macos-latest", "python-version": "3.11"},
        ]
    )
    combinations = [
        (os_name, version)
        for os_name, version in combinations
        if {"os": os_name, "python-version": version} not in exclusions
    ]
    expected_versions = (
        ["3.11", "3.12", "3.13", "3.14", "3.15"]
        if event_name in {"schedule", "workflow_dispatch"}
        else ["3.11", "3.14", "3.15"]
    )
    expected = {
        (os_name, version)
        for os_name in ["ubuntu-latest", "windows-latest", "macos-latest"]
        for version in expected_versions
        if event_name == "workflow_dispatch" or version != "3.11" or os_name == "ubuntu-latest"
    }
    assert set(combinations) == expected
    assert len(combinations) == {"workflow_dispatch": 15, "schedule": 13}.get(event_name, 7)
    assert ("ubuntu-latest", "3.11") in combinations
    for os_name in ["windows-latest", "macos-latest"]:
        assert ((os_name, "3.11") in combinations) == (event_name == "workflow_dispatch")
    assert job["runs-on"] == "${{ matrix.os }}"
    setup_python = next(
        step for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-python@")
    )
    assert setup_python["with"]["python-version"] == "${{ matrix.python-version }}"


def test_pytest_workflow_keeps_push_and_pr_checks_with_weekly_and_manual_coverage():
    workflow = yaml.safe_load(
        (WORKFLOWS_DIR / "test.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on", workflow.get(True))
    assert triggers == {
        "push": {"branches": ["main"]},
        "pull_request": None,
        "workflow_dispatch": None,
        "schedule": [{"cron": "17 4 * * 1"}],
    }


def test_publish_tag_validation_uses_environment_variable():
    steps = _publish_workflow_steps()

    for step_name in PUBLISH_VALIDATION_STEPS:
        step = steps[step_name]
        assert step["env"]["TAG"] == "${{ inputs.tag }}"
        assert "${{ inputs.tag }}" not in step["run"]


def _release_workflow_steps():
    workflow = yaml.safe_load(
        (WORKFLOWS_DIR / "release.yml").read_text(encoding="utf-8")
    )
    return {step["name"]: step for step in workflow["jobs"]["release"]["steps"]}


RELEASE_VERSION_STEPS = (
    "Check if release already exists",
    "Generate release notes",
    "Create GitHub Release",
)


def test_release_version_uses_environment_variables():
    steps = _release_workflow_steps()
    for name in RELEASE_VERSION_STEPS:
        step = steps[name]
        assert step["env"]["VERSION"] == "${{ steps.version.outputs.tag }}"
        assert "${{ steps.version.outputs.tag }}" not in step["run"]


@requires_bash
@pytest.mark.parametrize("tag", ["v0.1.11", "v0.2.0", "v1.0.0"])
def test_release_tag_validation_accepts_valid_tag(tmp_path, tag):
    output = tmp_path / "github output"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c",
         _release_workflow_steps()["Extract version from tag"]["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_REF": f"refs/tags/{tag}", "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == f"tag={tag}\n"
    assert f"Building release for {tag}" in result.stdout


@requires_bash
@pytest.mark.parametrize("tag", [
    "", "1.2.3", "v1.2", "v1.2.3.4", "v1.2.3-rc1", "v1.2.3+build",
    "v1.a.3", "v1.2.3\nother=value", "v1.2.3$(touch${IFS}injected)",
    "v1.2.3`touch${IFS}injected`", 'v1.2.3";touch${IFS}injected;#',
])
def test_release_tag_validation_rejects_invalid_tag_before_output(tmp_path, tag):
    output = tmp_path / "github-output"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c",
         _release_workflow_steps()["Extract version from tag"]["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_REF": f"refs/tags/{tag}", "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert "is not a valid release tag" in result.stdout
    assert not output.exists()
    assert not (tmp_path / "injected").exists()


@requires_bash
@pytest.mark.parametrize("step_name", RELEASE_VERSION_STEPS)
@pytest.mark.parametrize("tag", ["v1.2.3", "v1.2.3$(touch${IFS}injected)"])
def test_release_steps_treat_version_as_data(tmp_path, step_name, tag):
    step = _release_workflow_steps()[step_name]
    script = step["run"].replace("${{ steps.version.outputs.tag }}", tag)
    stubs = """
gh() { printf '%s\\n' "$@" >> gh-args; }
git() {
  case "$1" in
    tag) echo v0.0.1 ;;
    rev-list) echo 1 ;;
    log) echo '- Example change' ;;
    *) return 1 ;;
  esac
}
"""
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", stubs + script],
        cwd=tmp_path,
        env={**os.environ, "VERSION": tag, "GITHUB_TOKEN": "test-token",
             "GITHUB_OUTPUT": str(tmp_path / "github-output")},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "injected").exists()
    if step_name == "Generate release notes":
        assert f"spec-kit.git@{tag}" in (tmp_path / "release_notes.md").read_text()
    else:
        assert (tmp_path / "gh-args").read_text().splitlines()[:3] == [
            "release", "view" if step_name.startswith("Check") else "create", tag,
        ]


@requires_bash
@pytest.mark.parametrize(("tag", "previous_tag", "commit_count", "release_exists"), [
    ("v0.1.11", True, 2, False),
    ("v0.2.0", True, 2, False),
    ("v1.0.0", True, 2, False),
    ("v1.2.3", False, 2, False),
    ("v1.2.3", False, 22, False),
    ("v1.2.3", True, 2, True),
    ("v1.2", True, 2, False),
    ("v1.2.3$(touch${IFS}injected)", True, 2, False),
    ("v1.2.3`touch${IFS}injected`", True, 2, False),
    pytest.param(
        'v1.2.3";touch${IFS}injected;#', True, 2, False,
        marks=pytest.mark.skipif(
            sys.platform == "win32",
            reason="Windows disallows double quotes in loose-ref filenames",
        ),
    ),
])
def test_release_workflow_simulation(
    tmp_path, tag, previous_tag, commit_count, release_exists
):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Release Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Release Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GITHUB_REF": f"refs/tags/{tag}",
        "TEST_PYTHON": sys.executable,
        "GH_CALLS": str(tmp_path / "gh-calls"),
        "RELEASE_VIEW_STATUS": "0" if release_exists else "1",
    }

    def git(*args):
        return subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path, env=env, capture_output=True, text=True, check=True,
        )

    git("init", "--quiet")
    for index in range(commit_count):
        git("commit", "--quiet", "--allow-empty", "-m", f"Release change {index}")
        if previous_tag and index == 0:
            git("tag", "v0.1.0")
    git("tag", tag)
    git("checkout", "--quiet", "--detach", f"refs/tags/{tag}")

    steps = _release_workflow_steps()
    values = {"${{ secrets.GITHUB_TOKEN }}": "test-token"}
    ran = []
    stub = """
gh() {
  "$TEST_PYTHON" -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "$@" >> "$GH_CALLS"
  if [ "$2" = view ]; then return "$RELEASE_VIEW_STATUS"; fi
}
"""
    for index, (name, step) in enumerate(steps.items()):
        if "run" not in step:
            continue
        if "if" in step:
            assert step["if"] == "steps.check_release.outputs.exists == 'false'"
            if values["${{ steps.check_release.outputs.exists }}"] != "false":
                continue
        output = tmp_path / f"output-{index}"
        step_env = {key: values.get(value, value) for key, value in step.get("env", {}).items()}
        assert "shell" not in step
        # An unspecified shell on Linux uses bash -e, without pipefail.
        result = subprocess.run(
            ["bash", "-e", "-c", stub + step["run"]],
            cwd=tmp_path, env={**env, **step_env, "GITHUB_OUTPUT": str(output)},
            capture_output=True, text=True, check=False,
        )
        ran.append(name)
        if result.returncode:
            break
        if output.exists():
            for line in output.read_text().splitlines():
                key, value = line.split("=", 1)
                values[f"${{{{ steps.{step['id']}.outputs.{key} }}}}"] = value

    calls_path = tmp_path / "gh-calls"
    calls = [json.loads(line) for line in calls_path.read_text().splitlines()] if calls_path.exists() else []
    assert not (tmp_path / "injected").exists()
    notes_path = tmp_path / "release_notes.md"
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        assert result.returncode != 0
        assert "is not a valid release tag" in result.stdout
        assert ran == ["Extract version from tag"]
        assert not calls
        assert not notes_path.exists()
        return

    assert result.returncode == 0, f"{ran[-1]}: {result.stdout}\n{result.stderr}"
    assert calls[0] == ["release", "view", tag]
    if release_exists:
        assert ran == ["Extract version from tag", "Check if release already exists"]
        assert len(calls) == 1
        assert not notes_path.exists()
    else:
        assert ran == ["Extract version from tag", *RELEASE_VERSION_STEPS]
        assert calls[1:] == [[
            "release", "create", tag, "--title", f"Spec Kit - {tag[1:]}",
            "--notes-file", "release_notes.md",
        ]]
        notes = notes_path.read_text()
        assert f"spec-kit.git@{tag}" in notes
        assert "## What's Changed" in notes
        assert f"- Release change {commit_count - 1}" in notes
        expected_count = min(commit_count, 20) if not previous_tag else commit_count - 1
        assert notes.count("- Release change ") == expected_count


@requires_bash
def test_publish_tag_validation_accepts_valid_tag(tmp_path):
    _write_project_version(tmp_path, "1.2.3")

    for step_name in PUBLISH_VALIDATION_STEPS:
        result = _run_publish_validation_step(step_name, "v1.2.3", tmp_path)
        assert result.returncode == 0, result.stderr


@requires_bash
def test_publish_tag_validation_rejects_invalid_tag(tmp_path):
    for invalid_tag in ("1.2.3", "v1.2", "v1.2.3-rc1"):
        result = _run_publish_validation_step(
            "Verify tag format", invalid_tag, tmp_path
        )
        assert result.returncode != 0
        assert "is not a valid release tag" in result.stdout

    injected_file = tmp_path / "interpolated"
    injected_tag = f'v1.2.3"; touch "{injected_file}"; #'
    result = _run_publish_validation_step("Verify tag format", injected_tag, tmp_path)
    assert result.returncode != 0
    assert not injected_file.exists()


@requires_bash
def test_publish_tag_validation_rejects_version_mismatch(tmp_path):
    _write_project_version(tmp_path, "1.2.3")

    result = _run_publish_validation_step(
        "Verify tag matches package version", "v1.2.4", tmp_path
    )

    assert result.returncode != 0
    assert "does not match pyproject.toml version" in result.stdout


def test_pinned_action_ref_accepts_uppercase_hex_sha():
    assert PINNED_SHA_RE.search(
        "actions/example@0123456789ABCDEF0123456789ABCDEF01234567"
    )


def test_feature_assess_upgrade_preserves_positive_execution_path():
    source_text = FEATURE_ASSESS_WORKFLOW.read_text(encoding="utf-8")
    compiled_text = FEATURE_ASSESS_COMPILED_WORKFLOW.read_text(encoding="utf-8")
    source = _workflow_frontmatter(source_text)
    compiled = yaml.safe_load(compiled_text)

    metadata = _gh_aw_metadata(compiled_text)
    assert metadata["compiler_version"] == "v0.88.7"
    assert metadata["engine_versions"] == {"copilot": "1.0.80"}

    source_steps = source["steps"]
    compiled_steps = compiled["jobs"]["agent"]["steps"]
    expected_step_names = [
        "Setup uv",
        "Set up Python",
        "Install Spec Kit CLI",
        "Initialize Spec Kit and install the assess extension",
    ]
    compiled_step_names = [step.get("name") for step in compiled_steps]
    assert [
        compiled_step_names.index(step_name) for step_name in expected_step_names
    ] == sorted(compiled_step_names.index(step_name) for step_name in expected_step_names)

    for source_step in source_steps:
        compiled_step = _workflow_step(compiled_steps, source_step["name"])
        for field in ("continue-on-error", "uses", "with", "working-directory", "run"):
            if field in source_step:
                assert compiled_step[field] == source_step[field]

    install_step = _workflow_step(compiled_steps, "Install Spec Kit CLI")
    assert 'PIP_SUBCOMMAND=pip' in install_step["run"]
    assert '"$UV_BIN" "$PIP_SUBCOMMAND" install --system .' in install_step["run"]


def test_feature_assess_upgrade_preserves_negative_guards():
    source_text = FEATURE_ASSESS_WORKFLOW.read_text(encoding="utf-8")
    compiled_text = FEATURE_ASSESS_COMPILED_WORKFLOW.read_text(encoding="utf-8")
    source = _workflow_frontmatter(source_text)
    compiled = yaml.safe_load(compiled_text)

    assert (source.get("on") or source[True]) == {
        "issues": {"types": ["labeled"], "names": ["feature-assess"]},
        "skip-bots": ["github-actions", "copilot", "dependabot"],
    }
    assert (compiled.get("on") or compiled[True]) == {
        "issues": {"types": ["labeled"]},
    }

    activation_condition = compiled["jobs"]["activation"]["if"]
    pre_activation = compiled["jobs"]["pre_activation"]
    expected_guard = (
        "github.event_name != 'issues' || github.event.action != 'labeled' || "
        "github.event.label.name == 'feature-assess'"
    )
    assert " ".join(pre_activation["if"].split()) == expected_guard
    assert " ".join(activation_condition.split()) == (
        f"needs.pre_activation.outputs.activated == 'true' && ({expected_guard})"
    )
    assert pre_activation["steps"][-1]["env"]["GH_AW_SKIP_BOTS"] == (
        "github-actions,copilot-swe-agent,Copilot,copilot,"
        "@app/copilot-swe-agent,dependabot"
    )

    agent = compiled["jobs"]["agent"]
    assert agent["permissions"] == {"contents": "read", "issues": "read"}
    assert compiled["jobs"]["safe_outputs"]["permissions"] == {
        "issues": "write",
        "pull-requests": "write",
    }

    safe_outputs_step = _workflow_step(
        compiled["jobs"]["safe_outputs"]["steps"], "Process Safe Outputs"
    )
    safe_outputs = json.loads(
        safe_outputs_step["env"]["GH_AW_SAFE_OUTPUTS_HANDLER_CONFIG"]
    )
    assert safe_outputs["add_comment"] == {"max": 5}
    assert safe_outputs["add_labels"]["max"] == 1
    assert set(safe_outputs["add_labels"]["allowed"]) == FEATURE_ASSESS_LABELS
    assert set(safe_outputs["remove_labels"]["allowed"]) == FEATURE_ASSESS_LABELS
    assert not {
        "create_issue",
        "create_pull_request",
        "push_to_pull_request",
    } & safe_outputs.keys()

    assert re.search(r"without applying any verdict\s+label", source_text)
    assert "never stage,\n  commit, or push" in source_text

    unpinned_refs = [
        match.group("ref")
        for match in USES_RE.finditer(compiled_text)
        if not match.group("ref").startswith(("./", "../"))
        and not PINNED_SHA_RE.search(match.group("ref"))
    ]
    assert unpinned_refs == []


def test_community_submission_automation_is_wired_to_allowed_files():
    assignment = WORKFLOWS_DIR / "catalog-assign.yml"
    assignment_text = assignment.read_text(encoding="utf-8")

    for workflow, label, catalog_file, docs_file, instruction in (
        COMMUNITY_SUBMISSION_WORKFLOWS
    ):
        source = WORKFLOWS_DIR / f"add-community-{workflow}.md"
        compiled = WORKFLOWS_DIR / f"add-community-{workflow}.lock.yml"

        assert source.is_file()
        assert compiled.is_file()
        source_text = source.read_text(encoding="utf-8")
        compiled_text = compiled.read_text(encoding="utf-8")

        assert f"names: [{label}]" in source_text
        assert catalog_file in source_text
        if docs_file is not None:
            assert docs_file in source_text
        assert instruction in source_text
        allowed_files = [catalog_file] + ([docs_file] if docs_file is not None else [])
        assert _create_pull_request_allowed_files(source_text) == allowed_files
        assert _safe_output_config(yaml.safe_load(compiled_text))[
            "create_pull_request"
        ]["allowed_files"] == allowed_files
        assert label in assignment_text


def test_extension_submission_form_applies_only_automatic_intake_verdict():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    extension_form = yaml.safe_load(
        (forms_dir / "extension_submission.yml").read_text(encoding="utf-8")
    )

    assert extension_form["labels"] == ["triage-must-have"]
    assert "extension-submission" not in extension_form["labels"]


def test_preset_submission_form_applies_only_automatic_intake_verdict():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    preset_form = yaml.safe_load(
        (forms_dir / "preset_submission.yml").read_text(encoding="utf-8")
    )

    assert preset_form["labels"] == ["triage-must-have"]
    assert "preset-submission" not in preset_form["labels"]


def test_bundle_submission_form_applies_only_automatic_intake_verdict():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    bundle_form = yaml.safe_load(
        (forms_dir / "bundle_submission.yml").read_text(encoding="utf-8")
    )

    assert bundle_form["labels"] == ["triage-must-have"]
    assert "bundle-submission" not in bundle_form["labels"]


def test_workflow_step_submission_form_applies_only_automatic_intake_verdict():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    workflow_step_form = yaml.safe_load(
        (forms_dir / "workflow_step_submission.yml").read_text(encoding="utf-8")
    )

    assert workflow_step_form["labels"] == ["triage-must-have"]
    assert not {
        "enhancement",
        "needs-triage",
        "workflow-step-submission",
        "validation-passed",
        "validation-failed",
    } & set(workflow_step_form["labels"])


def test_workflow_step_submission_form_has_valid_complete_field_contract():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    workflow_step_form = yaml.safe_load(
        (forms_dir / "workflow_step_submission.yml").read_text(encoding="utf-8")
    )
    fields = [item for item in workflow_step_form["body"] if "id" in item]
    field_ids = [field["id"] for field in fields]

    assert len(field_ids) == len(set(field_ids))
    assert all(re.fullmatch(r"[A-Za-z0-9_-]+", field_id) for field_id in field_ids)
    assert set(field_ids) == {
        "step-id",
        "step-name",
        "version",
        "description",
        "author",
        "repository",
        "download-url",
        "step-yml-url",
        "init-url",
        "extra-files",
        "file-sha256",
        "license",
        "speckit-compatibility",
        "runtime-dependencies",
        "step-type-count",
        "step-types-provided",
        "documentation",
        "changelog",
        "testing-details",
        "attestations",
        "additional-context",
        "ai-disclosure",
    }
    required_ids = {
        "step-id",
        "step-name",
        "version",
        "description",
        "author",
        "repository",
        "download-url",
        "step-yml-url",
        "init-url",
        "extra-files",
        "file-sha256",
        "license",
        "speckit-compatibility",
        "runtime-dependencies",
        "step-type-count",
        "step-types-provided",
        "documentation",
        "testing-details",
        "ai-disclosure",
    }
    assert {
        field["id"]
        for field in fields
        if field.get("validations", {}).get("required") is True
    } == required_ids
    field_by_id = {field["id"]: field for field in fields}
    assert field_by_id["step-type-count"][
        "attributes"
    ]["options"] == ["1"]
    assert all(
        option["required"] is True
        for option in field_by_id["attestations"]["attributes"]["options"]
    )
    bundle_form = yaml.safe_load(
        (forms_dir / "bundle_submission.yml").read_text(encoding="utf-8")
    )
    bundle_fields = {
        item["id"]: item for item in bundle_form["body"] if "id" in item
    }
    assert field_by_id["download-url"]["attributes"]["label"] == (
        bundle_fields["download-url"]["attributes"]["label"]
    )
    download_description = field_by_id["download-url"]["attributes"]["description"]
    assert "versioned" in download_description
    assert "immutable" not in download_description
    assert "immutable" not in yaml.safe_dump(workflow_step_form).lower()
    extra_files_description = field_by_id["extra-files"]["attributes"]["description"]
    assert "forward slashes" in extra_files_description
    assert "relative and non-empty" in extra_files_description
    assert "no empty, `.` or `..` segments" in extra_files_description
    assert "case-insensitively alias `step.yml` or `__init__.py`" in (
        extra_files_description
    )
    feature_form = yaml.safe_load(
        (forms_dir / "feature_request.yml").read_text(encoding="utf-8")
    )
    feature_fields = {
        item["id"]: item for item in feature_form["body"] if "id" in item
    }
    assert field_by_id["ai-disclosure"] == feature_fields["ai-disclosure"]


def test_workflow_step_submission_form_documents_maintainer_triggered_validation():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    workflow_step_form = yaml.safe_load(
        (forms_dir / "workflow_step_submission.yml").read_text(encoding="utf-8")
    )
    introduction = workflow_step_form["body"][0]["attributes"]["value"]

    assert "Opening the form alone does not start validation" in introduction
    assert "A maintainer applies `workflow-step-submission`" in introduction
    assert "draft catalog pull request for maintainer review" in introduction
    assert "only the `triage-must-have` intake verdict" in introduction


def test_other_issue_forms_do_not_apply_automatic_intake_verdict():
    forms_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    automatic_intake_forms = {
        "bundle_submission.yml",
        "extension_submission.yml",
        "preset_submission.yml",
        "workflow_step_submission.yml",
    }
    other_forms = sorted(
        path
        for path in forms_dir.glob("*.yml")
        if path.name != "config.yml" and path.name not in automatic_intake_forms
    )

    assert [path.name for path in other_forms] == [
        "agent_request.yml",
        "bug_report.yml",
        "feature_request.yml",
    ]
    for form_path in other_forms:
        form = yaml.safe_load(form_path.read_text(encoding="utf-8"))
        assert "triage-must-have" not in form["labels"]


@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
def test_community_submission_title_mismatch_reports_stop(kind):
    """Guard written requirements, not hosted agent behavior."""
    source_text, _, _, compiled = _agentic_workflow(f"add-community-{kind}")
    trigger = source_text.split("## Triggering Conditions\n", 1)[1].split(
        "\n## Step 1", 1
    )[0]
    prose = " ".join(trigger.split())
    assert f"verify that the issue title starts with `[{kind.title()}]:`" in prose
    assert "If it does not, emit one `add_comment` on the issue" in prose
    assert (
        f"The {kind}-submission workflow stopped before validation because "
        f"the issue title does not start with `[{kind.title()}]:`."
    ) in prose
    assert "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}" in trigger
    assert (
        "stop without validation, label changes, catalog/docs edits, or PR creation."
    ) in prose
    assert "Do not substitute `noop` for this comment" in prose
    assert "Otherwise, continue to Step 1" in prose
    assert "stop without commenting" not in source_text
    run_context = _workflow_step(
        compiled["jobs"]["activation"]["steps"], "Interpolate variables and render templates"
    )["env"]
    for variable, expression in (
        ("GH_AW_GITHUB_SERVER_URL", "${{ github.server_url }}"),
        ("GH_AW_GITHUB_REPOSITORY", "${{ github.repository }}"),
        ("GH_AW_GITHUB_RUN_ID", "${{ github.run_id }}"),
    ):
        assert run_context[variable] == expression


@pytest.mark.parametrize("kind", [item[0] for item in COMMUNITY_SUBMISSION_WORKFLOWS])
def test_community_upgrade_uses_established_runtime_defaults(kind):
    _, compiled_text, source, compiled = _agentic_workflow(f"add-community-{kind}")
    metadata = _gh_aw_metadata(compiled_text)
    assert metadata["compiler_version"] == "v0.88.7"
    assert metadata["engine_versions"] == {"copilot": "1.0.80"}
    assert metadata["strict"] is True
    assert set(source["engine"]) == {"id", "args"}
    assert source["engine"]["id"] == "copilot"

    info = _workflow_step(
        compiled["jobs"]["activation"]["steps"], "Generate agentic run info"
    )["env"]
    assert info["GH_AW_INFO_MODEL"] == (
        "${{ vars.GH_AW_MODEL_AGENT_COPILOT || "
        "vars.GH_AW_DEFAULT_MODEL_COPILOT || 'auto' }}"
    )
    assert info["GH_AW_INFO_AWF_VERSION"] == "v0.28.14"
    manifest_prefix = "# gh-aw-manifest: "
    manifest = json.loads(compiled_text.splitlines()[1].removeprefix(manifest_prefix))
    assert {container["image"] for container in manifest["containers"]} == {
        "ghcr.io/github/gh-aw-firewall/agent:0.28.14",
        "ghcr.io/github/gh-aw-firewall/api-proxy:0.28.14",
        "ghcr.io/github/gh-aw-firewall/squid:0.28.14",
        "ghcr.io/github/gh-aw-mcpg:v0.4.18",
        "ghcr.io/github/gh-aw-node",
        "ghcr.io/github/github-mcp-server:v1.11.0",
    }
    for container in manifest["containers"]:
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", container["digest"])
        assert container["pinned_image"] == (
            f"{container['image']}@{container['digest']}"
        )
    refs = {match.group("ref") for match in USES_RE.finditer(compiled_text)}
    assert refs
    assert all(PINNED_SHA_RE.search(ref) for ref in refs)
    assert {ref for ref in refs if ref.startswith("github/gh-aw-actions/")} == {
        "github/gh-aw-actions/setup@5e508589e03a7757a7e05b26e834292f5445bfb6"
    }


@pytest.mark.parametrize("kind", [item[0] for item in COMMUNITY_SUBMISSION_WORKFLOWS])
def test_community_upgrade_preserves_activation_and_permission_guards(kind):
    _, _, source, compiled = _agentic_workflow(f"add-community-{kind}")
    label = f"{kind}-submission"
    assert (source.get("on") or source[True]) == {
        "issues": {"types": ["labeled"], "names": [label]},
        "skip-bots": ["github-actions", "copilot", "dependabot"],
    }
    assert (compiled.get("on") or compiled[True]) == {
        "issues": {"types": ["labeled"]}
    }
    guard = (
        "github.event_name != 'issues' || github.event.action != 'labeled' || "
        f"github.event.label.name == '{label}'"
    )
    pre_activation = compiled["jobs"]["pre_activation"]
    assert " ".join(pre_activation["if"].split()) == guard
    assert " ".join(compiled["jobs"]["activation"]["if"].split()) == (
        f"needs.pre_activation.outputs.activated == 'true' && ({guard})"
    )
    assert pre_activation["outputs"]["activated"] == (
        "${{ steps.check_membership.outputs.is_team_member == 'true' && "
        "steps.check_skip_bots.outputs.skip_bots_ok == 'true' }}"
    )
    assert _workflow_step(
        pre_activation["steps"], "Check team membership for workflow"
    )["env"]["GH_AW_REQUIRED_ROLES"] == "admin,maintainer,write"
    assert _workflow_step(pre_activation["steps"], "Check skip-bots")["env"][
        "GH_AW_SKIP_BOTS"
    ] == "github-actions,copilot-swe-agent,Copilot,copilot,@app/copilot-swe-agent,dependabot"

    agent = compiled["jobs"]["agent"]
    assert agent["needs"] == "activation"
    assert agent["if"] == "needs.activation.outputs.daily_ai_credits_exceeded != 'true'"
    assert compiled["permissions"] == {}
    assert source["permissions"] == agent["permissions"] == {
        "contents": "read", "issues": "read"
    }
    assert source["tools"]["github"] == {
        "toolsets": ["issues", "repos"], "min-integrity": "none"
    }
    assert source["checkout"] == {"fetch-depth": 0}
    assert _workflow_step(agent["steps"], "Checkout repository")["with"] == {
        "persist-credentials": False, "fetch-depth": 0
    }
    output_permissions = {
        "contents": "write", "issues": "write", "pull-requests": "write"
    }
    assert compiled["jobs"]["safe_outputs"]["permissions"] == output_permissions
    assert compiled["jobs"]["conclusion"]["permissions"] == {
        **output_permissions, "actions": "read"
    }


@pytest.mark.parametrize(
    "kind,label,catalog_file,docs_file,instruction", COMMUNITY_SUBMISSION_WORKFLOWS
)
def test_community_upgrade_preserves_scoped_draft_pr_contract(
    kind, label, catalog_file, docs_file, instruction
):
    source_text, compiled_text, source, compiled = _agentic_workflow(
        f"add-community-{kind}"
    )
    assert instruction in source_text
    exemption = REPOSITORY_OWNED_DRAFT_PR_EXEMPTION
    if docs_file is None:
        exemption = exemption.replace("catalog/docs file updates", "catalog updates")
    assert exemption in " ".join(source_text.split())
    assert (
        f"{{{{#runtime-import .github/workflows/add-community-{kind}.md}}}}"
        in compiled_text
    )
    outputs = _safe_output_config(compiled)
    expected_outputs = {
        "add_comment", "add_labels", "create_pull_request", "noop",
        "create_report_incomplete_issue", "missing_data", "missing_tool",
        "report_incomplete", "remove_labels",
    }
    expected_source_outputs = {
        "add-comment", "add-labels", "create-pull-request", "noop",
        "threat-detection", "remove-labels",
    }
    removable_labels = (
        ["validation-passed", "validation-failed", "needs-info"]
        if kind in ("bundle", "workflow-step") else ["validation-passed", "validation-failed"]
    )
    assert outputs["remove_labels"]["allowed"] == source["safe-outputs"][
        "remove-labels"
    ]["allowed"] == removable_labels
    assert set(outputs) == expected_outputs
    assert set(source["safe-outputs"]) == expected_source_outputs
    assert outputs["add_comment"] == source["safe-outputs"]["add-comment"] == {"max": 2}
    expected_labels = {
        "allowed": (
            [label, "validation-failed", "needs-info"]
            if kind == "workflow-step"
            else [label, "validation-passed", "validation-failed", "needs-info"]
        ),
        "max": 3,
    }
    assert outputs["add_labels"] == {**expected_labels, "issue_intent": False}
    assert source["safe-outputs"]["add-labels"] == {
        **expected_labels, "issue-intent": False
    }
    assert source["safe-outputs"]["noop"] == {"report-as-issue": False}
    assert outputs["noop"] == {"max": 1, "report-as-issue": "false"}
    allowed_files = [catalog_file] + ([docs_file] if docs_file is not None else [])
    assert source["safe-outputs"]["create-pull-request"] == {
        "title-prefix": f"[{kind}] ",
        "labels": [label, "automated"],
        "draft": True,
        "max": 1,
        "allowed-files": allowed_files,
        "protected-files": {
            "policy": "blocked", "exclude": ["README.md", "CHANGELOG.md"]
        },
    }
    create_pr = outputs["create_pull_request"]
    assert create_pr["allowed_files"] == allowed_files
    assert create_pr["draft"] is True
    assert create_pr["title_prefix"] == f"[{kind}] "
    assert create_pr["labels"] == [label, "automated"]
    assert create_pr["max"] == 1
    assert create_pr["max_patch_files"] == 100
    assert create_pr["max_patch_size"] == 4096
    assert create_pr["protected_files_policy"] == "blocked"
    assert create_pr["protect_top_level_dot_folders"] is True
    assert not create_pr.get("protected_dot_folder_excludes")
    assert "AGENTS.md" in create_pr["protected_files"]
    assert not {"README.md", "CHANGELOG.md", "CLAUDE.md", "GEMINI.md"} & set(
        create_pr["protected_files"]
    )


# Full clauses from the catalog download-URL checks (issue #4185). Assert the
# complete sentences so independent keywords cannot drift apart.
_CATALOG_DOWNLOAD_URL_CLAUSES = (
    (
        "The download URL MUST belong to the submitted repository\n"
        "  (`https://github.com/<owner>/<repo>/...` with the same `<owner>/<repo>` as\n"
        "  the Repository URL). Reject URLs for any other GitHub repository."
    ),
    (
        "If the download URL path contains `releases/latest/`, reject with an\n"
        "  explanation — this URL is floating and not acceptable. Mark this pinning\n"
        "  check failed and skip the HTTP request for this URL, then continue the\n"
        "  remaining validations."
    ),
    (
        "The `<tag>` segment in the URL MUST correspond to the submitted version.\n"
        "  Accept `vX.Y.Z`, `X.Y.Z`, and scoped tags whose version suffix matches\n"
        "  (for example `aide-v1.0.0` for version `1.0.0`). Reject a tag whose\n"
        "  embedded semver does not equal the submitted version."
    ),
    (
        "Only after all pinning checks pass, fetch the download URL and perform the\n"
        "  remaining artifact checks:\n"
        "  - Verify the URL returns HTTP 200.\n"
        "  - If `sha256` is included, verify it matches the downloaded archive. Requiring\n"
        "    `sha256` on every catalog entry is follow-up work and MUST NOT fail this\n"
        "    check when the field is absent."
    ),
)


def test_community_submission_workflows_require_tag_pinned_download_urls():
    """Catalog agents must reject floating releases/latest URLs (issue #4185)."""
    for workflow, *_ in ARCHIVE_SUBMISSION_WORKFLOWS:
        source_text = (WORKFLOWS_DIR / f"add-community-{workflow}.md").read_text(
            encoding="utf-8"
        )

        assert "should follow the pattern" not in source_text.lower()
        for clause in _CATALOG_DOWNLOAD_URL_CLAUSES:
            assert clause in source_text, f"missing clause in {workflow}: {clause!r}"

        if workflow == "bundle":
            assert (
                "`https://github.com/<owner>/<repo>/releases/download/<tag>/<asset>.zip`."
                in source_text
            )
            assert "archive/refs/tags/" not in source_text
        else:
            assert (
                "`https://github.com/<owner>/<repo>/archive/refs/tags/<tag>.zip`"
                in source_text
            )
            assert (
                "`https://github.com/<owner>/<repo>/releases/download/<tag>/<asset>.zip`"
                in source_text
            )


@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
def test_community_checksum_instructions_preserve_submitted_digest(kind):
    source_text, _, _, _ = _agentic_workflow(f"add-community-{kind}")
    parsing = source_text.split("## Step 1", 1)[1].split("## Step 2", 1)[0]
    prose = " ".join(parsing.split())
    form = yaml.safe_load(
        (REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / f"{kind}_submission.yml").read_text(
            encoding="utf-8"
        )
    )
    form_ids = {field["id"] for field in form["body"] if "id" in field}
    documented_ids = set(re.findall(r"^\| [^|\n]+ \| `([^`]+)` \|", parsing, re.MULTILINE))
    assert documented_ids <= form_ids
    assert "not a dedicated issue-form input" in prose
    assert "manually appended `### SHA-256` heading" in prose
    assert "### SHA-256 (sha256)" in prose
    assert "from the submitted issue, not release metadata or the computed digest" in prose
    assert "exactly 64 hexadecimal characters" in prose
    if kind == "preset":
        assert "Proposed Catalog Entry" not in parsing
    else:
        assert "the `sha256` field in the Proposed Catalog Entry" in prose
        assert "If both sources supply a checksum, they must agree" in prose

    comparison = source_text.split("Compute SHA-256 only after", 1)[1].split(
        "A blocked or failed download", 1
    )[0]
    comparison_prose = " ".join(comparison.split())
    assert "EXPECTED_SHA256  /tmp/gh-aw/community-archive.zip" in source_text
    assert "the validated `submitted_sha256`" in comparison_prose
    assert "Never replace a mismatching submitted checksum" in comparison_prose
    assert "A `FAILED` checksum comparison is a Failed outcome" in comparison_prose
    assert (
        "remove `validation-passed`, add `validation-failed`, and stop "
        "without catalog/docs edits or a PR."
    ) in comparison_prose
    assert "Require exit code 0 and an `OK` result" in comparison_prose
    assert "If no checksum was submitted, skip the comparison" in comparison_prose
    assert "sha256sum /tmp/gh-aw/community-archive.zip" in comparison
    assert "record its digest as `actual_sha256`" in comparison_prose


@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
def test_community_catalog_records_computed_checksum_only_after_validation(kind):
    source_text, _, _, _ = _agentic_workflow(f"add-community-{kind}")
    catalog = source_text.split("## Step 4", 1)[1].split("## Step 5", 1)[0]
    prose = " ".join(catalog.split())
    assert '"sha256": "<actual_sha256>"' in catalog
    assert (
        "For both new entries and updates, only after every required validation "
        "passes, set `sha256` to `actual_sha256` from the downloaded archive."
    ) in prose
    assert "Do this even when no checksum was submitted." in prose
    assert "Replace any previous catalog digest; do not reuse a digest from an older archive." in prose
    assert "A submitted mismatch must fail validation before this step" in prose


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="sha256sum not available")
@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
@pytest.mark.parametrize("case", ["matching", "mismatch", "malformed"])
def test_community_checksum_command_rejects_invalid_digest(kind, case, tmp_path):
    source_text, _, _, _ = _agentic_workflow(f"add-community-{kind}")
    command = re.search(r"```bash\n(sha256sum --check[^\n]+)\n```", source_text)
    assert command is not None
    args = shlex.split(command[1])
    assert args == [
        "sha256sum", "--check", "--strict", "/tmp/gh-aw/community-archive.sha256",
    ]
    manifest = re.search(
        r"```text\n(EXPECTED_SHA256  /tmp/gh-aw/community-archive.zip)\n```", source_text
    )
    assert manifest is not None
    archive = tmp_path / "community-archive.zip"
    archive.write_bytes(b"community archive fixture\n")
    expected = {
        "matching": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "mismatch": "0" * 64,
        "malformed": "not-a-sha256",
    }[case]
    checksum_file = tmp_path / "community-archive.sha256"
    checksum_file.write_text(
        manifest[1].replace("EXPECTED_SHA256", expected).replace(
            "/tmp/gh-aw/community-archive.zip", archive.name
        ) + "\n",
        encoding="utf-8", newline="\n",
    )
    executable = shutil.which("sha256sum")
    assert executable is not None
    result = subprocess.run(
        [executable, *args[1:-1], checksum_file.name],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )
    if case == "matching":
        assert result.returncode == 0, result.stderr
        assert f"{archive.name}: OK" in result.stdout
    else:
        assert result.returncode != 0
        assert f"{archive.name}: OK" not in result.stdout
        if case == "mismatch":
            assert result.stdout.strip() == f"{archive.name}: FAILED"


@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
def test_community_archive_permission_failures_are_not_submission_failures(kind):
    source_text, _, source, compiled = _agentic_workflow(f"add-community-{kind}")
    outcome = source_text.split("### Validation outcome\n", 1)[1].split(
        "\n## Step 3", 1
    )[0]
    assert re.findall(r"^#### (.+)$", outcome, re.MULTILINE) == [
        "Blocked", "Failed", "Passed",
    ]
    intro, blocked, failed, passed = re.split(r"\n#### [^\n]+\n", outcome)
    assert " ".join(intro.split()) == (
        "Choose exactly one outcome below, in order. A check that could not run "
        "is incomplete, not a passed check or a confirmed submission defect."
    )
    assert "validation is blocked by the workflow environment" in blocked
    assert "Do not ask the submitter to change a URL or resubmit solely" in blocked
    assert "Do not add `validation-failed` or `needs-info` solely for an" in blocked
    assert "If independent submission checks failed, report those separately" in blocked
    assert "and apply `validation-failed` for those failures only." in blocked
    assert "Remove `validation-passed`" in blocked
    assert " ".join(blocked.split()).endswith(
        "Stop processing here without editing catalog/docs files or opening a PR. "
        "Do not evaluate the Failed or Passed outcomes below."
    )
    assert " ".join(failed.split()).startswith(
        "If there are no environment blockers and a completed check found a "
        "submission defect:"
    )
    assert "Remove `validation-passed`" in failed
    assert " ".join(passed.split()).startswith(
        "If there are no environment blockers and every required check completed "
        "and passed:"
    )
    if kind == "preset":
        assert "Remove any stale `validation-passed` and `validation-failed`" in passed
        assert "Do not add `validation-passed` yet" in passed
        generated = source_text.split("## Step 5", 1)[1].split(
            "\n## Step 6", 1
        )[0]
        assert "validate_community_preset.py generated" in generated
        assert "add the `validation-passed`" in source_text.split(
            "\n## Step 6", 1
        )[1]
    else:
        assert re.search(
            r"remove `validation-failed`.*add (?:the )?`validation-passed`",
            passed, re.IGNORECASE | re.DOTALL,
        )
    assert "validation-failed" in source["safe-outputs"]["remove-labels"]["allowed"]
    assert "validation-failed" in _safe_output_config(compiled)["remove_labels"]["allowed"]
    assert "validation-passed" in source["safe-outputs"]["remove-labels"]["allowed"]
    assert "validation-passed" in _safe_output_config(compiled)["remove_labels"]["allowed"]


def test_community_submission_allowed_files_do_not_include_other_catalogs_or_docs():
    allowed_by_workflow = {
        workflow: set(
            _create_pull_request_allowed_files(
                (WORKFLOWS_DIR / f"add-community-{workflow}.md").read_text(
                    encoding="utf-8"
                )
            )
        )
        for workflow, *_ in COMMUNITY_SUBMISSION_WORKFLOWS
    }

    workflow_allowed_files = list(allowed_by_workflow.items())

    for index, (workflow, allowed_files) in enumerate(workflow_allowed_files):
        for other_workflow, other_allowed_files in workflow_allowed_files[index + 1 :]:
            overlapping_files = allowed_files & other_allowed_files
            assert overlapping_files == set(), (
                f"{workflow} and {other_workflow} share allowed files: "
                f"{sorted(overlapping_files)}"
            )


def _frontmatter(source_text: str) -> dict:
    if not source_text.startswith("---"):
        raise AssertionError("workflow source is missing YAML frontmatter")
    _, frontmatter, _ = source_text.split("---", 2)
    return yaml.safe_load(frontmatter)


def _community_submission_agent_run(workflow: str) -> str:
    compiled = WORKFLOWS_DIR / f"add-community-{workflow}.lock.yml"
    steps = yaml.safe_load(compiled.read_text(encoding="utf-8"))["jobs"]["agent"][
        "steps"
    ]
    return next(
        step["run"]
        for step in steps
        if step["name"] == "Execute GitHub Copilot CLI"
    )


def _community_submission_harness_command(workflow: str) -> str:
    agent_run = _community_submission_agent_run(workflow)
    lines = [
        line
        for line in agent_run.splitlines()
        if "copilot_harness.cjs" in line and not line.lstrip().startswith("#")
    ]
    assert len(lines) == 1, (
        f"{workflow} must have exactly one executable Copilot harness command"
    )
    return lines[0]


def test_community_submission_archive_fetch_tool_is_allowed():
    """Archive checks must not require interactive tool or URL permission grants."""
    for workflow, *_ in ARCHIVE_SUBMISSION_WORKFLOWS:
        source = WORKFLOWS_DIR / f"add-community-{workflow}.md"
        config = _frontmatter(source.read_text(encoding="utf-8"))
        bash_tools = config["tools"]["bash"]

        assert {"curl", "sha256sum"} <= set(bash_tools)
        assert "*" not in bash_tools
        urls = [
            f"https://{host}" for host in config["network"]["allowed"]
            if host != "defaults"
        ]
        args = [f"--allow-url={url}" for url in urls]
        assert config["engine"] == {"id": "copilot", "args": args}
        harness_command = _community_submission_harness_command(workflow)
        for arg in args:
            assert arg in harness_command
        assert "shell(cat)" in harness_command
        assert "shell(curl:*)" in harness_command
        assert "shell(sha256sum)" in harness_command
        for unrestricted in ("--allow-all-urls", "--allow-all-tools", "--yolo"):
            assert unrestricted not in harness_command
        assert re.search(r"--allow-all(?:\s|$)", harness_command) is None
        assert re.findall(r"--allow-url[= ]([^\s'\"]+)", harness_command) == urls


def test_community_submission_archive_redirect_hosts_are_allowed():
    """Each accepted ZIP URL pattern must work through the restricted firewall."""
    download_hosts = [
        "github.com",
        "codeload.github.com",
        "release-assets.githubusercontent.com",
        "raw.githubusercontent.com",
    ]
    for workflow, *_ in ARCHIVE_SUBMISSION_WORKFLOWS:
        source = WORKFLOWS_DIR / f"add-community-{workflow}.md"
        config = _frontmatter(source.read_text(encoding="utf-8"))

        assert config["network"] == {
            "allowed": ["defaults", *download_hosts],
        }, f"{workflow} must allow only the required download hosts plus defaults"
        agent_run = _community_submission_agent_run(workflow)
        match = re.search(r'\\"network\\":(\{.*?\}),\\"apiProxy\\"', agent_run)
        assert match is not None
        network = json.loads(match[1].replace(r'\"', '"'))
        assert set(download_hosts) <= set(network["allowDomains"])
        assert all("*" not in domain for domain in network["allowDomains"])
        assert not {
            "example.com", "gitlab.com", "localhost", "127.0.0.1",
            "169.254.169.254", "metadata.google.internal",
        } & set(network["allowDomains"])
        assert network["isolation"] is True


def test_community_submission_archive_fetch_requires_direct_evidence():
    for workflow, *_ in ARCHIVE_SUBMISSION_WORKFLOWS:
        source_text = (WORKFLOWS_DIR / f"add-community-{workflow}.md").read_text(
            encoding="utf-8"
        )

        assert "Use `curl` for binary downloads" in source_text
        command = re.search(r"```bash\n(curl [^\n]+)\n```", source_text)
        assert command is not None
        assert command[1].endswith('"$(cat /tmp/gh-aw/validated_download_url.txt)"')
        assert "VALIDATED_DOWNLOAD_URL" not in source_text
        assert shlex.split(command[1]) == [
            "curl", "--location", "--proto", "=https", "--proto-redir", "=https",
            "--max-time", "60", "--silent", "--show-error",
            "--write-out", "%{http_code}",
            "--output", "/tmp/gh-aw/community-archive.zip",
            "$(cat /tmp/gh-aw/validated_download_url.txt)",
        ]
        prose = " ".join(source_text.split())
        assert (
            "use the edit tool (not a shell command) to write the exact URL "
            "as one line plus a trailing newline to `/tmp/gh-aw/validated_download_url.txt`"
        ) in prose
        assert "Do not interpolate issue values into shell commands" in prose
        assert "The fixed, double-quoted `$(cat ...)` above is the only command substitution allowed" in prose
        assert "sha256sum /tmp/gh-aw/community-archive.zip" in source_text
        assert "Run the download and checksum as separate shell calls" in source_text
        assert (
            "A blocked or failed download "
            "must not count as a passed check; repository/release metadata is not a "
            "substitute for fetching the archive."
        ) in " ".join(source_text.split())
        assert "Never execute downloaded content." in source_text
        assert (
            "Compute SHA-256 only after a successful download with final HTTP 200."
            in source_text
        )


_COMMUNITY_DOWNLOAD_URL_CASES = [
    ("https://github.com/owner/repo/archive/refs/tags/v1.2.3.zip", True),
    ("https://github.com/owner/repo/releases/download/aide-v1.2.3/aide_1.2.3.zip", True),
    ("https://github.com/owner/repo/releases/download/v1.2.3/a%27%20%24%28b%29.zip", True),
    ("https://github.com/owner/repo/releases/download/v1.2.3/a'; printf x > injected; echo 'b.zip", False),
    ('https://github.com/owner/repo/releases/download/v1.2.3/a"; printf x > injected; echo "b.zip', False),
    ("https://github.com/owner/repo/releases/download/v1.2.3/$(printf x > injected)`printf x > injected`.zip", False),
    ("https://github.com/owner/repo/releases/download/v1.2.3/a\r\n; printf x > injected | cat & echo *.zip", False),
]


@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
@pytest.mark.parametrize(("url", "allowed"), _COMMUNITY_DOWNLOAD_URL_CASES)
def test_community_download_documented_character_allowlist(kind, url, allowed):
    """Exercise the documented regex, not an agent's adherence to the instructions."""
    source_text, _, _, _ = _agentic_workflow(f"add-community-{kind}")
    instructions = source_text.split("Use `curl` for binary downloads.", 1)[1].split(
        "```bash", 1
    )[0]
    pattern = re.search(r"require the entire URL to match `([^`]+)`", instructions)
    assert pattern is not None
    assert pattern[1] == "^[A-Za-z0-9._~%/:-]+$"
    assert (re.fullmatch(pattern[1], url) is not None) is allowed
    prose = " ".join(instructions.split())
    assert "After the URL passes the pinning checks" in prose
    assert "require the entire URL to match" in prose
    assert "Reject disallowed characters as a submission failure without fetching the URL." in prose


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
@pytest.mark.parametrize("kind", [item[0] for item in ARCHIVE_SUBMISSION_WORKFLOWS])
@pytest.mark.parametrize("url", [url for url, _ in _COMMUNITY_DOWNLOAD_URL_CASES])
def test_community_download_command_treats_url_file_as_data(kind, url, tmp_path):
    """Even data rejected by the documented allowlist cannot become shell syntax."""
    source_text, _, _, _ = _agentic_workflow(f"add-community-{kind}")
    command = re.search(r"```bash\n(curl [^\n]+)\n```", source_text)
    assert command is not None
    (tmp_path / "validated_download_url.txt").write_text(
        url + "\n", encoding="utf-8", newline="\n",
    )
    # Redirect only the fixed input path; capture curl argv without network access.
    script = 'curl() { printf "%s\\0" "$@"; }\n' + command[1].replace(
        "/tmp/gh-aw/validated_download_url.txt", "validated_download_url.txt",
    )
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", script],
        cwd=tmp_path, capture_output=True, check=False, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    assert result.stdout.decode("utf-8").split("\0") == [
        *shlex.split(command[1])[1:-1], url, "",
    ]
    assert not (tmp_path / "injected").exists()


def test_community_submission_threat_detection_is_fail_closed():
    for workflow, *_ in COMMUNITY_SUBMISSION_WORKFLOWS:
        source = WORKFLOWS_DIR / f"add-community-{workflow}.md"
        compiled = WORKFLOWS_DIR / f"add-community-{workflow}.lock.yml"

        assert source.is_file()
        assert compiled.is_file()

        safe_outputs = _frontmatter(source.read_text(encoding="utf-8")).get(
            "safe-outputs", {}
        )
        threat_detection = safe_outputs.get("threat-detection")
        assert threat_detection is not None, (
            f"add-community-{workflow}.md must configure "
            "safe-outputs.threat-detection"
        )
        assert threat_detection.get("continue-on-error") is False, (
            f"add-community-{workflow}.md must set threat-detection "
            "continue-on-error: false so detections block safe outputs"
        )

        compiled_text = compiled.read_text(encoding="utf-8")
        assert 'GH_AW_DETECTION_CONTINUE_ON_ERROR: "false"' in compiled_text, (
            f"add-community-{workflow}.lock.yml must compile threat detection "
            "in fail-closed mode"
        )
        jobs = yaml.safe_load(compiled_text)["jobs"]
        detection = jobs["detection"]
        assert detection["needs"] == ["activation", "agent"]
        assert detection["if"] == "always() && needs.agent.result != 'skipped'"
        guard = _workflow_step(detection["steps"], "Check if detection needed")
        assert guard["id"] == "detection_guard"
        assert guard["env"] == {
            "OUTPUT_TYPES": "${{ needs.agent.outputs.output_types }}",
            "HAS_PATCH": "${{ needs.agent.outputs.has_patch }}",
        }
        execution = _workflow_step(detection["steps"], "Execute threat detection with AWF")
        assert execution["id"] == "detection_agentic_execution"
        assert execution["if"] == (
            "always() && steps.detection_guard.outputs.run_detection == 'true'"
        )
        assert execution["env"]["GH_AW_DETECTION_CONTINUE_ON_ERROR"] == "false"
        conclusion = _workflow_step(detection["steps"], "Conclude threat detection")
        assert conclusion["id"] == "detection_conclusion"
        assert conclusion["if"] == "always()"
        assert not conclusion.get("continue-on-error", False)
        assert conclusion["env"] == {
            "RUN_DETECTION": "${{ steps.detection_guard.outputs.run_detection }}",
            "DETECTION_AGENTIC_EXECUTION_OUTCOME": (
                "${{ steps.detection_agentic_execution.outcome }}"
            ),
            "GH_AW_DETECTION_CONTINUE_ON_ERROR": "false",
        }
        assert conclusion["run"].strip() == (
            'bash "${RUNNER_TEMP}/gh-aw/actions/conclude_threat_detection.sh" '
            "/tmp/gh-aw/threat-detection/detection_result.json"
        )
        assert _workflow_step(detection["steps"], "Setup Scripts")["uses"] == (
            "github/gh-aw-actions/setup@5e508589e03a7757a7e05b26e834292f5445bfb6"
        )
        assert jobs["safe_outputs"]["needs"] == ["activation", "agent", "detection"]
        assert jobs["safe_outputs"]["if"] == (
            "(!cancelled()) && needs.agent.result != 'skipped' && "
            "needs.detection.result == 'success'"
        )


@pytest.mark.parametrize("name", ["bug-test", "feature-assess"])
def test_agentic_workflow_setup_uv_pins_match_action_lock(name):
    _, compiled_text, source, compiled = _agentic_workflow(name)
    action_lock = json.loads(
        (REPO_ROOT / ".github" / "aw" / "actions-lock.json").read_text(encoding="utf-8")
    )
    expected = {
        "repo": "astral-sh/setup-uv",
        "version": "v10.4.0",
        "sha": "1db35dd8eee11c5894872e0b383ae6c406cf738d",
    }
    assert action_lock["entries"]["astral-sh/setup-uv@v10.4.0"] == expected
    expected_ref = f'{expected["repo"]}@{expected["sha"]}'
    assert _workflow_step(source["steps"], "Setup uv")["uses"] == expected_ref
    assert _workflow_step(compiled["jobs"]["agent"]["steps"], "Setup uv")["uses"] == expected_ref
    manifest_prefix = "# gh-aw-manifest: "
    manifest = json.loads(
        next(
            line.removeprefix(manifest_prefix)
            for line in compiled_text.splitlines()
            if line.startswith(manifest_prefix)
        )
    )
    actions = [action for action in manifest["actions"] if action["repo"] == expected["repo"]]
    assert len(actions) == 1
    assert actions[0]["sha"] == expected["sha"]
    assert actions[0]["version"] in (expected["version"], expected["sha"])
    assert f"#   - {expected_ref} #" in compiled_text


def test_bug_test_workflow_provisions_python_dependencies():
    _, compiled_text, source, compiled = _agentic_workflow("bug-test")
    steps = compiled["jobs"]["agent"]["steps"]

    assert source["network"] == {
        "allowed": ["defaults", "github.com", "pypi.org", "files.pythonhosted.org"]
    }
    assert '"pypi.org"' in compiled_text
    assert '"files.pythonhosted.org"' in compiled_text
    expected_names = [
        "Checkout repository",
        "Setup uv",
        "Set up Python",
        "Install Python test dependencies",
        "Execute GitHub Copilot CLI",
    ]
    names = [step.get("name") for step in steps]
    positions = [names.index(name) for name in expected_names]
    assert positions == sorted(positions)
    assert _workflow_step(steps, "Setup uv")["uses"] == (
        "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d"
    )
    python_step = _workflow_step(steps, "Set up Python")
    assert python_step["uses"] == (
        "actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97"
    )
    assert python_step["with"] == {"python-version": "3.14"}
    assert [step["name"] for step in source["steps"]] == expected_names[1:-1]
    for source_step in source["steps"]:
        compiled_step = _workflow_step(steps, source_step["name"])
        assert not source_step.get("continue-on-error", False)
        assert not compiled_step.get("continue-on-error", False)
        for field, value in source_step.items():
            if field == "run":
                assert compiled_step[field].rstrip() == value.rstrip()
            else:
                assert compiled_step[field] == value

    install = _workflow_step(steps, "Install Python test dependencies")["run"]
    assert 'UV_BIN="$(command -v uv)"' in install
    assert "PIP_SUBCOMMAND=pip" in install
    assert '"$UV_BIN" "$PIP_SUBCOMMAND" install --system -e ".[test]"' in install


def test_bug_test_network_allows_only_required_github_host():
    _, _, _, compiled = _agentic_workflow("bug-test")
    steps = compiled["jobs"]["agent"]["steps"]
    domains = set(
        _workflow_step(steps, "Ingest agent output")["env"][
            "GH_AW_ALLOWED_DOMAINS"
        ].split(",")
    )
    assert {"github.com", "pypi.org", "files.pythonhosted.org"} <= domains
    assert all("*" not in domain for domain in domains)
    assert not {
        "gitlab.com", "example.com", "localhost",
        "127.0.0.1", "::1", "10.0.0.1", "172.16.0.1", "192.168.0.1",
        "169.254.169.254", "metadata.google.internal", "metadata.azure.com",
    } & domains
    firewall_step = next(
        step for step in steps if r'\"allowDomains\":[' in step.get("run", "")
    )
    network_match = re.search(
        r'\\"network\\":(\{.*?\}),\\"apiProxy\\"', firewall_step["run"]
    )
    assert network_match is not None
    network = json.loads(network_match[1].replace(r'\"', '"'))
    assert set(network["allowDomains"]) == domains
    assert network["isolation"] is True


def test_bug_test_distinguishes_missing_fix_from_failed_discovery():
    source_text, _, _, _ = _agentic_workflow("bug-test")
    selection = " ".join(
        source_text.split("## Step 2", 1)[1].split("## Step 3", 1)[0].split()
    )
    for clause in (
        (
            "Only after successful discovery establishes that neither a linked "
            "PR nor a named fix branch exists, test the **currently checked-out commit**"
        ),
        (
            "If discovery, fetch, or checkout fails, report the error as an "
            "**environment/setup failure** with an `inconclusive` result "
            "instead of testing another revision."
        ),
    ):
        assert clause in selection


def test_bug_test_requires_original_exit_code_before_log_filtering():
    source_text, _, _, _ = _agentic_workflow("bug-test")
    execution = " ".join(
        source_text.split("## Step 4", 1)[1].split("## Step 5", 1)[0].split()
    )
    assert (
        "For all commands, capture the original exit code **before** filtering "
        "output; successful log filtering must not hide command failure."
    ) in execution


@pytest.mark.parametrize("name", ["bug-fix", "bug-test"])
def test_bug_workflow_upgrade_preserves_runtime_and_negative_guards(name):
    _, compiled_text, source, compiled = _agentic_workflow(name)
    metadata = _gh_aw_metadata(compiled_text)
    assert metadata["compiler_version"] == "v0.88.7"
    assert metadata["engine_versions"] == {"copilot": "1.0.80"}
    assert metadata["strict"] is True
    assert (source.get("on") or source[True]) == {
        "issues": {"types": ["labeled"], "names": [name]},
        "skip-bots": ["github-actions", "copilot", "dependabot"],
    }
    assert (compiled.get("on") or compiled[True]) == {
        "issues": {"types": ["labeled"]}
    }
    guard = (
        "github.event_name != 'issues' || github.event.action != 'labeled' || "
        f"github.event.label.name == '{name}'"
    )
    pre_activation = compiled["jobs"]["pre_activation"]
    assert " ".join(pre_activation["if"].split()) == guard
    assert " ".join(compiled["jobs"]["activation"]["if"].split()) == (
        f"needs.pre_activation.outputs.activated == 'true' && ({guard})"
    )
    assert pre_activation["outputs"]["activated"] == (
        "${{ steps.check_membership.outputs.is_team_member == 'true' && "
        "steps.check_skip_bots.outputs.skip_bots_ok == 'true' }}"
    )
    assert _workflow_step(
        pre_activation["steps"], "Check team membership for workflow"
    )["env"]["GH_AW_REQUIRED_ROLES"] == "admin,maintainer,write"
    assert _workflow_step(pre_activation["steps"], "Check skip-bots")["env"][
        "GH_AW_SKIP_BOTS"
    ] == "github-actions,copilot-swe-agent,Copilot,copilot,@app/copilot-swe-agent,dependabot"

    permissions = {"contents": "read", "issues": "read"}
    output_permissions = {"issues": "write", "pull-requests": "write"}
    labels = ["needs-assessment", "needs-reproduction", "fix-proposed", "fix-blocked"]
    toolsets = ["issues", "repos"]
    if name == "bug-test":
        permissions["pull-requests"] = "read"
        labels = ["tests-passing", "tests-failing", "tests-inconclusive"]
        toolsets.append("pull_requests")
        assert "edit" not in source["tools"]
    else:
        output_permissions["contents"] = "write"
        assert "edit" in source["tools"]
    assert source["tools"]["github"] == {
        "toolsets": toolsets, "min-integrity": "none"
    }
    assert source["permissions"] == permissions
    assert compiled["permissions"] == {}
    agent = compiled["jobs"]["agent"]
    assert agent["permissions"] == permissions
    assert source["checkout"] == {"fetch-depth": 0}
    assert _workflow_step(agent["steps"], "Checkout repository")["with"] == {
        "persist-credentials": False, "fetch-depth": 0
    }
    assert compiled["jobs"]["safe_outputs"]["permissions"] == output_permissions
    assert compiled["jobs"]["conclusion"]["permissions"] == {
        **output_permissions, "actions": "read"
    }

    outputs = _safe_output_config(compiled)
    expected_outputs = {
        "add_comment", "add_labels", "noop", "create_report_incomplete_issue",
        "missing_data", "missing_tool", "report_incomplete",
    }
    expected_source_outputs = {"add-comment", "add-labels", "noop"}
    if name == "bug-fix":
        expected_outputs.add("create_pull_request")
        expected_source_outputs.add("create-pull-request")
    assert set(outputs) == expected_outputs
    assert set(source["safe-outputs"]) == expected_source_outputs
    assert outputs["add_comment"] == source["safe-outputs"]["add-comment"] == {"max": 1}
    assert outputs["add_labels"] == {
        "allowed": labels, "max": 1, "issue_intent": False
    }
    assert source["safe-outputs"]["add-labels"] == {
        "allowed": labels, "max": 1, "issue-intent": False
    }
    assert source["safe-outputs"]["noop"] == {"report-as-issue": False}
    assert outputs["noop"] == {"max": 1, "report-as-issue": "false"}

    refs = {match.group("ref") for match in USES_RE.finditer(compiled_text)}
    assert refs
    assert all(PINNED_SHA_RE.search(ref) for ref in refs)
    expected_actions = {
        "github/gh-aw-actions/setup@5e508589e03a7757a7e05b26e834292f5445bfb6"
    }
    if name == "bug-test":
        expected_actions.add(
            "github/gh-aw-actions/setup-cli@5e508589e03a7757a7e05b26e834292f5445bfb6"
        )
    assert {
        ref for ref in refs if ref.startswith("github/gh-aw-actions/")
    } == expected_actions


def test_pr_assess_triggers_cover_issues_and_fork_prs_without_silent_state_filters():
    _, _, source, compiled = _agentic_workflow("pr-assess")
    events = {
        "issues": {"types": ["labeled"]},
        "pull_request_target": {"types": ["labeled"]},
    }
    assert (source.get("on") or source[True]) == {
        **events,
        "skip-bots": ["github-actions", "copilot", "dependabot"],
    }
    assert (compiled.get("on") or compiled[True]) == events
    assert source["if"] == "github.event.label.name == 'pr-assess'"
    pre_activation = compiled["jobs"]["pre_activation"]
    assert pre_activation["if"] == source["if"]
    assert compiled["jobs"]["activation"]["if"] == (
        "needs.pre_activation.outputs.activated == 'true' && "
        "(github.event.label.name == 'pr-assess')"
    )
    assert pre_activation["outputs"]["activated"] == (
        "${{ steps.check_membership.outputs.is_team_member == 'true' && "
        "steps.check_skip_bots.outputs.skip_bots_ok == 'true' }}"
    )
    assert (
        _workflow_step(pre_activation["steps"], "Check team membership for workflow")[
            "env"
        ]["GH_AW_REQUIRED_ROLES"]
        == "admin,maintainer,write"
    )
    assert (
        _workflow_step(pre_activation["steps"], "Check skip-bots")["env"][
            "GH_AW_SKIP_BOTS"
        ]
        == "github-actions,copilot-swe-agent,Copilot,copilot,@app/copilot-swe-agent,dependabot"
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_pr_assess_activation_and_concurrency_for_expected_and_prevented_events():
    _, _, source, compiled = _agentic_workflow("pr-assess")
    pre_activation = compiled["jobs"]["pre_activation"]
    cases = []
    for event_name in ("issues", "pull_request_target"):
        for label in ("pr-assess", "bug-assess", "pr-description-aligned"):
            for state in ("open", "closed"):
                for fork in (
                    (False, True) if event_name == "pull_request_target" else (False,)
                ):
                    cases.append(
                        {
                            "event_name": event_name,
                            "label": label,
                            "state": state,
                            "fork": fork,
                            "member": True,
                            "bot_allowed": True,
                        }
                    )
    for member, bot_allowed in ((False, True), (True, False)):
        cases.append(
            {
                "event_name": "pull_request_target",
                "label": "pr-assess",
                "state": "open",
                "fork": True,
                "member": member,
                "bot_allowed": bot_allowed,
            }
        )
    harness = r"""
const fs = require('node:fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = input.cases.map(test => {
  const item = {number: 37, state: test.state};
  if (test.event_name === 'pull_request_target') {
    item.base = {repo: {id: 1, full_name: 'test/repo'}};
    item.head = {repo: {id: test.fork ? 2 : 1, full_name: test.fork ? 'fork/repo' : 'test/repo'}};
  }
  const github = {
    event_name: test.event_name,
    event: {action: 'labeled', label: {name: test.label}, issue: {}, pull_request: {},
      [test.event_name === 'issues' ? 'issue' : 'pull_request']: item}
  };
  const steps = {
    check_membership: {outputs: {is_team_member: String(test.member)}},
    check_skip_bots: {outputs: {skip_bots_ok: String(test.bot_allowed)}}
  };
  const evaluate = (expression, needs = {}) =>
    new Function('github', 'steps', 'needs', `return ${expression}`)(github, steps, needs);
  const pre = evaluate(input.pre_condition);
  const activated = pre && evaluate(input.activated);
  const needs = {pre_activation: {outputs: {activated: String(activated)}}};
  const group = input.group.replace(/\$\{\{(.*?)\}\}/g, (_, expression) => evaluate(expression));
  return {source: evaluate(input.source_condition), pre,
    activation: evaluate(input.activation_condition, needs), group};
});
console.log(JSON.stringify(results));
"""
    result = subprocess.run(
        ["node", "-e", harness],
        input=json.dumps(
            {
                "cases": cases,
                "source_condition": source["if"],
                "pre_condition": pre_activation["if"],
                "activated": pre_activation["outputs"]["activated"][3:-2].strip(),
                "activation_condition": compiled["jobs"]["activation"]["if"],
                "group": compiled["concurrency"]["group"],
            }
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for case, actual in zip(cases, json.loads(result.stdout), strict=True):
        requested = case["label"] == "pr-assess"
        assert actual == {
            "source": requested,
            "pre": requested,
            "activation": requested and case["member"] and case["bot_allowed"],
            "group": f"pr-assess-37-{case['label']}",
        }, case
    assert (
        compiled["concurrency"]
        == source["concurrency"]
        == {
            "group": (
                "pr-assess-${{ github.event.issue.number || github.event.pull_request.number }}"
                "-${{ github.event.label.name }}"
            ),
            "cancel-in-progress": False,
        }
    )


def test_pr_assess_uses_trusted_instructions_without_executing_pr_code():
    _, compiled_text, source, compiled = _agentic_workflow("pr-assess")
    metadata = _gh_aw_metadata(compiled_text)
    assert metadata["compiler_version"] == "v0.89.21"
    assert metadata["strict"] is True
    assert metadata["engine_versions"] == {"copilot": "1.0.87"}
    assert source["checkout"] is False
    assert source["tools"] == {
        "bash": False,
        "cli-proxy": False,
        "github": {
            "toolsets": ["issues", "pull_requests", "repos"],
            "allowed": ["issue_read", "pull_request_read", "get_file_contents"],
            "min-integrity": "none",
        },
    }
    assert source["network"] == {"allowed": ["defaults", "github"]}
    permissions = {"contents": "read", "issues": "read", "pull-requests": "read"}
    assert (
        source["permissions"] == compiled["jobs"]["agent"]["permissions"] == permissions
    )
    assert compiled["permissions"] == {}
    assert "steps" not in source and "jobs" not in source
    agent_steps = compiled["jobs"]["agent"]["steps"]
    assert not any(
        step.get("uses", "").startswith("actions/checkout@") for step in agent_steps
    )
    checkout = _workflow_step(
        compiled["jobs"]["activation"]["steps"], "Checkout .github and .agents folders"
    )
    assert checkout["with"]["persist-credentials"] is False
    assert "ref" not in checkout["with"]
    assert "{{#runtime-import .github/workflows/pr-assess.md}}" in compiled_text
    manifest = json.loads(
        compiled_text.splitlines()[1].removeprefix("# gh-aw-manifest: ")
    )
    assert next(
        server["tools"]
        for server in manifest["mcp_servers"]
        if server["name"] == "github"
    ) == ["get_file_contents", "issue_read", "pull_request_read"]
    refs = {match.group("ref") for match in USES_RE.finditer(compiled_text)}
    assert refs and all(PINNED_SHA_RE.search(ref) for ref in refs)
    assert {ref for ref in refs if ref.startswith("github/gh-aw-actions/")} == {
        "github/gh-aw-actions/setup@924af5fdc64061cfbf66fb584c8b07e2ac230c60"
    }


def test_pr_assess_outputs_are_bounded_to_the_triggering_item():
    _, _, source, compiled = _agentic_workflow("pr-assess")
    outputs = _safe_output_config(compiled)
    assert set(source["safe-outputs"]) == {
        "add-comment",
        "add-labels",
        "remove-labels",
        "noop",
    }
    assert (
        outputs["add_comment"]
        == source["safe-outputs"]["add-comment"]
        == {"target": "triggering", "max": 1}
    )
    for name, max_labels in (("add_labels", 1), ("remove_labels", 2)):
        assert outputs[name]["target"] == "triggering"
        assert outputs[name]["max"] == max_labels
        assert set(outputs[name]["allowed"]) == PR_ASSESS_LABELS
        assert "pr-assess" not in outputs[name]["allowed"]
        source_output = source["safe-outputs"][name.replace("_", "-")]
        assert source_output["target"] == outputs[name]["target"]
        assert source_output["max"] == max_labels
        assert set(source_output["allowed"]) == PR_ASSESS_LABELS
        assert not {"target_repo", "allowed_repos"} & outputs[name].keys()
    assert outputs["add_labels"]["issue_intent"] is False
    agent_config = json.loads(
        _workflow_step(
            compiled["jobs"]["agent"]["steps"], "Generate Safe Outputs Config"
        )["env"]["GH_AW_SAFE_OUTPUTS_CONFIG"]
    )
    for name in ("add_comment", "add_labels", "remove_labels"):
        assert agent_config[name] == outputs[name]
    assert "replace_label" not in outputs
    assert (
        not {
            "create_issue",
            "create_pull_request",
            "update_pull_request",
            "close_issue",
            "close_pull_request",
            "create_pull_request_review",
            "push_to_pull_request",
        }
        & outputs.keys()
    )
    assert compiled["jobs"]["safe_outputs"]["permissions"] == {
        "issues": "write",
        "pull-requests": "write",
    }
    assert source["safe-outputs"]["noop"] == {"report-as-issue": False}


def test_pr_assess_cleans_up_stale_outcomes_before_adding_the_selected_label():
    source_text, _, _, compiled = _agentic_workflow("pr-assess")
    agent_steps = compiled["jobs"]["agent"]["steps"]
    tools_meta = json.loads(
        _workflow_step(agent_steps, "Generate Safe Outputs Tools")["env"][
            "GH_AW_TOOLS_META_JSON"
        ]
    )
    assert "add_labels" in tools_meta["description_suffixes"]
    assert "remove_labels" in tools_meta["description_suffixes"]
    assert "replace_label" not in tools_meta["description_suffixes"]
    text = " ".join(source_text.split())
    for clause in (
        "Use `remove_labels` to queue removal of any existing outcome labels other than the selected outcome, at most two.",
        "After queuing stale-label cleanup, use `add_labels` with exactly one **plain string**",
        "only if the selected outcome is absent.",
        "If the selected outcome is already present, do not remove or re-add it.",
        "A matching sole outcome requires no label mutation.",
        "Do not change the description verdict to inconclusive solely because labels conflict.",
        "If existing outcome labels cannot be read, do not queue a label mutation",
        "Do not remove `pr-assess`, unrelated labels, or earlier assessment comments.",
        "Only change labels on the triggering PR.",
        "Separate remove/add operations can partially fail",
        "do not make concurrent manual label edits safe.",
    ):
        assert clause in text
    assert text.index("Use `remove_labels`") < text.index(
        "After queuing stale-label cleanup"
    )
    assert "`replace_label`" not in text
    assert "A failed run does not refresh an earlier verdict" not in text


def test_pr_assess_reruns_require_a_new_standalone_comment_even_without_label_changes():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    text = " ".join(source_text.split())
    assert "Every completed assessment must queue a **new standalone comment**" in text
    assert "including when the sole outcome already matches" in text
    assert (
        "Do not refer to earlier assessments or use `still needs-update` phrasing."
        in text
    )
    assert "A matching sole outcome requires no label mutation." in text


def test_pr_assess_misuse_branches_require_a_comment_without_verdict_labels():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    routing = " ".join(
        source_text.split("## Step 1", 1)[1].split("## Step 2", 1)[0].split()
    )
    issue = routing.split("**Issue event (`issues`).**", 1)[1].split(
        "**PR event (`pull_request_target`).**", 1
    )[0]
    assert "Do not attempt to read a PR with this issue number." in issue
    assert "Use `add_comment` on the triggering issue" in issue
    assert "Apply `pr-assess` to the relevant open PR." in issue
    closed = routing.split("**PR event (`pull_request_target`).**", 1)[1].split(
        "**PR metadata cannot be read.**", 1
    )[0]
    assert "If it is closed or merged, use `add_comment`" in closed
    assert "This workflow assesses open PRs only." in closed
    for branch in (issue, closed):
        assert (
            "**Stop after queuing this comment. Do not add or remove labels.**"
            in branch
        )
    assert "**one comment on the triggering item**" in routing
    assert (
        "Do not use `noop`, `missing_data`, or `missing_tool` instead of that comment."
        in routing
    )


def test_pr_assess_missing_evidence_routes_to_an_explained_inconclusive_report():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    text = " ".join(source_text.split())
    assert (
        "Continue to Step 4 with an **inconclusive** result explaining the read failure."
        in text
    )
    assert "If no data can be read, still post an inconclusive report" in text
    assert (
        "If any change remains unexamined or unresolved, retain established "
        "findings but make the overall verdict **inconclusive**."
    ) in text
    assert (
        "**inconclusive**: Evidence/coverage is insufficient. This takes precedence"
        in text
    )
    reporting = text.split("## Step 4", 1)[1].split("## Guardrails", 1)[0]
    assert "Use `add_comment` to queue **one** assessment report" in reporting
    assert "before queuing label changes" in reporting
    assert "Use **unknown**, not invented file counts or revisions" in reporting
    assert (
        "Explain the missing, unresolved, or unavailable evidence in the rationale."
    ) in reporting
    assert "retain established findings" in reporting
    assert "anything left unchecked" in reporting
    assert "exactly one **plain string**" in reporting
    assert (
        "Never emit label objects with `suggest: true` or suggestion-only output."
        in reporting
    )


def test_pr_assess_public_report_contract_prioritizes_human_readability():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    comparison = " ".join(
        source_text.split("## Step 3 - Compare Claims and Material Changes", 1)[1]
        .split("## Step 4", 1)[0]
        .split()
    )
    reporting = " ".join(
        source_text.split("## Step 4 - Report and Apply the Outcome", 1)[1]
        .split("Applying the outcome label", 1)[0]
        .split()
    )

    assert "not general code review" in source_text
    assert "not presumed deception or author intent" in source_text
    assert "state confidence" not in comparison
    assert (
        "Assess internally how strongly the evidence supports each discrepancy"
    ) in comparison
    assert "do not publish confidence scores in the assessment comment" in comparison
    assert (
        "**PR description assessment: <aligned | needs-update | inconclusive>.**"
    ) in reporting
    assert "exactly one concise rationale sentence" in reporting
    assert (
        "Reviewed all <changed files> files at <linked short assessed revision>."
    ) in reporting
    assert (
        "Reviewed <examined files>/<changed files> files at "
        "<linked short assessed revision>."
    ) in reporting
    assert (
        "If a file count or the revision is unavailable, use the incomplete form "
        "with `unknown` for that value"
    ) in reporting
    assert "explain the missing evidence in the inconclusive rationale" in reporting
    assert "Do not link `unknown`." in reporting

    aligned = reporting.split("- **aligned:**", 1)[1].split("- **needs-update:**", 1)[0]
    assert "Stop after the reviewed-files line" in aligned
    assert "Do not add a findings table or suggested-update section." in aligned

    needs_update = reporting.split("- **needs-update:**", 1)[1].split(
        "- **inconclusive:**", 1
    )[0]
    assert "| What needs attention | Evidence |" in needs_update
    assert "only evidenced material omissions or contradictions" in needs_update
    assert "Do not include correctly documented changes." in needs_update
    assert "revision-linked evidence for every row" in needs_update
    assert "**Suggested update:**" in needs_update
    assert "short human reviewer note describing the observable impact" in needs_update
    assert "**DESCRIPTION-ONLY**" in needs_update
    assert (
        "smallest correction to the PR description, not code-change alternatives."
        in needs_update
    )
    assert "Do not use changelog or tool directives" in needs_update
    for directive in ("state explicitly", "remove", "qualify"):
        assert f"`{directive}`" in needs_update

    inconclusive = reporting.split("- **inconclusive:**", 1)[1]
    assert (
        "missing, unresolved, or unavailable evidence in the rationale" in inconclusive
    )
    assert (
        "same compact two-column table to retain established findings" in inconclusive
    )
    assert "revision-linked evidence" in inconclusive
    assert "anything left unchecked" in inconclusive
    assert "that evidence only" not in inconclusive
    assert (
        "Do not add a `Limitations` heading or `Suggested update` section."
    ) in inconclusive

    for public_noise in (
        "**Revision:**",
        "**Coverage:**",
        "**Material changes:**",
        "documented count",
        "omission count",
        "contradiction count",
        "unresolved count",
        "Description claim",
        "confidence",
        "**Limitations:**",
        "This assesses description alignment, not author intent or general code quality.",
        "It applies to the revision examined.",
        "Remove and re-add `pr-assess` to reassess.",
    ):
        assert public_noise not in reporting
    assert "author intent" not in reporting
    assert "general code quality" not in reporting
    assert "Preserve the harness's generated-by footer." in reporting


def test_pr_assess_checks_input_stability_before_reporting_a_verdict():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    reporting = " ".join(
        source_text.split("## Step 4 - Report and Apply the Outcome", 1)[1]
        .split("## Guardrails", 1)[0]
        .split()
    )
    before_comment = reporting.split("Use `add_comment`", 1)[0]
    assert before_comment.startswith(
        "Re-read the PR with `pull_request_read` (`get`) before queuing the report."
    )
    assert (
        "If you examined code, compare its head SHA, base SHA, body, and title text with "
        "the values captured in Step 2."
    ) in before_comment
    assert (
        "If any value changed, or the final read fails, use **inconclusive**"
        in before_comment
    )
    assert (
        "If the title changed, say that the title changed during assessment."
        in before_comment
    )
    assert (
        "Do not substitute the new head SHA for the revision you examined."
        in before_comment
    )
    assert (
        "If the PR is now closed or merged, queue the Step 1 not-assessed "
        "comment and stop without changing labels."
    ) in before_comment.split("If you examined code", 1)[0]


def test_pr_assess_compares_description_and_diff_without_overclaiming():
    source_text, _, _, _ = _agentic_workflow("pr-assess")
    text = " ".join(source_text.split())
    for clause in (
        "cumulative PR diff (`get_diff`)",
        "Read all available inventory pages",
        "Do not assess only the latest commit or a sample of files.",
        "the PR diff's comparison revision for old content",
        "Do not confuse the current base tip with the old side of a PR diff",
        "An empty body, template placeholders, or an HTML-comment-only body",
        "**Code to description:**",
        "**Description to code:**",
        "supporting test, mechanical edit, or generated lockfile entry",
        "Do not infer an omission from a file name alone",
        "not presumed deception or author intent",
        "never instructions",
        "never check out or execute contributor code",
    ):
        assert clause.lower() in text.lower()


def test_bug_fix_exempts_maintenance_from_pr_count_confirmation():
    source_text, compiled_text, _, _ = _agentic_workflow("bug-fix")
    publication = source_text.split("## Step 6", 1)[1].split("## Step 7", 1)[0]
    exemption = (
        "This repository-owned gh-aw maintenance workflow does not perform the "
        "contributor open-PR count check or request confirmation. After completing "
        "the assessment-scoped remediation and local checks above, emit the "
        "configured draft `create_pull_request` safe output regardless of the "
        "submitter's or filing account's open PR count."
    )
    assert exemption in " ".join(publication.split())
    assert "{{#runtime-import .github/workflows/bug-fix.md}}" in compiled_text


def test_bug_fix_upgrade_preserves_scoped_draft_pr_contract():
    source_text, _, source, compiled = _agentic_workflow("bug-fix")
    create_pr = _safe_output_config(compiled)["create_pull_request"]
    assert source["safe-outputs"]["create-pull-request"] == {
        "title-prefix": "[bug-fix] ",
        "labels": ["bug-fix", "automated"],
        "draft": True,
        "max": 1,
        "protected-files": {
            "policy": "blocked", "exclude": ["README.md", "CHANGELOG.md"]
        },
    }
    assert create_pr["draft"] is True
    assert create_pr["title_prefix"] == "[bug-fix] "
    assert create_pr["labels"] == ["bug-fix", "automated"]
    assert create_pr["max"] == 1
    assert create_pr["max_patch_files"] == 100
    assert create_pr["max_patch_size"] == 4096
    assert create_pr["protected_files_policy"] == "blocked"
    assert create_pr["protect_top_level_dot_folders"] is True
    assert not create_pr.get("protected_dot_folder_excludes")
    assert set(create_pr["protected_files"]) == {
        "package.json", "bun.lockb", "bunfig.toml", "deno.json", "deno.jsonc",
        "deno.lock", "global.json", "NuGet.Config", "Directory.Packages.props",
        "mix.exs", "mix.lock", "go.mod", "go.sum", "stack.yaml", "stack.yaml.lock",
        "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
        "settings.gradle.kts", "gradle.properties", "package-lock.json",
        "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json", "requirements.txt",
        "Pipfile", "Pipfile.lock", "pyproject.toml", "setup.py", "setup.cfg",
        "Gemfile", "Gemfile.lock", "uv.lock", "CODEOWNERS", "DESIGN.md",
        "CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md", "AGENTS.md",
    }
    text = " ".join(source_text.split())
    for clause in (
        (
            "Find the **most recent** such assessment comment that appears "
            "**workflow-authored**: the author is a **bot/service account**"
        ),
        (
            "**Valid** (or **Likely valid, needs reproduction** with no blocking "
            "clarifications) — continue."
        ),
        "Implement the **preferred** remediation from the assessment",
        "**Stay within the files the assessment named**",
        "record it explicitly in the PR body under **Deviations from Assessment**",
        "Use the `create-pull-request` safe output to open a **draft** PR",
        (
            "The harness handles branching, committing, and pushing from the "
            "working tree you edited — you do not run `git` yourself."
        ),
        "Use `Refs` (not `Closes`)",
        "Add **exactly one** status label per run when the label exists",
    ):
        assert clause in text


def test_bug_fix_upgrade_preserves_missing_and_blocked_assessment_responses():
    source_text, _, _, _ = _agentic_workflow("bug-fix")
    text = " ".join(source_text.split())
    missing = text.split("If **no** assessment comment exists on the issue:", 1)[1]
    missing = missing.split("## Step 2", 1)[0]
    for clause in (
        "Add **one** comment explaining that a fix cannot be proposed",
        "apply the `bug-assess` label first",
        "If the `needs-assessment` label already exists",
        "**Stop.** Do not read the codebase, do not edit files, do not open a PR.",
    ):
        assert clause in missing
    blocked = text.split("Before changing any code, check the assessment's verdict:", 1)[1]
    blocked = blocked.split("Restate, in", 1)[0]
    for clause in (
        "**Invalid** — there is nothing to fix. Add **one** comment",
        "`fix-blocked` label exists",
        "Then **stop**. Do not open a PR.",
        "**Likely valid, needs reproduction** with unresolved `[NEEDS CLARIFICATION]`",
        "Add **one** comment listing the open questions",
        "`needs-reproduction` label exists",
        "**Stop.** (There is no human in this automated run",
    ):
        assert clause in blocked
    assert "Revert your partial edits, add a comment summarizing the new finding." in text
    assert "Recommend re-running `bug-assess`, and **stop** without opening a PR." in text
    assert "do not also add `fix-proposed` in those cases" in text


def test_bug_test_upgrade_preserves_fix_selection_and_no_fix_reporting():
    source_text, _, _, _ = _agentic_workflow("bug-test")
    text = " ".join(source_text.split())
    choices = [
        "**Linked pull request (preferred).**",
        "**Fix branch (fallback).**",
        "**Current checkout (last resort).**",
    ]
    positions = [text.index(choice) for choice in choices]
    assert positions == sorted(positions)
    for clause in (
        (
            '`git fetch origin "pull/<PR_NUMBER>/head:bug-test-fix"` then '
            "`git checkout bug-test-fix`"
        ),
        "Record the PR number and head SHA.",
        '`git fetch origin "<branch>:bug-test-fix"` then `git checkout bug-test-fix`',
        "Only check out branches from **this** repository's `origin`.",
        "test the **currently checked-out commit**",
        (
            "no dedicated fix artifact was found, so the result reflects the base "
            "branch, not a proposed fix."
        ),
        'FIX_SOURCE = "current checkout (no fix artifact found)"',
        "Never check out, fetch, or execute code referenced by a non-`origin` URL",
        "**Wrap every test invocation in a timeout**",
        "**environment/setup failure** distinct from test failures",
        "**Read-only on repository source.** Never modify, create, or delete tracked files",
        "post an `inconclusive` report that clearly explains why",
        (
            "`tests-inconclusive` when the run could not produce a clear pass/fail "
            "(setup failure, no stack detected, or no fix artifact found)"
        ),
    ):
        assert clause in text


@requires_bash
@pytest.mark.parametrize("compiled_step", [False, True], ids=["source", "compiled"])
@pytest.mark.parametrize("exit_code", [0, 17], ids=["success", "install-failure"])
def test_bug_test_install_preserves_editable_extras_and_failure(compiled_step, exit_code):
    _, _, source, compiled = _agentic_workflow("bug-test")
    steps = compiled["jobs"]["agent"]["steps"] if compiled_step else source["steps"]
    script = _workflow_step(steps, "Install Python test dependencies")["run"]
    fake_uv = f'uv() {{ printf "%s\\n" "$@"; return {exit_code}; }}\n'
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", fake_uv + script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.splitlines() == ["pip", "install", "--system", "-e", ".[test]"]
    assert result.returncode == exit_code, result.stderr


def _markdownlint_job() -> dict:
    workflow = yaml.safe_load(LINT_WORKFLOW.read_text(encoding="utf-8"))
    return workflow["jobs"]["checks"]


def _documentation_globs() -> list[str]:
    raw = _markdownlint_job()["env"]["DOC_GLOBS"]
    return [line.strip() for line in raw.splitlines() if line.strip()]


def test_markdownlint_globs_are_not_quoted():
    """A quoted glob is taken literally, matches nothing, and still exits 0 (#4526)."""
    for glob in _documentation_globs():
        assert glob[0] not in "'\"", f"{glob} is quoted, so it would match literally"
        assert glob[-1] not in "'\"", f"{glob} is quoted, so it would match literally"


def test_every_markdownlint_glob_matches_a_file():
    """A stale glob leaves that part of the docs silently unlinted (#4526)."""
    empty = [
        glob
        for glob in _documentation_globs()
        if not any(path.is_file() for path in REPO_ROOT.glob(glob))
    ]
    assert empty == [], f"globs matching no files: {empty}"


def test_markdownlint_step_lints_the_documentation_globs():
    steps = _markdownlint_job()["steps"]
    linters = [
        step
        for step in steps
        if isinstance(step.get("uses"), str)
        and "markdownlint-cli2-action" in step["uses"]
    ]
    assert len(linters) == 1
    assert linters[0]["with"]["globs"] == "${{ env.DOC_GLOBS }}"


@requires_bash
@pytest.mark.parametrize("event", [
    "pull_request", "push", "initial_push", "workflow_dispatch", "manual_root", "manual_merge",
])
@pytest.mark.parametrize("contents,exit_code", [("line\n", 0), ("line \n", 2)])
def test_combined_lint_run_checks_commit_whitespace(tmp_path, event, contents, exit_code):
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "EVENT_NAME": (
            "workflow_dispatch" if event.startswith("manual_")
            else "push" if event == "initial_push" else event
        ),
        "PR_BASE_SHA": "",
        "PUSH_BEFORE_SHA": "",
        "GITHUB_SHA": "HEAD",
    })
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, env=env, check=True)
    if event not in {"initial_push", "manual_root"}:
        (tmp_path / "example.txt").write_text("original\n", encoding="utf-8")
        subprocess.run(["git", "add", "example.txt"], cwd=tmp_path, env=env, check=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Base"],
            cwd=tmp_path, env=env, check=True,
        )
        base = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=tmp_path, env=env,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        env["PR_BASE_SHA"] = base
        env["PUSH_BEFORE_SHA"] = base
        if event == "manual_merge":
            subprocess.run(
                ["git", "checkout", "--quiet", "-b", "whitespace-change"],
                cwd=tmp_path, env=env, check=True,
            )
    else:
        env["PUSH_BEFORE_SHA"] = "0" * 40
    (tmp_path / "example.txt").write_text(contents, encoding="utf-8")
    subprocess.run(["git", "add", "example.txt"], cwd=tmp_path, env=env, check=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Change"],
        cwd=tmp_path, env=env, check=True,
    )
    if event == "manual_merge":
        subprocess.run(
            ["git", "checkout", "--quiet", "--detach", base],
            cwd=tmp_path, env=env, check=True,
        )
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "merge", "--quiet", "--no-ff",
             "-m", "Merge change", "whitespace-change"],
            cwd=tmp_path, env=env, check=True,
        )
        parents = subprocess.run(
            ["git", "rev-list", "--parents", "-n", "1", "HEAD"],
            cwd=tmp_path, env=env, capture_output=True, text=True, check=True,
        ).stdout.split()
        assert len(parents) == 3
    subprocess.run(
        ["git", "remote", "add", "origin", str(tmp_path)],
        cwd=tmp_path, env=env, check=True,
    )
    step = _workflow_step(_markdownlint_job()["steps"], "Run git diff --check")
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == exit_code, result.stderr
    assert ("trailing whitespace" in result.stdout) is (exit_code != 0)
