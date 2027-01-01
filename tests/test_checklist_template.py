import re
import shutil
from pathlib import Path

import pytest

from tests.parity_helpers import (
    PROJECT_ROOT,
    install_scripts,
    json_stdout,
    make_repo,
    py_cmd,
    run,
    write_feature_json,
)

SCRIPT = "check-prerequisites"


@pytest.mark.parametrize(
    "feature_directory", ["specs/001-my-feature", "docs/features/001-my-feature"]
)
def test_stock_checklist_links_to_feature_spec(
    tmp_path: Path, feature_directory: str
) -> None:
    repo = make_repo(tmp_path)
    install_scripts(repo, SCRIPT)
    write_feature_json(repo, feature_directory)
    feature = repo / feature_directory
    checklists = feature / "checklists"
    checklists.mkdir(parents=True)
    spec = feature / "spec.md"
    spec.write_text("# Spec\n", encoding="utf-8")
    (feature / "plan.md").write_text("# Plan\n", encoding="utf-8")
    templates = repo / ".specify" / "templates"
    templates.mkdir()
    shutil.copy(PROJECT_ROOT / "templates" / "checklist-template.md", templates)

    result = run(
        py_cmd(
            repo, SCRIPT, "--json", "--require-spec", "--template", "checklist-template"
        ),
        repo,
    )

    assert result.returncode == 0, result.stderr
    payload = json_stdout(result)
    assert Path(payload["FEATURE_DIR"]) == feature.resolve()
    link = re.search(
        r"^\*\*Feature\*\*: \[spec\.md\]\(([^)]+)\)$",
        payload["TEMPLATE_CONTENT"],
        re.MULTILINE,
    )
    assert link is not None
    assert link[1] == "../spec.md"
    assert (checklists / link[1]).samefile(spec)


def test_specify_command_checklist_links_to_sibling_spec() -> None:
    command = (PROJECT_ROOT / "templates" / "commands" / "specify.md").read_text(
        encoding="utf-8"
    )

    assert "SPECIFY_FEATURE_DIRECTORY/checklists/requirements.md" in command
    assert re.findall(r"^\s*\*\*Feature\*\*: (.+)$", command, re.MULTILINE) == [
        "[spec.md](../spec.md)"
    ]
