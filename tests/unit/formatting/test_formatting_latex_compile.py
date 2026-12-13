"""Agent-facing ``cap.latex.compile`` formatter tests.

These pin the failure-path contract: a LaTeX error cascade is capped at the
first few entries, with a pointer to the retained log for the rest, while
warnings are surfaced in full.

They also pin the one discrimination this formatter carries that its siblings
do not. Two different things arrive as ``ok: false`` — a compile that ran and
failed, whose log is the payload, and a domain guard's refusal of the call —
and only the second may render as a rejection.
"""

from __future__ import annotations

from openphysics.formatting.latex import _MAX_ERRORS, format_cap_latex_compile


def _failure(*, errors: int, log_path: str | None = "papers/draft.log") -> dict:
    result: dict = {
        "ok": False,
        "passes": 1,
        "report": {
            "errors": [{"message": f"Error {i}", "line": i} for i in range(errors)],
            "unresolved": [],
            "rerun_advised": False,
            "other_warnings": [f"LaTeX Warning: warn {i}" for i in range(_MAX_ERRORS + 2)],
            "bad_boxes": [],
        },
    }
    if log_path is not None:
        result["log_path"] = log_path
    return result


def test_errors_truncated_with_log_pointer() -> None:
    out = format_cap_latex_compile(_failure(errors=_MAX_ERRORS + 3))

    assert f"Errors ({_MAX_ERRORS}):" in out
    assert "Error 0" in out
    assert f"Error {_MAX_ERRORS - 1}" in out
    assert f"Error {_MAX_ERRORS}" not in out  # first dropped error is not shown
    assert "3 additional errors truncated, complete log at papers/draft.log" in out


def test_warnings_are_not_truncated() -> None:
    out = format_cap_latex_compile(_failure(errors=1))

    # Every warning is surfaced — truncation is errors-only.
    assert f"Warnings ({_MAX_ERRORS + 2}):" in out
    assert "warn 0" in out
    assert f"warn {_MAX_ERRORS + 1}" in out


def test_no_truncation_at_the_cap() -> None:
    out = format_cap_latex_compile(_failure(errors=_MAX_ERRORS))

    assert f"Errors ({_MAX_ERRORS}):" in out
    assert "additional errors truncated" not in out


def test_no_truncation_without_a_log_to_point_at() -> None:
    out = format_cap_latex_compile(_failure(errors=_MAX_ERRORS + 3, log_path=None))

    # With no retained log, all errors are shown rather than silently dropped.
    assert f"Errors ({_MAX_ERRORS + 3}):" in out
    assert "additional errors truncated" not in out


def test_a_failed_compile_is_not_rendered_as_a_rejection() -> None:
    """``ok: false`` from the engine is a completed call, not a refused one.

    This formatter spends ``ok`` on the compile verdict, so the rejection
    branch is recognized by the top-level ``errors`` list a refusal carries and
    a compile result never does — its own diagnostics live under ``report``."""
    out = format_cap_latex_compile({"ok": False, "error": "engine_not_found"})

    assert out == (
        "LaTeX compile failed: no engine found. Set a LaTeX engine in "
        "Settings → Capabilities, or install TeX Live."
    )
    assert "rejected" not in out


def test_a_domain_refusal_is_rendered_as_a_rejection() -> None:
    out = format_cap_latex_compile(
        {"ok": False, "errors": [{"message": "papers/draft.tex is outside the project."}]}
    )

    assert out == (
        "cap.latex.compile rejected:\n  - papers/draft.tex is outside the project."
    )


# --- the retained log on a successful compile ---------------------------------
#
# A bad box's entry is a bare log line ("at lines 340--352") with no file
# attribution, so on a multi-file document the log is the only copy that
# addresses it. The compile keeps it whenever the report is non-empty; the
# render says where.


def _success(**report_over: object) -> dict:
    report = {
        "errors": [],
        "unresolved": [],
        "rerun_advised": False,
        "other_warnings": [],
        "bad_boxes": [],
    }
    report.update(report_over)
    return {"ok": True, "engine": "pdflatex", "passes": 1,
            "pdf": "papers/draft.pdf", "report": report}


def test_a_successful_compile_points_at_a_retained_log() -> None:
    result = _success(
        bad_boxes=["Overfull \\hbox (12.0pt too wide) in paragraph at lines 340--352"]
    )
    result["log_path"] = "papers/draft.log"

    text = format_cap_latex_compile(result)
    assert "Bad boxes (1):" in text
    assert "Log left at papers/draft.log for inspection." in text
    assert "Log clean." not in text


def test_a_clean_compile_has_no_log_to_point_at() -> None:
    text = format_cap_latex_compile(_success())
    assert "Log clean." in text
    assert "Log left at" not in text


def test_a_failed_compile_prints_the_reason_before_its_log_diagnostics() -> None:
    result = _failure(errors=1)
    result.update(error="interactive_prompt", detail="The run stopped at a prompt.")

    text = format_cap_latex_compile(result)

    assert text.splitlines()[:3] == [
        "LaTeX compile failed (1 pass).",
        "The run stopped at a prompt.",
        "Errors (1):",
    ]
