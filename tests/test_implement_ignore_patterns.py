"""Regression test for the ignore patterns listed in the implement command."""

from pathlib import Path

IMPLEMENT_TEMPLATE = (
    Path(__file__).resolve().parent.parent / "templates" / "commands" / "implement.md"
)


def test_terraform_patterns_do_not_ignore_the_lock_file():
    """HashiCorp recommends committing .terraform.lock.hcl, so it must not be listed."""
    lines = [
        line.strip()
        for line in IMPLEMENT_TEMPLATE.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("- **Terraform**:")
    ]

    assert len(lines) == 1
    for pattern in ("`.terraform/`", "`*.tfstate*`", "`*.tfvars`"):
        assert pattern in lines[0]
    assert ".terraform.lock.hcl" not in lines[0]
