"""Pin how ``HookExecutor`` renders a hook command for each invocation style.

These cases record the behavior that must stay the same when the rendering is
rebuilt on top of the shared ``__SPECKIT_COMMAND_<NAME>__`` resolution.
"""

import json
from pathlib import Path

import pytest

from specify_cli.extensions import HookExecutor
from specify_cli.integrations import get_integration
from specify_cli.integrations.manifest import IntegrationManifest

# (ai, ai_skills, hook command, expected invocation)
CASES = [
    # slash skills: hyphenated name
    ("claude", True, "speckit.plan", "/speckit-plan"),
    ("claude", True, "speckit.git.commit", "/speckit-git-commit"),
    ("claude", True, "speckit.agent-context.update", "/speckit-agent-context-update"),
    # no skills mode: the dotted command id
    ("amp", False, "speckit.git.commit", "/speckit.git.commit"),
    ("claude", None, "speckit.plan", "/speckit.plan"),
    # hyphenated by the agent's own formatter, also for non-speckit ids
    ("cline", None, "speckit.git.commit", "/speckit-git-commit"),
    ("forge", None, "my-extension.do-something", "/speckit-my-extension-do-something"),
    ("junie", None, "speckit.git.commit", "/speckit-git-commit"),
    ("junie", None, "speckit.agent-context.update", "/speckit-agent-context-update"),
    # dollar skills
    ("codex", True, "speckit.plan", "$speckit-plan"),
    ("codex", True, "speckit.git.commit", "$speckit-git-commit"),
    ("codex", True, "speckit.agent-context.update", "$speckit-agent-context-update"),
    ("zcode", True, "speckit.git.commit", "$speckit-git-commit"),
    ("command-code", True, "speckit.git.commit", "$speckit-git-commit"),
    ("codex", False, "speckit.git.commit", "/speckit.git.commit"),
    ("codex", None, "speckit.git.commit", "/speckit.git.commit"),
    # kimi
    ("kimi", None, "speckit.git.commit", "/skill:speckit-git-commit"),
    # commands that are not "speckit.*" keep their id and a slash, even in
    # dollar mode
    ("codex", True, "my-extension.do-something", "/my-extension.do-something"),
    ("claude", True, "pre_tasks_test", "/pre_tasks_test"),
    # unknown or missing agent
    ("zzz", True, "speckit.plan", "/speckit.plan"),
    (None, None, "speckit.plan", "/speckit.plan"),
]


def _executor(tmp_path, ai, ai_skills):
    options = {}
    if ai is not None:
        options["ai"] = ai
    if ai_skills is not None:
        options["ai_skills"] = ai_skills
    (tmp_path / ".specify").mkdir(exist_ok=True)
    (tmp_path / ".specify" / "init-options.json").write_text(json.dumps(options))
    return HookExecutor(tmp_path)


@pytest.mark.parametrize(("ai", "ai_skills", "command", "expected"), CASES)
def test_render_hook_invocation(tmp_path, ai, ai_skills, command, expected):
    assert _executor(tmp_path, ai, ai_skills)._render_hook_invocation(command) == expected


@pytest.mark.parametrize(
    ("ai", "ai_skills", "invocation"),
    [("codex", True, "$speckit-git-commit"), ("claude", True, "/speckit-git-commit")],
)
def test_hook_message_lines_use_the_rendered_invocation(
    tmp_path, ai, ai_skills, invocation
):
    executor = _executor(tmp_path, ai, ai_skills)
    base = {"extension": "git", "command": "speckit.git.commit", "prompt": "Commit?"}

    optional = executor.format_hook_message("after_plan", [{**base, "optional": True}])
    assert f"Command: `{invocation}`" in optional
    assert f"To execute: `{invocation}`" in optional

    mandatory = executor.format_hook_message("after_plan", [{**base, "optional": False}])
    assert f"Executing: `{invocation}`" in mandatory
    assert "EXECUTE_COMMAND: speckit.git.commit" in mandatory
    assert f"EXECUTE_COMMAND_INVOCATION: {invocation}" in mandatory


# --- the marker in first-party hook blocks -------------------------------

MARKER = "__SPECKIT_COMMAND_{command}__"
HOOK_LABELS = ("Command", "To execute", "Executing")
CORE_TEMPLATES = sorted((Path(__file__).parent.parent / "templates" / "commands").glob("*.md"))
HOOK_TEMPLATES = [p for p in CORE_TEMPLATES if "Executing: `" in p.read_text(encoding="utf-8")]


@pytest.mark.parametrize("template", HOOK_TEMPLATES, ids=lambda p: p.stem)
def test_core_hook_blocks_use_the_marker(template):
    text = template.read_text(encoding="utf-8")
    for label in HOOK_LABELS:
        assert f"{label}: `{MARKER}`" in text
    assert "`/{command}`" not in text


def test_core_templates_with_hook_blocks_are_found():
    assert len(HOOK_TEMPLATES) == 9


# install-time prefix of the marker -> the prefix HookExecutor renders for
# the same agent: the timing differs, the marker is the same.
@pytest.mark.parametrize(
    ("ai", "prefix"),
    [
        ("claude", "/"),
        ("codex", "$"),
        ("zcode", "$"),
        ("command-code", "$"),
        ("kimi", "/skill:"),
    ],
)
def test_installed_hook_blocks_and_runtime_rendering_agree(tmp_path, ai, prefix):
    integration = get_integration(ai)
    integration.setup(tmp_path, IntegrationManifest(ai, tmp_path), script_type="sh")

    skill = next(tmp_path.rglob("speckit-specify/SKILL.md"))
    text = skill.read_text(encoding="utf-8")
    assert MARKER not in text
    for label in HOOK_LABELS:
        assert f"{label}: `{prefix}{{command}}`" in text

    runtime = _executor(tmp_path, ai, True)._render_hook_invocation("speckit.git.commit")
    assert runtime.startswith(prefix)
