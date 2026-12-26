"""Tests for HookExecutor._evaluate_condition."""

from __future__ import annotations

from pathlib import Path

from specify_cli.extensions import HookExecutor


def _write_extension_config(project_root: Path, extension_id: str, content: str) -> None:
    ext_dir = project_root / ".specify" / "extensions" / extension_id
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / f"{extension_id}-config.yml").write_text(content, encoding="utf-8")


class TestHookConditionEvaluation:
    """Verify full-match safety, quoting, empty strings, and missing config keys."""

    def test_compound_or_trailing_garbage_fails_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("DRY_RUN", "true")
        _write_extension_config(tmp_path, "my-ext", "mode: strict\n")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI == 'true' and env.DRY_RUN != 'true'", "my-ext") is False
        assert he._evaluate_condition("env.CI is set and env.MISSING is set", "my-ext") is False
        assert he._evaluate_condition("env.CI is set_trailing_garbage", "my-ext") is False
        assert he._evaluate_condition("config.mode is set and config.other is set", "my-ext") is False
        assert he._evaluate_condition("config.mode == 'strict' and config.other == 'x'", "my-ext") is False

    def test_mismatched_quotes_fail_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        _write_extension_config(tmp_path, "my-ext", "mode: strict\n")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI == 'true\"", "my-ext") is False
        assert he._evaluate_condition('env.CI == "true\'', "my-ext") is False
        assert he._evaluate_condition("config.mode == 'strict\"", "my-ext") is False
        assert he._evaluate_condition('config.mode == "strict\'', "my-ext") is False

    def test_empty_string_comparisons_are_supported(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TOKEN", "secret")
        monkeypatch.delenv("MISSING_VAR", raising=False)
        _write_extension_config(tmp_path, "my-ext", 'mode: strict\nempty: ""\n')
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.TOKEN != ''", "my-ext") is True
        assert he._evaluate_condition("env.TOKEN == ''", "my-ext") is False
        assert he._evaluate_condition("env.MISSING_VAR == ''", "my-ext") is True
        assert he._evaluate_condition("env.MISSING_VAR != ''", "my-ext") is False
        assert he._evaluate_condition("config.empty == ''", "my-ext") is True
        assert he._evaluate_condition("config.empty != ''", "my-ext") is False
        assert he._evaluate_condition("config.mode != ''", "my-ext") is True
        assert he._evaluate_condition("config.mode == ''", "my-ext") is False

    def test_missing_config_key_does_not_match_literal_none(self, tmp_path):
        _write_extension_config(tmp_path, "my-ext", "mode: strict\n")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("config.missing_key == 'None'", "my-ext") is False
        assert he._evaluate_condition("config.missing_key != 'None'", "my-ext") is True
        assert he._evaluate_condition("config.missing_key is set", "my-ext") is False

    def test_valid_conditions_still_match(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("LABEL", "it's ok")
        _write_extension_config(tmp_path, "my-ext", 'mode: strict\nlabel: "it\'s ok"\n')
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI is set", "my-ext") is True
        assert he._evaluate_condition("env.CI == 'true'", "my-ext") is True
        assert he._evaluate_condition('env.LABEL == "it\'s ok"', "my-ext") is True
        assert he._evaluate_condition("config.mode is set", "my-ext") is True
        assert he._evaluate_condition("config.mode == 'strict'", "my-ext") is True
        assert he._evaluate_condition("config.mode != 'relaxed'", "my-ext") is True
        assert he._evaluate_condition("config.mode == 'relaxed'", "my-ext") is False
        assert he._evaluate_condition('config.label == "it\'s ok"', "my-ext") is True
