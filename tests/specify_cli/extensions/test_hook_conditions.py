"""Tests for HookExecutor._evaluate_condition."""

from __future__ import annotations

from specify_cli.extensions import HookExecutor


class TestHookConditionEvaluation:
    """Verify full-match safety, quoting, empty strings, and missing config keys."""

    def test_compound_or_trailing_garbage_fails_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("DRY_RUN", "true")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI == 'true' and env.DRY_RUN != 'true'", "my-ext") is False
        assert he._evaluate_condition("env.CI is set and env.MISSING is set", "my-ext") is False
        assert he._evaluate_condition("env.CI is set_trailing_garbage", "my-ext") is False
        assert he._evaluate_condition("config.mode is set and config.other is set", "my-ext") is False

    def test_mismatched_quotes_fail_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI == 'true\"", "my-ext") is False
        assert he._evaluate_condition('env.CI == "true\'', "my-ext") is False

    def test_empty_string_comparisons_are_supported(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TOKEN", "secret")
        monkeypatch.delenv("MISSING_VAR", raising=False)
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.TOKEN != ''", "my-ext") is True
        assert he._evaluate_condition("env.TOKEN == ''", "my-ext") is False
        assert he._evaluate_condition("env.MISSING_VAR == ''", "my-ext") is True
        assert he._evaluate_condition("env.MISSING_VAR != ''", "my-ext") is False

    def test_missing_config_key_does_not_match_literal_none(self, tmp_path):
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("config.missing_key == 'None'", "my-ext") is False
        assert he._evaluate_condition("config.missing_key != 'None'", "my-ext") is True

    def test_valid_conditions_still_match(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("LABEL", "it's ok")
        he = HookExecutor(tmp_path)

        assert he._evaluate_condition("env.CI is set", "my-ext") is True
        assert he._evaluate_condition("env.CI == 'true'", "my-ext") is True
        assert he._evaluate_condition('env.LABEL == "it\'s ok"', "my-ext") is True
