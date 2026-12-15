"""Text-level regression tests for the spec-template Input-line instruction.

``templates/commands/specify.md`` is a prompt, so these tests cannot run the
agent. They pin the instruction text so a future edit cannot silently drop
either branch (fill the line verbatim, or leave templates without it alone)
or the rule that keeps the line unchanged through later writes.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
SPECIFY_TEMPLATE = REPO_ROOT / "templates" / "commands" / "specify.md"
SPEC_TEMPLATE = REPO_ROOT / "templates" / "spec-template.md"
INPUT_LINE_PREFIX = "**Input**: User description:"
SPEC_WRITE_STEP = "7. Write the specification to SPEC_FILE"


def _normalize(text: str) -> str:
    """Collapse whitespace so assertions do not depend on line wrapping."""
    return " ".join(text.split())


def _input_line_bullet() -> str:
    """Return the specify.md bullet that governs the Input line."""
    bullets = [
        line.strip()
        for line in SPECIFY_TEMPLATE.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("- ") and INPUT_LINE_PREFIX in line
    ]
    assert len(bullets) == 1, (
        f"Expected exactly one specify.md bullet about the {INPUT_LINE_PREFIX!r} "
        f"line, found {len(bullets)}"
    )
    return _normalize(bullets[0])


def _spec_write_step() -> str:
    text = SPECIFY_TEMPLATE.read_text(encoding="utf-8")
    match = re.search(rf"^{re.escape(SPEC_WRITE_STEP)}.*$", text, re.MULTILINE)
    assert match, "Could not find the specification write step in specify.md"
    return _normalize(match.group(0))


def test_core_spec_template_has_an_input_line_to_fill():
    """The instruction only matters while the core template ships the line."""
    template = SPEC_TEMPLATE.read_text(encoding="utf-8")
    assert INPUT_LINE_PREFIX in template


def test_fills_input_line_with_verbatim_description():
    bullet = _input_line_bullet()

    assert "replace that placeholder in `spec.md`" in bullet
    assert "exactly as the user typed it" in bullet
    assert "Do not summarize, rephrase, or correct it" in bullet
    assert "do not leave the placeholder text in `spec.md`" in bullet


def test_does_not_add_input_line_when_template_omits_it():
    bullet = _input_line_bullet()

    assert "If the template has no such line" in bullet
    assert "do not add one" in bullet


def test_filled_input_line_is_preserved_through_later_writes():
    bullet = _input_line_bullet()
    assert "fixed" in bullet
    assert "unchanged through every later write or edit of `spec.md`" in bullet
    for later_edit in ("step 7", "clarification answers", "validation fixes"):
        assert later_edit in bullet

    write_step = _spec_write_step()
    assert "`**Input**:` line" in write_step
    assert "exactly as filled in step 3" in write_step


def test_instruction_does_not_name_the_argument_token():
    """Integrations rewrite the argument token inside command bodies.

    Naming it in prose would be rewritten to the user's text (or another
    integration-specific token), so the instruction must describe the line by
    its content instead.
    """
    bullet = _input_line_bullet()
    write_step = _spec_write_step()

    for text in (bullet, write_step):
        assert "$ARGUMENTS" not in text
        assert "{{args}}" not in text
        assert "{{parameters}}" not in text


def test_lean_preset_specify_fills_input_line_verbatim():
    """The lean preset replaces speckit.specify, so it needs the same rule."""
    lean = _normalize(
        (REPO_ROOT / "presets" / "lean" / "commands" / "speckit.specify.md")
        .read_text(encoding="utf-8")
    )

    assert INPUT_LINE_PREFIX in lean
    assert "exactly as the user typed it" in lean
    assert "never leave an unfilled argument placeholder" in lean
    assert "do not add one" in lean
    # The body's own Input block legitimately uses the token; the instruction
    # line itself must not.
    instruction = lean[lean.index(INPUT_LINE_PREFIX):]
    assert "{{args}}" not in instruction
