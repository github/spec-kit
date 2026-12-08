"""Parse test and scan reports into evidence: JUnit XML, SARIF 2.1, Cobertura XML, LCOV.

Counts always come from the individual results, never from summary attributes
a tool writes at the top of its report. Reports are untrusted input: size is
capped, they must stay inside the project, and XML with a DOCTYPE (the vector
for entity-expansion attacks) is refused.
"""

from __future__ import annotations

import hashlib
import json
import re
import math
import xml.etree.ElementTree as ET
import xml.parsers.expat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_REPORT_BYTES = 50 * 1024 * 1024
_MESSAGE = 2000


class ReportError(ValueError):
    pass


@dataclass(frozen=True)
class CaseResult:
    key: str
    name: str
    outcome: str            # passed | failed | error | skipped
    duration: float | None
    message: str | None


@dataclass(frozen=True)
class Finding:
    fingerprint: str
    rule: str
    title: str
    severity: str           # info | low | medium | high | critical
    location: str | None
    detail: str | None


def read_report(project_root: Path, rel: str) -> bytes:
    root = Path(project_root).resolve()
    path = (root / rel).resolve()
    if not path.is_relative_to(root):
        raise ReportError(f"{rel} resolves outside the project")
    if not path.is_file():
        raise ReportError(f"{rel} was not written")
    if path.stat().st_size > MAX_REPORT_BYTES:
        raise ReportError(f"{rel} is larger than {MAX_REPORT_BYTES // (1024 * 1024)} MB")
    return path.read_bytes()


def fingerprint_of(project_root: Path, rel: str | None) -> tuple[int, int, str] | None:
    """(mtime_ns, size, sha256) of a report before a run, to prove the run rewrote it."""
    if not rel:
        return None
    path = Path(project_root) / rel
    if not path.is_file():
        return None
    st = path.stat()
    return st.st_mtime_ns, st.st_size, hashlib.sha256(path.read_bytes()).hexdigest()


class _Doctype(Exception):
    pass


def _refuse(*_args: Any) -> None:
    raise _Doctype


def _xml(data: bytes, what: str) -> ET.Element:
    # Ask expat itself: it decodes the document (UTF-16 included) and sees a
    # DOCTYPE wherever it is, which a byte scan cannot.
    probe = xml.parsers.expat.ParserCreate()
    probe.StartDoctypeDeclHandler = probe.EntityDeclHandler = _refuse
    try:
        probe.Parse(data, True)
    except _Doctype:
        raise ReportError(f"{what}: XML with a DOCTYPE or entities is refused") from None
    except xml.parsers.expat.ExpatError as exc:
        raise ReportError(f"{what}: not valid XML ({exc})") from exc
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ReportError(f"{what}: not valid XML ({exc})") from exc


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.strip()
    return text[:_MESSAGE] if text else None


def parse_junit(data: bytes) -> list[CaseResult]:
    root = _xml(data, "JUnit report")
    if root.tag not in ("testsuites", "testsuite"):
        raise ReportError(f"JUnit report: unexpected root element <{root.tag}>")
    cases: dict[str, CaseResult] = {}
    for case in root.iter("testcase"):
        name = case.get("name") or ""
        cls = case.get("classname") or case.get("class") or ""
        if not name:
            continue
        key = f"{cls}::{name}" if cls else name
        outcome, message = "passed", None
        for tag, result in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            node = case.find(tag)
            if node is not None:
                outcome = result
                message = _clip(" ".join(filter(None, (node.get("message"), node.text))))
                break
        try:
            duration = float(case.get("time")) if case.get("time") else None
        except ValueError:
            duration = None
        if key in cases:                 # parametrized duplicates: keep the worst outcome
            order = ("passed", "skipped", "failed", "error")
            if order.index(outcome) <= order.index(cases[key].outcome):
                continue
        cases[key] = CaseResult(key, name, outcome, duration, message)
    return list(cases.values())


def _sarif_severity(result: dict[str, Any], rule: dict[str, Any]) -> str:
    for props in (result.get("properties") or {}, rule.get("properties") or {}):
        raw = props.get("security-severity")
        try:
            score = float(raw)
        except (TypeError, ValueError):
            continue
        return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"
    level = result.get("level") or (rule.get("defaultConfiguration") or {}).get("level") or "warning"
    return {"error": "high", "warning": "medium", "note": "low", "none": "info"}.get(level, "medium")


def parse_sarif(data: bytes) -> list[Finding]:
    try:
        doc = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ReportError(f"SARIF report: not valid JSON ({exc})") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("runs"), list):
        raise ReportError("SARIF report: no 'runs' array")
    try:
        return _sarif_findings(doc["runs"])
    except (AttributeError, TypeError, ValueError, KeyError, IndexError) as exc:
        raise ReportError(f"SARIF report: malformed result ({type(exc).__name__})") from exc


def _sarif_findings(runs: list[Any]) -> list[Finding]:
    findings: dict[str, Finding] = {}
    for run in runs:
        driver = ((run or {}).get("tool") or {}).get("driver") or {}
        rules = {r.get("id"): r for r in driver.get("rules") or [] if isinstance(r, dict)}
        for result in (run or {}).get("results") or []:
            if not isinstance(result, dict) or result.get("suppressions") or result.get("baselineState") == "absent":
                continue
            rule_id = str(result.get("ruleId") or (result.get("rule") or {}).get("id") or "unknown")
            rule = rules.get(rule_id, {})
            message = ((result.get("message") or {}).get("text")
                       or ((rule.get("shortDescription") or {}).get("text")) or rule_id)
            if not isinstance(message, str):
                raise TypeError("message text is not a string")
            loc = ((result.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
            uri = (loc.get("artifactLocation") or {}).get("uri")
            line = (loc.get("region") or {}).get("startLine")
            location = f"{uri}:{line}" if uri and line else uri
            partial = result.get("partialFingerprints") or result.get("fingerprints") or {}
            stable = next(iter(sorted(partial.items())), None)
            basis = f"{rule_id}|{uri}|{stable[1]}" if stable else f"{rule_id}|{uri}|{message}"
            fp = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]
            findings[fp] = Finding(fp, rule_id, _clip(message.splitlines()[0] if message else rule_id) or rule_id,
                                   _sarif_severity(result, rule), location, _clip(message))
    return list(findings.values())


def parse_coverage(data: bytes) -> float:
    """Line coverage percent from Cobertura XML (coverage.py, JaCoCo converters) or LCOV."""
    text_head = data[:200].lstrip()
    if text_head.startswith(b"<"):
        root = _xml(data, "coverage report")
        rate = root.get("line-rate")
        if root.tag != "coverage" or rate is None:
            raise ReportError("coverage report: expected Cobertura <coverage line-rate=...>")
        try:
            value = float(rate)
        except ValueError as exc:
            raise ReportError("coverage report: line-rate is not a number") from exc
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ReportError("coverage report: line-rate must be between 0 and 1")
        return round(value * 100, 2)
    found = hit = 0
    for line in data.decode("utf-8", errors="replace").splitlines():
        if m := re.match(r"^LF:(\d+)$", line):
            found += int(m.group(1))
        elif m := re.match(r"^LH:(\d+)$", line):
            hit += int(m.group(1))
    if not found:
        raise ReportError("coverage report: neither Cobertura XML nor LCOV with LF/LH lines")
    if hit > found:
        raise ReportError("coverage report: more lines hit (LH) than found (LF)")
    return round(hit / found * 100, 2)
