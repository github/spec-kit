"""Bounded Markdown section replacement, also shipped with standalone helpers."""

from __future__ import annotations

import base64
import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict


class SectionCandidate(TypedDict):
    heading: str
    line: int


class SectionDiagnostic(TypedDict):
    code: str
    preset: str
    contribution: str
    artifact: str
    selector: str
    match_count: int
    candidates: list[SectionCandidate]
    remediation: str


class SectionReplacementError(ValueError):
    """A section selector did not identify exactly one eligible heading."""

    def __init__(self, details: SectionDiagnostic):
        self.details = details
        super().__init__(json.dumps(details, ensure_ascii=True))


def validate_section_selector(strategy: str, selector: object, *, present: bool) -> None:
    """Validate opt-in selector metadata without silently changing strategies."""
    if strategy != "replace-section":
        if present:
            raise ValueError("selector is only valid with strategy 'replace-section'")
        return
    if (
        not isinstance(selector, str)
        or not selector
        or selector != selector.lower()
        or any(
            char not in "-_" and unicodedata.category(char)[0] not in "LN"
            for char in selector
        )
    ):
        raise ValueError(
            "replace-section selector must be a non-empty lowercase anchor "
            "(letters, numbers, hyphens, underscores; no leading #)"
        )


# Matched only at the start of a backtick run, so an escaped backtick
# before the run does not hide its opener.
_CODE_SPAN = re.compile(r"(`+)(?!`)(.*?)(?<!`)\1(?!`)")


_WORD_EDGE = "\x03"
# A protected token, with the edge markers a label token carries.
_TOKEN = re.compile("[\x03\u200b]?\0(\\d+)Z[\x03\u200b]?")


def _edge(char: str) -> str:
    """The marker for a label edge. A word character, a word-edge marker or
    the end of a code token reads as a word to the emphasis pass."""
    word = char == _WORD_EDGE or (char != "\0" and re.match(r"\w", char))
    return _WORD_EDGE if word else "\u200b"


def _link_labels(
    text: str, protect: Callable[[str], str], plain: Callable[[str], str]
) -> str:
    parts: list[str] = []
    openings: list[int] = []
    last_link_opening = -1
    cursor = 0
    while cursor < len(text):
        if text[cursor] == "`":
            code = _CODE_SPAN.match(text, cursor)
            if code:
                parts.append(protect(code[2]))
                cursor = code.end()
                continue
            run = re.match(r"`+", text[cursor:])[0]
            parts.append(run)
            cursor += len(run)
            continue
        if text.startswith(("\\!", "\\[", "\\]", "\\`", "\\\\"), cursor):
            parts.append(text[cursor:cursor + 2])
            cursor += 2
            continue
        # Keep the source opener intact. A previous label may end in "!"
        # even when the next "[" starts an ordinary link.
        if text.startswith(("![", "["), cursor):
            marker = "![" if text[cursor] == "!" else "["
            openings.append(len(parts))
            parts.append(marker)
            cursor += len(marker)
            continue
        opening = openings.pop() if text[cursor] == "]" and openings else None
        # A completed link rules out enclosing links. Images can still
        # contain a link or be enclosed by one.
        is_image = opening is not None and parts[opening] == "!["
        if (
            opening is not None
            and (is_image or opening > last_link_opening)
            and text.startswith("](", cursor)
        ):
            depth = 1
            end = cursor + 2
            while end < len(text) and depth:
                if text[end] == "\\":
                    end += 2
                    continue
                if text[end] == "(":
                    depth += 1
                elif text[end] == ")":
                    depth -= 1
                end += 1
            if depth == 0:
                # Emphasis cannot cross a link boundary. Normalize the label
                # on its own, then protect it so surrounding emphasis can wrap
                # the whole link without pairing delimiters inside it. Each
                # side gets a marker that reads to emphasis as a word or a
                # non-word character, like the label's own edge. Expansion
                # removes the markers; an image keeps its "!".
                label = plain("".join(parts[opening + 1:]))
                del parts[opening:]
                if label:
                    parts.append(
                        ("!" if is_image else "")
                        + _edge(label[0])
                        + protect(label)
                        + _edge(label[-1])
                    )
                else:
                    # An empty label still takes a slot, so a following link
                    # opens after it. An empty-alt image keeps its "!".
                    parts.append("!" if is_image else "")
                # The label collapsed into this slot, so a link it held is
                # now tracked here as well.
                if not is_image or last_link_opening > opening:
                    last_link_opening = opening
                cursor = end
                continue
        parts.append(text[cursor])
        cursor += 1
    return "".join(parts)


def _anchor(text: str) -> str:
    # NUL marks protected tokens. A literal NUL is dropped by the final filter
    # anyway, so an equally inert control character takes its place.
    text = text.replace("\0", "\x01").replace(_WORD_EDGE, "\x01")
    protected: list[str] = []

    def protect(content: str) -> str:
        protected.append(content)
        return f"\0{len(protected) - 1}Z"

    def expand(fragment: str) -> str:
        # Each token is expanded once, where it is used. A stack instead of
        # recursion keeps deeply nested labels within Python's call limit.
        pieces: list[str] = []
        stack = [enumerate(re.split(_TOKEN, fragment))]
        while stack:
            for index, piece in stack[-1]:
                if index % 2:
                    stack.append(enumerate(re.split(_TOKEN, protected[int(piece)])))
                    break
                pieces.append(piece)
            else:
                stack.pop()
        return "".join(pieces)

    def plain(fragment: str) -> str:
        fragment = re.sub(r"(\*{1,2}|~~)(.*?)\1", r"\2", fragment)
        while True:
            normalized = re.sub(
                r"(?<![\w\x03])(_+)(?!_)(.*?)(?<!_)\1(?![\w\x03])", r"\2", fragment
            )
            if normalized == fragment:
                break
            fragment = normalized
        return fragment

    text = expand(plain(_link_labels(text, protect, plain)))
    return "".join(
        "-" if char == " " else char
        for char in text.lower()
        if char in " -_" or unicodedata.category(char)[0] in "LN"
    )


def replace_section(
    content: str,
    replacement: str,
    selector: str,
    *,
    preset: str,
    contribution: str,
    artifact: str,
) -> str:
    """Replace one ATX section body without rewriting any surrounding text."""
    validate_section_selector("replace-section", selector, present=True)
    headings: list[tuple[int, str, int, int, int]] = []
    fence_marker = ""
    fence_length = 0
    in_html_comment = False
    # Scan past a UTF-8 BOM while keeping offsets in the original content.
    offset = 1 if content.startswith("\ufeff") else 0
    metadata = re.match(r"---[ \t]*(?:\r\n|\r|\n)", content[offset:]) is not None
    for number, line in enumerate(
        re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+", content[offset:]), 1
    ):
        start = offset
        offset += len(line)
        text = line.rstrip("\r\n")
        if metadata:
            if number > 1 and re.fullmatch(r"---[ \t]*", text):
                metadata = False
            continue
        if fence_marker:
            closing = re.fullmatch(r" {0,3}(`+|~+)[ \t]*", text)
            if closing and closing[1][0] == fence_marker and len(closing[1]) >= fence_length:
                fence_marker = ""
            continue
        if in_html_comment or re.match(r" {0,3}<!--", text):
            in_html_comment = "-->" not in text
            continue
        opening = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", text)
        if opening and not (opening[1][0] == "`" and "`" in opening[2]):
            fence_marker, fence_length = opening[1][0], len(opening[1])
            continue
        heading = re.fullmatch(r" {0,3}(#{1,6})(?:[ \t]+(.*?)|)[ \t]*", text)
        if heading:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2] or "").strip(" \t")
            headings.append((len(heading[1]), title, number, start, offset))

    matches = [index for index, heading in enumerate(headings) if _anchor(heading[1]) == selector]
    if len(matches) != 1:
        raise SectionReplacementError({
            "code": "SECTION_NOT_FOUND" if not matches else "SECTION_AMBIGUOUS",
            "preset": preset,
            "contribution": contribution,
            "artifact": artifact,
            "selector": selector,
            "match_count": len(matches),
            "candidates": [
                {"heading": headings[index][1], "line": headings[index][2]}
                for index in matches
            ],
            "remediation": (
                "Check the selector and current target headings."
                if not matches else "Make the target heading anchors unique."
            ),
        })

    index = matches[0]
    level, _, _, _, body_start = headings[index]
    body_end = next(
        (heading[3] for heading in headings[index + 1:] if heading[0] <= level),
        len(content),
    )
    if (
        replacement
        and body_start == len(content)
        and not content.endswith(("\n", "\r"))
        and not replacement.startswith(("\n", "\r"))
    ):
        last_newline = content.rfind("\n")
        separator = "\r\n" if last_newline > 0 and content[last_newline - 1] == "\r" else "\n"
        replacement = separator + replacement
    if (
        replacement
        and body_end < len(content)
        and not replacement.endswith(("\n", "\r"))
    ):
        # Keep the following heading on its own line, using the line ending
        # that already precedes it in the target.
        replacement += "\r\n" if content.endswith("\r\n", 0, body_end) else content[body_end - 1]
    return content[:body_start] + replacement + content[body_end:]


def _main() -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("selector")
    parser.add_argument("replacement", type=Path)
    parser.add_argument("--preset", required=True)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--selector-base64", action="store_true")
    args = parser.parse_args()
    try:
        content = args.input.read_bytes() if args.input else sys.stdin.buffer.read()
        result = replace_section(
            content.decode("utf-8"), args.replacement.read_bytes().decode("utf-8"),
            base64.b64decode(args.selector, validate=True).decode("utf-8")
            if args.selector_base64 else args.selector,
            preset=args.preset, contribution=str(args.replacement),
            artifact=args.artifact,
        ).encode("utf-8")
        if args.output:
            args.output.write_bytes(result)
        else:
            sys.stdout.buffer.write(result)
    except (OSError, UnicodeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
