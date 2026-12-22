"""Junie integration (JetBrains)."""

from ..base import MarkdownIntegration
from ..manifest import IntegrationManifest


import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

# Note injected into hook sections so Junie maps dot-notation command
# names (from extensions.yml) to the hyphenated slash commands it uses.
_HOOK_COMMAND_NOTE = (
    "- When constructing slash commands from hook command names, "
    "replace dots (`.`) with hyphens (`-`). "
    "For example, `speckit.git.commit` → `/speckit-git-commit`.\n"
)


def format_junie_command_name(cmd_name: str) -> str:
    """Convert command name to Junie-compatible hyphenated format.

    Junie does not allow dots inside of slash-commands.
    This function converts dot-notation command names to hyphenated format.

    The function is idempotent: already-formatted names are returned unchanged.

    Examples:
        >>> format_junie_command_name("plan")
        'speckit-plan'
        >>> format_junie_command_name("speckit.plan")
        'speckit-plan'
        >>> format_junie_command_name("speckit.git.commit")
        'speckit-git-commit'

    Args:
        cmd_name: Command name in dot notation (speckit.foo.bar),
                  hyphenated format (speckit-foo-bar), or plain name (foo)

    Returns:
        Hyphenated command name with 'speckit-' prefix
    """
    cmd_name = cmd_name.replace(".", "-")

    if not cmd_name.startswith("speckit-"):
        cmd_name = f"speckit-{cmd_name}"

    return cmd_name


# Dotted ``speckit.*`` references in extension and preset command content.
_SPECKIT_REWRITE_REF = re.compile(
    r"(?<![A-Za-z0-9_])(_{0,3})(speckit\.[A-Za-z0-9-_]+(?:\.[A-Za-z0-9-_]+)*)\b"
)


def _is_path_char(ch: str) -> bool:
    """Whether *ch* can end the directory part of a path before a separator."""
    return ch.isalnum() or ch in "._-~/\\}$+#@&"


_SEGMENT_CHARS = frozenset("._-~+@$%#&")
_SEP_LEADING_BOUNDARY = frozenset(' \t\r\n"\'`([<{')
# Top-level YAML frontmatter sections that hold command/script file invocations
# rather than user-facing prose or command descriptions.
_PRESERVED_FRONTMATTER_KEYS = frozenset({"scripts", "agent_scripts"})


def _is_segment_char(ch: str) -> bool:
    """Whether *ch* can appear inside an unquoted filename or directory segment."""
    return ch.isalnum() or ch in _SEGMENT_CHARS


def _is_glob_component_before_separator(text: str, sep: int) -> bool:
    """Whether a ``*``/``?`` immediately before *sep* is a glob directory."""
    if sep < 1 or text[sep - 1] not in "*?":
        return False
    before_glob = sep - 1
    while before_glob >= 0 and text[before_glob] in "*?":
        before_glob -= 1
    return before_glob >= 0 and (
        _is_path_char(text[before_glob]) or text[before_glob] in "/\\"
    )


def _is_drive_prefix(text: str, sep: int) -> bool:
    """Whether a Windows drive (``C:``) ends right before the separator at *sep*.

    The drive letter must stand alone, so ``C:\\speckit.foo.md`` and
    ``C:/speckit.foo.md`` count as root-level paths while ``ab:/speckit.foo.md``
    does not.
    """
    return (
        sep >= 2
        and text[sep - 1] == ":"
        and text[sep - 2].isascii()
        and text[sep - 2].isalpha()
        and (sep == 2 or not _is_path_char(text[sep - 3]))
    )


def _is_valid_env_var_end(text: str, seg_start: int, seg_end: int) -> bool:
    """Whether ``text[seg_start:seg_end]`` ends with a ``%VAR%`` directory token."""
    if seg_end - seg_start < 3 or text[seg_end - 1] != "%":
        return False
    pct_open = text.rfind("%", seg_start, seg_end - 1)
    if pct_open < 0 or seg_end - pct_open < 3:
        return False
    first = text[pct_open + 1]
    if not (first.isascii() and (first.isalpha() or first == "_")):
        return False
    return all(
        c.isascii() and (c.isalnum() or c in "_()")
        for c in text[pct_open + 2 : seg_end - 1]
    )


def _find_closing_quote(line: str, open_idx: int, limit: int) -> int:
    """Return the index of the matching closing quote for ``line[open_idx]`` before *limit*, else ``-1``."""
    quote = line[open_idx]
    j = open_idx + 1
    while j < limit:
        if line[j] == quote and (quote == "'" or not _is_escaped(line, j)):
            return j
        j += 1
    return -1


def _find_inline_bracket_end(line: str, open_idx: int) -> int:
    """Return the closing bracket index for a single-line non-path bracket group."""
    open_ch = line[open_idx]
    closer = ")" if open_ch == "(" else "]"
    n = len(line)
    if (
        open_ch == "("
        and open_idx >= 1
        and line[open_idx - 1] == "]"
        and not _is_escaped(line, open_idx - 1)
    ):
        return -1
    idx = open_idx + 1
    while idx < n:
        ch = line[idx]
        if ch == closer:
            return idx if idx > open_idx + 1 else -1
        if ch in "/\\" or ch == open_ch:
            return -1
        idx += 1
    return -1


def _has_matching_emphasis_close(line: str, anchor_idx: int, run_len: int) -> bool:
    """Whether ``line`` closes an underscore emphasis span before another opener."""
    delim = "_" * run_len
    n = len(line)
    pos = anchor_idx + 1
    while pos < n:
        idx = line.find(delim, pos)
        if idx < 0:
            return False
        after = idx + run_len
        if (idx > 0 and line[idx - 1] == "_") or (after < n and line[after] == "_"):
            while after < n and line[after] == "_":
                after += 1
            pos = after
            continue
        prev_ch = line[idx - 1] if idx > 0 else " "
        next_ch = line[after] if after < n else " "
        if (
            idx > anchor_idx + 1
            and not prev_ch.isspace()
            and (after == n or (not next_ch.isalnum() and next_ch != "_"))
        ):
            return True
        if (
            (
                idx == 0
                or prev_ch.isspace()
                or prev_ch in _SEP_LEADING_BOUNDARY
                or (
                    not prev_ch.isalnum()
                    and prev_ch not in "/\\_"
                    and next_ch.isalnum()
                )
            )
            and after < n
            and not next_ch.isspace()
        ):
            return False
        pos = after
    return False


def _is_emphasis_underline_before_slash(line: str, slash_idx: int) -> bool:
    """Whether underscores right before *slash_idx* open Markdown emphasis around ``/speckit.*``."""
    if slash_idx < 1 or line[slash_idx] != "/" or line[slash_idx - 1] != "_":
        return False
    run_start = slash_idx - 1
    while run_start > 0 and line[run_start - 1] == "_":
        run_start -= 1
    run_len = slash_idx - run_start
    if run_len > 3:
        return False
    if run_start > 0 and (
        line[run_start - 1].isalnum() or line[run_start - 1] in "/\\_"
    ):
        return False
    if not line.startswith("speckit.", slash_idx + 1):
        return False
    return _has_matching_emphasis_close(line, slash_idx, run_len)


def _rewrite_segment(
    segment: str, line: str | None = None, seg_start: int = 0
) -> str:
    """Hyphenate ``speckit.*`` matches inside one unprotected segment."""
    if "speckit." not in segment:
        return segment
    full_line = segment if line is None else line

    def repl(m: re.Match[str]) -> str:
        lead = m.group(1)
        ref = m.group(2)
        abs_start = seg_start + m.start(1)
        if lead:
            if abs_start > 0 and (
                full_line[abs_start - 1].isalnum()
                or full_line[abs_start - 1] in "/\\_"
            ):
                return m.group(0)
            if not _has_matching_emphasis_close(
                full_line, abs_start + len(lead) - 1, len(lead)
            ):
                return m.group(0)
        elif abs_start > 0 and (
            full_line[abs_start - 1].isalnum() or full_line[abs_start - 1] == "_"
        ):
            return m.group(0)
        return f"{lead}{ref.replace('.', '-')}"

    return _SPECKIT_REWRITE_REF.sub(repl, segment)


def _is_escaped(line: str, idx: int) -> bool:
    """Whether ``line[idx]`` is preceded by an odd number of backslashes."""
    bs = 0
    j = idx - 1
    while j >= 0 and line[j] == "\\":
        bs += 1
        j -= 1
    return (bs % 2) == 1


def _has_ref_link_prefix(line: str) -> bool:
    """Whether ``line`` begins with optional Markdown containers and <=3 spaces before ``[``."""
    n = len(line)
    p = 0
    while p < n:
        spaces = 0
        while p < n and spaces < 3 and line[p] == " ":
            p += 1
            spaces += 1
        if p >= n:
            return False
        ch = line[p]
        if ch == ">":
            p += 1
            if p < n and line[p] in " \t":
                p += 1
            continue
        if ch in "-*+" and p + 1 < n and line[p + 1] in " \t":
            p += 2
            continue
        if ch.isascii() and ch.isdigit():
            q = p
            while q < n and q - p < 9 and line[q].isascii() and line[q].isdigit():
                q += 1
            if q < n and line[q] in ".)" and q + 1 < n and line[q + 1] in " \t":
                p = q + 2
                continue
        return ch == "["
    return False


_MARKDOWN_CONTINUATION_PREFIX = re.compile(r"[ \t]*(?:>[ \t]*)*")


class _MarkdownLinkContinuation(NamedTuple):
    """Valid ways for a following nonblank line to finish an inline link."""

    closes_link: bool = False
    closes_destination: bool = False
    closes_titles: frozenset[str] = frozenset()


def _markdown_title_closes(
    line: str, start: int, opener: str, following: _MarkdownLinkContinuation
) -> bool:
    """Check a title suffix using the already-scanned following lines."""
    closer = ")" if opener == "(" else opener
    n = len(line)
    while start < n:
        ch = line[start]
        if ch == "\\":
            start += 2
            continue
        if ch == closer:
            start += 1
            while start < n and line[start] in " \t":
                start += 1
            return line.startswith(")", start) or (
                (start == n or line[start] in "\r\n") and following.closes_link
            )
        if opener == "(" and ch == "(":
            return False
        start += 1
    return opener in following.closes_titles


def _markdown_link_continuation(
    line: str, following: _MarkdownLinkContinuation
) -> _MarkdownLinkContinuation:
    start = _MARKDOWN_CONTINUATION_PREFIX.match(line).end()
    # Blank lines end the paragraph and cannot occur inside a link title.
    if start == len(line) or line[start] in "\r\n":
        return _MarkdownLinkContinuation()
    closes_link = line[start] == ")"
    closes_destination = closes_link or (
        line[start] in "\"'(" and _markdown_title_closes(line, start + 1, line[start], following)
    )
    closes_titles = frozenset(
        opener for opener in "\"'(" if _markdown_title_closes(line, start, opener, following)
    )
    return _MarkdownLinkContinuation(closes_link, closes_destination, closes_titles)


def _find_markdown_angle_link_dest_end(
    line: str,
    lt_idx: int,
    has_ref_prefix: bool,
    *,
    continuation: str = "",
    following: _MarkdownLinkContinuation = _MarkdownLinkContinuation(),
) -> int:
    """Return closing ``>`` index for a Markdown ``<...>`` directory path destination, else ``-1``."""
    n = len(line)
    if lt_idx < 0 or line[lt_idx] != "<":
        return -1

    k = lt_idx - 1
    while k >= 0 and line[k] in " \t":
        k -= 1
    if continuation:
        is_inline = continuation == "("
    elif k >= 1 and line[k] == "(" and line[k - 1] == "]" and not _is_escaped(line, k - 1):
        is_inline = True
    elif (
        k >= 2
        and line[k] == ":"
        and line[k - 1] == "]"
        and not _is_escaped(line, k - 1)
        and has_ref_prefix
    ):
        is_inline = False
    else:
        return -1

    j = lt_idx + 1
    has_dir_sep = False
    while j < n:
        ch = line[j]
        if ch == "\\" and j + 1 < n and line[j + 1] in "<>":
            j += 2
            continue
        if ch in "<\r\n":
            return -1
        if ch == ">":
            break
        if ch == "\\" or (ch == "/" and j > lt_idx + 1):
            has_dir_sep = True
        j += 1
    if j >= n or line[j] != ">" or j == lt_idx + 1 or (line[lt_idx + 1] == "/" and not has_dir_sep):
        return -1

    tail = j + 1
    while tail < n and line[tail] in " \t":
        tail += 1
    if is_inline:
        if tail == n or line[tail] in "\r\n":
            return j if following.closes_destination else -1
        if line[tail] == ")" or (
            line[tail] in "\"'(" and _markdown_title_closes(line, tail + 1, line[tail], following)
        ):
            return j
        return -1
    if tail == n or line[tail] in "\r\n\"'(":
        return j
    return -1


def _is_bare_markdown_link_dest(
    line: str,
    seg_start: int,
    seg_end: int,
    has_ref_prefix: bool,
    *,
    continuation: str = "",
    following: _MarkdownLinkContinuation = _MarkdownLinkContinuation(),
) -> bool:
    """Whether ``line[seg_start:seg_end]`` is a bare Markdown link destination."""
    n = len(line)
    if continuation:
        is_inline = continuation == "("
    else:
        k = seg_start - 1
        while k >= 0 and line[k] in " \t":
            k -= 1
        if k >= 1 and line[k] == "(" and line[k - 1] == "]" and not _is_escaped(line, k - 1):
            is_inline = True
        elif (
            k >= 2
            and line[k] == ":"
            and line[k - 1] == "]"
            and not _is_escaped(line, k - 1)
            and has_ref_prefix
        ):
            is_inline = False
        else:
            return False

    tail = seg_end
    while tail < n and line[tail] in " \t":
        tail += 1
    if is_inline:
        if tail == n or line[tail] in "\r\n":
            return following.closes_destination
        return line[tail] == ")" or (
            line[tail] in "\"'(" and _markdown_title_closes(line, tail + 1, line[tail], following)
        )
    return tail == n or line[tail] in "\r\n\"'("


def _hyphenate_line(
    line: str,
    previous_line: str = "",
    following: _MarkdownLinkContinuation = _MarkdownLinkContinuation(),
) -> str:
    """Normalize dotted refs on one line using Markdown destination context."""
    if "speckit." not in line:
        return line

    n = len(line)
    i = 0
    out: list[str] | None = None
    last_emitted = 0

    last_sep = -1
    last_sep_is_dir = False
    last_sep_explicit = False
    since_sep_valid = True
    since_sep_len = 0
    between_starts_speckit = False
    last_closed_bracket_end = -1
    last_closed_bracket_has_space = False
    last_closed_bracket_has_prefix = False
    last_env_var_end = -1
    last_closed_escaped_space_end = -1
    last_closed_quote_end = -1
    double_close = -1
    single_close = -1
    no_double_before = -1
    no_single_before = -1
    ref_link_prefix: bool | None = None
    continued_dest = -1
    continuation = ""
    start = _MARKDOWN_CONTINUATION_PREFIX.match(line).end()
    if start < n:
        previous = previous_line.rstrip(" \t\r\n")
        if (
            previous.endswith(("](", "]:"))
            and not _is_escaped(previous, len(previous) - 2)
            and (previous.endswith("](") or _has_ref_link_prefix(previous))
        ):
            continued_dest = start
            continuation = previous[-1]

    def emit_replacement(start: int, end: int, replacement: str) -> None:
        nonlocal out, last_emitted
        if out is None:
            out = []
        if start > last_emitted:
            out.append(line[last_emitted:start])
        out.append(replacement)
        last_emitted = end

    while i < n:
        ch = line[i]

        if ch == "<":
            if ref_link_prefix is None:
                ref_link_prefix = _has_ref_link_prefix(line)
            angle_end = _find_markdown_angle_link_dest_end(
                line,
                i,
                ref_link_prefix,
                continuation=continuation if i == continued_dest else "",
                following=following,
            )
            if angle_end >= 0:
                last_sep = -1
                last_sep_is_dir = False
                last_sep_explicit = False
                since_sep_valid = False
                since_sep_len = 0
                between_starts_speckit = False
                last_closed_bracket_end = -1
                last_env_var_end = -1
                last_closed_escaped_space_end = -1
                last_closed_quote_end = -1
                if double_close <= angle_end:
                    double_close = -1
                if single_close <= angle_end:
                    single_close = -1
                i = angle_end + 1
                continue

        if (ch == '"' and not _is_escaped(line, i)) or ch == "'":
            is_double = ch == '"'
            active_close = double_close if is_double else single_close
            if i == active_close:
                if is_double:
                    double_close = -1
                else:
                    single_close = -1
                since_sep_valid = False
                last_closed_bracket_end = -1
                last_env_var_end = -1
                last_closed_escaped_space_end = -1
                last_closed_quote_end = -1
                i += 1
                continue
            no_before = no_double_before if is_double else no_single_before
            can_open = active_close < 0 and i >= no_before and (
                is_double or i == 0 or not line[i - 1].isalnum()
            )
            if can_open:
                other_close = single_close if is_double else double_close
                limit = other_close if other_close > i else n
                q_end = _find_closing_quote(line, i, limit)
                if q_end < 0:
                    if is_double:
                        no_double_before = limit
                    else:
                        no_single_before = limit
                else:
                    is_non_empty = q_end > i + 1 and not line[i + 1 : q_end].isspace()
                    ends_with_dir_sep = (
                        is_non_empty
                        and q_end > i + 2
                        and line[q_end - 1] in "/\\"
                        and q_end + 1 < n
                        and (
                            _is_segment_char(line[q_end + 1])
                            or line[q_end + 1] in "\"'([\\"
                        )
                    )
                    if is_non_empty and (
                        (q_end + 1 < n and line[q_end + 1] in "/\\")
                        or ends_with_dir_sep
                        or (
                            last_sep == i - 1
                            and last_sep_is_dir
                            and line[i + 1] not in "/\\"
                        )
                    ):
                        last_sep = q_end if ends_with_dir_sep else -1
                        last_sep_is_dir = ends_with_dir_sep
                        last_sep_explicit = ends_with_dir_sep
                        since_sep_valid = ends_with_dir_sep
                        since_sep_len = 0
                        between_starts_speckit = False
                        last_closed_bracket_end = -1
                        last_env_var_end = -1
                        last_closed_escaped_space_end = -1
                        last_closed_quote_end = q_end
                        i = q_end + 1
                        continue
                    if is_double:
                        double_close = q_end
                    else:
                        single_close = q_end
                    since_sep_valid = False
                    last_closed_bracket_end = -1
                    last_env_var_end = -1
                    last_closed_escaped_space_end = -1
                    last_closed_quote_end = -1
                    i += 1
                    continue

        if ch in "/\\" and not (
            ch == "\\"
            and i + 1 < n
            and line[i + 1] == " "
            and last_sep == i - 1
            and line[last_sep] == "/"
            and last_sep_is_dir
        ):
            is_dir = ch == "\\"
            if i >= 1:
                prev = line[i - 1]
                if (
                    (
                        _is_path_char(prev)
                        and not (
                            prev == "_"
                            and _is_emphasis_underline_before_slash(line, i)
                        )
                        and not (
                            ch == "/"
                            and prev == "\\"
                            and not _is_escaped(line, i - 1)
                            and (i - 1 == 0 or line[i - 2] in _SEP_LEADING_BOUNDARY)
                        )
                    )
                    or _is_drive_prefix(line, i)
                    or _is_glob_component_before_separator(line, i)
                    or (
                        last_closed_bracket_end == i - 1
                        and (
                            not last_closed_bracket_has_space
                            or last_closed_bracket_has_prefix
                        )
                    )
                    or (
                        last_env_var_end == i - 1
                        or last_closed_escaped_space_end == i - 1
                        or last_closed_quote_end == i - 1
                    )
                ):
                    is_dir = True
            last_sep = i
            last_sep_is_dir = is_dir
            last_sep_explicit = is_dir or (
                ch == "/" and (i == 0 or line[i - 1] in _SEP_LEADING_BOUNDARY)
            )
            since_sep_valid = True
            since_sep_len = 0
            between_starts_speckit = False
            last_closed_bracket_end = -1
            last_env_var_end = -1
            last_closed_escaped_space_end = -1
            last_closed_quote_end = -1
            i += 1
            continue

        if (
            _is_segment_char(ch)
            or (ch in ("(", "[") and _find_inline_bracket_end(line, i) >= 0)
            or (
                ch == "\\"
                and i + 1 < n
                and line[i + 1] == " "
                and last_sep == i - 1
                and line[last_sep] == "/"
                and last_sep_is_dir
            )
        ):
            seg_start = i
            seg_bracket_end = -1
            seg_bracket_has_space = False
            seg_bracket_has_prefix = False
            seg_ended_escaped_space = False
            while i < n:
                cur = line[i]
                if _is_segment_char(cur):
                    if last_sep >= 0:
                        if since_sep_len == 0:
                            between_starts_speckit = line.startswith("speckit.", last_sep + 1)
                        since_sep_len += 1
                    seg_ended_escaped_space = False
                    i += 1
                elif cur in ("(", "["):
                    b_end = _find_inline_bracket_end(line, i)
                    if b_end < 0:
                        break
                    b_prefix = (i > 0 and _is_segment_char(line[i - 1])) or (
                        last_sep >= 0
                        and (
                            (
                                since_sep_valid
                                and since_sep_len > 0
                                and last_sep_explicit
                            )
                            or (
                                i == last_sep + 1
                                and last_sep_is_dir
                                and last_sep_explicit
                            )
                        )
                        and not (not last_sep_is_dir and between_starts_speckit)
                    )
                    b_space = any(c.isspace() for c in line[i + 1 : b_end])
                    b_has_non_space_ws = any(
                        c.isspace() and c != " " for c in line[i + 1 : b_end]
                    )
                    if b_has_non_space_ws:
                        since_sep_valid = False
                    if last_sep >= 0:
                        if since_sep_len == 0:
                            between_starts_speckit = line.startswith("speckit.", last_sep + 1)
                        since_sep_len += b_end - i + 1
                    seg_bracket_end = b_end
                    seg_bracket_has_space = b_space
                    seg_bracket_has_prefix = b_prefix
                    seg_ended_escaped_space = False
                    i = b_end + 1
                elif cur == "\\" and i + 1 < n and line[i + 1] == " ":
                    if last_sep >= 0:
                        if since_sep_len == 0:
                            between_starts_speckit = line.startswith("speckit.", last_sep + 1)
                        since_sep_len += 2
                    seg_ended_escaped_space = True
                    i += 2
                else:
                    break

            seg_end = i
            if seg_bracket_end == seg_end - 1:
                last_closed_bracket_end = seg_bracket_end
                last_closed_bracket_has_space = seg_bracket_has_space
                last_closed_bracket_has_prefix = seg_bracket_has_prefix
            else:
                last_closed_bracket_end = -1
            last_env_var_end = (
                seg_end - 1
                if line[seg_end - 1] == "%"
                and _is_valid_env_var_end(line, seg_start, seg_end)
                else -1
            )
            last_closed_escaped_space_end = seg_end - 1 if seg_ended_escaped_space else -1
            last_closed_quote_end = -1

            preceded_by_dir = seg_start >= 1 and last_sep == seg_start - 1 and last_sep_is_dir
            followed_by_dir = False
            if seg_end < n and line[seg_end] in "/\\":
                end_ch = line[seg_end - 1]
                if end_ch == "%":
                    followed_by_dir = last_env_var_end == seg_end - 1
                elif _is_path_char(end_ch) or seg_ended_escaped_space:
                    followed_by_dir = True
                elif seg_bracket_end == seg_end - 1 and (
                    not seg_bracket_has_space or seg_bracket_has_prefix
                ):
                    followed_by_dir = True
            if not (preceded_by_dir or followed_by_dir):
                seg = line[seg_start:seg_end]
                if "speckit." in seg:
                    if ref_link_prefix is None:
                        ref_link_prefix = _has_ref_link_prefix(line)
                    if not _is_bare_markdown_link_dest(
                        line,
                        seg_start,
                        seg_end,
                        ref_link_prefix,
                        following=following,
                    ):
                        rewritten = _rewrite_segment(seg, line, seg_start)
                        if rewritten != seg:
                            emit_replacement(seg_start, seg_end, rewritten)
            continue

        if ch == " ":
            if last_sep >= 0:
                if since_sep_len == 0:
                    between_starts_speckit = line.startswith("speckit.", last_sep + 1)
                since_sep_len += 1
        else:
            since_sep_valid = False
        last_closed_bracket_end = -1
        last_env_var_end = -1
        last_closed_escaped_space_end = -1
        last_closed_quote_end = -1
        i += 1

    if out is None:
        return line
    if last_emitted < n:
        out.append(line[last_emitted:])
    return "".join(out)


def hyphenate_command_refs(text: str) -> str:
    """Hyphenate dotted ``speckit.*`` command references in *text*.

    Scans lines backwards with bounded state for multiline Markdown link titles.
    Explicit path syntax (tokens directly adjacent to ``/`` or ``\\``, including Windows drive
    roots, ``%VAR%`` directories, dotted ancestor directories, bracketed
    directory components, shell paths with ``\\ `` escaped spaces, and
    angle-bracket Markdown link path destinations) keeps its dots, while bare,
    slash-prefixed, quoted, and underscore-emphasized command references are
    hyphenated.
    """
    if "speckit." not in text:
        return text

    lines = text.split("\n")
    following = _MarkdownLinkContinuation()
    has_angles = "<" in text
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        previous_line = lines[i - 1] if i else ""
        lines[i] = _hyphenate_line(line, previous_line, following)
        # Use the original line, not its rewritten title/prose, and carry only
        # closure flags so even long or unclosed titles are scanned in O(N).
        if has_angles:
            following = _markdown_link_continuation(line, following)
    return "\n".join(lines)


def _hyphenate_frontmatter_refs(
    val: Any,
    _memo: dict[tuple[int, bool], Any] | None = None,
    *,
    _preserve: bool = False,
    _depth: int = 0,
) -> Any:
    """Recursively hyphenate dotted ``speckit.*`` references in frontmatter values.

    Values under top-level ``scripts`` and ``agent_scripts`` keys are kept
    verbatim by field context so quoted or spaced script paths passed to
    ``{SCRIPT}`` keep their dots; all other string values use explicit path
    syntax via :func:`hyphenate_command_refs`.
    """
    if isinstance(val, dict):
        if _memo is None:
            _memo = {}
        key = (id(val), _preserve)
        if key in _memo:
            return _memo[key]
        out_dict: dict[Any, Any] = {}
        _memo[key] = out_dict
        for k, v in val.items():
            child_preserve = _preserve or (
                _depth == 0 and isinstance(k, str) and k in _PRESERVED_FRONTMATTER_KEYS
            )
            out_dict[k] = _hyphenate_frontmatter_refs(
                v, _memo, _preserve=child_preserve, _depth=_depth + 1
            )
        return out_dict
    if isinstance(val, list):
        if _memo is None:
            _memo = {}
        key = (id(val), _preserve)
        if key in _memo:
            return _memo[key]
        out_list: list[Any] = []
        _memo[key] = out_list
        for item in val:
            out_list.append(
                _hyphenate_frontmatter_refs(
                    item, _memo, _preserve=_preserve, _depth=_depth + 1
                )
            )
        return out_list
    if isinstance(val, str):
        if _preserve or "speckit." not in val:
            return val
        return hyphenate_command_refs(val)
    return val


class JunieIntegration(MarkdownIntegration):
    key = "junie"
    config = {
        "name": "Junie",
        "folder": ".junie/",
        "commands_subdir": "commands",
        "install_url": "https://junie.jetbrains.com/",
        "requires_cli": True,
    }
    registrar_config = {
        "dir": ".junie/commands",
        "format": "markdown",
        "args": "$ARGUMENTS",
        "extension": ".md",
        "inject_name": True,
        "format_name": format_junie_command_name,
        "invoke_separator": "-",
    }
    multi_install_safe = True
    invoke_separator = "-"

    def command_filename(self, template_name: str) -> str:
        return format_junie_command_name(template_name) + ".md"

    def build_command_invocation(self, command_name: str, args: str = "") -> str:
        """Junie installs hyphenated slash-commands (``/speckit-<name>``), so the
        dispatch invocation must match. The inherited MarkdownIntegration default
        builds the dotted ``/speckit.<name>``, which references a command Junie
        never registered. Reuse the same hyphenation as command_filename /
        the injected frontmatter name (see ``format_junie_command_name``),
        mirroring the forge integration.
        """
        invocation = "/" + format_junie_command_name(command_name)
        if args:
            invocation = f"{invocation} {args}"
        return invocation

    def process_template(self, *args, **kwargs):
        """Ensure shared templates render Junie command references with hyphens."""
        kwargs.setdefault("invoke_separator", self.invoke_separator)
        return super().process_template(*args, **kwargs)

    @staticmethod
    def _inject_hook_command_note(content: str) -> str:
        """Insert a dot-to-hyphen note before each hook output instruction.

        Targets the line ``- For each executable hook, output the following``
        and inserts the note on the line before it, matching its indentation.
        Skips individual instructions that already have the note immediately
        above them.
        """
        note = _HOOK_COMMAND_NOTE.rstrip("\n")

        def repl(m: re.Match[str]) -> str:
            indent = m.group(1)
            instruction = m.group(2)
            # Check only the line immediately above this instruction in O(1)
            # instead of splitting the entire prefix, mirroring
            # ClineIntegration / SkillsIntegration without quadratic work on
            # documents with many hook instructions. The previous whole-document
            # ``if "replace dots" in content`` scan meant unrelated prose
            # containing that phrase suppressed the note entirely -- leaving the
            # agent told to emit ``/speckit.git.commit``, which Junie never
            # registers -- and a second un-noted hook section was skipped when
            # an earlier section already carried the note.
            expected = indent + note
            prev_end = m.start()
            if prev_end > 0 and content[prev_end - 1] == "\n":
                prev_end -= 1
                if prev_end > 0 and content[prev_end - 1] == "\r":
                    prev_end -= 1
                prev_start = prev_end - len(expected)
                if (
                    prev_start >= 0
                    and content[prev_start:prev_end] == expected
                    and (prev_start == 0 or content[prev_start - 1] in "\r\n")
                ):
                    return m.group(0)
            # ``eol`` is empty when the regex matched via ``$`` because the
            # instruction was the final line of a file with no trailing
            # newline. Default to ``\n`` so the note never collapses onto
            # the same line as the instruction.
            eol = m.group(3) or "\n"
            return (
                indent
                + note
                + eol
                + indent
                + instruction
                + eol
            )

        # ``[ \t]*`` rather than ``\s*``: ``\s`` matches newlines, so the
        # captured "indent" could swallow a preceding blank line and re-emit it
        # between the note and the instruction, preventing the per-instruction
        # check above from lining up.
        return re.sub(
            r"(?m)^([ \t]*)(- For each executable hook, output the following[^\r\n]*)(\r\n|\n|$)",
            repl,
            content,
        )

    @staticmethod
    def _rewrite_handoff_references(content: str) -> str:
        """Replace dot-notation agent references in handoffs with hyphens."""
        return re.sub(
            r"(?m)^(\s*agent:\s*)(speckit\.[A-Za-z0-9-_]+(?:\.[A-Za-z0-9-_]+)*)",
            lambda m: f"{m.group(1)}{format_junie_command_name(m.group(2))}",
            content,
        )

    def process_registered_command(
        self, frontmatter: dict[str, Any], body: str, *, source_id: str
    ) -> tuple[dict[str, Any], str]:
        """Hyphenate dotted command references in extension and preset commands.

        Junie only registers hyphenated slash commands, so references such as
        ``/speckit.git.commit`` in extension and preset command content are
        rewritten to ``/speckit-git-commit``.  Explicit path-qualified segments
        (adjacent to ``/`` or ``\\``, such as ``commands/speckit.git.commit.md``
        or ``speckit.demo/commands/speckit.git.commit.md``) and frontmatter
        ``scripts`` / ``agent_scripts`` entries keep their dots.  Core commands
        (``source_id == "core"``) are left unchanged; their references are
        rendered through ``invoke_separator`` instead.
        """
        if source_id == "core":
            return frontmatter, body
        return _hyphenate_frontmatter_refs(frontmatter), hyphenate_command_refs(body)

    def post_process_command_content(self, content: str) -> str:
        """Apply Junie-specific transformations to command content.

        Overrides the ``IntegrationBase`` hook of the same name so that
        ``CommandRegistrar.register_commands()`` (which dispatches to
        ``post_process_command_content``) applies these transforms to
        extension/preset command files too, not just core commands.
        """
        updated = self._inject_hook_command_note(content)
        updated = self._rewrite_handoff_references(updated)
        return updated

    def setup(
        self,
        project_root: Path,
        manifest: IntegrationManifest,
        parsed_options: dict[str, Any] | None = None,
        **opts: Any,
    ) -> list[Path]:
        """Install Junie commands and apply post-processing transformations."""
        created = super().setup(project_root, manifest, parsed_options, **opts)

        # Post-process generated command files
        dest_dir = self.commands_dest(project_root).resolve()

        for path in created:
            # Only touch .md files under the commands directory
            try:
                path.resolve().relative_to(dest_dir)
            except ValueError:
                continue
            if path.suffix != ".md":
                continue

            content_bytes = path.read_bytes()
            content = content_bytes.decode("utf-8")

            updated = self.post_process_command_content(content)

            if updated != content:
                from .._file_changes import write_bytes

                write_bytes(path, updated.encode("utf-8"))
                self.record_file_in_manifest(path, project_root, manifest)

        return created

    def build_exec_args(
        self,
        prompt: str,
        *,
        model: str | None = None,
        output_json: bool = True,
        integration_args: Sequence[str] | None = None,
        integration_options: Mapping[str, Any] | None = None,
        project_root: Path | None = None,
    ) -> list[str] | None:
        """Build CLI arguments for non-interactive ``junie`` execution.

        ``MarkdownIntegration``'s default passes the prompt as ``-p <prompt>``,
        but Junie's ``-p`` is ``--project <path>``, so the prompt would be
        taken as the project directory and no task would be given. Junie
        takes a non-interactive task as a positional argument or ``--task``.
        """
        self.validate_runtime_config(integration_args, integration_options)
        if not self.config or not self.config.get("requires_cli"):
            return None
        args = [self._resolve_executable(), "--task", prompt]
        self._apply_extra_args_env_var(args)
        if model:
            args.extend(["--model", model])
        if output_json:
            args.extend(["--output-format", "json"])
        return args
