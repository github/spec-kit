#!/usr/bin/env python3
"""Refresh the managed Spec Kit section in the coding agent's context file(s).

Python port of ``update-agent-context.sh`` / ``update-agent-context.ps1``.

Reads ``context_files`` or ``context_file``, plus ``context_markers.{start,end}``,
from the agent-context extension config:
    .specify/extensions/agent-context/agent-context-config.yml

Usage: update_agent_context.py [plan_path]

When ``plan_path`` is omitted, the script derives it from
``.specify/feature.json`` (written by /speckit-specify). Falls back to the most
recently modified ``plan.md`` found anywhere under ``specs/`` — scoped layouts
nest it as ``specs/<scope>/<feature>/plan.md`` — only when feature.json is
absent or its plan does not exist yet.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from stat import S_ISREG

DEFAULT_START = "<!-- SPECKIT START -->"
DEFAULT_END = "<!-- SPECKIT END -->"


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _get_str(obj: object, *keys: str) -> str:
    node = obj
    for key in keys:
        if isinstance(node, dict) and key in node:
            node = node[key]
        else:
            return ""
    return node if isinstance(node, str) else ""


def _collect_context_files(data: dict, project_root: str) -> list[str]:
    """Resolve the managed context files from config, mirroring the bash logic."""
    context_files: list[str] = []
    seen: set[str] = set()
    case_insensitive = sys.platform.startswith(("win32", "cygwin", "msys"))

    def add(value: object) -> None:
        if not isinstance(value, str):
            return
        candidate = value.strip()
        if not candidate:
            return
        key = candidate.casefold() if case_insensitive else candidate
        if key in seen:
            return
        context_files.append(candidate)
        seen.add(key)

    raw_files = data.get("context_files")
    if isinstance(raw_files, list):
        for value in raw_files:
            add(value)
    if not context_files:
        add(_get_str(data, "context_file"))
    if not context_files:
        # Self-seed: when the config declares no target, derive one from the
        # active integration recorded in init-options.json, mapped through the
        # bundled agent-context-defaults.json file. Independent of the Specify
        # CLI by design.
        integration_key = ""
        try:
            with open(
                f"{project_root}/.specify/init-options.json", "r", encoding="utf-8"
            ) as fh:
                opts = json.load(fh)
            if isinstance(opts, dict):
                value = opts.get("integration") or opts.get("ai") or ""
                integration_key = value if isinstance(value, str) else ""
        except Exception:
            integration_key = ""
        if integration_key:
            defaults_path = (
                f"{project_root}/.specify/extensions/agent-context/"
                "agent-context-defaults.json"
            )
            mapping = {}
            try:
                with open(defaults_path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                agents = loaded.get("agents", {}) if isinstance(loaded, dict) else {}
                mapping = agents if isinstance(agents, dict) else {}
            except Exception:
                _err(
                    "agent-context: unable to read %s; cannot self-seed the context "
                    "file. Set context_file in the extension config." % defaults_path
                )
                mapping = {}
            add(mapping.get(integration_key, "") or "")
            if not context_files:
                _err(
                    "agent-context: no default context file is known for integration "
                    "%s. Set context_file in the extension config to choose one."
                    % integration_key
                )
    return context_files


def _validate_context_file(project_root: str, context_file: str) -> str | None:
    """Return an error message when the path escapes the project root."""
    if context_file.startswith("/") or re.match(r"^[A-Za-z]:", context_file):
        return (
            "agent-context: context files must be project-relative paths; "
            f"got '{context_file}'."
        )
    if "\\" in context_file:
        return (
            "agent-context: context files must not contain backslash separators; "
            f"got '{context_file}'."
        )
    if ".." in context_file.split("/"):
        return (
            "agent-context: context files must not contain '..' path segments; "
            f"got '{context_file}'."
        )
    root = Path(project_root).resolve()
    target = (root / context_file).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return (
            "agent-context: context file path resolves outside the project root; "
            f"got '{context_file}'."
        )
    return None


def _resolve_plan_path(project_root: str) -> str:
    """Derive the plan path: feature.json first, then the mtime fallback."""
    plan_path = ""
    feature_json = Path(project_root) / ".specify" / "feature.json"
    if feature_json.is_file():
        feature_dir = ""
        try:
            with open(feature_json, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            value = data.get("feature_directory", "")
            feature_dir = value if isinstance(value, str) else ""
        except Exception:
            feature_dir = ""
        # Normalize backslashes (written by PS on Windows) before path ops.
        feature_dir = feature_dir.replace("\\", "/").rstrip("/")
        if feature_dir:
            # feature_directory may be relative or absolute (absolute paths
            # outside the project root are preserved as-is), including
            # drive-qualified paths (C:/...) written by PowerShell on Windows.
            if feature_dir.startswith("/") or re.match(r"^[A-Za-z]:/", feature_dir):
                candidate = Path(feature_dir) / "plan.md"
            else:
                candidate = Path(project_root) / feature_dir / "plan.md"
            if candidate.is_file():
                # Resolve symlinks before comparing so paths like /var/… vs
                # /private/var/… (macOS) are treated as equivalent.
                root = Path(project_root).resolve()
                resolved = candidate.resolve()
                try:
                    plan_path = resolved.relative_to(root).as_posix()
                except ValueError:
                    plan_path = resolved.as_posix()

    if not plan_path:
        root = Path(project_root).resolve()
        specs = root / "specs"

        def _resolved_rel(p: Path) -> Path | None:
            # Resolve symlinks before checking containment: relative_to() is
            # lexical and would otherwise accept a plan reached through a specs/
            # symlink that points outside the project, emitting an
            # in-project-looking path for an out-of-project file (or picking it
            # as "most recent").
            try:
                return p.resolve().relative_to(root)
            except (OSError, ValueError):
                return None

        # Recurse (rather than the old one-level specs/*/plan.md glob) so scoped
        # layouts created via SPECIFY_FEATURE_DIRECTORY, e.g.
        # specs/<scope>/<feature>/plan.md, are still discovered when
        # feature.json is absent (#3024). Mirrors the bash and PowerShell twins.
        candidates = []
        for p in specs.rglob("plan.md"):
            rel = _resolved_rel(p)
            if rel is None:
                continue
            # Follow file links without suppressing errors for contained candidates.
            try:
                mode = p.stat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            if S_ISREG(mode):
                candidates.append((p, rel))
        candidates.sort(key=lambda pr: pr[0].stat().st_mtime, reverse=True)
        if candidates:
            plan_path = candidates[0][1].as_posix()
    return plan_path


def _build_section(marker_start: str, marker_end: str, plan_path: str) -> str:
    lines = [
        marker_start,
        "For additional context about technologies to be used, project structure,",
        "shell commands, and other important information, read the current plan",
    ]
    if plan_path:
        lines.append(f"at {plan_path}")
    lines.append(marker_end)
    return "\n".join(lines) + "\n"


def ensure_mdc_frontmatter(content: str) -> str:
    """Ensure ``.mdc`` content has YAML frontmatter with ``alwaysApply: true``.

    Cursor only auto-loads ``.mdc`` rule files that carry frontmatter with
    ``alwaysApply: true``. Prepend it when missing. Otherwise parse the
    frontmatter with PyYAML and set the root ``alwaysApply`` key in place, so
    the rest of the frontmatter keeps its bytes. When PyYAML cannot parse the
    frontmatter, as with an unquoted glob such as ``globs: *.ts``, the
    ``alwaysApply`` key line at column 0 gets the value ``true``, or the key is
    appended when no such line exists. A key line inside a multi-line quoted
    value or flow collection also changes. The frontmatter stays unchanged,
    with a warning on stderr, when it holds a ``---`` or ``...`` line or more
    than one such key line, or when its first content line is indented or
    starts a sequence or a flow collection. The same applies when a key line
    has a value that is not one plain or quoted token, when the next content
    line is indented, or when an empty value comes before a sequence entry. The
    frontmatter also stays unchanged, with the warning, when it is not a
    mapping, or when the check cannot confirm the repair. The check reads a
    merge key (``<<``) as a separate key and does not expand it.
    """
    import yaml

    leading_ws = len(content) - len(content.lstrip())
    leading = content[:leading_ws]
    stripped = content[leading_ws:]

    if not stripped.startswith("---"):
        return "---\nalwaysApply: true\n---\n\n" + content

    match = re.match(
        r"^(---[ \t]*\r?\n)(.*?)(\r?\n---[ \t]*)(\r?\n|$)(.*)",
        stripped,
        re.DOTALL,
    )
    if not match:
        return "---\nalwaysApply: true\n---\n\n" + content

    opening, fm_text, closing, sep, rest = match.groups()
    newline = "\r\n" if "\r\n" in opening else "\n"
    new_key = "alwaysApply: true"
    warning = (
        "agent-context: unable to set alwaysApply: true in the .mdc "
        "frontmatter; leaving it unchanged."
    )

    try:
        root = yaml.compose(fm_text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError):
        first = re.search(r"(?m)^([ \t]*)([^ \t\r\n#])(.?)", fm_text)
        if re.search(r"(?m)^(?:---|\.\.\.)(?:\s|$)", fm_text) or (
            first
            and (
                first.group(1)
                or first.group(2) in "[{"
                or (first.group(2) == "-" and not first.group(3).strip())
            )
        ):
            print(warning, file=sys.stderr)
            return content
        lines = list(
            re.finditer(r"(?m)^([\"']?)alwaysApply\1[ \t]*:([^\r\n]*)", fm_text)
        )
        if len(lines) > 1:
            print(warning, file=sys.stderr)
            return content
        next_line = re.compile(
            r"(?:[ \t]*(?:#[^\r\n]*)?\r?\n)+([ \t]+[^ \t\r\n#]|-(?:\s|$))"
        )
        token = re.compile(
            r"[^\s\"'{}\[\],#&*!|>%@`][^\s\"'{}\[\],#]*|\"[^\"\\]*\"|'[^']*'"
        )
        pieces = []
        pos = 0
        for line in lines:
            after = line.group(2)
            body = after.lstrip(" \t")
            lead = len(after) - len(body)
            found = token.match(body)
            value = found.group(0) if found else ""
            tail = body[len(value) :].rstrip(" \t")
            follow = next_line.match(fm_text, line.end())
            if (
                tail
                and not (tail[0] == "#" and lead and not value)
                and not re.match(r"[ \t]+#", tail)
            ) or (follow and (not value or follow.group(1)[0] != "-")):
                print(warning, file=sys.stderr)
                return content
            if value == "true" and lead:
                continue
            start = line.start(2)
            pieces += [fm_text[pos:start], " true"]
            pos = start + lead + len(value) if value else start
        new_text = "".join(pieces) + fm_text[pos:]
        if not lines:
            new_text += newline + new_key
        return f"{leading}{opening}{new_text}{closing}{sep}{rest}"

    if root is None:
        if fm_text.strip():
            edits = [(len(fm_text), len(fm_text), newline + new_key)]
        else:
            edits = [(0, len(fm_text), new_key)]
    elif not isinstance(root, yaml.MappingNode):
        print(warning, file=sys.stderr)
        return content
    else:
        keys = [
            (key, value)
            for key, value in root.value
            if isinstance(key, yaml.ScalarNode)
            and key.tag != "tag:yaml.org,2002:merge"
            and key.value == "alwaysApply"
        ]
        if len({id(key) for key, _ in keys}) < len(keys):
            print(warning, file=sys.stderr)
            return content
        edits = []
        for key, value in keys:
            if (
                isinstance(value, yaml.ScalarNode)
                and value.tag == "tag:yaml.org,2002:bool"
                and value.style is None
                and value.value == "true"
            ):
                continue
            if value.start_mark.index < key.end_mark.index:
                gap = r"(?:\s|#[^\r\n]*(?=[\r\n]))*"
                alias = re.compile(gap + ":" + gap + r"(\*[^\s,\[\]{}]+)").match(
                    fm_text, key.end_mark.index
                )
                if not alias:
                    print(warning, file=sys.stderr)
                    return content
                edits.append((alias.start(1), alias.end(1), "true"))
            elif value.start_mark.index == value.end_mark.index:
                colon = fm_text.find(":", key.end_mark.index, value.start_mark.index)
                if colon == -1:
                    print(warning, file=sys.stderr)
                    return content
                edits.append((colon + 1, colon + 1, " true"))
            else:
                text = "true"
                end = value.end_mark.index
                scalar = isinstance(value, yaml.ScalarNode)
                block_scalar = scalar and value.style in ("|", ">")
                span = fm_text[value.start_mark.index : end]
                part = re.compile(
                    r"([ \t\r\n\x85\u2028\u2029]*)"
                    r"(#[^\r\n\x85\u2028\u2029]*|[!&]\S*|[|>][0-9+-]*)"
                )
                pos = 0
                while True:
                    found = part.match(span, pos)
                    if not found or (not block_scalar and found.group(2)[0] in "|>"):
                        break
                    pos = found.end()
                    if found.group(2)[0] == "#":
                        text += found.group(0)
                    elif found.group(2)[0] in "|>":
                        break
                if block_scalar:
                    if not found:
                        print(warning, file=sys.stderr)
                        return content
                    comment = re.compile(r"[ \t]+#[^\r\n]*").match(span, pos)
                    if comment:
                        text += comment.group(0)
                    text += span[len(span.rstrip("\r\n")) :]
                elif not scalar and not value.flow_style:
                    start = value.start_mark.index
                    last = start
                    for token in yaml.scan(fm_text, Loader=yaml.SafeLoader):
                        if token.start_mark.index >= end:
                            break
                        if (
                            not isinstance(token, yaml.BlockEndToken)
                            and token.start_mark.index >= start
                            and token.end_mark.index <= end
                        ):
                            last = max(last, token.end_mark.index)
                    if last > start:
                        end = len(fm_text[:last].rstrip("\r\n"))
                if (
                    root.flow_style
                    and text != "true"
                    and not re.match(r"[ \t]*[\r\n]", fm_text[end:])
                ):
                    text += newline
                edits.append((value.start_mark.index, end, text))
        if keys and not edits:
            return content
        if not keys and root.flow_style:
            brace = next(
                token
                for token in yaml.scan(fm_text, Loader=yaml.SafeLoader)
                if isinstance(token, yaml.FlowMappingStartToken)
            ).end_mark.index
            text = new_key
            if root.value:
                text += "," if fm_text[brace : brace + 1].isspace() else ", "
            elif fm_text[brace : brace + 1] == "#":
                text += " "
            edits.append((brace, brace, text))
        elif not keys:
            start = next(
                token
                for token in yaml.scan(fm_text, Loader=yaml.SafeLoader)
                if isinstance(token, yaml.BlockMappingStartToken)
            )
            indent = " " * start.start_mark.column
            edits.append((len(fm_text), len(fm_text), newline + indent + new_key))

    new_text = fm_text
    for start, end, text in sorted(edits, reverse=True):
        new_text = new_text[:start] + text + new_text[end:]

    def same(a, b, seen):
        if a is b or (id(a), id(b)) in seen:
            return True
        if type(a) is not type(b):
            return False
        if isinstance(a, dict):
            seen.add((id(a), id(b)))
            return a.keys() == b.keys() and all(same(a[k], b[k], seen) for k in a)
        if isinstance(a, (list, tuple)):
            seen.add((id(a), id(b)))
            return len(a) == len(b) and all(same(x, y, seen) for x, y in zip(a, b))
        return a == b

    class NoMergeLoader(yaml.SafeLoader):
        def flatten_mapping(self, node):
            for key, _ in node.value:
                if key.tag == "tag:yaml.org,2002:merge":
                    key.tag = "!speckit-merge-key"
                elif key.tag == "tag:yaml.org,2002:value":
                    key.tag = "tag:yaml.org,2002:str"

    NoMergeLoader.add_constructor(
        "!speckit-merge-key",
        lambda loader, node: ("<<", loader.construct_scalar(node)),
    )

    try:
        before = yaml.load(fm_text + newline, Loader=NoMergeLoader) or {}
        after = yaml.load(new_text + newline, Loader=NoMergeLoader)
        repaired = (
            isinstance(after, dict)
            and after.get("alwaysApply") is True
            and same(
                {k: v for k, v in after.items() if k != "alwaysApply"},
                {k: v for k, v in before.items() if k != "alwaysApply"},
                set(),
            )
        )
    except Exception:
        repaired = False
    if not repaired:
        print(warning, file=sys.stderr)
        return content

    return f"{leading}{opening}{new_text}{closing}{sep}{rest}"


def _upsert_section(
    ctx_path: str, marker_start: str, marker_end: str, section: str
) -> None:
    """Insert or replace the managed section, then normalize and write."""
    if os.path.exists(ctx_path):
        with open(ctx_path, "r", encoding="utf-8-sig") as fh:
            content = fh.read()
        s = content.find(marker_start)
        e = content.find(marker_end, s if s != -1 else 0)
        if s != -1 and e != -1 and e > s:
            end_of_marker = e + len(marker_end)
            if end_of_marker < len(content) and content[end_of_marker] == "\r":
                end_of_marker += 1
            if end_of_marker < len(content) and content[end_of_marker] == "\n":
                end_of_marker += 1
            new_content = content[:s] + section + content[end_of_marker:]
        elif s != -1:
            new_content = content[:s] + section
        elif e != -1:
            end_of_marker = e + len(marker_end)
            if end_of_marker < len(content) and content[end_of_marker] == "\r":
                end_of_marker += 1
            if end_of_marker < len(content) and content[end_of_marker] == "\n":
                end_of_marker += 1
            new_content = section + content[end_of_marker:]
        else:
            if content and not content.endswith("\n"):
                content += "\n"
            new_content = (content + "\n" + section) if content else section
    else:
        new_content = section

    new_content = new_content.replace("\r\n", "\n").replace("\r", "\n")
    if ctx_path.casefold().endswith(".mdc"):
        new_content = ensure_mdc_frontmatter(new_content)
    with open(ctx_path, "wb") as fh:
        fh.write(new_content.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    project_root = os.getcwd()
    ext_config = (
        f"{project_root}/.specify/extensions/agent-context/agent-context-config.yml"
    )

    if not os.path.isfile(ext_config):
        _err(f"agent-context: {ext_config} not found; nothing to do.")
        return 0

    try:
        import yaml
    except ImportError:
        _err(
            "agent-context: PyYAML is required to parse extension config but is "
            "not available in the current Python environment.\n"
            "  To resolve: pip install pyyaml (or install it into the environment "
            "used by python3).\n"
            "  Context file will not be updated until PyYAML is importable."
        )
        _err("agent-context: skipping update (see above for details).")
        return 0

    try:
        with open(ext_config, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception as exc:
        _err(
            f"agent-context: unable to parse {ext_config} ({exc}); "
            "cannot update context."
        )
        _err("agent-context: skipping update (see above for details).")
        return 0
    if not isinstance(data, dict):
        data = {}

    context_files = _collect_context_files(data, project_root)
    if not context_files:
        _err(
            "agent-context: context_files/context_file not set in extension config; "
            "nothing to do."
        )
        return 0

    for context_file in context_files:
        error = _validate_context_file(project_root, context_file)
        if error:
            _err(error)
            return 1

    marker_start = _get_str(data, "context_markers", "start") or DEFAULT_START
    marker_end = _get_str(data, "context_markers", "end") or DEFAULT_END

    plan_path = args[0] if args else ""
    if not plan_path:
        plan_path = _resolve_plan_path(project_root)

    section = _build_section(marker_start, marker_end, plan_path)

    for context_file in context_files:
        ctx_path = os.path.join(project_root, context_file)
        os.makedirs(os.path.dirname(ctx_path) or ".", exist_ok=True)
        _upsert_section(ctx_path, marker_start, marker_end, section)
        print(f"agent-context: updated {context_file}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
