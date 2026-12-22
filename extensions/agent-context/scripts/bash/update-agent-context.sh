#!/usr/bin/env bash
# update-agent-context.sh
#
# Refresh the managed Spec Kit section in the coding agent's context file(s)
# (e.g. CLAUDE.md, .github/copilot-instructions.md, AGENTS.md).
#
# Reads `context_files` or `context_file`, plus `context_markers.{start,end}`, from the
# agent-context extension config:
#   .specify/extensions/agent-context/agent-context-config.yml
#
# Usage: update-agent-context.sh [plan_path]
#
# When `plan_path` is omitted, the script derives it from `.specify/feature.json`
# (written by /speckit-specify). Falls back to the most recently modified
# `specs/**/plan.md` only when feature.json is absent or its plan does not exist yet.

set -euo pipefail

PROJECT_ROOT="$(pwd)"
EXT_CONFIG="$PROJECT_ROOT/.specify/extensions/agent-context/agent-context-config.yml"
DEFAULT_START="<!-- SPECKIT START -->"
DEFAULT_END="<!-- SPECKIT END -->"

if [[ ! -f "$EXT_CONFIG" ]]; then
  echo "agent-context: $EXT_CONFIG not found; nothing to do." >&2
  exit 0
fi

# Locate a Python 3 interpreter with PyYAML available.
_python=""
_python_candidates=()
[[ -n "${SPECKIT_PYTHON:-}" ]] && _python_candidates+=("$SPECKIT_PYTHON")
_python_candidates+=("python3" "python")
for _candidate in "${_python_candidates[@]}"; do
  if command -v "$_candidate" >/dev/null 2>&1 \
    && "$_candidate" - <<'PY' >/dev/null 2>&1
import sys
try:
    import yaml  # noqa: F401
except ImportError:
    sys.exit(1)
sys.exit(0 if sys.version_info[0] == 3 else 1)
PY
  then
    _python="$_candidate"
    break
  fi
done
unset _candidate _python_candidates

if [[ -z "$_python" ]]; then
  echo "agent-context: Python 3 with PyYAML not found on PATH; skipping update." >&2
  echo "  To resolve: pip install pyyaml (or install it into the environment used by python3)." >&2
  exit 0
fi
_case_insensitive_context_files=0
case "$(uname -s 2>/dev/null || true)" in
  MINGW*|MSYS*|CYGWIN*) _case_insensitive_context_files=1 ;;
esac

# Parse extension config once; emit context files as JSON, followed by marker strings.
#
# NOTE (bash 3.2 / macOS portability): the embedded Python heredocs below run
# inside $(...) command substitution. bash 3.2 (the system /bin/bash on macOS)
# mis-parses a single-quote/apostrophe in a heredoc body nested in $(...),
# failing with "unexpected EOF while looking for matching `''". Keep these
# $(...)-nested heredoc bodies free of apostrophes (use double quotes in Python
# string literals and avoid contractions in comments).
if ! _raw_opts="$("$_python" - "$EXT_CONFIG" "$_case_insensitive_context_files" "$PROJECT_ROOT" <<'PY'
import json
import sys
try:
    import yaml
except ImportError:
    print(
        "agent-context: PyYAML is required to parse extension config but is not available "
        "in the current Python environment.\n"
        "  To resolve: pip install pyyaml (or install it into the environment used by python3).\n"
        "  Context file will not be updated until PyYAML is importable.",
        file=sys.stderr,
    )
    sys.exit(2)
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
except Exception as exc:
    print(
        f"agent-context: unable to parse {sys.argv[1]} ({exc}); cannot update context.",
        file=sys.stderr,
    )
    sys.exit(2)
if not isinstance(data, dict):
    data = {}
def get_str(obj, *keys):
    node = obj
    for k in keys:
        if isinstance(node, dict) and k in node:
            node = node[k]
        else:
            return ""
    return node if isinstance(node, str) else ""
context_files = []
seen_context_files = set()
case_insensitive = sys.argv[2] == "1" or sys.platform.startswith(("win32", "cygwin"))
def add_context_file(value):
    if not isinstance(value, str):
        return
    candidate = value.strip()
    if not candidate:
        return
    key = candidate.casefold() if case_insensitive else candidate
    if key in seen_context_files:
        return
    context_files.append(candidate)
    seen_context_files.add(key)
raw_files = data.get("context_files")
if isinstance(raw_files, list):
    for value in raw_files:
        add_context_file(value)
if not context_files:
    add_context_file(get_str(data, "context_file"))
if not context_files:
    # Self-seed: the agent-context extension manages its own lifecycle, so when
    # its config declares no target, it derives one from the active integration
    # recorded in init-options.json, mapped through the bundled
    # agent-context-defaults.json file. This is independent of the Specify CLI
    # by design; nothing here imports specify_cli.
    project_root = sys.argv[3] if len(sys.argv) > 3 else "."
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
            print(
                "agent-context: unable to read %s; cannot self-seed the context "
                "file. Set context_file in the extension config." % defaults_path,
                file=sys.stderr,
            )
            mapping = {}
        add_context_file(mapping.get(integration_key, "") or "")
        if not context_files:
            print(
                "agent-context: no default context file is known for integration "
                "%s. Set context_file in the extension config to choose one."
                % integration_key,
                file=sys.stderr,
            )
print(json.dumps(context_files))
print(get_str(data, "context_markers", "start"))
print(get_str(data, "context_markers", "end"))
PY
)"; then
  echo "agent-context: skipping update (see above for details)." >&2
  exit 0
fi

_opts_lines=()
while IFS= read -r _line || [[ -n "$_line" ]]; do
  _opts_lines+=("$_line")
done < <(printf '%s\n' "$_raw_opts")
if (( ${#_opts_lines[@]} < 1 )); then
  echo "agent-context: malformed config parser output; expected at least the context_files line, got ${#_opts_lines[@]}; skipping update." >&2
  exit 0
fi
# The marker lines may be absent: the $(...) capture above strips trailing
# newlines, so blank markers (the config omitting context_markers and relying on
# defaults) collapse the 3-line output to fewer lines. Default them to empty here
# and let the DEFAULT_START/END substitution below fill them in, matching the
# Python and PowerShell ports.
CONTEXT_FILES_JSON="${_opts_lines[0]}"
MARKER_START="${_opts_lines[1]:-}"
MARKER_END="${_opts_lines[2]:-}"

if ! _context_files_raw="$("$_python" - "$CONTEXT_FILES_JSON" <<'PY'
import json
import sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    data = []
if not isinstance(data, list):
    data = []
for value in data:
    if isinstance(value, str) and value:
        print(value)
PY
)"; then
  echo "agent-context: malformed context_files parser output; skipping update." >&2
  exit 0
fi

CONTEXT_FILES=()
while IFS= read -r _line || [[ -n "$_line" ]]; do
  [[ -n "$_line" ]] && CONTEXT_FILES+=("$_line")
done < <(printf '%s\n' "$_context_files_raw")

if (( ${#CONTEXT_FILES[@]} == 0 )); then
  echo "agent-context: context_files/context_file not set in extension config; nothing to do." >&2
  exit 0
fi

for CONTEXT_FILE in "${CONTEXT_FILES[@]}"; do
  # Reject absolute paths, backslash separators, and '..' path segments in context files
  if [[ "$CONTEXT_FILE" == /* ]] || [[ "$CONTEXT_FILE" =~ ^[A-Za-z]: ]]; then
    echo "agent-context: context files must be project-relative paths; got '$CONTEXT_FILE'." >&2
    exit 1
  fi
  if [[ "$CONTEXT_FILE" == *\\* ]]; then
    echo "agent-context: context files must not contain backslash separators; got '$CONTEXT_FILE'." >&2
    exit 1
  fi
  IFS='/' read -ra _cf_parts <<< "$CONTEXT_FILE"
  for _seg in "${_cf_parts[@]}"; do
    if [[ "$_seg" == ".." ]]; then
      echo "agent-context: context files must not contain '..' path segments; got '$CONTEXT_FILE'." >&2
      exit 1
    fi
  done
  if ! "$_python" - "$PROJECT_ROOT" "$CONTEXT_FILE" <<'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
target = (root / sys.argv[2]).resolve(strict=False)
try:
    target.relative_to(root)
except ValueError:
    sys.exit(1)
PY
  then
    echo "agent-context: context file path resolves outside the project root; got '$CONTEXT_FILE'." >&2
    exit 1
  fi
done
unset _cf_parts _seg

[[ -z "$MARKER_START" ]] && MARKER_START="$DEFAULT_START"
[[ -z "$MARKER_END"   ]] && MARKER_END="$DEFAULT_END"

PLAN_PATH="${1:-}"
if [[ -z "$PLAN_PATH" ]]; then
  # Prefer .specify/feature.json (written by /speckit-specify) over mtime heuristic.
  _feature_json="$PROJECT_ROOT/.specify/feature.json"
  if [[ -f "$_feature_json" ]]; then
    _feature_dir="$("$_python" - "$_feature_json" <<'PY'
import sys, json
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        d = json.load(fh)
    val = d.get("feature_directory", "")
    print(val if isinstance(val, str) else "")
except Exception:
    print("")
PY
)"
    # Normalize backslashes (written by PS on Windows) to forward slashes before path ops.
    _feature_dir="$(printf '%s' "$_feature_dir" | tr '\\' '/')"
    _feature_dir="${_feature_dir%/}"
    if [[ -n "$_feature_dir" ]]; then
      # feature_directory may be relative or absolute (absolute paths outside PROJECT_ROOT
      # are preserved as-is by _persist_feature_json in common.sh).
      # Also match drive-qualified paths (C:/...) written by PowerShell on Windows.
      if [[ "$_feature_dir" == /* ]] || [[ "$_feature_dir" =~ ^[A-Za-z]:/ ]]; then
        _candidate="$_feature_dir/plan.md"
      else
        _candidate="$PROJECT_ROOT/$_feature_dir/plan.md"
      fi
      if [[ -f "$_candidate" ]]; then
        # Resolve symlinks before comparing so paths like /var/… vs /private/var/…
        # (macOS) are treated as equivalent. Mirrors the mtime-fallback approach.
        PLAN_PATH="$("$_python" - "$PROJECT_ROOT" "$_candidate" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
cand = Path(sys.argv[2]).resolve()
try:
    print(cand.relative_to(root).as_posix())
except ValueError:
    # Outside project root: emit the resolved path in POSIX form.
    # as_posix() converts backslashes correctly on native Windows Python.
    print(cand.as_posix())
PY
)"
      fi
    fi
  fi

  # Fall back to mtime only when feature.json is absent or its plan does not exist yet.
  # Python emits a project-relative POSIX path directly to avoid bash prefix-strip
  # issues with backslash paths on Windows (Git bash / MSYS2).
  if [[ -z "$PLAN_PATH" ]]; then
    _plan_rel="$("$_python" - "$PROJECT_ROOT" <<'PY'
import sys
from pathlib import Path
from stat import S_ISREG
root = Path(sys.argv[1]).resolve()
specs = root / "specs"

def _resolved_rel(p):
    # Resolve symlinks before checking containment: relative_to() is lexical
    # and would otherwise accept a plan reached through a specs/ symlink that
    # points outside the project, emitting an in-project-looking path for an
    # out-of-project file (or picking it as "most recent").
    try:
        return p.resolve().relative_to(root)
    except (OSError, ValueError):
        return None

# Recurse (rather than the old one-level specs/*/plan.md glob) so scoped layouts
# created via SPECIFY_FEATURE_DIRECTORY, e.g. specs/<scope>/<feature>/plan.md,
# are still discovered when feature.json is absent (#3024).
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
    print(candidates[0][1].as_posix())
else:
    print("")
PY
)"
    if [[ -n "$_plan_rel" ]]; then
      PLAN_PATH="$_plan_rel"
    fi
  fi
fi

# Build the managed section
TMP_SECTION="$(mktemp)"
trap 'rm -f "$TMP_SECTION"' EXIT
{
  echo "$MARKER_START"
  echo "For additional context about technologies to be used, project structure,"
  echo "shell commands, and other important information, read the current plan"
  if [[ -n "$PLAN_PATH" ]]; then
    echo "at $PLAN_PATH"
  fi
  echo "$MARKER_END"
} > "$TMP_SECTION"

for CONTEXT_FILE in "${CONTEXT_FILES[@]}"; do
  CTX_PATH="$PROJECT_ROOT/$CONTEXT_FILE"
  mkdir -p "$(dirname "$CTX_PATH")"

  "$_python" - "$CTX_PATH" "$MARKER_START" "$MARKER_END" "$TMP_SECTION" <<'PY'
import os
import re
import sys

ctx_path, start, end, section_path = sys.argv[1:5]
with open(section_path, "r", encoding="utf-8") as fh:
    section = fh.read().rstrip("\n") + "\n"


def ensure_mdc_frontmatter(content):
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


if os.path.exists(ctx_path):
    with open(ctx_path, "r", encoding="utf-8-sig") as fh:
        content = fh.read()
    s = content.find(start)
    e = content.find(end, s if s != -1 else 0)
    if s != -1 and e != -1 and e > s:
        end_of_marker = e + len(end)
        if end_of_marker < len(content) and content[end_of_marker] == "\r":
            end_of_marker += 1
        if end_of_marker < len(content) and content[end_of_marker] == "\n":
            end_of_marker += 1
        new_content = content[:s] + section + content[end_of_marker:]
    elif s != -1:
        new_content = content[:s] + section
    elif e != -1:
        end_of_marker = e + len(end)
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
PY

  echo "agent-context: updated $CONTEXT_FILE"
done
