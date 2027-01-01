#!/usr/bin/env python3
"""Preview and publish milestone tracking for the active Spec Kit feature."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import stat
import secrets
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from specify_cli._external_tools import (
    canonical_worktree, captured_stream, find_trusted_executable, trusted_environment,
)

VERSION = "<!-- speckit-tracking-version: 1 -->"
MILESTONE = re.compile(r"## Milestone ([a-z0-9]+(?:-[a-z0-9]+)*)")
TASK = re.compile(r"^\s*[-*+]\s+\[[ xX]\]\s+(T[0-9]{3,})\b")
TASK_TITLE_IDS = re.compile(r"\bT[0-9]{3,}\b")
TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
MAX_ISSUE_BODY_LENGTH = 65_536
REQUIREMENT = re.compile(r"(?:[A-Z]+-)+[0-9]+")
TRACKING_MARKER = re.compile(
    r"<!-- speckit-tracking:[^ :]+:(?:epic|milestone-[a-z0-9-]+|tasks) -->"
)
REMOTE = re.compile(
    r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+?)(?:\.git)?/?"
)
DOCS = ("spec.md", "plan.md", "tasks.md")
FIELDS = ("Outcome", "Requirements", "Design", "Tasks", "Issue")


class TrackingError(ValueError):
    """Invalid or conflicting milestone tracking data."""


@dataclass(frozen=True)
class Milestone:
    id: str
    outcome: str
    requirements: str
    design: str
    tasks: str
    issue: str
    issue_line: int


@dataclass(frozen=True)
class Issue:
    title: str
    body: str
    url: str = ""
    missing_links: tuple[str, ...] = ()



def _executable(name: str, root: Path) -> str:
    """Find a tool outside the untrusted checkout, or report that none exists."""
    executable = find_trusted_executable(name, root)
    if executable is None:
        raise TrackingError(f"Required executable {name!r} is unavailable outside the project.")
    return executable


# A stuck CLI must not hold the project lock indefinitely. Captured output is
# stored outside process memory and bounded before decoding or JSON parsing.
COMMAND_TIMEOUT_SECONDS = 60
MAX_COMMAND_OUTPUT_BYTES = 16 * 1024 * 1024



def _run(*args: str, root: Path, payload: str | None = None) -> str:
    try:
        with captured_stream() as output, captured_stream() as errors, captured_stream() as source:
            if payload is not None:
                source.write(payload.encode("utf-8"))
                source.seek(0)
            process = subprocess.Popen(
                (_executable(args[0], root), *args[1:]), cwd=root,
                stdin=source if payload is not None else subprocess.DEVNULL,
                stdout=output, stderr=errors, env=trusted_environment(root),
            )
            deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS
            try:
                while True:
                    if os.fstat(output.fileno()).st_size > MAX_COMMAND_OUTPUT_BYTES:
                        raise TrackingError(f"{args[0]} produced too much output; preview again to reconcile any created issues.")
                    if os.fstat(errors.fileno()).st_size > MAX_COMMAND_OUTPUT_BYTES:
                        raise TrackingError(f"{args[0]} produced too much error output.")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TrackingError(f"{args[0]} timed out after {COMMAND_TIMEOUT_SECONDS} seconds.")
                    try:
                        code = process.wait(timeout=min(remaining, 0.05))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if os.fstat(output.fileno()).st_size > MAX_COMMAND_OUTPUT_BYTES:
                    raise TrackingError(f"{args[0]} produced too much output; preview again to reconcile any created issues.")
                if os.fstat(errors.fileno()).st_size > MAX_COMMAND_OUTPUT_BYTES:
                    raise TrackingError(f"{args[0]} produced too much error output.")
                errors.seek(0)
                error_data = errors.read(MAX_COMMAND_OUTPUT_BYTES + 1)
                if len(error_data) > MAX_COMMAND_OUTPUT_BYTES:
                    raise TrackingError(f"{args[0]} produced too much error output.")
                if code:
                    raise TrackingError(f"{args[0]} failed: {error_data.decode('utf-8', 'replace').strip()}")
                output.seek(0)
                output_data = output.read(MAX_COMMAND_OUTPUT_BYTES + 1)
                if len(output_data) > MAX_COMMAND_OUTPUT_BYTES:
                    raise TrackingError(f"{args[0]} produced too much output; preview again to reconcile any created issues.")
                return output_data.decode("utf-8", "replace")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    except FileNotFoundError as exc:
        raise TrackingError(f"Required executable {args[0]!r} is unavailable.") from exc


_BACKTICKS = re.compile(r"`+")
_LIST_MARKER = re.compile(r"^ *(?:[-+*]|[0-9]{1,9}[.)]) {1,4}(?=\S)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


_HTML_BLOCK = re.compile(
    r"^</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|"
    r"details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|"
    r"head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|"
    r"option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul)"
    r"(?=\s|/?>|$)", re.I,
)
_HTML_TAG_LINE = re.compile(
    r"""^(?:</[a-z][a-z0-9-]*\s*>|<[a-z][a-z0-9-]*(?:\s+[a-z_:][\w.:_-]*"""
    r"""(?:\s*=\s*(?:'[^']*'|"[^"]*"|[^\s"'=<>`]+))?)*\s*/?>)\s*$""", re.I,
)


def _code_spans(line: str) -> list[tuple[int, int]]:
    """Return where each backtick run that can open a code span starts and ends it.

    CommonMark code spans close only at the next backtick run of the same
    length. One backward pass finds it, so unmatched runs stay linear.
    """
    spans = []
    following: dict[int, int] = {}
    for run in reversed(list(_BACKTICKS.finditer(line))):
        length = run.end() - run.start()
        end = following.get(length)
        if end is not None and line[run.start() - 1:run.start()] != "\\":
            spans.append((run.start(), end))
        following[length] = run.end()
    spans.reverse()
    return spans


def _visible_text(line: str, in_comment: bool) -> tuple[str, bool]:
    """Drop HTML comments outside code spans, and tell if one is still open."""
    visible = []
    spans = _code_spans(line)
    position = index = 0
    comment = line.find("<!--")
    while position < len(line):
        if in_comment:
            end = line.find("-->", position)
            if end == -1:
                break
            position = end + len("-->")
            in_comment = False
            continue
        if comment != -1 and comment < position:
            comment = line.find("<!--", position)
        while index < len(spans) and spans[index][0] < position:
            index += 1
        if index < len(spans) and (comment == -1 or spans[index][0] < comment):
            visible.append(line[position:spans[index][1]])
            position = spans[index][1]
        elif comment == -1:
            visible.append(line[position:])
            break
        else:
            visible.append(line[position:comment])
            position = comment + len("<!--")
            in_comment = True
    return "".join(visible), in_comment


def _markdown_lines(text: str):
    """Yield numbered Markdown lines outside code blocks and HTML comments."""
    fence = ""
    fence_indent = 0
    in_comment = False
    html_end = None
    paragraph = False
    list_indents: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        expanded = line.expandtabs(4)
        stripped = expanded.lstrip(" ")
        indent = len(expanded) - len(stripped)
        if html_end is not None:
            if (not html_end and not stripped) or (html_end and html_end in stripped.lower()):
                html_end = None
            continue
        if fence:
            if not stripped or indent >= fence_indent:
                token = _FENCE.match(expanded[fence_indent:])
                if token and token[1].startswith(fence) and not token[2].strip():
                    fence = ""
                continue
            # A fence inside a list ends when the document leaves that item.
            fence = ""
        if not stripped:
            paragraph = False
            continue
        if not in_comment:
            while list_indents and indent < list_indents[-1]:
                list_indents.pop()
            container_indent = list_indents[-1] if list_indents else 0
            if indent - container_indent >= 4:
                continue
            content = expanded[container_indent:]
            while item := _LIST_MARKER.match(content):
                container_indent += item.end()
                list_indents.append(container_indent)
                content = content[item.end():]
            token = _FENCE.match(content)
            if token and not (token[1].startswith("`") and "`" in token[2]):
                fence, fence_indent = token[1], container_indent
                paragraph = False
                continue
            start = content.lstrip(" ")
            raw = re.match(r"^<(pre|script|style|textarea)(?=\s|>|$)", start, re.I)
            if raw:
                html_end = f"</{raw[1].lower()}>"
            elif start.startswith("<?"):
                html_end = "?>"
            elif start.startswith("<![CDATA["):
                html_end = "]]>"
            elif re.match(r"^<![A-Z]", start):
                html_end = ">"
            elif _HTML_BLOCK.match(start) or (not paragraph and _HTML_TAG_LINE.fullmatch(start)):
                html_end = ""
            if html_end is not None:
                if html_end and html_end in start.lower():
                    html_end = None
                paragraph = False
                continue
        active, in_comment = _visible_text(line, in_comment)
        if active.strip():
            paragraph = not re.match(r"^ {0,3}#{1,6}(?:\s|$)", active)
            yield number, active



def _inline_heading_text(tokens) -> str:
    """Return rendered inline text, excluding markup and link destinations."""
    result = []
    for token in tokens or ():
        if token.type in {"text", "code_inline"}:
            result.append(token.content)
        elif token.type in {"softbreak", "hardbreak"}:
            result.append(" ")
        elif token.type == "image":
            result.append(_inline_heading_text(token.children))
    return "".join(result)


def _anchors(text: str) -> set[str]:
    """Collect GitHub-style fragments from parsed Markdown headings."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").enable(["table", "strikethrough"]).parse(text)
    used: set[str] = set()
    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        title = _inline_heading_text(tokens[index + 1].children)
        slug = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        candidate = slug
        suffix = 1
        while candidate in used:
            candidate = f"{slug}-{suffix}"
            suffix += 1
        used.add(candidate)
    return used


def _read_map(text: str) -> tuple[str, list[Milestone]]:
    lines = text.splitlines()
    if lines[:2] != ["# Milestone tracking", VERSION]:
        raise TrackingError("tracking.md must start with the version 1 tracking header.")
    if len(lines) < 3 or not lines[2].startswith("- Epic:"):
        raise TrackingError("tracking.md needs an '- Epic:' line under the version header.")
    epic = lines[2].removeprefix("- Epic:").strip()
    milestones = []
    position = 3
    ids: set[str] = set()
    while position < len(lines):
        if not lines[position].strip():
            position += 1
            continue
        heading = MILESTONE.fullmatch(lines[position])
        if not heading or heading[1] in ids:
            raise TrackingError(f"Invalid or duplicate milestone heading on line {position + 1}.")
        if heading[1] == "tracking":
            raise TrackingError("Milestone ID 'tracking' is reserved for the document title.")
        fields = {}
        for offset, field in enumerate(FIELDS, 1):
            index = position + offset
            prefix = f"- {field}:"
            if index >= len(lines) or not lines[index].startswith(prefix):
                raise TrackingError(f"Milestone {heading[1]} needs a {prefix!r} field in order.")
            fields[field.lower()] = lines[index][len(prefix):].strip()
        if not all(fields[key] for key in ("outcome", "requirements", "design", "tasks")):
            raise TrackingError(f"Milestone {heading[1]} has an empty mapping field.")
        if len(fields["outcome"]) > 200:
            raise TrackingError(f"Milestone {heading[1]} needs an outcome of at most 200 characters.")
        position += len(FIELDS)
        milestones.append(Milestone(heading[1], issue_line=position, **fields))
        ids.add(heading[1])
        position += 1
    if not milestones:
        raise TrackingError("tracking.md needs at least one milestone.")
    return epic, milestones


def _csv(value: str) -> list[str]:
    items = [item.strip() for item in value.split(",")]
    if not all(items) or len(set(items)) != len(items):
        raise TrackingError(f"Empty or repeated mapping references: {value!r}.")
    return items


def _task_numbers(text: str) -> dict[str, int]:
    tasks: dict[str, int] = {}
    for number, line in _markdown_lines(text):
        match = TASK.match(line)
        if match:
            if match[1] in tasks:
                raise TrackingError(f"Duplicate task ID in tasks.md: {match[1]}.")
            tasks[match[1]] = number
    return tasks


def _task_ids(value: str, tasks: dict[str, int]) -> list[str]:
    selected: list[str] = []
    ordered = list(tasks)
    for token in _csv(value):
        ends = token.split("..")
        if len(ends) > 2 or any(end not in tasks for end in ends):
            raise TrackingError(f"Unknown task ID or range: {token}.")
        first, last = ordered.index(ends[0]), ordered.index(ends[-1])
        if last < first:
            raise TrackingError(f"Task range is reversed: {token}.")
        selected.extend(ordered[first:last + 1])
    if len(set(selected)) != len(selected):
        raise TrackingError(f"Overlapping task references: {value!r}.")
    return selected


def _references(milestone: Milestone, docs: dict[str, str], tasks: dict[str, int]):
    spec_anchors = _anchors(docs["spec.md"])
    plan_anchors = _anchors(docs["plan.md"])
    links = []
    for token in _csv(milestone.requirements):
        if token.startswith("#") and token[1:] in spec_anchors:
            links.append(("spec.md", token[1:], token))
        elif REQUIREMENT.fullmatch(token):
            lines = [
                number for number, line in _markdown_lines(docs["spec.md"])
                if re.match(
                    rf"\s*(?:[-*+]\s+|\d+\.\s+)?(?:\*\*|`)?{re.escape(token)}(?:\*\*|`)?\s*:",
                    line,
                )
            ]
            if len(lines) != 1:
                raise TrackingError(f"Expected one definition of {token} in spec.md.")
            links.append(("spec.md", f"L{lines[0]}", token))
        else:
            raise TrackingError(f"Unknown spec.md anchor: {token}.")
    for token in _csv(milestone.design):
        if not token.startswith("#") or token[1:] not in plan_anchors:
            raise TrackingError(f"Unknown plan.md anchor: {token}.")
        links.append(("plan.md", token[1:], token))
    ids = _task_ids(milestone.tasks, tasks)
    links.extend(("tasks.md", f"L{tasks[token]}", token) for token in ids)
    return links, ids


def _map_without_urls(text: str, milestones: list[Milestone]) -> str:
    lines = text.splitlines()
    lines[2] = "- Epic:"
    for milestone in milestones:
        lines[milestone.issue_line] = "- Issue:"
    return "\n".join(lines)


def _repository_root(root: Path) -> Path:
    return canonical_worktree(_run("git", "rev-parse", "--show-toplevel", root=root).strip())


def _feature(root: Path, files=None) -> Path:
    from specify_cli._file_policy import project_files

    if files is None:
        with project_files(root) as owner:
            return _feature(root, owner)
    raw = os.environ.get("SPECIFY_FEATURE_DIRECTORY")
    if not raw:
        try:
            feature_config = json.loads(files.read_text(".specify/feature.json"))
        except FileNotFoundError:
            feature_config = {}
        raw = feature_config.get("feature_directory") if isinstance(feature_config, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        raise TrackingError("Select an active feature using a nonempty feature directory string.")
    feature = Path(raw)
    if feature.is_absolute():
        try:
            feature = feature.relative_to(root)
        except ValueError as exc:
            raise TrackingError("The feature must be inside the selected project.") from exc
    if not feature.parts or ".." in feature.parts:
        raise TrackingError("The feature must be inside the selected project.")
    try:
        if not files.directory_exists(feature):
            raise TrackingError("The feature must be an existing directory inside the selected project.")
        return root / feature
    except ValueError as exc:
        raise TrackingError(f"Invalid feature directory: {exc}") from exc


def _marker(feature_path: str, issue_id: str) -> str:
    return f"<!-- speckit-tracking:{quote(feature_path)}:{issue_id} -->"


def _issue_url(url: object, repo: str) -> bool:
    return isinstance(url, str) and re.fullmatch(
        rf"https://github\.com/{re.escape(repo)}/issues/[1-9][0-9]*", url, re.IGNORECASE
    ) is not None


def _plan(
    repo: str, feature_path: str, commit: str, tracking: str, docs: dict[str, str],
    remote_issues: list[dict], *, branch: str = "main", actor: str = "",
    untrusted: list[str] | None = None,
) -> dict[str, Issue]:
    epic, milestones = _read_map(tracking)
    tasks = _task_numbers(docs["tasks.md"])
    blobs = f"https://github.com/{repo}/blob"
    base = f"{blobs}/{commit}/{quote(feature_path)}"
    tracking_url = f"{blobs}/{commit}/{quote(feature_path)}/tracking.md"
    latest_tracking_url = f"{blobs}/HEAD/{quote(feature_path)}/tracking.md"
    wanted = {"epic": epic, **{f"milestone-{m.id}": m.issue for m in milestones}}
    markers = {_marker(feature_path, key): key for key in wanted}
    found: dict[str, Issue] = {}
    for issue in remote_issues:
        if "pull_request" in issue:
            continue
        body_lines = (issue.get("body") or "").splitlines()
        markers_in_issue = [line for line in body_lines if TRACKING_MARKER.fullmatch(line)]
        matched = [markers[line] for line in markers_in_issue if line in markers]
        task_ids = TASK_TITLE_IDS.findall(issue.get("title", ""))
        task_conflict = _marker(feature_path, "tasks") in markers_in_issue or (
            not markers_in_issue and tasks.keys() & set(task_ids)
        )
        if not matched and not task_conflict:
            continue
        url = issue.get("html_url")
        login = (issue.get("user") or {}).get("login", "")
        trusted = (
            issue.get("author_association") in TRUSTED_ASSOCIATIONS
            or bool(actor and login.casefold() == actor.casefold())
        )
        if not trusted:
            if untrusted is not None and _issue_url(url, repo):
                untrusted.append(url)
            continue
        if task_conflict:
            raise TrackingError(f"Task-per-issue tracking already exists or a legacy task issue is ambiguous: {url} ({issue.get('title', '')}).")
        if len(markers_in_issue) != 1 or matched[0] in found or not _issue_url(url, repo):
            raise TrackingError(f"Conflicting GitHub issues share a milestone identity: {url} ({issue.get('title', '')}); previously matched: {found[matched[0]].url if matched and matched[0] in found else 'none'}.")
        found[matched[0]] = Issue(issue.get("title", ""), issue.get("body") or "", url)

    for key, url in wanted.items():
        issue = found.get(key)
        if url and (issue is None or url.casefold() != issue.url.casefold()):
            raise TrackingError(f"Stale or conflicting recorded issue URL for {key}: {url}")

    def new_issue(key: str, title: str, text: str) -> Issue:
        existing = found.get(key)
        if existing:
            expected = [line for line in text.splitlines() if line.startswith("- [") or tracking_url in line or latest_tracking_url in line]
            missing = tuple(line for line in expected if line not in existing.body.splitlines())
            return Issue(existing.title, existing.body, existing.url, missing)
        body = f"{_marker(feature_path, key)}\n\n{text}"
        if len(body) > MAX_ISSUE_BODY_LENGTH:
            raise TrackingError(
                f"Issue '{key}' exceeds GitHub's {MAX_ISSUE_BODY_LENGTH:,}-character body limit."
            )
        return Issue(title, body)

    planned: dict[str, Issue] = {}
    mapped: set[str] = set()
    for milestone in milestones:
        key = f"milestone-{milestone.id}"
        links, ids = _references(milestone, docs, tasks)
        if overlap := mapped.intersection(ids):
            raise TrackingError(f"Tasks mapped to multiple milestones: {', '.join(sorted(overlap))}")
        mapped.update(ids)
        refs = []
        for file, anchor, label in links:
            query = "?plain=1" if re.fullmatch(r"L[0-9]+", anchor) else ""
            refs.append(f"- [{label}]({base}/{file}{query}#{quote(anchor)})")
        references = "\n".join(refs)
        body = (f"[Delivery mapping at preview]({tracking_url}#{key})\n\n"
                f"[Current mapping on the default branch]({latest_tracking_url}#{key}) "
                f"(available after the updated map reaches the default branch).\n\n{references}")
        planned[key] = new_issue(key, milestone.outcome, body)

    index = "\n".join(f"- [{key}]({tracking_url}#{key})" for key in planned)
    title = f"Delivery tracking: {feature_path.rsplit('/', 1)[-1]}"
    body = (f"[Feature tracking map at preview]({tracking_url})\n\n"
            f"[Current map on the default branch]({latest_tracking_url}) "
            f"(available after the updated map reaches the default branch).\n\n{index}")
    return {"epic": new_issue("epic", title, body), **planned}


def _restore_interrupted_map(path: Path, files=None) -> None:
    """Restore a claimed map without overwriting a subsequent editor save."""
    if files is None:
        from specify_cli._file_policy import project_files

        with project_files(path.parent) as owner:
            return _restore_interrupted_map(path, owner)
    candidates = []
    for folder in files.iterdir(path.parent, select=lambda name: name.startswith(".tracking-recovery-")):
        try:
            files.stat(folder / "staged")
            files.stat(folder / path.name)
        except (FileNotFoundError, ValueError):
            continue
        candidates.append(folder / path.name)
    try:
        current = files.read_text(path)
    except FileNotFoundError:
        if len(candidates) > 1:
            raise TrackingError(f"Multiple interrupted tracking maps require reconciliation: {candidates}")
        if not candidates:
            return
        original = candidates[0]
        try:
            restore = original.parent / f"restore-{secrets.token_hex(16)}"
            files.create_text(restore, files.read_text(original), mode=stat.S_IMODE(files.stat(original).st_mode))
            files.move_noreplace(restore, path)
        except FileExistsError:
            raise TrackingError(f"tracking.md appeared during recovery; prior file preserved at {original}.")
        current = files.read_text(path)
    for original in candidates:
        staged = original.parent / "staged"
        if current not in (files.read_text(original), files.read_text(staged)):
            raise TrackingError(
                f"Interrupted publication requires manual reconciliation; preserve tracking.md and {original}."
            )
        files.delete(staged)



def _publish(root: Path, repo: str, path: Path, tracking: str, plan: dict[str, Issue], files) -> tuple[dict[str, str], Path | None]:
    _, milestones = _read_map(tracking)
    lines = tracking.splitlines()
    results = {}
    for key, issue in plan.items():
        url = issue.url
        if not url:
            if files.read_text(path) != tracking:
                raise TrackingError("tracking.md changed during publishing. Preview again to recover issue URLs.")
            created = json.loads(_run(
                "gh", "api", "--hostname", "github.com", "--method", "POST",
                f"repos/{repo}/issues", "--input", "-", root=root,
                payload=json.dumps({"title": issue.title, "body": issue.body}),
            ))
            url = created.get("html_url")
            if not _issue_url(url, repo):
                raise TrackingError(f"GitHub did not return a valid issue URL for {key}.")
        results[key] = url
    lines[2] = f"- Epic: {results['epic']}"
    for milestone in milestones:
        lines[milestone.issue_line] = f"- Issue: {results[f'milestone-{milestone.id}']}"
    if files.read_text(path) != tracking:
        raise TrackingError("tracking.md changed during publishing. Preview again to recover issue URLs.")
    rendered = "\n".join(lines) + "\n"
    if tracking == rendered:
        return results, None
    recovery = path.parent / f".tracking-recovery-{secrets.token_hex(16)}"
    files.mkdir(recovery)
    original = recovery / path.name
    staged = recovery / "staged"
    files.create_text(recovery / ".gitignore", "*\n")
    files.create_text(staged, rendered, mode=stat.S_IMODE(files.stat(path).st_mode))
    files.move_noreplace(path, original)
    try:
        if files.read_text(original) != tracking:
            raise TrackingError("tracking.md changed during publishing.")
        with files.file_identity(staged) as expected:
            files.move_noreplace(staged, path)
            installed = files.stat(path)
            if (installed.st_dev, installed.st_ino) != (expected.st_dev, expected.st_ino):
                raise TrackingError(f"Staged map changed during publication; prior file preserved at {original}.")
            if files.read_text(path) != rendered:
                raise TrackingError(f"Staged map contents changed during publication; prior file preserved at {original}.")
    except BaseException as exc:
        try:
            restore = recovery / f"restore-{secrets.token_hex(16)}"
            files.create_text(restore, files.read_text(original), mode=stat.S_IMODE(files.stat(original).st_mode))
            files.move_noreplace(restore, path)
        except FileExistsError:
            raise TrackingError(
                f"tracking.md changed during publishing; prior file preserved at {original}."
            ) from exc
        try:
            files.delete(staged)
        except FileNotFoundError:
            pass
        raise
    return results, original


def _execute(root: Path, feature: Path, apply: str | None, files=None) -> dict:
    from specify_cli._file_policy import project_files

    if files is None:
        with project_files(root) as owner:
            return _execute(root, feature, apply, owner)
    from specify_cli.file_helper import FileHelper

    with FileHelper(root) as strict_files:
        return _execute_scoped(root, feature, apply, files, strict_files)


def _execute_scoped(root: Path, feature: Path, apply: str | None, files, strict_files) -> dict:
    relative_feature = feature.relative_to(root)
    if not files.directory_exists(relative_feature):
        raise TrackingError("The feature directory is unavailable.")
    match = REMOTE.fullmatch(_run("git", "remote", "get-url", "origin", root=root).strip())
    if not match:
        raise TrackingError("origin must point to a repository on github.com.")
    repo = match[1]
    repo_root = _repository_root(root)
    canonical_feature = files.directory_path(relative_feature)
    feature_path = canonical_feature.relative_to(repo_root).as_posix()
    path = canonical_feature / "tracking.md"
    # The map itself must be a regular file even when project symlinks are enabled.
    try:
        info = strict_files.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise TrackingError("Create a regular tracking.md file for the active feature first.")
    except FileNotFoundError:
        pass
    except ValueError as exc:
        raise TrackingError("Create a regular tracking.md file for the active feature first.") from exc
    _restore_interrupted_map(path, strict_files)
    try:
        info = strict_files.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise TrackingError("Create a regular tracking.md file for the active feature first.")
        tracking = strict_files.read_text(path)
    except (FileNotFoundError, ValueError) as exc:
        raise TrackingError("Create a regular tracking.md file for the active feature first.") from exc
    _, milestones = _read_map(tracking)
    docs = {}
    for name in DOCS:
        try:
            docs[name] = files.read_text(relative_feature / name)
        except FileNotFoundError as exc:
            raise TrackingError(f"The active feature is missing {name}.") from exc
    commit = _run("git", "rev-parse", "--verify", "HEAD", root=repo_root).strip()
    branch = _run("git", "symbolic-ref", "--short", "HEAD", root=repo_root).strip()
    for name in (*DOCS, "tracking.md"):
        try:
            committed = _run("git", "show", f"{commit}:{feature_path}/{name}", root=repo_root)
        except TrackingError as exc:
            raise TrackingError(f"Commit {name} before publishing tracking.") from exc
        if name == "tracking.md":
            _, committed_milestones = _read_map(committed)
            if _map_without_urls(committed, committed_milestones) == _map_without_urls(tracking, milestones):
                continue
        elif committed.splitlines() == docs[name].splitlines():
            continue
        raise TrackingError(f"Commit changes to {name} before publishing tracking.")
    remote_branch = json.loads(_run(
        "gh", "api", "--hostname", "github.com",
        f"repos/{repo}/branches/{quote(branch, safe='')}", root=root,
    ))
    if remote_branch.get("commit", {}).get("sha") != commit:
        raise TrackingError(f"Push the current commit to the origin branch '{branch}' before publishing.")
    actor = json.loads(_run("gh", "api", "--hostname", "github.com", "user", root=root)).get("login")
    if not isinstance(actor, str) or not actor:
        raise TrackingError("GitHub did not identify the authenticated user.")
    pages = json.loads(_run(
        "gh", "api", "--hostname", "github.com", "--paginate", "--slurp",
        f"repos/{repo}/issues?state=all&per_page=100", root=root,
    ))
    untrusted: list[str] = []
    plan = _plan(
        repo, feature_path, commit, tracking, docs,
        [issue for page in pages for issue in page], branch=branch, actor=actor, untrusted=untrusted,
    )
    preview = {
        "repository": repo,
        "feature": feature_path,
        "untrusted_matches": sorted(set(untrusted)),
        "issues": [
            {"id": key, "action": "reuse" if issue.url else "create",
             "title": issue.title, "body": issue.body, "url": issue.url, "missing_tracking_links": list(issue.missing_links)}
            for key, issue in plan.items()
        ],
    }
    confirmation = hashlib.sha256(json.dumps({"preview": preview, "commit": commit, "tracking": tracking}, sort_keys=True).encode()).hexdigest()
    if apply is None:
        return {**preview, "confirmation": confirmation}
    if apply != confirmation:
        raise TrackingError("The issue plan changed. Preview it again before publishing.")
    # Verify no-clobber rename support before the first irreversible GitHub write.
    with strict_files.temporary_directory(canonical_feature, prefix=".tracking-probe-") as probe:
        strict_files.create_text(probe / "source", "")
        strict_files.move_noreplace(probe / "source", probe / "link")
    issues, previous = _publish(root, repo, path, tracking, plan, strict_files)
    return {"repository": repo, "issues": issues, "previous_tracking_map": str(previous) if previous else None}


@contextmanager
def _publication_lock(root: Path, feature: Path, files=None):
    from specify_cli._file_policy import project_files
    from specify_cli.file_helper import FileHelper

    if files is None:
        with project_files(root) as owner:
            with _publication_lock(root, feature, owner):
                yield
        return
    try:
        files.stat(feature / ".tracking-publish.lock")
    except FileNotFoundError:
        pass
    else:
        raise TrackingError("A tracking publish lock exists for this feature.")
    git_dir = Path(_run("git", "rev-parse", "--absolute-git-dir", root=root).strip())
    key = hashlib.sha256(os.fsencode(files.directory_path(feature))).hexdigest()
    name = f"speckit-tracking-{key}.lock"
    with FileHelper(git_dir) as git_files:
        try:
            git_files.create_bytes(name, b"\0", mode=0o600)
        except FileExistsError:
            pass
        with git_files.open_rewrite(name) as fd:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError) as exc:
                raise TrackingError("A tracking publish lock exists for this feature.") from exc
            yield


def run(root: Path, apply: str | None, files) -> dict:
    feature = _feature(root, files)
    with _publication_lock(root, feature, files):
        return _execute(root, feature, apply, files)
