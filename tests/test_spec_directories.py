"""Check directory resolution in the agent instructions shipped with Spec Kit."""

from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]


class SpecDirectoryTests(TestCase):
    def test_only_configured_roots_require_project_containment(self):
        templates = {"templates/commands/specify.md": "specs/"}
        for stage in ("assess", "fix", "test"):
            templates[f"extensions/bug/commands/speckit.bug.{stage}.md"] = (
                ".specify/bugs/"
            )

        for template, default in templates.items():
            with self.subTest(template=template):
                text = (ROOT / template).read_text(encoding="utf-8")
                instructions = text.split(".specify/spec-directories.json", 1)[1]
                fallback, configured = instructions.split("If the key is present,", 1)
                self.assertIn("valid JSON object", fallback)
                self.assertIn(
                    f"file or key is absent, default to `{default}`", fallback
                )
                self.assertIn("without resolving symlinks", fallback)
                self.assertNotIn("resolves outside the project", fallback)
                self.assertIn("non-empty string", configured)
                self.assertIn("absolute", configured)
                self.assertIn("resolves outside the project", configured)
                self.assertIn("`..` components", configured)

    def test_feature_override_precedes_root_and_numbering_uses_it(self):
        text = (ROOT / "templates/commands/specify.md").read_text(encoding="utf-8")
        step = text.split("**Resolution order for `SPECIFY_FEATURE_DIRECTORY`**")[1]
        self.assertIn(".specify/spec-directories.json", step)
        self.assertLess(
            step.index("explicitly provided"), step.index("specify_feature_directory")
        )
        self.assertIn("even when `specs/` points outside the project", step)
        persistence = step.split("to `.specify/feature.json`:", 1)[1]
        self.assertIn("Keep the default `specs/` prefix", persistence)
        self.assertIn("scanning existing directories in `FEATURE_ROOT`", step)
        self.assertIn("FEATURE_ROOT/<directory-name>", step)
        self.assertNotIn("specs/<directory-name>", step)

    def test_bug_stages_share_root_for_creation_and_discovery(self):
        for stage, lookup in [
            ("assess", "BUG_ROOT/<slug>/"),
            ("fix", "BUG_ROOT/*/assessment.md"),
            ("test", "BUG_ROOT/*/fix.md"),
        ]:
            with self.subTest(stage=stage):
                path = ROOT / f"extensions/bug/commands/speckit.bug.{stage}.md"
                text = path.read_text(encoding="utf-8")
                self.assertIn(".specify/spec-directories.json", text)
                self.assertIn("specify_bug_directory", text)
                self.assertIn("BUG_DIR = BUG_ROOT/<BUG_SLUG>", text)
                self.assertIn(lookup, text)
                self.assertNotIn(".specify/bugs/", text.split("## User Input")[1])
