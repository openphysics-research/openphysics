"""``format_comm_get_brief`` — the dispatched subagent's brief + startup bundle.

Pins the drop-when-empty behavior on the startup-brief path: a subscription whose
producer marked it ``status="empty"`` is skipped in the render (and the
"Startup state:" header is suppressed when nothing remains), while the
``data`` stays in the payload.

Also pins the full-form report rows this bundle inlines (``recent_blockers``
for the Analyst / Assistant / Orchestrator, ``recent_incomplete_warnings`` for
the Assistant): they carry the same checklist verdict and the same bounded
field heads as the styled ``workflow.get_status`` row, from the same
``_report_verdict``.
"""

from __future__ import annotations

from types import SimpleNamespace

from openphysics.formatting import format_comm_get_brief
from openphysics.formatting import comm as comm_formatting
from openphysics.formatting import subscriptions as _subs


def _sub(subscription_id: str, summary: str, data: dict, status: str = "available") -> dict:
    return {"subscription_id": subscription_id, "summary": summary, "data": data,
            "warnings": [], "status": status}


def _brief(subscriptions: dict) -> dict:
    return {
        "brief": {"target_id": "t1", "role_set": "analyst", "payload": {"objective": "do X"}},
        "startup": {"subscriptions": subscriptions, "warnings": []},
    }


def test_empty_startup_subscriptions_are_dropped_and_header_suppressed() -> None:
    # All subscriptions empty -> no "Startup state:" header, no per-block lines.
    text = format_comm_get_brief(_brief({
        "project_description": _sub("project_description", "No project description set.", {}, status="empty"),
        "recent_blockers": _sub("recent_blockers", "No recent blockers.", {"recent_blockers": []}, status="empty"),
    }))
    assert "Startup state:" not in text
    assert "project_description" not in text
    assert "recent_blockers" not in text


def test_nonempty_startup_subscriptions_render_under_header() -> None:
    text = format_comm_get_brief(_brief({
        "recent_blockers": _sub(
            "recent_blockers", "1 recent blocker(s).",
            {"recent_blockers": [{"role_set": "calculator-critic", "round": 3,
                                  "summary": "loop exhausted", "blocked_on": "draft:X"}]}),
        "project_description": _sub("project_description", "No project description set.", {}, status="empty"),
    }))
    assert "Startup state:" in text
    assert (
        '- calculator-critic r3: summary: "loop exhausted"; blocked on: draft:X'
        in text
    )
    # The empty one is still dropped even when a sibling renders.
    assert "project_description" not in text


def test_the_conventions_block_carries_the_project_blocks_conventions_line() -> None:
    project = format_comm_get_brief(_brief({
        "project_description": _sub(
            "project_description", "Project description.",
            {"research_question": "Q", "conventions": ["mostly-minus metric", "hbar = 1"]}),
    }))
    assert "    conventions: mostly-minus metric; hbar = 1" in project
    text = format_comm_get_brief(_brief({
        "conventions": _sub(
            "conventions", "Project conventions.",
            {"conventions": ["mostly-minus metric", "hbar = 1"]}),
    }))
    assert (
        "Startup state:\n- conventions: Project conventions.\n"
        "    conventions: mostly-minus metric; hbar = 1"
    ) in text
    assert "research question" not in text
    empty = format_comm_get_brief(_brief({
        "conventions": _sub("conventions", "No conventions set.", {}, status="empty"),
    }))
    assert "Startup state:" not in empty
    assert "conventions" not in empty


#: A report ``summary`` at one real project's median length (4,443 chars over
#: 162 reports): the field the startup bundle inlines is a body in disguise.
_CASE_STUDY_SUMMARY = "Section three is partial. " * 170  # 4,419 chars collapsed
_CASE_STUDY_BLOCKED_ON = (
    "convention choice. " * 100 + "and the scheme is still unchosen"
)


def _wire_bytes(text: str) -> int:
    """The denomination the brief's budget is compared in (JSON-escaped)."""
    import json

    return len(json.dumps(text, ensure_ascii=False).encode("utf-8"))


def _blocker_brief(rows: list[dict]) -> str:
    return format_comm_get_brief(_brief({
        "recent_blockers": _sub(
            "recent_blockers", f"{len(rows)} recent blocker(s).",
            {"recent_blockers": rows}),
    }))


def test_startup_report_row_opens_with_the_checklist_verdict() -> None:
    """The inlined row states its verdict from the structured checklist — how
    many items are unchecked, and the first unchecked one's own text and reason
    — before the summary head, exactly as the styled status row does. The
    Assistant is the role that subscribes the incomplete slice."""
    text = format_comm_get_brief(_brief({
        "recent_incomplete_warnings": _sub(
            "recent_incomplete_warnings", "1 incomplete warning(s).",
            {"recent_incomplete_warnings": [
                {"role_set": "writer", "round": 4, "target_id": "t3",
                 "summary": "Section three is partial.",
                 "checklist_total": 7, "checklist_unchecked": 3,
                 "first_unchecked": {
                     "text": "State the renormalization scheme in the introduction",
                     "reason": "the scheme is still under discussion with the user"}},
            ]}),
    }))
    assert (
        '- writer r4: 3 unchecked of 7; first unchecked: "State the '
        'renormalization scheme in the introduction"; reason: "the scheme is '
        'still under discussion with the user"; summary: "Section three is '
        'partial."' in text
    )


def test_startup_report_row_without_a_checklist_still_serves_its_summary() -> None:
    """A row whose producer surfaced no checklist: the counts and the first
    unchecked item are simply absent from the segments."""
    text = _blocker_brief([
        {"role_set": "calculator", "round": 2, "summary": "section 3 partial"},
    ])
    assert '- calculator r2: summary: "section 3 partial"' in text


def test_startup_report_row_within_its_caps_renders_whole() -> None:
    """A summary shorter than its cap is served entire, with no elision
    marker — the marker means a cut happened."""
    text = _blocker_brief([
        {"role_set": "calculator", "round": 2, "summary": "loop exhausted",
         "blocked_on": "draft:X", "checklist_total": 4, "checklist_unchecked": 1,
         "first_unchecked": {"text": "Close the loop", "reason": "prenode unapproved"}},
    ])
    assert (
        '- calculator r2: 1 unchecked of 4; first unchecked: "Close the loop"; '
        'reason: "prenode unapproved"; summary: "loop exhausted"; '
        "blocked on: draft:X" in text
    )
    assert "…" not in text
    assert "chars)" not in text


def test_startup_report_row_bounds_a_case_study_sized_summary(monkeypatch) -> None:
    """With the summary head turned down to 1,200, the head is served with the
    size of what stayed behind the retrieval call, so the remainder plus the
    head is the field's own length. The shipped head is held open; this pins
    the machinery the knob controls."""
    monkeypatch.setattr(_subs, "_REPORT_SUMMARY_CHARS", 1200)
    text = _blocker_brief([
        {"role_set": "calculator", "round": 2, "summary": _CASE_STUDY_SUMMARY},
    ])
    served = text.partition('summary: "')[2].split('"')[0]
    assert served.endswith("Section three is partial. Sect… (+3219 chars)")
    assert len(served) == 1200 + len("… (+3219 chars)")
    assert 1200 + 3219 == len(" ".join(_CASE_STUDY_SUMMARY.split()))


def test_startup_blocker_row_bounds_its_obstruction_too(monkeypatch) -> None:
    """Both free-text fields the row carries have a head, not just the summary."""
    monkeypatch.setattr(_subs, "_REPORT_BLOCKED_ON_CHARS", 1200)
    text = _blocker_brief([
        {"role_set": "calculator", "round": 2, "summary": "blocked",
         "blocked_on": _CASE_STUDY_BLOCKED_ON},
    ])
    assert "and the scheme is still unchosen" not in text
    obstruction = text.partition("blocked on: ")[2]
    assert obstruction.endswith("convention choice. con… (+732 chars)")
    assert 1200 + 732 == len(_CASE_STUDY_BLOCKED_ON)


def test_startup_bundle_stays_bounded_across_the_whole_blocker_slice(monkeypatch) -> None:
    """Five rows is the producer's limit and every field on them is written by
    an agent at whatever length it chose; with the heads turned down, the
    block's size is set by them rather than by the reports."""
    monkeypatch.setattr(_subs, "_REPORT_SUMMARY_CHARS", 1200)
    monkeypatch.setattr(_subs, "_REPORT_BLOCKED_ON_CHARS", 1200)
    text = _blocker_brief([
        {"role_set": "calculator", "round": index,
         "summary": _CASE_STUDY_SUMMARY, "blocked_on": _CASE_STUDY_BLOCKED_ON}
        for index in range(5)
    ])
    assert len(text) < 16_000
    # The same five reports served whole are over three times that, before any
    # of the render's own scaffolding.
    whole = 5 * (len(" ".join(_CASE_STUDY_SUMMARY.split()))
                 + len(_CASE_STUDY_BLOCKED_ON))
    assert whole > 31_000


def test_injected_target_content_renders() -> None:
    # comm.write_brief injects the target's deliverables / suggested_stages /
    # one_off_instructions into the payload; the formatter surfaces them.
    text = format_comm_get_brief({
        "target_id": "t1",
        "role_set": "calculator",
        "payload": {
            "deliverables": ["the one-loop beta function"],
            "suggested_stages": ["regularize", "renormalize"],
            "one_off_instructions": ["use MS-bar"],
        },
    })
    assert "Deliverables:" in text
    assert "  - the one-loop beta function" in text
    assert "Suggested Stages:" in text
    assert "  1. regularize" in text
    assert "  2. renormalize" in text
    assert "Additional instructions for this target:" in text
    assert "  - use MS-bar" in text


def test_partner_report_pointers_render_as_read_instructions() -> None:
    # Backend-filled loop-partner ids render as action lines: the re-briefed
    # author reads its critic's feedback; the critic reads the report under
    # review. At most one id appears on a real brief.
    author_view = format_comm_get_brief({
        "role_set": "calculator",
        "payload": {"critic_report_id": "report-c1"},
    })
    assert (
        'Critic feedback on your prior round: read '
        'comm.get_report("report-c1", full=true) before resuming.' in author_view
    )
    critic_view = format_comm_get_brief({
        "role_set": "calculator-critic",
        "payload": {"author_report_id": "report-a1"},
    })
    assert (
        'The report under review: read '
        'comm.get_report("report-a1", full=true) first.' in critic_view
    )
    # An author no Critic reviews reads its own previous round's report.
    scout_view = format_comm_get_brief({
        "role_set": "scout",
        "payload": {"prior_report_id": "report-s0"},
    })
    assert (
        "Your prior round's report: read "
        'comm.get_report("report-s0", full=true) before resuming.' in scout_view
    )


def test_no_partner_pointer_lines_without_ids() -> None:
    text = format_comm_get_brief({"role_set": "calculator", "payload": {}})
    assert "comm.get_report" not in text


def test_superseded_revision_report_renders_as_a_read_instruction() -> None:
    # A bumping edit supersedes the loop's briefs and judgments; its reports
    # survive and carry the critic's findings. The first brief of the bumped
    # revision names that report, or the dispatch has to rediscover it by hand.
    text = format_comm_get_brief({
        "brief": {"role_set": "calculator", "payload": {"objective": "do X"}},
        "superseded_report_id": "report-r0",
    })
    assert (
        "This target was edited onto a fresh revision. The superseded "
        "revision's closing report carries its findings: read "
        'comm.get_report("report-r0", full=true).'
        in text
    )


def test_an_abandoned_brief_leads_with_the_stop_notice() -> None:
    # The body still serves — it is the record of what the failed dispatch was
    # told — but a zombie subagent re-reading it must stop, so the notice leads.
    text = format_comm_get_brief({
        "brief": {"role_set": "calculator", "payload": {"objective": "do X"}},
        "abandoned": True,
    })
    assert text.splitlines()[0] == (
        "This brief was abandoned — its dispatch was declared failed. Do not "
        "continue this task and do not write a report against it; end your turn."
    )
    assert "Objective: do X" in text


def test_an_ordinary_brief_carries_no_stop_notice() -> None:
    text = format_comm_get_brief({
        "brief": {"role_set": "calculator", "payload": {"objective": "do X"}},
    })
    assert text.splitlines()[0] == "Brief:"


def test_no_superseded_report_line_without_an_id() -> None:
    # Nothing to point at renders nothing: the ordinary case is a brief on the
    # revision it was written under.
    text = format_comm_get_brief({
        "brief": {"role_set": "calculator", "payload": {"objective": "do X"}},
        "superseded_report_id": None,
    })
    assert "fresh revision" not in text
    assert "comm.get_report" not in text


def test_write_up_directory_renders() -> None:
    # Writer/Writer-Critic/Editor get a backend-filled write_up_directory. A
    # payload-only fill is inert: the agent reads the *rendered* brief, so a
    # stored-but-unrendered path is exactly the "agent invents its own directory"
    # bug the field exists to prevent.
    text = format_comm_get_brief({
        "role_set": "writer",
        "payload": {"write_up_directory": "write-up"},
    })
    assert "Write-up directory: write-up" in text


def test_graph_references_render() -> None:
    # comm.write_brief FK-checks each graph_references entry against the graph and
    # persists it; the dispatched subagent is the only reader of this render, so an
    # unrendered reference is validated, stored, and never delivered
    # (communication-files.md §Briefs: "compact references to graph/frontier/prenode
    # surfaces the role should inspect").
    text = format_comm_get_brief({
        "role_set": "calculator",
        "payload": {
            "objective": "do X",
            "graph_references": ["one-loop-beta", "draft:two-loop"],
        },
    })
    assert "Graph references to inspect:" in text
    assert "  - `one-loop-beta`" in text
    assert "  - `draft:two-loop`" in text


def test_no_graph_reference_lines_without_references() -> None:
    text = format_comm_get_brief({"role_set": "calculator", "payload": {"objective": "do X"}})
    assert "Graph references" not in text


def _worklist_brief(open_prenodes: list, judgments: dict) -> str:
    return format_comm_get_brief({
        "brief": {"target_id": "t1", "role_set": "calculator",
                  "payload": {"objective": "do X"}},
        "startup": None,
        "open_prenodes": open_prenodes,
        "worklist_judgments": judgments,
    })


def _prenode(handle: str, description: str) -> SimpleNamespace:
    return SimpleNamespace(draft_handle=handle, description=description)


def test_open_prenode_worklist_renders_the_verdict_under_the_prenode() -> None:
    """The round-start worklist: one entry per open prenode on the target, the
    standing judgment (verdict, feedback, diff) indented under the one that
    carries it. An unjudged prenode is its entry line alone."""
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0"),
         _prenode("draft:BETA", "Vacuum energy density")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 0,
            "verdict": "SERIOUS", "feedback": "the contour is wrong",
            "suggested_diff": "close the contour in the lower half-plane",
        }]},
    )
    assert text.endswith(
        "Open prenodes on this target (2), whichever round emitted them:\n"
        "  - draft:ALPHA: Residue at s=0\n"
        "    latest critic verdict (calculator-critic r0): SERIOUS\n"
        "    feedback: the contour is wrong\n"
        "    suggested diff (independently verify it — do not paste):\n"
        "    close the contour in the lower half-plane\n"
        "  - draft:BETA: Vacuum energy density"
    )


def test_open_prenode_without_a_diff_renders_verdict_and_feedback_only() -> None:
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 2,
            "verdict": "MINOR", "feedback": "prose nit",
        }]},
    )
    assert "    latest critic verdict (calculator-critic r2): MINOR" in text
    assert "    feedback: prose nit" in text
    assert "suggested diff" not in text


def test_every_critic_that_judged_a_prenode_renders_under_it() -> None:
    """One row per critic role-set, all of them served: the block is the whole
    standing position on the prenode, not the newest slice of it."""
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [
            {"critic_role_set": "calculator-critic", "round": 1,
             "verdict": "SERIOUS", "feedback": "the contour is wrong"},
            {"critic_role_set": "coder-critic", "round": 0,
             "verdict": "NOISSUE", "feedback": "the script reproduces it"},
        ]},
    )
    assert "    latest critic verdict (calculator-critic r1): SERIOUS" in text
    assert "    latest critic verdict (coder-critic r0): NOISSUE" in text


def test_a_multi_line_diff_stays_inside_the_prenode_entry() -> None:
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0"),
         _prenode("draft:BETA", "Vacuum energy density")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 0,
            "verdict": "SERIOUS", "feedback": "the contour is wrong",
            "suggested_diff": "- close in the upper half-plane\n\n+ close in the lower half-plane",
        }]},
    )
    assert (
        "    suggested diff (independently verify it — do not paste):\n"
        "    - close in the upper half-plane\n"
        "\n"
        "    + close in the lower half-plane\n"
        "  - draft:BETA: Vacuum energy density" in text
    )


def test_no_worklist_block_without_open_prenodes() -> None:
    # A targetless brief and a target whose prenode set is empty both arrive
    # here as an empty list; an empty heading would read as a truncated worklist.
    assert "Open prenodes" not in _worklist_brief([], {})
    assert "Open prenodes" not in format_comm_get_brief(
        {"role_set": "calculator", "payload": {"objective": "do X"}}
    )


def test_a_prenode_judged_noissue_by_every_critic_is_listed_not_dumped() -> None:
    """A NOISSUE-only prenode calls for no action: it is named on one line and
    its judgment body stays behind graph.get_prenode; the count still covers
    the whole worklist."""
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0"),
         _prenode("draft:BETA", "Vacuum energy density")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "NOISSUE", "feedback": "checks ran, all reproduce",
            "counts": True,
        }],
         "draft:BETA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": "step 3 unsupported",
        }]},
    )
    assert "Judged `NOISSUE` by every critic, nothing to act on: draft:ALPHA" in text
    assert "checks ran, all reproduce" not in text
    assert "  - draft:ALPHA" not in text
    assert "Open prenodes on this target (2)" in text
    assert "    feedback: step 3 unsupported" in text


def test_a_mixed_verdict_prenode_stays_in_the_full_dump() -> None:
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [
            {"critic_role_set": "calculator-critic", "round": 1,
             "verdict": "NOISSUE", "feedback": "algebra reproduces"},
            {"critic_role_set": "coder-critic", "round": 1,
             "verdict": "WARNING", "feedback": "script path fragile"},
        ]},
    )
    assert "Judged `NOISSUE`" not in text
    assert "    feedback: algebra reproduces" in text


def test_an_unjudged_prenode_is_never_swept_into_the_noissue_line() -> None:
    text = _worklist_brief([_prenode("draft:ALPHA", "Residue at s=0")], {})
    assert "Judged `NOISSUE`" not in text
    assert "  - draft:ALPHA: Residue at s=0" in text


def test_an_oversize_render_drops_judgment_bodies_but_keeps_verdicts(
    monkeypatch,
) -> None:
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 300)
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": "F" * 400,
            "suggested_diff": "D" * 200,
        }]},
    )
    assert "too large to inline" in text
    assert "`graph.get_prenode`" in text
    assert "latest critic verdict (calculator-critic r1): WARNING" in text
    assert "FFFF" not in text
    assert "DDDD" not in text
    # The brief document itself is never the part that gives way.
    assert "Objective: do X" in text


def test_an_oversize_render_still_names_every_prenode(monkeypatch) -> None:
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 300)
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0"),
         _prenode("draft:BETA", "Vacuum energy density"),
         _prenode("draft:GAMMA", "Boundary term")],
        {"draft:ALPHA": [{"critic_role_set": "calculator-critic", "round": 1,
                          "verdict": "WARNING", "feedback": "F" * 400}],
         "draft:BETA": [{"critic_role_set": "calculator-critic", "round": 1,
                         "verdict": "NOISSUE", "feedback": "N" * 100, "counts": True}]},
    )
    assert "Judged `NOISSUE` by every critic, nothing to act on: draft:BETA" in text
    assert "  - draft:ALPHA: Residue at s=0" in text
    # An unjudged prenode keeps its entry line in the compact block too.
    assert "  - draft:GAMMA: Boundary term" in text


def test_a_render_under_the_budget_keeps_judgment_bodies_inline() -> None:
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": "short and inline",
        }]},
    )
    assert "    feedback: short and inline" in text
    assert "too large to inline" not in text


def test_an_oversize_render_without_a_worklist_is_left_alone(monkeypatch) -> None:
    # Nothing to degrade: a giant brief with no open prenodes renders as-is.
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 100)
    text = format_comm_get_brief({
        "brief": {"target_id": "t1", "role_set": "calculator",
                  "payload": {"objective": "X" * 500}},
        "startup": None,
        "open_prenodes": [],
        "worklist_judgments": {},
    })
    assert "X" * 500 in text


def test_the_oversize_swap_leaves_the_startup_block_intact(monkeypatch) -> None:
    """The compact worklist replaces exactly the worklist slice; the startup
    block appended after it survives in content and position."""
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 300)
    text = format_comm_get_brief({
        "brief": {"target_id": "t1", "role_set": "calculator",
                  "payload": {"objective": "do X"}},
        "startup": {
            "subscriptions": {"s": {"subscription_id": "s", "status": "ok",
                                    "summary": "3 prenodes awaiting review"}},
            "warnings": ["maple unavailable"],
        },
        "open_prenodes": [_prenode("draft:ALPHA", "Residue at s=0")],
        "worklist_judgments": {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": "F" * 400,
        }]},
    })
    assert "too large to inline" in text
    assert "FFFF" not in text
    assert "Startup state:" in text
    assert "Warnings:\n  - maple unavailable" in text
    assert text.index("too large to inline") < text.index("Startup state:")


def test_the_budget_counts_utf8_bytes_not_characters(monkeypatch) -> None:
    """400 Greek alphas are 400 characters but 800 utf-8 bytes: a budget the
    character count fits under still trips when the wire bytes exceed it."""
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 800)
    feedback = "α" * 400
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": feedback,
        }]},
    )
    assert "too large to inline" in text
    assert feedback not in text


def test_the_budget_counts_escaped_wire_bytes(monkeypatch) -> None:
    """Harness caps bind on JSON-escaped bytes: 300 backslash pairs are 600 raw
    bytes but 1200 on the wire. A budget the raw byte count fits under still
    trips when the escaped bytes exceed it."""
    from openphysics.formatting import comm as comm_formatting

    monkeypatch.setattr(comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", 950)
    feedback = "\\a" * 300  # 600 raw bytes; each backslash doubles when escaped
    text = _worklist_brief(
        [_prenode("draft:ALPHA", "Residue at s=0")],
        {"draft:ALPHA": [{
            "critic_role_set": "calculator-critic", "round": 1,
            "verdict": "WARNING", "feedback": feedback,
        }]},
    )
    assert "too large to inline" in text
    assert feedback not in text


# --- the startup bundle's own degradation lever (the second fallback) -------


def test_a_startup_report_row_alone_can_overrun_the_budget_and_is_degraded() -> None:
    """The per-field caps on an act-now row sit far above the brief's budget, so
    one report summary can overrun it by itself. The lever is the row's own
    depth — the same `short_form` marking `workflow.get_status` applies under
    its budget — leaving the brief document and the row's actionable segments
    whole."""
    rows = [{"role_set": "calculator", "round": 2, "summary": "S" * 100_000,
             "blocked_on": "draft:X", "checklist_total": 4,
             "checklist_unchecked": 1}]
    text = _blocker_brief(rows)

    assert rows[0]["short_form"] is True
    assert len(text.encode("utf-8")) < comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    # Everything that makes the row actionable survives the cut.
    assert "- calculator r2: 1 unchecked of 4;" in text
    assert "blocked on: draft:X" in text
    assert "… (+90000 chars)" in text
    # And the brief document itself never gives way.
    assert "Objective: do X" in text


def test_the_startup_lever_stops_as_soon_as_the_render_fits() -> None:
    """Oldest first, and no further than the budget needs: the freshest blocker
    is the last to lose depth."""
    # Two full rows overrun the budget; one full row plus one short-form row
    # fits under it, so the lever must stop after the older row.
    full = (
        comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
        - _subs._REPORT_SUMMARY_SHORT_CHARS
        - 5_000
    )
    rows = [
        {"role_set": "calculator", "round": 3, "summary": "N" * full,
         "created_at": "2026-05-02T00:00:00Z"},
        {"role_set": "calculator", "round": 2, "summary": "O" * full,
         "created_at": "2026-05-01T00:00:00Z"},
    ]
    _blocker_brief(rows)

    assert rows[1].get("short_form") is True
    assert rows[0].get("short_form") is None


def test_a_brief_within_the_budget_leaves_its_startup_rows_at_full_depth() -> None:
    rows = [{"role_set": "calculator", "round": 2, "summary": "loop exhausted"}]
    text = _blocker_brief(rows)

    assert "short_form" not in rows[0]
    assert 'summary: "loop exhausted"' in text


def test_a_full_act_now_inbox_of_oversize_rows_still_fits_the_budget() -> None:
    """Depth alone is not a lever that can close: a degraded row is bounded, not
    free, and the act-now slices carry up to ten rows apiece. Ten of them at the
    short head clear the budget twice over, so rows are shed oldest-first with
    the count stated — and the brief document survives, which is the invariant
    the whole guard exists for."""
    rows = [
        {"role_set": "calculator", "round": index, "summary": "S" * 100_000,
         "blocked_on": "B" * 100_000, "created_at": f"2026-05-{index + 1:02d}T00:00:00Z"}
        for index in range(10)
    ]
    text = _blocker_brief(rows)

    assert _wire_bytes(text) < comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    assert "Objective: do X" in text
    # The freshest blockers survive; the older ones are named as a count.
    assert "- calculator r9:" in text
    assert all(row.get("short_form") for row in rows)
    shed = [row for row in rows if row.get("omitted")]
    assert shed and all(row["round"] < 9 for row in shed)
    assert f"- (+{len(shed)} older, not shown.)" in text


def test_a_degraded_row_bounds_every_field_it_carries_not_just_the_summary() -> None:
    """The hole depth-shedding used to leave: `blocked_on` and the checklist's
    text and reason are written by the same author under the same open knobs, so
    a row degraded on its summary alone still cost whatever those ran to."""
    rows = [{
        "role_set": "calculator", "round": 2, "summary": "short enough",
        "blocked_on": "B" * 100_000,
        "checklist_total": 4, "checklist_unchecked": 1,
        "first_unchecked": {"text": "T" * 100_000, "reason": "R" * 100_000},
    }]
    text = _blocker_brief(rows)

    assert _wire_bytes(text) < comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    assert rows[0].get("short_form") is True
    # Every field is served at the short head, each naming its own remainder.
    assert text.count("… (+90000 chars)") == 3
    assert 'summary: "short enough"' in text


def test_the_shed_lever_is_not_reached_when_depth_alone_suffices() -> None:
    rows = [
        {"role_set": "calculator", "round": index, "summary": "S" * 30_000,
         "created_at": f"2026-05-{index + 1:02d}T00:00:00Z"}
        for index in range(2)
    ]
    text = _blocker_brief(rows)

    assert _wire_bytes(text) < comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    assert not any(row.get("omitted") for row in rows)
    assert "not shown" not in text


def test_the_shed_lever_leaves_an_already_seen_row_alone() -> None:
    """A row this session already saw is one identity line: shedding it would
    spend a row that costs almost nothing, and the count would name a row the
    reader never had. Not reachable from the brief today — only the status
    serve's cursor marks `unchanged`, and that path renders these blocks
    through `status_assembly`'s styled row — so the guard is the lever's own,
    not a caller's invariant."""
    rows = [
        {"role_set": "calculator", "round": 0, "unchanged": True,
         "summary": "already seen", "created_at": "2026-05-01T00:00:00Z"},
    ] + [
        {"role_set": "calculator", "round": index, "summary": "S" * 100_000,
         "created_at": f"2026-05-{index + 1:02d}T00:00:00Z"}
        for index in range(1, 9)
    ]
    text = _blocker_brief(rows)

    assert _wire_bytes(text) < comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    assert rows[0].get("omitted") is None
    assert rows[0].get("short_form") is None
    assert 'summary: "already seen"' in text
    assert any(row.get("omitted") for row in rows[1:])


# --- the file-product block and the critic worklist's own lever -------------


def _authors_brief(file_products, target_completion=()) -> dict:
    return {
        "brief": {
            "target_id": "target-1",
            "role_set": "writer",
            "payload": {"objective": "draft the section"},
        },
        "startup": None,
        "file_products": list(file_products),
        "target_completion": list(target_completion),
    }


def _verdict(**overrides) -> dict:
    row = {
        "critic_role_set": "writer-critic",
        "round": 1,
        "verdict": "SERIOUS",
        "counts": True,
        "vanished": False,
        "feedback": "the derivation is missing",
        "suggested_diff": None,
    }
    row.update(overrides)
    return row


def test_the_file_product_block_inlines_the_feedback_and_the_diff() -> None:
    text = format_comm_get_brief(
        _authors_brief([{
            "ref": "write-up/section-3.md", "kind": "file",
            "verdicts": [_verdict(suggested_diff="add the derivation from S2")],
        }])
    )

    assert "Your files (1)" in text
    assert "comm.get_judgments" in text
    assert "write-up/section-3.md  —  SERIOUS (writer-critic, round 1)" in text
    assert "    the derivation is missing" in text
    assert "    Suggested diff: add the derivation from S2" in text


def test_a_lapsed_and_a_deleted_file_product_say_which() -> None:
    text = format_comm_get_brief(
        _authors_brief([
            {"ref": "write-up/a.md", "kind": "file",
             "verdicts": [_verdict(verdict="WARNING", counts=False)]},
            {"ref": "write-up/b.md", "kind": "file",
             "verdicts": [_verdict(counts=False, vanished=True)]},
        ])
    )

    assert "WARNING (writer-critic, round 1; lapsed — changed since)" in text
    assert "SERIOUS (writer-critic, round 1; deleted since)" in text


def test_a_restaffed_loop_renders_one_line_per_critic() -> None:
    text = format_comm_get_brief(
        _authors_brief([{
            "ref": "write-up/section-3.md", "kind": "file",
            "verdicts": [
                _verdict(critic_role_set="writer-critic"),
                _verdict(critic_role_set="digester-critic--writer-critic",
                         verdict="NOISSUE"),
            ],
        }])
    )

    assert "SERIOUS (writer-critic, round 1)" in text
    assert "NOISSUE (digester-critic--writer-critic, round 1)" in text


def test_the_compaction_ladder_drops_the_diffs_then_the_feedback_then_the_block(
    monkeypatch,
) -> None:
    """Five levers in order, the prenode one first. Each step is exercised by
    growing the body until only the next one can bring the render under."""
    filler = "x" * 30_000

    def _render(budget: int) -> str:
        monkeypatch.setattr(
            comm_formatting, "GET_BRIEF_INLINE_BUDGET_BYTES", budget
        )
        return format_comm_get_brief(
            _authors_brief(
                [{
                    "ref": "write-up/section-3.md", "kind": "file",
                    "verdicts": [_verdict(
                        feedback=f"first line\n{filler}",
                        suggested_diff=filler,
                    )],
                }],
                target_completion=[{
                    "critic_role_set": "writer-critic", "round": 1,
                    "verdict": "WARNING", "counts": True,
                    "feedback": "the introduction overpromises",
                    "suggested_diff": filler,
                }],
            )
        )

    full = _render(10_000_000)
    assert full.count(filler) == 3

    # Step 2: the whole-work diff goes first.
    stepped = _render(80_000)
    assert stepped.count(filler) == 2
    assert "the introduction overpromises" in stepped

    # Steps 3 and 4: the file diff, then the feedback to its first line.
    stepped = _render(2_000)
    assert filler not in stepped
    assert "    first line" in stepped

    # Step 5: the block collapses to its count and the routing line.
    stepped = _render(200)
    assert "Your files (1) — read them with comm.get_judgments." in stepped


def test_the_critic_worklists_changed_since_list_caps_at_eight() -> None:
    entry = {
        "ref": "code/one-loop.1", "kind": "directory", "hash": "abc",
        "counts": False, "approved": False, "vanished": False,
        "verdict": "NOISSUE", "round": 1,
        "changed_since": [f"code/one-loop.1/f{index}.py" for index in range(11)],
    }
    lines = comm_formatting._critic_product_lines(
        {"to_judge": [entry], "standing": []}
    )

    assert any("(+3 more)" in line for line in lines)
    assert not any("f8.py" in line for line in lines)


def test_the_critic_worklists_own_lever_drops_the_changed_since_details() -> None:
    entry = {
        "ref": "code/one-loop.1", "kind": "directory", "hash": "abc",
        "counts": False, "approved": False, "vanished": False,
        "verdict": "NOISSUE", "round": 1,
        "changed_since": ["code/one-loop.1/poles.py"],
    }
    compact = comm_formatting._critic_product_lines(
        {"to_judge": [entry], "standing": []}, compact=True
    )

    assert any("changed since" in line for line in compact)
    assert not any("poles.py" in line for line in compact)
    assert any("abc" in line and "NOISSUE" in line for line in compact)


def test_a_compacted_completion_keeps_the_lapse_and_routes_to_full_details() -> None:
    paths = [f"write-up/{index}-" + "directory/" * 250 + "result.md" for index in range(8)]
    verdict = _verdict(kind="target_completion", counts=False, changed_since=paths)
    brief = _authors_brief([], [verdict])
    brief["brief"]["payload"]["objective"] = "a" * 27_000

    text = format_comm_get_brief(brief)

    assert _wire_bytes(text) <= comm_formatting.GET_BRIEF_INLINE_BUDGET_BYTES
    assert "lapsed — the work changed since" in text
    assert "Read what changed with `comm.get_judgments`." in text
    assert not any(path in text for path in paths)


def test_a_changed_directory_member_stays_on_its_verdict_line() -> None:
    verdict = _verdict(counts=False, changed_since=["code/first\nsecond.txt"])
    brief = _authors_brief([{"ref": "code", "kind": "directory", "verdicts": [verdict]}])
    text = format_comm_get_brief(brief)

    assert 'changed since: "code/first\\nsecond.txt"' in text
