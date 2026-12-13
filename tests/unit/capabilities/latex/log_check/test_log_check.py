"""log_check.py absorption regression: the import path works.

The Editor compile loop uses :func:`parse_log` + :func:`is_clean` to
decide whether to re-run the engine. This test pins the categorization
contract for the categories that gate the loop.
"""

from __future__ import annotations

from openphysics.capabilities.latex import is_clean, parse_log
from openphysics.capabilities.latex.log_check import MAX_PRINT_LINE, unwrap_log


# Verbatim from a real `pdflatex -interaction=nonstopmode` run on a document
# whose `\usepackage` names a package that does not exist. TeX hard-wraps the
# error at max_print_line (79) mid-filename, and the file-not-found error has no
# `l.<n>` context of its own — the next one along belongs to `! Emergency stop.`.
_LOG_HARD_WRAPPED = """\
This is pdfTeX, Version 3.141592653-2.6-1.40.26
)

! LaTeX Error: File `averyveryverylongpackagenamethatdoesnotexistanywhereatall.
sty' not found.

Type X to quit or <RETURN> to proceed,
or enter new name. (Default extension: sty)

Enter file name:\x20
! Emergency stop.
<read *>\x20
\x20
l.3 \\begin
          {document}
*** (cannot \\read from terminal in nonstop modes)
"""


_LOG_WITH_ERROR = """\
This is pdfTeX, Version 3.141592653-2.6-1.40.26
! Undefined control sequence.
l.42 \\foo
The control sequence at the end of the top line
"""

_LOG_WITH_REF = """\
This is pdfTeX, Version 3.141592653-2.6-1.40.26
LaTeX Warning: Reference `eq:missing' on page 3 undefined on input line 17.
LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.
"""

_LOG_CLEAN = """\
This is pdfTeX, Version 3.141592653-2.6-1.40.26
Output written on main.pdf (1 page, 1234 bytes).
Transcript written on main.log.
"""


def _report(**overrides: object) -> dict:
    """A parse_log-shaped report, clean except for the named categories."""
    return {
        "errors": [],
        "unresolved": [],
        "rerun_advised": False,
        "other_warnings": [],
        "bad_boxes": [],
        **overrides,
    }


def test_parses_error_with_line_number() -> None:
    report = parse_log(_LOG_WITH_ERROR)
    assert report["errors"] == [
        {"message": "Undefined control sequence.", "line": 42}
    ]
    assert not is_clean(report)


def test_parses_unresolved_reference_and_rerun_advice() -> None:
    report = parse_log(_LOG_WITH_REF)
    assert {"kind": "ref", "key": "eq:missing", "page": 3} in report["unresolved"]
    assert report["rerun_advised"] is True
    assert not is_clean(report)


def test_clean_log_returns_clean() -> None:
    report = parse_log(_LOG_CLEAN)
    assert report["errors"] == []
    assert report["unresolved"] == []
    assert report["rerun_advised"] is False
    assert is_clean(report) is True


def test_unresolved_alone_is_not_clean() -> None:
    """Each gating category blocks on its own: an unresolved citation keeps the
    loop running even with no error and no rerun advice."""
    assert is_clean(_report(unresolved=[{"kind": "cite", "key": "x"}])) is False


def test_rerun_advice_alone_is_not_clean() -> None:
    assert is_clean(_report(rerun_advised=True)) is False


def test_other_warnings_and_bad_boxes_stay_clean() -> None:
    """The two non-gating categories are reported but never re-run the engine —
    an overfull box is a typesetting remark, not an unfinished compile."""
    report = _report(
        other_warnings=["LaTeX Warning: Marginpar on page 1 moved."],
        bad_boxes=["Overfull \\hbox (12.0pt too wide) in paragraph at lines 1--2"],
    )
    assert is_clean(report) is True


def test_hard_wrapped_error_message_is_rejoined() -> None:
    """TeX wraps at max_print_line with no continuation marker, so a long message
    arrives split mid-token. Parsing the raw text would report the fragment
    ``…thatdoesnotexistanywhereatall.`` — a filename missing its extension and an
    error missing the words that say what went wrong."""
    errors = parse_log(_LOG_HARD_WRAPPED)["errors"]
    assert errors[0]["message"] == (
        "LaTeX Error: File `averyveryverylongpackagenamethatdoesnotexistanywhereatall."
        "sty' not found."
    )


def test_error_without_source_line_does_not_borrow_the_next_error_s() -> None:
    """The ``l.<n>`` lookahead must stop at the next ``!``. The file-not-found error
    has no source-line context; the ``l.3`` further down belongs to the
    ``! Emergency stop.`` that follows it."""
    errors = parse_log(_LOG_HARD_WRAPPED)["errors"]
    assert "line" not in errors[0]
    assert errors[1] == {"message": "Emergency stop.", "line": 3}


def test_unwrap_never_swallows_a_line_that_opens_an_anchor() -> None:
    """A line that merely *ends* on the wrap column is indistinguishable from a
    wrapped one — TeX's end-of-run statistics regularly land there. Joining the
    following line would erase its anchor, so a real error would vanish from the
    report entirely."""
    stats = "x" * MAX_PRINT_LINE
    log = f"{stats}\n!  ==> Fatal error occurred, no output PDF file produced!\n"
    assert unwrap_log(log).splitlines()[1].startswith("!")
    assert parse_log(log)["errors"] == [
        {"message": "==> Fatal error occurred, no output PDF file produced!"}
    ]
