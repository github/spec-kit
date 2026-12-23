"""Document discovery shared by check-prerequisites and setup-tasks."""

from pathlib import Path

import pytest

from tests.parity_helpers import (
    install_scripts,
    json_stdout,
    make_repo,
    ps_cmd,
    py_cmd,
    run,
    write_feature_json,
)
from tests.powershell_helpers import HAS_PWSH


@pytest.mark.skipif(not HAS_PWSH, reason="pwsh not available")
@pytest.mark.parametrize("script", ["check-prerequisites", "setup-tasks"])
@pytest.mark.parametrize("valid", [False, True], ids=["wrong-types", "valid"])
def test_available_docs_requires_matching_path_types(
    tmp_path: Path, script: str, valid: bool
) -> None:
    repo = make_repo(tmp_path)
    install_scripts(repo, script)
    write_feature_json(repo)
    feature = repo / "specs/001-my-feature"
    feature.mkdir(parents=True)
    for name in ("spec.md", "plan.md"):
        (feature / name).write_text("# Example\n", encoding="utf-8")
    templates = repo / ".specify/templates"
    templates.mkdir()
    (templates / "tasks-template.md").write_text("# Tasks\n", encoding="utf-8")

    names = ["research.md", "data-model.md", "quickstart.md", "tasks.md"]
    if valid:
        for name in names:
            (feature / name).touch()
        (feature / "contracts/v1").mkdir(parents=True)
    else:
        for name in names:
            (feature / name).mkdir()
        (feature / "contracts").touch()

    ps_args, py_args = ["-Json"], ["--json"]
    expected = ["research.md", "data-model.md", "contracts/", "quickstart.md"]
    if script == "check-prerequisites":
        ps_args.append("-IncludeTasks")
        py_args.append("--include-tasks")
        expected.append("tasks.md")

    ps = run(ps_cmd(repo, script, *ps_args), repo)
    py = run(py_cmd(repo, script, *py_args), repo)
    assert ps.returncode == 0, ps.stderr
    assert py.returncode == 0, py.stderr
    docs = expected if valid else []
    assert json_stdout(py)["AVAILABLE_DOCS"] == docs
    assert json_stdout(ps)["AVAILABLE_DOCS"] == docs
