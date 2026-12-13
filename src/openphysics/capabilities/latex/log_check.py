"""pdflatex / xelatex / lualatex log-file analyzer.

Parses a LaTeX `.log` file and reports blocking issues by category.
Used by Editor's compile loop to decide whether to re-run the engine,
fix errors, or surface unresolved cross-references / citations to the
user.

Output shape (the dict returned by :func:`parse_log`):

- ``errors`` — list of ``{message, line?}``
- ``unresolved`` — list of ``{kind: "ref"|"cite", key, page?, note?}``
- ``rerun_advised`` — bool; pdflatex left "Label(s) may have changed"
- ``other_warnings`` — list of strings
- ``bad_boxes`` — list of strings (Overfull/Underfull h/vbox)

Editor resolve order: errors → unresolved → other_warnings → bad_boxes.
The compile loop terminates when categories 1+2 are empty AND
``rerun_advised`` is ``False``.
"""

from __future__ import annotations

import re
from typing import Any


_RE_ERROR = re.compile(r"^!\s+(.*)$")
_RE_LINENO = re.compile(r"^l\.(\d+)\s")
_RE_REF_UNDEF = re.compile(
    r"LaTeX Warning: Reference [`'](?P<key>[^']+?)' on page (?P<page>\d+) undefined"
)
_RE_CITE_UNDEF = re.compile(
    r"LaTeX Warning: Citation [`'](?P<key>[^']+?)' on page (?P<page>\d+) undefined"
)
_RE_NATBIB_CITE = re.compile(
    r"Package natbib Warning: Citation [`'](?P<key>[^']+?)'"
)
_RE_RERUN = re.compile(r"LaTeX Warning: Label\(s\) may have changed")
_RE_SUMMARY_REFS = re.compile(r"LaTeX Warning: There were undefined references")
_RE_SUMMARY_CITES = re.compile(r"LaTeX Warning: There were undefined citations")
_RE_GENERIC_WARN = re.compile(r"^(?:LaTeX Warning|Package \S+ Warning):\s*(.*)$")
_RE_BAD_BOX = re.compile(r"^(?:Overfull|Underfull) \\[hv]box.*")

#: TeX's ``max_print_line`` — the fixed column at which the engine hard-wraps
#: every line it writes to the log.
MAX_PRINT_LINE = 79

#: A line starting one of these begins a new logical log entry, never a wrap
#: continuation: TeX emits each at the start of a fresh line.
_RE_LOG_ANCHOR = re.compile(
    r"^(?:!|l\.\d|LaTeX Warning:|Package \S+ Warning:|(?:Over|Under)full \\[hv]box)"
)


def unwrap_log(text: str, width: int = MAX_PRINT_LINE) -> str:
    """Rejoin lines TeX hard-wrapped at ``max_print_line``.

    TeX breaks log output at a fixed column with no continuation marker, mid-token
    if need be, so a long error message arrives split across lines and a
    line-anchored parse reads only its first fragment. A line of exactly the wrap
    width is a wrap in progress: join it to the next line. A shorter line ended
    naturally and is left alone.

    Exactly-``width`` is a *possible* wrap, not a certain one — a line that happens
    to end on the wrap column is indistinguishable from a wrapped one, and TeX's
    end-of-run statistics regularly land there. So a following line that opens a
    recognized log anchor (``!``, ``l.<n>``, a Warning, a bad box) is never joined:
    TeX starts each of those on a fresh line, so it cannot be a continuation, and
    swallowing it would erase the very anchor :func:`parse_log` keys on.
    """
    out: list[str] = []
    for line in text.splitlines():
        if out and len(out[-1]) == width and not _RE_LOG_ANCHOR.match(line):
            out[-1] += line
        else:
            out.append(line)
    return "\n".join(out)


def parse_log(text: str) -> dict[str, Any]:
    """Return a structured report keyed by category.

    The log is unwrapped (:func:`unwrap_log`) before parsing: every anchor below
    is line-based, and TeX's hard wrap would otherwise truncate any message longer
    than ``max_print_line`` at its first fragment.
    """
    text = unwrap_log(text)
    errors: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    rerun_advised = False
    other_warnings: list[str] = []
    bad_boxes: list[str] = []

    lines = text.splitlines()
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]

        m_err = _RE_ERROR.match(line)
        if m_err:
            entry: dict[str, Any] = {"message": m_err.group(1).strip()}
            # TeX prints an error's source-line context (``l.<n>``) within the
            # following few lines, but only when it has one. The scan therefore
            # stops at the next ``!`` error: past that point any ``l.<n>`` belongs
            # to *that* error, and borrowing it would pin this error to a line it
            # never mentioned. An error with no context of its own carries no
            # ``line`` key.
            for j in range(i + 1, min(i + 20, n)):
                if _RE_ERROR.match(lines[j]):
                    break
                m_ln = _RE_LINENO.match(lines[j])
                if m_ln:
                    entry["line"] = int(m_ln.group(1))
                    break
            errors.append(entry)
            i += 1
            continue

        m_ref = _RE_REF_UNDEF.search(line)
        if m_ref:
            kk = ("ref", m_ref.group("key"))
            if kk not in seen_keys:
                seen_keys.add(kk)
                unresolved.append(
                    {
                        "kind": "ref",
                        "key": m_ref.group("key"),
                        "page": int(m_ref.group("page")),
                    }
                )
            i += 1
            continue

        m_cite = _RE_CITE_UNDEF.search(line)
        if m_cite:
            kk = ("cite", m_cite.group("key"))
            if kk not in seen_keys:
                seen_keys.add(kk)
                unresolved.append(
                    {
                        "kind": "cite",
                        "key": m_cite.group("key"),
                        "page": int(m_cite.group("page")),
                    }
                )
            i += 1
            continue

        m_natbib = _RE_NATBIB_CITE.search(line)
        if m_natbib:
            kk = ("cite", m_natbib.group("key"))
            if kk not in seen_keys:
                seen_keys.add(kk)
                unresolved.append({"kind": "cite", "key": m_natbib.group("key")})
            i += 1
            continue

        if _RE_RERUN.search(line):
            rerun_advised = True
            i += 1
            continue

        m_bad = _RE_BAD_BOX.match(line)
        if m_bad:
            bad_boxes.append(line.strip())
            i += 1
            continue

        m_warn = _RE_GENERIC_WARN.match(line)
        if m_warn:
            other_warnings.append(line.strip())
            i += 1
            continue

        i += 1

    if not unresolved:
        if _RE_SUMMARY_REFS.search(text):
            unresolved.append(
                {
                    "kind": "ref",
                    "key": "<unparsed>",
                    "note": "summary line only — re-check log",
                }
            )
        if _RE_SUMMARY_CITES.search(text):
            unresolved.append(
                {
                    "kind": "cite",
                    "key": "<unparsed>",
                    "note": "summary line only — re-check log",
                }
            )

    return {
        "errors": errors,
        "unresolved": unresolved,
        "rerun_advised": rerun_advised,
        "other_warnings": other_warnings,
        "bad_boxes": bad_boxes,
    }


def is_clean(report: dict[str, Any]) -> bool:
    return (
        not report["errors"]
        and not report["unresolved"]
        and not report["rerun_advised"]
    )
