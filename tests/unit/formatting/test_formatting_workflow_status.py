"""``format_workflow_get_status`` — the tiered agent render (WS7 assembly).

Pins the get-status-target-renders conventions: a deterministic headline
from act-now facts, tier order (act_now → workload → context → reference),
action-semantic labels with no producer-name headings, the §5
totals-vs-deltas invariant (bare numbers are totals; motion carries its own
marker), and the datum contracts (retrieval call on blocker rows, next
dispatch on loop rows, ``[reopened]`` visible on the row). Blocks without a
styled renderer (dashboard-profile blocks like ``staff_roster``) fall back
to the shared ``render_subscription`` form, whose overflow/budget machinery
is pinned directly.
"""

from __future__ import annotations

import pytest

from openphysics.formatting import format_workflow_get_status
from openphysics.formatting import status_assembly as _assembly
from openphysics.formatting import subscriptions as _subs
from openphysics.formatting.subscriptions import render_subscription


def _curated(subscription_id: str, summary: str, data: dict, status: str = "available") -> dict:
    return {"subscription_id": subscription_id, "summary": summary, "data": data,
            "warnings": [], "status": status}


def _populated() -> dict:
    return {
        "serve": {"mode": "delta", "first_serve": False},
        "subscriptions": {
            "project_description": _curated(
                "project_description", "Project description.",
                {"research_question": "Q", "conventions": ["c1", "c2"]}),
            "pokes": _curated(
                "pokes", "1 poke(s) active.",
                {"pokes": {"curator": {"suggested": True, "count": 15, "threshold": 10,
                                       "delta_since_last_serve": 3,
                                       "reason": "unused by the styled render"}}}),
            "recent_blockers": _curated(
                "recent_blockers", "1 recent blocker(s).",
                {"recent_blockers": [
                    {"role_set": "calculator", "round": 2, "target_id": "t9",
                     "target_label": "Two-loop sunset counterterm",
                     "summary": "Could not extract the tadpole pole",
                     "checklist_total": 4, "checklist_unchecked": 1,
                     "first_unchecked": {
                         "text": "Extract the 1/eps pole of the sunset",
                         "reason": "the epsilon-expansion convention is unfixed"},
                     "blocked_on": "convention choice — needs the user"},
                ]}),
            "recent_incomplete_warnings": _curated(
                "recent_incomplete_warnings", "1 recent incomplete-warning(s).",
                {"recent_incomplete_warnings": [
                    {"role_set": "writer", "round": 2, "target_id": "t3",
                     "target_label": "Section three", "summary": "section 3 partial"}]}),
            "dispatch_state": _curated(
                "dispatch_state", "Dispatch state for 2 active target(s).",
                {"dispatch_state": [
                    {"target_id": "t1", "label": "TARGET_A", "state": "inflight",
                     "latest_author_round": 3, "latest_critic_round": 2,
                     "awaiting": "critic", "reopened": False,
                     "next_dispatch": {"role_set": "calculator-critic", "round": 3}},
                    {"target_id": "t2", "label": "TARGET_B", "state": "queued",
                     "latest_author_round": 0, "latest_critic_round": 0,
                     "awaiting": "author", "reopened": True,
                     "next_dispatch": None}]}),
            "prenode_state": _curated(
                "prenode_state", "5 prenode(s); 2 approved-pending-curation.",
                {"total_prenodes": 5, "approved_pending_curation": 2, "unapproved": 3,
                 "delta_since_last_serve": 2}),
            "verification_frontier_summary": _curated(
                "verification_frontier_summary", "8 verification-frontier node(s).",
                {"top_labels": ["X", "Y"], "count": 8}),
            "review_blockers_summary": _curated(
                "review_blockers_summary", "5 review blocker(s); 2 pending-closure node(s).",
                {"review_blocker_count": 5, "review_blockers": ["A"],
                 "pending_closure_count": 2, "pending_closure": ["B"]}),
            "workflow_knobs": _curated(
                "workflow_knobs", "Workflow knobs.",
                {"knobs": {"max_rounds": 6, "auto_target": False}}),
        },
        "warnings": [],
    }


def test_headline_leads_with_act_now_facts() -> None:
    text = format_workflow_get_status(_populated())
    lines = text.splitlines()
    assert lines[0] == "Workflow Status"
    headline = lines[1]
    assert "1 blocked target needs routing" in headline
    # The curation count renders once — on its POKE row; a headline clause
    # whose producing block also renders would state the datum twice.
    assert "prenodes await curation" not in headline


def test_tier_order_act_now_workload_context() -> None:
    text = format_workflow_get_status(_populated())
    blocked = text.index("BLOCKED")
    targets = text.index("Active targets:")
    knobs = text.index("Workflow knobs:")
    assert blocked < targets < knobs
    assert "Act now:" in text


def test_workflow_knobs_render_deviations_only() -> None:
    text = format_workflow_get_status(_populated())
    # max_rounds 6 deviates from the shipped default and renders; auto_target
    # False IS the default, so a default-configured knob costs no line.
    assert "max_rounds 6" in text
    assert "auto_target" not in text


def test_poke_line_is_total_plus_marked_delta() -> None:
    # §5 invariant: the bare number is the total; motion is the annotation.
    text = format_workflow_get_status(_populated())
    assert (
        "- POKE curator: 15 prenodes await curation "
        "(+3 since your last workflow.get_status)." in text
    )
    # No mechanism/threshold noise in render text.
    assert "threshold" not in text


def test_stage_drift_renders_beside_the_other_pokes() -> None:
    # Stage narratives that no longer describe their products are attention the
    # same shape as the curation pile — and the row names the drifted Stages,
    # since the instruction dispatches repair per Stage.
    payload = _populated()
    payload["subscriptions"]["pokes"]["data"]["pokes"]["stage_drift"] = {
        "suggested": True,
        "count": 2,
        "handles": ["draft:alpha", "draft:beta"],
        "reason": "unused by the styled render",
    }
    text = format_workflow_get_status(payload)
    assert (
        "- POKE stage drift: 2 Stage(s) behind the graph: "
        "draft:alpha, draft:beta." in text
    )


def test_stage_drift_row_survives_a_missing_handle_list() -> None:
    payload = _populated()
    payload["subscriptions"]["pokes"]["data"]["pokes"]["stage_drift"] = {
        "suggested": True, "count": 1, "reason": "unused by the styled render",
    }
    text = format_workflow_get_status(payload)
    assert "- POKE stage drift: 1 Stage(s) behind the graph." in text


def test_blocker_row_carries_label_and_retrieval_call() -> None:
    text = format_workflow_get_status(_populated())
    # The row head already carries target, role_set, and round; the retrieval
    # pointer is the bare tool name, never a re-print of those arguments.
    assert (
        "- BLOCKED Two-loop sunset counterterm — calculator r2: "
        '1 unchecked of 4; first unchecked: "Extract the 1/eps pole of the '
        'sunset"; reason: "the epsilon-expansion convention is unfixed"; '
        'summary: "Could not extract the tadpole pole"; blocked on: '
        "convention choice — needs the user. Report: comm.get_report." in text
    )


def test_report_row_states_the_verdict_from_the_checklist() -> None:
    """The row's verdict segments come from the structured checklist: how many
    items are unchecked, out of how many, and the first unchecked item's own
    text and reason — the fields whose position is fixed."""
    text = format_workflow_get_status(_one_report(
        {"id": "c1", "role_set": "writer", "round": 4, "target_id": "t3",
         "target_label": "Section three", "summary": "Section three is partial.",
         "checklist_total": 7, "checklist_unchecked": 3,
         "first_unchecked": {
             "text": "State the renormalization scheme in the introduction",
             "reason": "the scheme is still under discussion with the user"}}))
    assert (
        "- INCOMPLETE Section three — writer r4: 3 unchecked of 7; "
        'first unchecked: "State the renormalization scheme in the '
        'introduction"; reason: "the scheme is still under discussion with '
        'the user"; summary: "Section three is partial.". '
        "Report: comm.get_report." in text
    )


def test_a_head_that_contradicts_the_verdict_does_not_move_it() -> None:
    """A report's ``summary`` is prose its author positions freely, and heads
    that read as a clean pass sit on reports the flags mark blocked. The row's
    verdict is its flag and its checklist; the head is orientation, and it is
    served after them."""
    text = format_workflow_get_status(_one_blocker(
        {"id": "c1", "role_set": "calculator", "round": 3, "target_id": "t9",
         "target_label": "Two-loop sunset counterterm",
         "summary": "All success criteria are met and nothing is blocking. "
                    + "Detail follows. " * 40,
         "checklist_total": 5, "checklist_unchecked": 3,
         "first_unchecked": {
             "text": "Reproduce the published 1/eps coefficient",
             "reason": "stuck on the convention: no coefficient can be compared "
                       "until the user picks one"},
         "blocked_on": "convention choice — needs the user"}))
    row = next(line for line in text.splitlines() if line.startswith("- BLOCKED"))
    assert row.startswith(
        "- BLOCKED Two-loop sunset counterterm — calculator r3: 3 unchecked of 5; "
        'first unchecked: "Reproduce the published 1/eps coefficient"; '
        'reason: "stuck on the convention: no coefficient can be compared '
        'until the user picks one"; '
    )
    # The misleading head is present, and after the verdict it contradicts.
    assert row.index("3 unchecked of 5") < row.index("All success criteria are met")
    assert row.endswith(
        "blocked on: convention choice — needs the user. Report: comm.get_report."
    )


def test_row_carries_one_terminal_stop_before_the_retrieval_call() -> None:
    """``blocked_on`` is the row's one unquoted field, so its author's own full
    stop lands where the row appends its own. The row supplies exactly one."""
    text = format_workflow_get_status(_one_blocker(
        {"id": "c1", "role_set": "calculator", "round": 3, "target_id": "t9",
         "target_label": "Two-loop sunset counterterm",
         "blocked_on": "the user has to pick a convention."}))
    row = next(line for line in text.splitlines() if line.startswith("- BLOCKED"))
    assert row.endswith(
        "blocked on: the user has to pick a convention. Report: comm.get_report."
    )


def _one_report(row: dict) -> dict:
    return {
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {
            "recent_incomplete_warnings": _curated(
                "recent_incomplete_warnings", "1 recent incomplete-warning(s).",
                {"recent_incomplete_warnings": [row]}),
        },
        "warnings": [],
    }


def _one_blocker(row: dict) -> dict:
    return {
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {
            "recent_blockers": _curated(
                "recent_blockers", "1 recent blocker(s).",
                {"recent_blockers": [row]}),
        },
        "warnings": [],
    }


def test_report_row_serves_a_bounded_head_of_the_summary(monkeypatch) -> None:
    """The row's data are the report's own ``summary`` and ``blocked_on``, and
    an agent writes those at whatever length it likes. With the head turned
    down to 1,200, one line's worth reaches the serve and the rest is a
    ``comm.get_report`` away. The shipped head is held open; this pins the
    machinery the knob controls."""
    monkeypatch.setattr(_subs, "_REPORT_SUMMARY_CHARS", 1200)
    tail = "the pole cancels against the counterterm"
    summary = "Section three is partial.\n" * 80 + tail
    text = format_workflow_get_status(_one_report(
        {"id": "c1", "role_set": "writer", "round": 2, "target_id": "t3",
         "target_label": "Section three", "summary": summary}))
    rows = [line for line in text.splitlines() if line.startswith("- INCOMPLETE")]
    # One line, whatever the summary's own line structure was.
    assert len(rows) == 1
    assert tail not in text
    # 1200 chars of head, then the size of what stayed behind the retrieval call.
    assert rows[0].endswith(
        'partial. Section three is partial. Sect… (+920 chars)". '
        "Report: comm.get_report."
    )
    assert len(rows[0]) < 1500


def test_a_blocker_row_bounds_its_obstruction_too(monkeypatch) -> None:
    """Both free-text fields have a head, so with the knob turned down the
    act-now tier the budget never sheds stays bounded by its row count."""
    monkeypatch.setattr(_subs, "_REPORT_BLOCKED_ON_CHARS", 1200)
    tail = "and the scheme is still unchosen"
    text = format_workflow_get_status(_one_blocker(
        {"id": "c1", "role_set": "calculator", "round": 1, "target_id": "t9",
         "target_label": "Two-loop sunset counterterm", "summary": "blocked",
         "blocked_on": "convention choice. " * 100 + tail}))
    assert tail not in text
    row = next(line for line in text.splitlines() if line.startswith("- BLOCKED"))
    obstruction = row.split("blocked on: ")[1]
    assert obstruction.startswith("convention choice. ")
    assert obstruction.endswith(
        "convention choice. con… (+732 chars). Report: comm.get_report."
    )
    # 1200 chars of obstruction, and nothing of the report behind it.
    assert len(obstruction) - len(". Report: comm.get_report.") < 1240


def test_a_row_without_checklist_facts_still_serves_its_summary() -> None:
    """A row whose producer surfaced no checklist — the counts and the first
    unchecked item are simply absent from the row's segments."""
    text = format_workflow_get_status(_one_report(
        {"id": "c1", "role_set": "writer", "round": 2, "target_id": "t3",
         "target_label": "Section three", "summary": "section 3 partial"}))
    assert (
        '- INCOMPLETE Section three — writer r2: summary: "section 3 partial". '
        "Report: comm.get_report." in text
    )


def test_dispatch_state_bounds_its_rows_and_names_the_remainder(monkeypatch) -> None:
    """One row per active target and the user sets how many are active; with
    the row limit turned down to 12, the block states its own remainder rather
    than dropping rows silently."""
    monkeypatch.setattr(_assembly, "_DISPATCH_ROW_LIMIT", 12)
    rows = [
        {"target_id": f"t{index:02d}", "label": f"TARGET_{index:02d}",
         "state": "queued", "latest_author_round": 0, "latest_critic_round": 0,
         "awaiting": "author", "reopened": False, "next_dispatch": None}
        for index in range(15)
    ]
    text = format_workflow_get_status({
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {"dispatch_state": _curated(
            "dispatch_state", "Dispatch state for 15 active target(s).",
            {"dispatch_state": rows})},
        "warnings": [],
    })
    served = [line for line in text.splitlines() if line.startswith("- TARGET_")]
    assert len(served) == 12
    assert "TARGET_11" in text and "TARGET_12" not in text
    assert "- (+3 more active targets — see the dashboard.)" in text


def test_dispatch_row_carries_the_open_unapproved_progress_line() -> None:
    """The loop's progress datum rides a continuation line under its own row:
    a bare current total plus a marked motion annotation. A loop that owes
    nothing and moved nothing stays one line."""
    rows = [
        {"target_id": "t1", "label": "TARGET_A", "state": "inflight",
         "latest_author_round": 1, "latest_critic_round": 1,
         "awaiting": "author", "reopened": False, "next_dispatch": None,
         "open_unapproved": {"count": 3, "delta": -2, "since_round": 0}},
        {"target_id": "t2", "label": "TARGET_B", "state": "queued",
         "latest_author_round": 0, "latest_critic_round": 0,
         "awaiting": "author", "reopened": False, "next_dispatch": None,
         "open_unapproved": {"count": 0, "delta": None, "since_round": None}},
    ]
    text = format_workflow_get_status({
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {"dispatch_state": _curated(
            "dispatch_state", "Dispatch state for 2 active target(s).",
            {"dispatch_state": rows})},
        "warnings": [],
    })
    assert "  open unapproved: 3 (-2 since r0)" in text
    assert "TARGET_B" in text
    assert text.count("open unapproved") == 1


def _relay(data: dict) -> dict:
    return {
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {
            "relay_handoff": _curated(
                "relay_handoff",
                "Handoff from the previous orchestrator thread (2h ago).",
                data),
        },
        "warnings": [],
    }


def test_relay_handoff_caps_every_field_it_inlines(monkeypatch) -> None:
    """The handoff inlines a previous thread's own writing on the act-now tier,
    and every field of it is unbounded at the source; each has a knob, pinned
    here at a small setting."""
    monkeypatch.setattr(_subs, "_RELAY_SUMMARY_CHARS", 2000)
    monkeypatch.setattr(_subs, "_RELAY_NEXT_ACTIONS", 6)
    monkeypatch.setattr(_subs, "_RELAY_NEXT_ACTION_CHARS", 500)
    monkeypatch.setattr(_subs, "_RELAY_BLOCKERS", 4)
    monkeypatch.setattr(_subs, "_RELAY_BLOCKER_CHARS", 450)
    text = format_workflow_get_status(_relay({
        "mode": "handoff", "role_set": "orchestrator", "age": "2h",
        "summary": "S" * 2500,
        "next_actions": [f"action {i}: " + "x" * 600 for i in range(10)],
        "unresolved_blockers": [f"blocker {i}: " + "y" * 500 for i in range(7)],
    }))
    assert f"Summary: {'S' * 2000}… (+500 chars)" in text
    actions = [line for line in text.splitlines() if line.strip().startswith("- action")]
    assert len(actions) == 6
    assert actions[0] == "  - action 0: " + "x" * 490 + "… (+110 chars)"
    assert "  - (+4 more: comm.get_latest_relay.)" in text
    blockers = [line for line in text.splitlines() if line.strip().startswith("- blocker")]
    assert len(blockers) == 4
    assert blockers[0] == "  - blocker 0: " + "y" * 439 + "… (+61 chars)"
    assert "  - (+3 more: comm.get_latest_relay.)" in text


def test_relay_handoff_within_its_caps_renders_whole() -> None:
    text = format_workflow_get_status(_relay({
        "mode": "handoff", "role_set": "orchestrator", "age": "2h",
        "summary": "Closed round 2; sunset blocked on a convention.",
        "next_actions": ["Surface the blocker."],
        "unresolved_blockers": ["Convention ambiguity."],
    }))
    assert "Summary: Closed round 2; sunset blocked on a convention." in text
    assert "  - Surface the blocker." in text
    assert "  - Convention ambiguity." in text
    assert "more: comm.get_latest_relay." not in text


def test_unchanged_report_row_keeps_its_identity_and_drops_its_reason() -> None:
    text = format_workflow_get_status(_one_report(
        {"id": "c1", "role_set": "writer", "round": 2, "target_id": "t3",
         "target_label": "Section three", "summary": "section 3 partial",
         "unchanged": True}))
    assert (
        "- INCOMPLETE Section three — writer r2: unchanged. "
        "Report: comm.get_report." in text
    )
    assert "section 3 partial" not in text


def test_shed_blocks_are_named_in_one_line() -> None:
    payload = _populated()
    payload["serve"]["dropped"] = ["project_description", "workflow_knobs"]
    text = format_workflow_get_status(payload)
    assert (
        "Dropped to fit the reply budget: project_description, workflow_knobs. "
        "Not marked served — your next workflow.get_status offers them again."
        in text
    )


def test_dispatch_rows_carry_next_brief_and_reopened_marker() -> None:
    text = format_workflow_get_status(_populated())
    assert (
        "- TARGET_A [inflight]: author r3 / critic r2 — "
        "next: brief calculator-critic r3." in text
    )
    # Reopened-ness is visible on the row, not inferred; with no report
    # history to name the role-set key, the action clause stands in.
    assert "- TARGET_B [queued] [reopened]:" in text
    assert "next: dispatch author" in text


def _one_dispatch_row(*, state: str, session_first_serve: bool) -> dict:
    """One dispatch row with no next brief to name — the fallthrough hint."""
    return {
        "serve": {
            "mode": "full",
            "first_serve": True,
            "session_first_serve": session_first_serve,
        },
        "subscriptions": {
            "dispatch_state": _curated(
                "dispatch_state", "Dispatch state for 1 active target(s).",
                {"dispatch_state": [
                    {"target_id": "t1", "label": "TARGET_A", "state": state,
                     "latest_author_round": 0, "latest_critic_round": 0,
                     "awaiting": "author", "reopened": False,
                     "next_dispatch": None}]}),
        },
        "warnings": [],
    }


def test_queued_row_on_the_sessions_first_serve_asks_for_direction() -> None:
    # The relay's next action is the previous thread's, and the user has not
    # spoken yet, so the row's action clause is an ask.
    text = format_workflow_get_status(
        _one_dispatch_row(state="queued", session_first_serve=True)
    )
    assert (
        "- TARGET_A [queued]: author r0 / critic r0 — "
        "next: take the user's direction." in text
    )


def test_queued_row_past_the_first_serve_names_the_dispatch() -> None:
    text = format_workflow_get_status(
        _one_dispatch_row(state="queued", session_first_serve=False)
    )
    assert "- TARGET_A [queued]: author r0 / critic r0 — next: dispatch author." in text


def test_a_non_queued_row_keeps_its_dispatch_hint_on_the_first_serve() -> None:
    # The ask is the queued row's: a loop already in flight is past the point
    # where the user's direction is what the next dispatch waits on.
    text = format_workflow_get_status(
        _one_dispatch_row(state="inflight", session_first_serve=True)
    )
    assert (
        "- TARGET_A [inflight]: author r0 / critic r0 — next: dispatch author." in text
    )


@pytest.fixture(params=["styled", "plain"])
def check_dispatch_clause(request):
    def check(row, styled, plain=None, *, opening=False):
        state = row.get("state", "inflight")
        sub = _curated("dispatch_state", "Dispatch state for 1 active target(s).", {
            "dispatch_state": [{"label": "T", "state": state, **row}],
        })
        if request.param == "styled":
            text = format_workflow_get_status({
                "serve": {"session_first_serve": opening},
                "subscriptions": {"dispatch_state": sub},
            })
            assert f"- T [{state}]: author r0 / critic r0 — {styled}." in text.splitlines()
        else:
            clause = styled if plain is None else plain
            assert f"    - T [{state}]: author r0 / critic r0; {clause}" in render_subscription(sub)

    return check


@pytest.mark.parametrize(("action", "clause"), [
    pytest.param(
        {"state": "choose", "side": "critic", "keys": ["calculator-critic", "coder-critic"],
         "round": 2, "rounds": {}},
        "next: brief calculator-critic r2 or coder-critic r2 (a tie: choose one), "
        "or accept the remainder", id="tie-one-round",
    ),
    pytest.param(
        {"state": "choose", "side": "critic", "keys": ["calculator-critic", "coder-critic"],
         "round": None, "rounds": {"calculator-critic": 2, "coder-critic": 3}},
        "next: brief calculator-critic r2 or coder-critic r3 (a tie: choose one), "
        "or accept the remainder", id="tie-different-rounds",
    ),
    pytest.param(
        {"state": "restaff", "side": "critic", "required_tool": "comm.judge_prenode"},
        "restaff with a critic that can use comm.judge_prenode", id="critic-tool",
    ),
    pytest.param(
        {"state": "restaff", "side": "author", "required_tool": "graph.store_prenode"},
        "restaff with an author that can use graph.store_prenode", id="author-tool",
    ),
    pytest.param(
        {"state": "restaff", "side": None, "keys": ["calculator", "coder-critic"],
         "required_tool": "graph.store_prenode"},
        "restaff with a staff member that can use graph.store_prenode "
        "(the user allowed calculator, coder-critic)", id="older-mixed-sides-tool",
    ),
    pytest.param(
        {"state": "restaff", "side": None, "keys": ["writer", "writer-critic", "coder"],
         "required_tool": "graph.store_prenode",
         "required_tools": {"writer": "graph.store_prenode", "writer-critic": "comm.judge_prenode"}},
        "to use an allowed dispatch, give 'writer' access to graph.store_prenode or "
        "give 'writer-critic' access to comm.judge_prenode or compose 'coder'",
        id="several-allowed-keys",
    ),
    pytest.param(
        {"state": "restaff", "side": "critic", "keys": ["calculator-critic"]},
        "restaff so that calculator-critic, which the user allowed, is composed",
        id="allowed-key-unstaffed",
    ),
    pytest.param(
        {"state": "restaff", "side": None, "keys": ["calculator", "coder-critic"]},
        "restaff with at least one of the keys the user allowed (calculator, coder-critic)",
        id="allowed-keys-unstaffed",
    ),
    pytest.param(
        {"state": "restaff", "side": "critic"},
        "restaff with the critic the loop awaits", id="missing-side",
    ),
    pytest.param(
        {"state": "blessing", "side": None, "refusal_id": "r2",
         "requests": {"calculator": "r1", "coder": "r2"}},
        "waiting for the user to allow 'coder' (request r2), or accept the remainder"
        "; the user is asked to allow 'calculator' (request r1)", id="requested-blessing",
    ),
    pytest.param(
        {"state": "blessing", "side": None},
        "two loops meet on this revision — the next brief asks the user to allow it",
        id="no-request-yet",
    ),
    pytest.param(
        {"state": "settled", "side": None},
        "loop closed — nothing to dispatch", id="settled-without-loop-closed",
    ),
])
def test_dispatch_decision_supplies_its_own_clause(check_dispatch_clause, action, clause) -> None:
    if action["state"] == "restaff" or (action["state"] == "blessing" and not action.get("requests")):
        clause += ", or accept the remainder"
    check_dispatch_clause({
        "awaiting": action["side"], "dispatch_action": action,
        "completes_by": "target.accept_incomplete",
    }, clause)


@pytest.mark.parametrize(("state", "opening", "styled", "plain"), [
    pytest.param("fresh", True, "next: take the user's direction", "next: dispatch author",
                 id="opening"),
    pytest.param("fresh", False, "next: dispatch author", "next: dispatch author", id="fresh"),
    pytest.param("dispatch", False, "next: brief calculator r2, or accept the remainder",
                 "next: dispatch author, or accept the remainder", id="dispatch"),
])
def test_guard_dispatch_decision_preserves_the_ordinary_clauses(
    check_dispatch_clause, state, opening, styled, plain,
) -> None:
    row = {
        "state": "queued" if state == "fresh" else "inflight",
        "awaiting": "author", "mid_dispatch": state == "open",
        "dispatch_action": {"state": state, "side": "author", "round": 2, "keys": ["calculator"]},
    }
    if state == "dispatch":
        row["next_dispatch"] = {"role_set": "calculator", "round": 2}
        row["completes_by"] = "target.accept_incomplete"
    check_dispatch_clause(row, styled, plain, opening=opening)


@pytest.mark.parametrize(("state", "styled", "plain"), [
    ("fresh", "next: take the user's direction", "next: dispatch author"),
    ("open", "critic brief b1 is open — await its report or have a fresh subagent read it",
     "critic brief b1 is open — await its report or have a fresh subagent read it"),
    ("dispatch", "next: brief calculator-critic r2, or complete the target",
     "next: dispatch critic, or complete the target"),
    ("choose", "next: brief calculator-critic r2 or coder-critic r2 (a tie: choose one)",
     "next: brief calculator-critic r2 or coder-critic r2 (a tie: choose one)"),
])
def test_dispatch_decision_keeps_the_legal_action_beside_a_request(
    check_dispatch_clause, state, styled, plain,
) -> None:
    tail = "; the user is asked to allow 'calculator' (request r1); the user is asked to allow 'writer' (request r2)"
    row = {
        "state": "queued" if state == "fresh" else "inflight",
        "awaiting": "author" if state == "fresh" else "critic",
        "mid_dispatch": state == "open",
        "dispatch_action": {
            "state": state, "side": "author" if state == "fresh" else "critic",
            "keys": ["calculator-critic", "coder-critic"] if state == "choose"
                    else ["calculator-critic"] if state != "fresh" else [],
            "round": 0 if state == "fresh" else 2, "refusal_id": "r2",
            "requests": {"calculator": "r1", "writer": "r2"},
            "brief_ids": ["b1"] if state == "open" else [],
        },
    }
    if state == "dispatch":
        row["next_dispatch"] = {"role_set": "calculator-critic", "round": 2}
        row["completes_by"] = "target.complete"
    check_dispatch_clause(row, styled + tail, plain + tail, opening=True)


def test_guard_a_dispatch_row_without_an_action_uses_its_old_fields(check_dispatch_clause) -> None:
    check_dispatch_clause({
        "awaiting": "critic", "next_dispatch": {"role_set": "calculator-critic", "round": 2},
    }, "next: brief calculator-critic r2", "next: dispatch critic")


def test_guard_blocked_precedes_the_dispatch_decision(check_dispatch_clause) -> None:
    check_dispatch_clause({
        "blocked": True, "loop_closed": True, "awaiting": "critic", "mid_dispatch": True,
        "dispatch_action": {"state": "open", "side": "critic"},
    }, "blocked — resolve before dispatching")


def test_guard_styled_loop_closed_precedes_the_dispatch_decision(check_dispatch_clause) -> None:
    check_dispatch_clause({
        "loop_closed": True, "awaiting": "critic",
        "dispatch_action": {"state": "dispatch", "side": "critic", "round": 1, "keys": ["coder-critic"]},
    }, "loop closed — nothing to dispatch", "next: dispatch critic")


def test_envelope_warning_already_stated_by_a_block_renders_once() -> None:
    # The admit-once contract: the envelope may carry copies of per-block
    # warnings for programmatic consumers; the render admits only what no
    # assembled block already stated. A distinct warning still renders.
    stated = "WolframKernel not found on PATH"
    payload = {
        "serve": {"mode": "delta"},
        "subscriptions": {
            "readiness_summary": _curated(
                "readiness_summary", "1 provider/capability readiness issue(s).",
                {"issues": [
                    {"id": "capability_mathematica_kernel", "status": "warning",
                     "severity": "warning", "message": stated}],
                 "not_ready_count": 1}),
        },
        "warnings": [stated, "a distinct resolution warning"],
    }
    text = format_workflow_get_status(payload)
    assert text.count(stated) == 1
    assert "a distinct resolution warning" in text


def test_a_closed_loop_row_never_proposes_a_dispatch() -> None:
    # Between the loop closing and the reconcile completing the target, the
    # row still lists — with null awaiting/next fields. The action clause
    # must state the closure, not fall back to proposing an author round.
    payload = {
        "serve": {"mode": "delta"},
        "subscriptions": {
            "dispatch_state": _curated(
                "dispatch_state", "Dispatch state for 1 active target(s).",
                {"dispatch_state": [
                    {"target_id": "t1", "label": "DONE_LOOP", "state": "inflight",
                     "latest_author_round": 0, "latest_critic_round": 0,
                     "awaiting": None, "next_round": None, "loop_closed": True,
                     "reopened": False, "next_dispatch": None}]}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert "loop closed — nothing to dispatch" in text
    assert "next: dispatch" not in text


def test_a_refused_completion_states_the_gates_reason() -> None:
    # A loop whose record has closed still proposes its next round: the round
    # numbers advance, and the gate refuses every pass. The producer's reason
    # follows the row, so the render never implies ordinary progress.
    payload = {
        "serve": {"mode": "delta"},
        "subscriptions": {
            "dispatch_state": _curated(
                "dispatch_state", "Dispatch state for 1 active target(s).",
                {"dispatch_state": [
                    {"target_id": "t1", "label": "GGD_PROJECTOR", "state": "inflight",
                     "latest_author_round": 6, "latest_critic_round": 6,
                     "awaiting": "author", "next_round": 7, "loop_closed": False,
                     "reopened": False,
                     "next_dispatch": {"role_set": "coder", "round": 7},
                     "completion_blocked_reason": (
                         "critic has not approved every open prenode: "
                         "draft:A, draft:B; target stays inflight"
                     )}]}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert (
        "- GGD_PROJECTOR [inflight]: author r6 / critic r6 — next: brief coder r7."
        in text
    )
    assert (
        "  completion refused: critic has not approved every open prenode: "
        "draft:A, draft:B; target stays inflight" in text
    )


def test_awaiting_curation_line_with_delta_below_threshold() -> None:
    # Below the poke threshold the datum renders in its plain data form,
    # total first with the marked delta (§5 invariant).
    payload = {
        "serve": {"mode": "delta"},
        "subscriptions": {
            "prenode_state": _curated(
                "prenode_state", "5 prenode(s); 2 approved-pending-curation.",
                {"total_prenodes": 5, "approved_pending_curation": 2,
                 "unapproved": 3, "delta_since_last_serve": 2}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert "Awaiting curation: 2 prenodes (+2 since your last workflow.get_status)." in text


def test_action_semantic_labels_replace_producer_names() -> None:
    text = format_workflow_get_status(_populated())
    assert "Ready for a Reviewer now: 8 nodes (top: X; Y)." in text
    assert (
        "Unreviewed nodes holding back reviewed dependents: 5. "
        "Reviewed, waiting on upstream trust: 2." in text
    )
    for producer_name in (
        "verification_frontier_summary",
        "review_blockers_summary",
        "prenode_state:",
        "dispatch_state:",
        "recent_blockers:",
        "- pokes:",
    ):
        assert producer_name not in text


def test_quiet_serve_headline_with_active_targets_and_standing() -> None:
    payload = {
        "serve": {
            "mode": "delta",
            "active_targets": (
                "2 active targets: 'A' (awaiting critic r2), "
                "'B' (awaiting author r2)"
            ),
            "standing": [
                {"fragment_id": "status_instruction.curator_pending_promotion",
                 "label": "curator poke active", "detail": "6 awaiting"}
            ],
        },
        "subscriptions": {},
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert text == (
        "Workflow Status\n"
        "Nothing changed since your last workflow.get_status. 2 active targets: "
        "'A' (awaiting critic r2), 'B' (awaiting author r2). "
        "Standing: curator poke active (6 awaiting)."
    )


def test_settings_delta_line_is_self_identifying() -> None:
    payload = {
        "serve": {"mode": "delta"},
        "subscriptions": {
            "settings_delta": _curated(
                "settings_delta", "2 setting(s) changed since your last workflow.get_status.",
                {"changes": [
                    {"path": "workflow.max_rounds", "old": 4, "new": 6},
                    {"path": "workflow.auto_target", "old": False, "new": True},
                ]}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    # One motion syntax for every value type — the render-language invariant
    # is old → new, booleans included.
    assert (
        "Settings changed: workflow.max_rounds 4 → 6; "
        "workflow.auto_target false → true." in text
    )
    assert "settings changed since your last workflow.get_status" in text.splitlines()[1].lower()


def test_readiness_renders_failing_checks_only() -> None:
    payload = {
        "subscriptions": {
            "readiness": _curated(
                "readiness", "1 provider/capability readiness issue(s).",
                {"checks": [
                    {"id": "ok_check", "status": "ready", "severity": "info",
                     "message": "fine"},
                    {"id": "capability_mathematica_executable", "status": "blocking",
                     "severity": "error", "message": "kernel unavailable"},
                ], "check_count": 2, "issue_count": 1}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert "capability_mathematica_executable [blocking/error]" in text
    assert "ok_check" not in text
    # All-pass renders nothing, anywhere.
    all_pass = {
        "subscriptions": {
            "readiness": _curated(
                "readiness", "0 provider/capability readiness issue(s).",
                {"checks": [{"id": "ok_check", "status": "ready",
                             "severity": "info", "message": "fine"}],
                 "check_count": 1, "issue_count": 0}),
        },
        "warnings": [],
    }
    assert format_workflow_get_status(all_pass) == "Workflow Status"


def test_unstyled_block_falls_back_to_shared_renderer() -> None:
    payload = {
        "subscriptions": {
            "staff_roster": {"subscription_id": "staff_roster",
                             "summary": "1 dispatchable staff member(s): calculator (author).",
                             "data": {"staff": [
                                 {"key": "calculator", "kind": "author", "model": "m1",
                                  "effort": "high",
                                  "roles": [{"role": "calculator",
                                             "delegation_summary": "Do calculations."}]}
                             ]}},
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert "- staff_roster: 1 dispatchable staff member(s)" in text
    assert "- calculator (author) m1/high" in text


def test_empty_subscriptions_render_only_the_header() -> None:
    payload = {"subscriptions": {}, "warnings": []}
    assert format_workflow_get_status(payload) == "Workflow Status"


def test_does_not_echo_internal_plumbing() -> None:
    text = format_workflow_get_status(_populated())
    assert "scoped_flagged" not in text
    assert "subscription_id" not in text


def test_one_datum_one_line_above_the_poke_threshold() -> None:
    # Above the threshold the curation count renders in its poke form only —
    # the workload-tier "Awaiting curation" line stands down (one datum, at
    # most one line per serve; the threshold picks the form).
    text = format_workflow_get_status(_populated())
    assert "POKE curator" in text
    assert "Awaiting curation" not in text


def test_knobs_stand_down_behind_the_settings_delta() -> None:
    knobs = _curated(
        "workflow_knobs", "Workflow knobs.",
        {"knobs": {"max_rounds": 6, "auto_target": True}})
    delta = _curated(
        "settings_delta", "1 setting(s) changed since your last workflow.get_status.",
        {"changes": [{"path": "workflow.max_rounds", "old": 4, "new": 6}]})
    on_delta = {
        "serve": {"mode": "delta"},
        "subscriptions": {"workflow_knobs": knobs, "settings_delta": delta},
        "warnings": [],
    }
    text = format_workflow_get_status(on_delta)
    assert "Settings changed: workflow.max_rounds 4 → 6." in text
    assert "Workflow knobs:" not in text
    # On a full serve the standing block renders (there is no delta line).
    on_full = {
        "serve": {"mode": "full"},
        "subscriptions": {"workflow_knobs": knobs},
        "warnings": [],
    }
    assert "Workflow knobs:" in format_workflow_get_status(on_full)


def test_reference_tier_block_collapses_to_its_summary_line() -> None:
    # Dynamic depth (§6): an unstyled reference-tier block renders its
    # summary line only on the agent path — the full form is a drill-down.
    payload = {
        "subscriptions": {
            "recent_sessions": _curated(
                "recent_sessions", "2 recent session(s).",
                {"recent_sessions": [
                    {"session_id": "s1", "provider": "claude_code"},
                    {"session_id": "s2", "provider": "codex"},
                ]}),
        },
        "warnings": [],
    }
    text = format_workflow_get_status(payload)
    assert "- recent_sessions: 2 recent session(s)." in text
    assert "claude_code" not in text


# ---- shared render_subscription machinery (get_brief + dashboard path) ----


def test_summary_form_overflow_hint() -> None:
    sub = _curated(
        "verification_frontier_summary", "8 frontier node(s).",
        {"top_labels": ["X", "Y"], "count": 8})
    lines = render_subscription(sub)
    # The catalog id (and its _summary form-selector suffix) is an internal
    # name, not agent content: summary form renders the sentence alone.
    assert lines[0] == "- 8 frontier node(s). (+6 more)"


def test_no_overflow_hint_when_list_complete() -> None:
    sub = _curated(
        "verification_frontier_summary", "2 frontier.",
        {"top_labels": ["A", "B"], "count": 2})
    assert "(+" not in "\n".join(render_subscription(sub))


def test_output_budget_note_stays_off_the_live_render() -> None:
    """#66: output_budget is warn-don't-truncate, and the over-budget note's
    audience is formatter authors (the gallery) — a live render never carries
    it, since it would land exactly when the render is already too large."""
    from openphysics.formatting.subscriptions import _budget_note

    big = "\n".join(f"Entry {i}: " + "x" * 80 for i in range(60))
    sub = _curated("project_guidance", "Inlined project guidance.", {"content": big})
    lines = render_subscription(sub)
    text = "\n".join(lines)
    assert "over output_budget" not in text
    assert "Entry 59:" in text  # never truncated
    # The authoring surface still computes the note for the same render.
    assert _budget_note("project_guidance", lines)


def test_output_budget_silent_within_budget() -> None:
    sub = _curated("project_guidance", "Inlined project guidance.",
                   {"content": "one short line"})
    assert "over output_budget" not in "\n".join(render_subscription(sub))


def test_full_form_dispatch_row_names_a_loop_with_no_critic_and_its_completion() -> None:
    sub = _curated(
        "dispatch_state", "Dispatch state for 2 active target(s).",
        {"dispatch_state": [
            {"target_id": "t1", "label": "SURVEY", "state": "inflight",
             "latest_author_round": 1, "latest_critic_round": 0,
             "awaiting": "author", "no_critic": True,
             "completes_by": "target.complete"},
            {"target_id": "t2", "label": "PARTIAL", "state": "inflight",
             "latest_author_round": 0, "latest_critic_round": 0,
             "awaiting": "author", "no_critic": False,
             "completes_by": "target.accept_incomplete", "incomplete": True},
        ]})
    text = "\n".join(render_subscription(sub))
    assert (
        "- SURVEY [inflight]: author r1, no critic; next: dispatch author, "
        "or complete the target"
    ) in text
    assert (
        "- PARTIAL [inflight]: author r0 / critic r0; next: dispatch author, "
        "or accept the remainder; incomplete"
    ) in text


def test_both_dispatch_renders_ask_for_the_user_where_the_user_completes() -> None:
    """``completes_by: user`` — the tool would refuse an agent, so the row's
    next action names the user's mark-completed, in either form."""
    rows = [
        {"target_id": "t1", "label": "SURVEY", "state": "inflight",
         "latest_author_round": 0, "latest_critic_round": 0,
         "awaiting": "author", "no_critic": True,
         "next_dispatch": {"role_set": "scout", "round": 1},
         "completes_by": "user"},
        {"target_id": "t2", "label": "PARTIAL", "state": "inflight",
         "latest_author_round": 0, "latest_critic_round": 0,
         "awaiting": "author", "no_critic": True,
         "next_dispatch": {"role_set": "scout", "round": 1},
         "completes_by": "user", "incomplete": True},
    ]
    sub = _curated(
        "dispatch_state", "Dispatch state for 2 active target(s).",
        {"dispatch_state": rows})

    full = "\n".join(render_subscription(sub))
    assert (
        "- SURVEY [inflight]: author r0, no critic; next: dispatch author, "
        "or ask the user to mark it completed"
    ) in full
    assert (
        "- PARTIAL [inflight]: author r0, no critic; next: dispatch author, "
        "or ask the user to mark it completed; incomplete"
    ) in full

    styled = format_workflow_get_status({
        "serve": {"mode": "full"},
        "subscriptions": {"dispatch_state": sub},
        "warnings": [],
    })
    assert (
        "- SURVEY [inflight]: author r0, no critic — next: brief scout r1, "
        "or ask the user to mark it completed."
    ) in styled
    assert (
        "- PARTIAL [inflight]: author r0, no critic — next: brief scout r1, "
        "or ask the user to mark it completed; incomplete."
    ) in styled


def test_full_form_flagged_renders_per_node_lines() -> None:
    sub = _curated(
        "flagged", "2 flagged node(s) in scope; 2 flagged stable node(s) total.",
        {"scoped_flagged": [
            {"label": "NODE_A", "status": "provisional", "flag_reason": "sign error"},
            {"label": "NODE_B", "status": "verified", "flag_reason": None},
        ], "total_flagged": 2})
    text = "\n".join(render_subscription(sub))
    assert "- NODE_A [provisional]: sign error" in text
    assert "- NODE_B [verified]" in text
    assert "NODE_B [verified]:" not in text


def test_the_conventions_block_renders_the_project_blocks_conventions_line() -> None:
    project = format_workflow_get_status(_populated())
    assert "Project: Q\nConventions: c1; c2" in project
    payload = _populated()
    payload["subscriptions"] = {
        "conventions": _curated(
            "conventions", "Project conventions.", {"conventions": ["c1", "c2"]})
    }
    text = format_workflow_get_status(payload)
    assert "Conventions: c1; c2" in text
    assert "Project:" not in text
    assert "Project conventions." not in text
    payload["subscriptions"] = {
        "conventions": _curated("conventions", "No conventions set.", {}, status="empty")
    }
    text = format_workflow_get_status(payload)
    assert "Conventions:" not in text
    assert "No conventions set." not in text