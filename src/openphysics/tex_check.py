"""Lightweight TeX syntax validator for node content.

Treats node content as text with embedded math segments delimited by `$...$`,
`$$...$$`, `\\(...\\)`, or `\\[...\\]`. Plain text outside these delimiters is
not validated; the content of each math segment is checked for matched math
delimiters and balanced braces.

The validator is deliberately permissive: it does not check command names or
semantics, only the lexical structure that catches the typical agent typos
(unclosed math, stray dollar sign, unbalanced braces).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class MathSegment:
    start: int
    end: int
    delimiter: str
    content: str


@dataclass(frozen=True)
class TexError:
    line: int
    column: int
    message: str
    snippet: str


def validate_node_content(text: str) -> list[TexError]:
    """Return a list of syntax errors in *text*. Empty list means valid."""
    if not text:
        return []
    errors: list[TexError] = []
    segments, segment_errors = _scan_math_segments(text)
    errors.extend(segment_errors)
    for segment in segments:
        errors.extend(_check_braces(text, segment))
    return errors


def format_tex_errors_for_user(errors: Sequence[TexError]) -> str:
    """Produce a human-readable error block for ValidationError messages."""
    if not errors:
        return ""
    bullets = []
    for err in errors:
        snippet = err.snippet.strip()
        suffix = f" near `{snippet}`" if snippet else ""
        bullets.append(f"line {err.line}, col {err.column}: {err.message}{suffix}")
    joined = "\n  - ".join(bullets)
    plural = "s" if len(errors) != 1 else ""
    return f"{len(errors)} TeX syntax error{plural}:\n  - {joined}"


def _scan_math_segments(text: str) -> tuple[list[MathSegment], list[TexError]]:
    segments: list[MathSegment] = []
    errors: list[TexError] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        opener: str | None = None
        closer: str | None = None
        if ch == "\\":
            if i + 1 < n and text[i + 1] == "[":
                opener, closer = "\\[", "\\]"
            elif i + 1 < n and text[i + 1] == "(":
                opener, closer = "\\(", "\\)"
            else:
                # Backslash escape outside math (e.g. \$ or \\); skip the pair.
                i += 2
                continue
        elif text.startswith("$$", i):
            opener = closer = "$$"
        elif ch == "$":
            opener = closer = "$"
        else:
            i += 1
            continue
        start = i
        body_start = i + len(opener)
        end = _find_closing(text, body_start, closer)
        if end == -1:
            line, col = _line_col(text, start)
            errors.append(
                TexError(
                    line=line,
                    column=col,
                    message=f"Unclosed math delimiter '{opener}'.",
                    snippet=text[start : start + 30],
                )
            )
            return segments, errors
        segments.append(
            MathSegment(
                start=start,
                end=end + len(closer),
                delimiter=opener,
                content=text[body_start:end],
            )
        )
        i = end + len(closer)
    return segments, errors


def _find_closing(text: str, start: int, closer: str) -> int:
    j = start
    n = len(text)
    while j < n:
        # Check the closer first: when the closer itself begins with '\\'
        # (e.g., '\]' or '\)'), the generic backslash-escape skip below would
        # incorrectly step over it.
        if text.startswith(closer, j):
            return j
        if text[j] == "\\" and j + 1 < n:
            j += 2
            continue
        j += 1
    return -1


def _check_braces(source: str, segment: MathSegment) -> list[TexError]:
    errors: list[TexError] = []
    depth = 0
    j = 0
    content = segment.content
    body_start = segment.start + len(segment.delimiter)
    while j < len(content):
        ch = content[j]
        if ch == "\\" and j + 1 < len(content):
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                line, col = _line_col(source, body_start + j)
                errors.append(
                    TexError(
                        line=line,
                        column=col,
                        message="Unmatched '}' in math segment.",
                        snippet=content[max(0, j - 10) : j + 10],
                    )
                )
                depth = 0
        j += 1
    if depth > 0:
        line, col = _line_col(source, segment.end - len(segment.delimiter))
        errors.append(
            TexError(
                line=line,
                column=col,
                message="Unclosed '{' in math segment.",
                snippet=content[-30:],
            )
        )
    return errors


def _line_col(text: str, offset: int) -> tuple[int, int]:
    if offset <= 0:
        return 1, 1
    prefix = text[:offset]
    line = prefix.count("\n") + 1
    last_newline = prefix.rfind("\n")
    column = offset - last_newline if last_newline >= 0 else offset + 1
    return line, column
