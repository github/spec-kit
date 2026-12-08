from __future__ import annotations

import json

import pytest

from sdlc_orchestrator.quality import QualityConfigError, load, parse_manifest
from sdlc_orchestrator.quality.reports import ReportError, parse_coverage, parse_junit, parse_sarif, read_report


def test_manifest_defaults_and_round_trip(project):
    (project / ".specify" / "orchestrator").mkdir(parents=True, exist_ok=True)
    (project / ".specify" / "orchestrator" / "quality.toml").write_text('''
[checks.unit]
kind = "unit"
stage = "unit_testing"
command = "pytest -q --junitxml=reports/unit.xml"
report = "reports/unit.xml"
coverage = "reports/coverage.xml"
min_coverage = 80
validate_tasks_in = ["implementation"]
generate = { skill = "test.unit", title = "Write unit tests" }

[checks.deps]
kind = "dependency_scan"
stage = "security_performance"
command = "audit --sarif out.sarif"
format = "sarif"
report = "out.sarif"
block_at = "critical"
remediate_at = "none"
required = false
''', encoding="utf-8")
    checks = load(project)
    unit, deps = checks["unit"], checks["deps"]
    assert unit.command == ("pytest", "-q", "--junitxml=reports/unit.xml")
    assert (unit.min_tests, unit.ok_exit_codes, unit.block_at, unit.remediate_at) == (1, (0, 1), "high", "high")
    assert (unit.generate_skill, unit.generate_title) == ("test.unit", "Write unit tests")
    assert (deps.min_tests, deps.remediate_at, deps.required) == (0, None, False)
    assert type(unit).from_json(unit.to_json()) == unit


@pytest.mark.parametrize("entry,problem", [
    ({"kind": "vibes"}, "kind must be one of"),
    ({"stage": "qa"}, "unknown stage"),
    ({"report": "../outside.xml"}, "relative path inside the project"),
    ({"report": "/etc/passwd"}, "relative path inside the project"),
    ({"min_coverage": 80}, "needs a 'coverage' report"),
    ({"min_coverage": 120, "coverage": "c.xml"}, "from 0 to 100"),
    ({"colour": "red"}, "unknown field"),
    ({"format": "exit_code"}, "takes no 'report'"),
    ({"format": "sarif", "min_tests": 3}, "needs format junit"),
    ({"block_at": "severe"}, "block_at must be one of"),
    ({"validate_tasks_in": ["nowhere"]}, "unknown stage"),
    ({"command": ""}, "command must be"),
    ({"generate": {"skill": "x"}}, "needs a 'title'"),
])
def test_manifest_problems_are_reported_together(entry, problem):
    base = {"kind": "unit", "stage": "unit_testing", "command": "t", "report": "r.xml"}
    with pytest.raises(QualityConfigError) as err:
        parse_manifest({"checks": {"unit": {**base, **entry}, "BAD KEY": {}}})
    assert any(problem in p for p in err.value.problems)
    assert any("BAD KEY" in p for p in err.value.problems)


def test_junit_counts_come_from_cases_not_header_attributes():
    xml = b'''<testsuites><testsuite tests="500" failures="0">
      <testcase classname="a" name="t1"/>
      <testcase classname="a" name="t2"><failure message="x">trace</failure></testcase>
      <testcase classname="a" name="t3"><error message="boom"/></testcase>
      <testcase classname="a" name="t4"><skipped/></testcase>
      <testcase classname="a" name="t5"/>
      <testcase classname="a" name="t5"><failure message="param 2"/></testcase>
    </testsuite></testsuites>'''
    cases = {c.key: c for c in parse_junit(xml)}
    assert {k: c.outcome for k, c in cases.items()} == {
        "a::t1": "passed", "a::t2": "failed", "a::t3": "error", "a::t4": "skipped", "a::t5": "failed"}
    assert cases["a::t2"].message == "x trace"


@pytest.mark.parametrize("data", [
    b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><testsuite>&a;</testsuite>',
    b"<testsuite><testcase",
    b"<html/>",
    # Audit findings: a DOCTYPE in UTF-16, or after 4 KB of comments, is still refused.
    '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "aa">]><testsuite>&a;</testsuite>'.encode("utf-16"),
    b"<?xml version='1.0'?>" + b"<!--" + b"x" * 5000 + b"-->" + b'<!DOCTYPE x [<!ENTITY a "aa">]><testsuite>&a;</testsuite>',
])
def test_unsafe_or_wrong_junit_is_refused(data):
    with pytest.raises(ReportError):
        parse_junit(data)


def _sarif(*results, rules=()):
    return json.dumps({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "x", "rules": list(rules)}},
                                                     "results": list(results)}]}).encode()


def test_sarif_severity_from_security_score_then_level():
    data = _sarif(
        {"ruleId": "sqli", "message": {"text": "SQL injection"}, "properties": {"security-severity": "9.8"}},
        {"ruleId": "xss", "level": "warning", "message": {"text": "XSS"}},
        {"ruleId": "weak", "message": {"text": "weak hash"}},
        {"ruleId": "style", "level": "note", "message": {"text": "nit"}},
        {"ruleId": "gone", "level": "error", "message": {"text": "fixed"}, "suppressions": [{"kind": "inSource"}]},
        rules=[{"id": "weak", "properties": {"security-severity": "7.5"}}])
    assert sorted((f.rule, f.severity) for f in parse_sarif(data)) == [
        ("sqli", "critical"), ("style", "low"), ("weak", "high"), ("xss", "medium")]


@pytest.mark.parametrize("result", [
    {"message": "plain string"},
    {"ruleId": "r", "message": {"text": 42}},
    {"ruleId": "r", "message": {"text": "m"}, "partialFingerprints": ["a"]},
    {"ruleId": "r", "message": {"text": "m"}, "locations": ["nowhere"]},
    {"ruleId": "r", "message": {"text": "m"}, "properties": ["x"]},
])
def test_malformed_sarif_is_a_report_error_not_a_crash(result):
    with pytest.raises(ReportError):
        parse_sarif(_sarif(result))
    with pytest.raises(ReportError):
        parse_sarif(json.dumps({"runs": [["not", "a", "run"]]}).encode())


def test_sarif_fingerprint_survives_line_moves_when_tool_gives_one():
    def one(line):
        return parse_sarif(_sarif({"ruleId": "r", "message": {"text": "m"}, "partialFingerprints": {"h": "abc"},
                                   "locations": [{"physicalLocation": {"artifactLocation": {"uri": "a.py"},
                                                                       "region": {"startLine": line}}}]}))[0]
    assert one(3).fingerprint == one(40).fingerprint and one(40).location == "a.py:40"


def test_coverage_from_cobertura_and_lcov():
    assert parse_coverage(b'<?xml version="1.0"?><coverage line-rate="0.8125" branch-rate="0"/>') == 81.25
    assert parse_coverage(b"TN:\nSF:a.js\nLF:10\nLH:5\nend_of_record\nSF:b.js\nLF:10\nLH:10\n") == 75.0
    with pytest.raises(ReportError):
        parse_coverage(b"nothing useful")
    for bad in (b"inf", b"nan", b"5", b"-0.1"):              # must be a finite fraction
        with pytest.raises(ReportError):
            parse_coverage(b'<coverage line-rate="' + bad + b'"/>')
    with pytest.raises(ReportError):
        parse_coverage(b"SF:a.js\nLF:10\nLH:11\n")


def test_reports_must_stay_inside_the_project(project, tmp_path):
    (tmp_path / "secret.xml").write_text("<testsuite/>")
    (project / "link.xml").symlink_to(tmp_path / "secret.xml")
    with pytest.raises(ReportError, match="outside the project"):
        read_report(project, "link.xml")
    with pytest.raises(ReportError, match="was not written"):
        read_report(project, "missing.xml")
