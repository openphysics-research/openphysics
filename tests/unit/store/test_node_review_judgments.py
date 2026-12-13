"""Unit tests for the `node_review_judgments` arc: `judge_node` verdict rows
plus the system-derived state effects (review pass / flag / clear) against
`workflow.review_threshold`."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.formatting import format_node
from openphysics.store import ensure_project
from openphysics.store.changelog import flag_cascade_members


def _seed(store, label: str = "N", dependencies: list[str] | None = None) -> None:
    store.store_node(
        label=label,
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=dependencies or [],
    )


def test_pass_verdict_applies_review_pass_and_promotes(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    result = store.judge_node(label="N", verdict="MINOR", feedback="nit: notation")
    assert result["effects"] == ["review_pass"]
    assert result["node"].review_state == "local_verified"
    assert result["node"].status == "verified"  # no deps -> closure holds
    rows = store.list_node_review_judgments(label="N")
    assert [row["verdict"] for row in rows] == ["MINOR"]


def test_warning_blocks_at_default_threshold_and_flags_with_feedback(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _seed(store, label="A")
    _seed(store, label="B", dependencies=["A"])
    result = store.judge_node(label="A", verdict="WARNING", feedback="sign slip in step 2")
    assert result["effects"] == ["flagged"]
    detail = store.get_node("A")
    assert detail.node.flagged
    assert detail.node.flag_reason == "sign slip in step 2"
    assert detail.active_flag_judgment is not None
    assert detail.active_flag_judgment.verdict == "WARNING"
    assert detail.active_flag_judgment.judgment_id == result["judgment_id"]
    # The overlay cascades downstream; the inherited flag event carries no
    # judgment, so the descendant renders none.
    downstream = store.get_node("B")
    assert downstream.node.flagged
    assert downstream.node.flag_source_label == "A"
    assert downstream.active_flag_judgment is None


def test_threshold_is_strictly_above(project_root: Path) -> None:
    """At review_threshold=MINOR a MINOR verdict blocks (the threshold itself
    is in the blocking set); only strictly-less-severe verdicts pass."""
    store = ensure_project(project_root)
    store.update_workflow_settings(review_threshold="MINOR")
    _seed(store)
    result = store.judge_node(label="N", verdict="MINOR", feedback="nit")
    assert result["effects"] == ["flagged"]


def test_below_threshold_on_flagged_node_records_only_when_toggle_off(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    result = store.judge_node(label="N", verdict="NOISSUE", feedback="fixed on re-check")
    assert result["effects"] == ["flag_stands", "review_pass"]
    node = store.get_node("N").node
    assert node.flagged  # the flag stands for the user to clear
    assert node.review_state == "local_verified"
    assert node.status == "provisional"  # promotion blocked by the flag


def test_below_threshold_on_flagged_node_unflags_when_toggle_on(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    store.update_agent_flag_clearing(True)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    result = store.judge_node(label="N", verdict="NOISSUE", feedback="fixed")
    assert result["effects"] == ["unflagged", "review_pass"]
    node = store.get_node("N").node
    assert not node.flagged
    assert node.status == "verified"


def test_human_pass_judgment_clears_flag_without_toggle(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="SERIOUS", feedback="wrong")
    result = store.judge_node(
        label="N", verdict="NOISSUE", feedback="verified by hand", actor="human"
    )
    assert result["effects"] == ["unflagged", "review_pass"]
    with store._connect() as conn:
        row = conn.execute(
            "SELECT judgment_id FROM flag_history WHERE action='unflagged' "
            "ORDER BY flag_event_id DESC LIMIT 1"
        ).fetchone()
    assert row["judgment_id"] == result["judgment_id"]


def test_flag_event_links_the_judgment(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    result = store.judge_node(label="N", verdict="FATAL", feedback="contradiction")
    with store._connect() as conn:
        row = conn.execute(
            "SELECT judgment_id FROM flag_history WHERE action='flagged' "
            "ORDER BY flag_event_id DESC LIMIT 1"
        ).fetchone()
    assert row["judgment_id"] == result["judgment_id"]


def test_user_flag_renders_no_judgment(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.flag_node(label="N", reason="user doubt", actor="human")
    assert store.get_node("N").active_flag_judgment is None


def test_newer_plain_flag_suppresses_older_judgment(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_agent_flag_clearing(True)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    store.judge_node(label="N", verdict="NOISSUE", feedback="fixed")
    store.flag_node(label="N", reason="user doubt", actor="human")
    assert store.get_node("N").active_flag_judgment is None


def test_plain_flag_suppresses_a_judgment_whose_feedback_it_repeats(
    project_root: Path,
) -> None:
    """The suppression clause does not turn on the reason string. A blocking
    verdict leaves its `feedback` as the tip's `flag_reason`, so a human
    flagging that node with the reason they are reading off the render collides
    exactly — and the idempotence no-op would swallow it, leaving the judgment
    rendering as the explanation of a flag it no longer owns. Idempotence covers
    plain-on-plain only; a plain flag always re-owns a judgment-linked tip."""
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="FATAL", feedback="bad sign")
    store.flag_node(label="N", reason="bad sign", actor="human")

    assert store.get_node("N").active_flag_judgment is None
    events = [
        (entry.action, entry.reason, entry.actor)
        for entry in store.get_node_full("N").flag_history
    ]
    assert events == [
        ("flagged", "bad sign", "agent"),
        ("flagged", "bad sign", "human"),
    ]
    assert [
        entry.operation
        for entry in store.get_change_log(limit=None)
        if entry.node_label_snapshot == "N" and entry.operation == "flag"
    ] == ["flag", "flag"]

    # Re-owned by a plain flag, the tip is plain: a further identical plain flag
    # no-ops again, so ruling (1)'s idempotence survives the narrowing.
    store.flag_node(label="N", reason="bad sign", actor="human")
    assert len(store.get_node_full("N").flag_history) == 2


def test_edit_under_inheritance_does_not_surface_stale_judgment(
    project_root: Path,
) -> None:
    """The edit preserves inherited state and leaves the old own judgment historical."""
    store = ensure_project(project_root)
    store.update_agent_flag_clearing(True)
    _seed(store, label="UP")
    _seed(store, label="DOWN", dependencies=["UP"])
    store.judge_node(label="UP", verdict="NOISSUE", feedback="ok")
    store.judge_node(label="DOWN", verdict="WARNING", feedback="bad")
    store.judge_node(label="DOWN", verdict="NOISSUE", feedback="ok now")
    store.flag_node(label="UP", reason="doubt", actor="human")
    assert store.get_node("DOWN").node.flag_source_label == "UP"

    store.store_node(label="DOWN", content="c2", actor="human", may_update=True)

    detail = store.get_node("DOWN")
    assert detail.node.flagged
    assert detail.node.flag_source_label == "UP"
    assert detail.active_flag_judgment is None


def test_pass_judgment_does_not_clear_inherited_flag(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_agent_flag_clearing(True)
    _seed(store, label="UP")
    _seed(store, label="DOWN", dependencies=["UP"])
    store.flag_node(label="UP", reason="doubt", actor="human")
    result = store.judge_node(
        label="DOWN", verdict="NOISSUE", feedback="down itself is sound"
    )
    assert result["effects"] == ["inherited_flag_stands", "review_pass"]
    node = store.get_node("DOWN").node
    assert node.flagged
    assert node.flag_source_label == "UP"
    assert node.review_state == "local_verified"


def test_blocking_judgment_owns_an_inherited_flagged_node_despite_a_matching_reason(
    project_root: Path,
) -> None:
    """A blocking verdict makes the node a direct tip even when its feedback
    happens to equal the inherited overlay's generated `upstream flagged:
    <label>` reason. Idempotence belongs to the tip, not the overlay: without
    that the flag event, its `judgment_id` linkage, and the tip are all dropped,
    and clearing the unrelated upstream tip releases a node carrying a standing
    FATAL verdict."""
    store = ensure_project(project_root)
    _seed(store, label="UP")
    _seed(store, label="DOWN", dependencies=["UP"])
    _seed(store, label="TAIL", dependencies=["DOWN"])
    store.flag_node(label="UP", reason="doubt", actor="human")
    assert store.get_node("DOWN").node.flag_reason == "upstream flagged: UP"

    result = store.judge_node(
        label="DOWN", verdict="FATAL", feedback="upstream flagged: UP", actor="human"
    )
    assert result["effects"] == ["flagged"]

    # The node owns the flag: direct tip, evidenced in both audit surfaces.
    node = store.get_node("DOWN").node
    assert node.flag_source == "direct"
    assert {tip.label for tip in store.list_flag_tips()} == {"DOWN", "UP"}
    events = [
        (entry.action, entry.reason, entry.source_label)
        for entry in store.get_node_full("DOWN").flag_history
    ]
    assert events == [
        ("flagged", "upstream flagged: UP", "UP"),
        ("flagged", "upstream flagged: UP", None),
    ]
    # The change log: the overlay stamp rides UP's cascade row (listing DOWN
    # as a member); the judgment's direct flag is DOWN's own row.
    changes = store.get_change_log(limit=None)
    assert [
        entry.operation
        for entry in changes
        if entry.node_label_snapshot == "DOWN" and entry.operation == "flag"
    ] == ["flag"]
    assert [
        [member["label"] for member in flag_cascade_members(entry.new_value)]
        for entry in changes
        if entry.operation == "flag_cascade" and entry.node_label_snapshot == "UP"
    ] == [["DOWN", "TAIL"]]

    # The judgment resolves through the node's most recent 'flagged' event.
    judgment = store.active_flag_judgment(label="DOWN")
    assert judgment is not None
    assert judgment["judgment_id"] == result["judgment_id"]
    assert judgment["verdict"] == "FATAL"

    # Clearing the unrelated upstream tip re-derives onto DOWN rather than
    # releasing a node the FATAL verdict still blocks.
    store.flag_node(label="UP", flagged=False, actor="human")
    assert store.get_node("DOWN").node.flagged is True
    tail = store.get_node("TAIL").node
    assert (tail.flagged, tail.flag_source_label) == (True, "DOWN")
    assert [tip.label for tip in store.list_flag_tips()] == ["DOWN"]

    # DOWN is the only remaining gate; clearing it releases the cone.
    store.flag_node(label="DOWN", flagged=False, actor="human")
    assert store.get_node("TAIL").node.flagged is False
    assert store.list_flag_tips() == []


def test_repeat_direct_flag_with_the_same_reason_stays_idempotent(
    project_root: Path,
) -> None:
    """The guard still no-ops a repeat flag on an already-*direct* tip: one
    flag event, one change_log row, and the human-authored reason intact."""
    store = ensure_project(project_root)
    _seed(store, label="N")
    store.flag_node(label="N", reason="user doubt", actor="human")
    store.flag_node(label="N", reason="user doubt", actor="human")

    assert [
        (entry.action, entry.reason)
        for entry in store.get_node_full("N").flag_history
    ] == [("flagged", "user doubt")]
    assert [
        entry.operation
        for entry in store.get_change_log(limit=None)
        if entry.node_label_snapshot == "N" and entry.operation == "flag"
    ] == ["flag"]


def test_repeat_blocking_judgment_relinks_the_flag_to_the_newest_judgment(
    project_root: Path,
) -> None:
    """A blocking verdict on a node that is already a direct tip under an
    identical feedback string still writes a flag event carrying *its*
    `judgment_id`. Equal feedback is not judgment equality — the rows differ in
    actor, role_set, created_at and suggested_diff — and data-model.md's read
    rule grants suppression of a judgment-linked event only to a newer
    user/plain/cascade flag, never to an older judgment."""
    store = ensure_project(project_root)
    _seed(store, label="N")
    first = store.judge_node(
        label="N", verdict="FATAL", feedback="sign error",
        role_set="calculator-critic", actor="agent",
    )
    second = store.judge_node(
        label="N", verdict="FATAL", feedback="sign error",
        suggested_diff="flip the sign in (3)", actor="human",
    )
    assert second["effects"] == ["flagged"]

    # Both blocking verdicts left an audit event; the tip's reason is unchanged.
    assert [
        (entry.action, entry.reason, entry.actor)
        for entry in store.get_node_full("N").flag_history
    ] == [
        ("flagged", "sign error", "agent"),
        ("flagged", "sign error", "human"),
    ]
    assert [
        entry.operation
        for entry in store.get_change_log(limit=None)
        if entry.node_label_snapshot == "N" and entry.operation == "flag"
    ] == ["flag", "flag"]
    node = store.get_node("N").node
    assert (node.flagged, node.flag_source, node.flag_reason) == (
        True, "direct", "sign error",
    )

    # The newest judgment is the one that resolves, with its own attribution.
    active = store.active_flag_judgment(label="N")
    assert active is not None
    assert active["judgment_id"] == second["judgment_id"]
    assert active["judgment_id"] != first["judgment_id"]
    assert (active["actor"], active["role_set"]) == ("human", None)
    assert active["suggested_diff"] == "flip the sign in (3)"

    # The agent-facing render carries the human's diff rather than dropping it.
    rendered = format_node(store.get_node("N"))
    assert "Flag judgment: FATAL (human" in rendered
    assert "flip the sign in (3)" in rendered


def test_repeat_blocking_judgment_does_not_churn_the_downstream_overlay(
    project_root: Path,
) -> None:
    """Relinking the tip re-derives the cone, but an already-covered descendant
    is left alone: no second inherited event, no second cascade row listing it,
    and no judgment leaks onto the descendant."""
    store = ensure_project(project_root)
    _seed(store, label="A")
    _seed(store, label="B", dependencies=["A"])
    store.judge_node(label="A", verdict="FATAL", feedback="bad", actor="agent")
    store.judge_node(label="A", verdict="FATAL", feedback="bad", actor="human")

    assert [
        (entry.action, entry.reason, entry.source_label)
        for entry in store.get_node_full("B").flag_history
    ] == [("flagged", "upstream flagged: A", "A")]
    changes = store.get_change_log(limit=None)
    assert not [
        entry for entry in changes
        if entry.node_label_snapshot == "B" and entry.operation == "flag"
    ]
    assert [
        [member["label"] for member in flag_cascade_members(entry.new_value)]
        for entry in changes
        if entry.operation == "flag_cascade"
    ] == [["B"]]
    assert store.active_flag_judgment(label="B") is None
    assert [tip.label for tip in store.list_flag_tips()] == ["A"]


def test_format_node_renders_active_flag_judgment(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(
        label="N",
        verdict="WARNING",
        feedback="sign slip",
        suggested_diff="flip the sign in (3)",
        role_set="reviewer",
    )
    rendered = format_node(store.get_node("N"))
    assert "FLAGGED: sign slip" in rendered
    assert "Flag judgment: WARNING (reviewer" in rendered
    assert "Suggested diff (independently verify it — do not paste):" in rendered
    assert "flip the sign in (3)" in rendered


def _shift_created_at(store, table: str, node_label: str, seconds: int) -> None:
    """Move a table's rows for one node forward in time (test clock control —
    utc_now has second granularity, and the sweep's temporal guard is strict)."""
    with store._write_transaction() as conn:
        node_id = conn.execute(
            "SELECT node_id FROM nodes WHERE label = ?", (node_label,)
        ).fetchone()["node_id"]
        conn.execute(
            f"UPDATE {table} SET created_at = "
            f"strftime('%Y-%m-%dT%H:%M:%SZ', created_at, '+{seconds} seconds') "
            "WHERE node_id = ?",
            (node_id,),
        )


def _pin_created_at(store, node_label: str, moment: str = "2026-07-28T12:00:00Z") -> None:
    """Collapse one node's judgment and flag rows onto a single timestamp — the
    same-second collision `utc_now`'s second granularity produces for
    back-to-back calls, made deterministic rather than left to whether the calls
    straddle a second boundary."""
    with store._write_transaction() as conn:
        node_id = conn.execute(
            "SELECT node_id FROM nodes WHERE label = ?", (node_label,)
        ).fetchone()["node_id"]
        for table in ("node_review_judgments", "flag_history"):
            conn.execute(
                f"UPDATE {table} SET created_at = ? WHERE node_id = ?",
                (moment, node_id),
            )


def test_sweep_clears_newer_below_threshold_judgment(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    store.judge_node(label="N", verdict="NOISSUE", feedback="fixed on re-check")
    # The passing judgment landed in the same second as the flag; move it
    # strictly after so the temporal guard sees judgment-after-flag.
    _shift_created_at(store, "node_review_judgments", "N", 5)
    assert store.get_node("N").node.flagged  # record-only while toggle off
    result = store.sweep_agent_clearable_flags()
    assert result == {"cleared": ["N"]}
    node = store.get_node("N").node
    assert not node.flagged
    assert node.status == "verified"  # the recorded review pass promotes on clear


def test_sweep_clears_a_judgment_cast_in_the_flag_s_own_second(
    project_root: Path,
) -> None:
    """`utc_now` is second-granular, so back-to-back verdicts — the ordinary
    scripted or fast-successive case — share a timestamp with the flag they
    answer. Insertion order decides: the passing verdict is a later row than the
    one the flag event links, so it clears on both the sweep and the suggestion
    read. The collision IS the case under test, so it is pinned rather than
    shifted apart."""
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    passing = store.judge_node(label="N", verdict="MINOR", feedback="fixed now")
    _pin_created_at(store, "N")

    suggestion = store.get_node_full("N").clear_suggestion_judgment
    assert suggestion is not None
    assert suggestion.judgment_id == passing["judgment_id"]
    assert store.sweep_agent_clearable_flags() == {"cleared": ["N"]}
    assert not store.get_node("N").node.flagged


def test_sweep_temporal_guard_holds_flag_when_judgment_predates_it(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="NOISSUE", feedback="looked fine then")
    store.flag_node(label="N", reason="new doubt", actor="human")
    _shift_created_at(store, "flag_history", "N", 5)
    result = store.sweep_agent_clearable_flags()
    assert result == {"cleared": []}
    assert store.get_node("N").node.flagged


def test_sweep_temporal_guard_holds_within_a_shared_second(project_root: Path) -> None:
    """The insertion-order tiebreak is not a `>=` loosening. Two same-second
    shapes must still hold the flag: a passing judgment cast *before* a plain
    flag (no linkage on the event, so nothing orders the two — the flag stands),
    and a node whose newest judgment IS the one behind its flag (the verdict the
    flag derives from is never an answer to it)."""
    store = ensure_project(project_root)
    _seed(store, label="PLAIN")
    store.judge_node(label="PLAIN", verdict="NOISSUE", feedback="fine")
    store.flag_node(label="PLAIN", reason="new doubt", actor="human")

    _seed(store, label="LINKED")
    store.judge_node(label="LINKED", verdict="NOISSUE", feedback="fine")
    store.judge_node(label="LINKED", verdict="WARNING", feedback="broken")

    _pin_created_at(store, "PLAIN")
    _pin_created_at(store, "LINKED")
    assert store.sweep_agent_clearable_flags() == {"cleared": []}
    for label in ("PLAIN", "LINKED"):
        assert store.get_node(label).node.flagged
        assert store.get_node_full(label).clear_suggestion_judgment is None


def test_sweep_skips_inherited_flags_and_blocking_judgments(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store, label="UP")
    _seed(store, label="DOWN", dependencies=["UP"])
    store.flag_node(label="UP", reason="doubt", actor="human")
    # DOWN's inherited overlay + a newer passing judgment: still not sweepable.
    store.judge_node(label="DOWN", verdict="NOISSUE", feedback="down is sound")
    _shift_created_at(store, "node_review_judgments", "DOWN", 5)
    # UP's own latest judgment is blocking: not sweepable either.
    store.judge_node(label="UP", verdict="SERIOUS", feedback="still broken")
    _shift_created_at(store, "node_review_judgments", "UP", 5)
    assert store.sweep_agent_clearable_flags() == {"cleared": []}
    assert store.get_node("UP").node.flagged
    assert store.get_node("DOWN").node.flagged


def test_clear_suggestion_surfaces_only_while_toggle_off(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    store.judge_node(label="N", verdict="MINOR", feedback="only a nit remains")
    _shift_created_at(store, "node_review_judgments", "N", 5)
    detail = store.get_node_full("N")
    assert detail.clear_suggestion_judgment is not None
    assert detail.clear_suggestion_judgment.verdict == "MINOR"
    store.update_agent_flag_clearing(True)
    # Toggle on: a qualifying judgment clears through the live path/sweep, so
    # the suggestion never renders.
    assert store.get_node_full("N").clear_suggestion_judgment is None


def test_an_installed_concern_needs_a_review_of_its_own_generation(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="old defect", actor="human")
    store.judge_node(label="N", verdict="NOISSUE", feedback="old defect repaired", actor="human")
    store.apply_shared_node_assessments([{
        "uid": store.get_node("N").node.uid, "flagged": 1, "flag_reason": "replacement issue",
        "review_state": "unreviewed", "locked": False,
    }])

    installed = store.get_node_full("N")
    assert installed.active_flag_judgment is None
    assert installed.clear_suggestion_judgment is None
    assert store.sweep_agent_clearable_flags() == {"cleared": []}

    review = store.judge_node(label="N", verdict="NOISSUE", feedback="replacement checked")
    current = store.get_node_full("N")
    assert current.flag_token == installed.flag_token
    assert current.clear_suggestion_judgment.judgment_id == review["judgment_id"]
    assert store.sweep_agent_clearable_flags() == {"cleared": ["N"]}


def test_suggest_next_advances_past_frontier_toward_recent_context(
    project_root: Path,
) -> None:
    """The crawl's forward step: after judging mid-chain S (local_verified,
    unpromoted — its own dep is still unreviewed), S's dependent T becomes
    reviewable and beats the older frontier root R for an agent whose recent
    context is S."""
    store = ensure_project(project_root)
    _seed(store, label="R")
    _seed(store, label="S", dependencies=["R"])
    _seed(store, label="T", dependencies=["S"])
    result = store.judge_node(label="S", verdict="NOISSUE", feedback="S holds")
    assert result["node"].status == "provisional"  # pending closure on R
    # Untailored: the oldest candidate (frontier root R) wins.
    assert store.suggest_next_review_node()["label"] == "R"
    # Tailored to the dispatch that just judged S: T (dep overlap) wins.
    store.record_session_artifact(
        subagent_session_id="s1",
        artifact_kind="judgment",
        artifact_ref=result["judgment_id"],
    )
    suggestion = store.suggest_next_review_node(session_key="s1")
    assert suggestion == {"label": "T", "reviewable": 2}


def test_suggest_next_prunes_behind_flags_and_ends_empty(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store, label="B")
    _seed(store, label="A")
    _seed(store, label="C", dependencies=["A"])
    store.judge_node(label="A", verdict="WARNING", feedback="broken")
    # A is flagged (not a candidate) and C rests on it (not reviewable) — only
    # the untouched root B remains.
    assert store.suggest_next_review_node()["label"] == "B"
    store.judge_node(label="B", verdict="NOISSUE", feedback="fine")
    assert store.suggest_next_review_node() is None


def test_judge_node_rejects_unknown_verdict_and_empty_feedback(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _seed(store)
    with pytest.raises(ValidationError):
        store.judge_node(label="N", verdict="BOGUS", feedback="x")
    with pytest.raises(ValidationError):
        store.judge_node(label="N", verdict="NOISSUE", feedback="   ")


def test_judge_node_rejects_system_actor_without_writing_anything(
    project_root: Path,
) -> None:
    """A review pass names the reviewing party, and `nodes.reviewed_by` is the
    deliberate ('agent','human') subset — the system derives promotion from a
    pass, it never casts one. `actor='system'` is client-suppliable through
    POST /node/{label}/judge, so it must be refused as a validation error rather
    than reaching the column CHECK as a raw IntegrityError (which aborted the
    transaction and rolled the judgment row back with it)."""
    store = ensure_project(project_root)
    _seed(store)

    with pytest.raises(ValidationError):
        store.judge_node(label="N", verdict="NOISSUE", feedback="ok", actor="system")

    # Nothing was written and no state was derived.
    assert store.list_node_review_judgments(label="N") == []
    node = store.get_node("N").node
    assert (node.review_state, node.reviewed_by, node.status) == (
        "unreviewed",
        None,
        "provisional",
    )

    # The reviewing actors still work, and stamp themselves onto `reviewed_by`.
    for actor in ("agent", "human"):
        _seed(store, label=f"N_{actor}")
        store.judge_node(label=f"N_{actor}", verdict="NOISSUE", feedback="ok", actor=actor)
        judged = store.get_node(f"N_{actor}").node
        assert (judged.review_state, judged.reviewed_by) == ("local_verified", actor)


# --------------------------------------------------------------------------- #
# `origin`: the incidental verdict (`graph.flag_node`) against the review       #
# verdict (`graph.judge_node`). The blocking arm is common to both; below the   #
# threshold the incidental row is an annotation and nothing else.               #
# --------------------------------------------------------------------------- #


def test_review_is_the_default_origin(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    result = store.judge_node(label="N", verdict="MINOR", feedback="nit")
    assert result["origin"] == "review"
    assert [row["origin"] for row in store.list_node_review_judgments(label="N")] == [
        "review"
    ]


def test_judge_node_rejects_unknown_origin(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    with pytest.raises(ValidationError):
        store.judge_node(label="N", verdict="NOISSUE", feedback="ok", origin="hunch")
    assert store.list_node_review_judgments(label="N") == []


def test_incidental_blocking_verdict_flags_and_links_like_a_review_verdict(
    project_root: Path,
) -> None:
    """At or above the threshold the two origins are the same act: a direct
    flag tip carrying the feedback, the judgment linked on the event, the
    overlay cascading downstream."""
    store = ensure_project(project_root)
    _seed(store, label="A")
    _seed(store, label="B", dependencies=["A"])
    result = store.judge_node(
        label="A", verdict="WARNING", feedback="sign slip in step 2", origin="incidental"
    )
    assert result["effects"] == ["flagged"]
    detail = store.get_node("A")
    assert detail.node.flagged
    assert detail.node.flag_reason == "sign slip in step 2"
    assert detail.active_flag_judgment is not None
    assert detail.active_flag_judgment.judgment_id == result["judgment_id"]
    assert detail.active_flag_judgment.origin == "incidental"
    assert store.get_node("B").node.flag_source_label == "A"
    with store._connect() as conn:
        row = conn.execute(
            "SELECT judgment_id FROM flag_history WHERE action='flagged' "
            "AND node_id = (SELECT node_id FROM nodes WHERE label='A') "
            "ORDER BY flag_event_id DESC LIMIT 1"
        ).fetchone()
    assert row["judgment_id"] == result["judgment_id"]


def test_incidental_passing_verdict_records_the_row_and_moves_no_state(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _seed(store)
    result = store.judge_node(
        label="N", verdict="MINOR", feedback="notation could be tighter", origin="incidental"
    )
    assert result["effects"] == ["recorded"]
    node = store.get_node("N").node
    assert (node.review_state, node.reviewed_by, node.status) == (
        "unreviewed",
        None,
        "provisional",
    )
    assert not node.flagged
    rows = store.list_node_review_judgments(label="N")
    assert [(row["verdict"], row["origin"]) for row in rows] == [("MINOR", "incidental")]


def test_incidental_passing_verdict_does_not_clear_a_standing_flag(
    project_root: Path,
) -> None:
    """Even with agent flag clearing on — the toggle answers "may an agent act
    on a review verdict", and an incidental verdict is not one."""
    store = ensure_project(project_root)
    store.update_agent_flag_clearing(True)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    result = store.judge_node(
        label="N", verdict="NOISSUE", feedback="looks fine to me", origin="incidental"
    )
    assert result["effects"] == ["recorded"]
    node = store.get_node("N").node
    assert node.flagged
    assert node.review_state == "unreviewed"
    with store._connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM flag_history WHERE action='unflagged'"
        ).fetchone()["n"] == 0


def test_incidental_passing_verdict_is_inert_to_the_sweep(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    store.judge_node(
        label="N", verdict="NOISSUE", feedback="looks fine to me", origin="incidental"
    )
    _shift_created_at(store, "node_review_judgments", "N", 5)
    assert store.sweep_agent_clearable_flags() == {"cleared": []}
    assert store.get_node("N").node.flagged
    assert store.get_node_full("N").clear_suggestion_judgment is None


def test_incidental_row_does_not_revoke_a_review_verdict_s_standing_clear(
    project_root: Path,
) -> None:
    """The incidental row is filtered out of the clear predicate rather than
    winning the recency race: the review verdict's clear-suggestion stands, and
    the sweep still acts on it."""
    store = ensure_project(project_root)
    _seed(store)
    store.judge_node(label="N", verdict="WARNING", feedback="broken")
    store.judge_node(label="N", verdict="MINOR", feedback="only a nit remains")
    store.judge_node(
        label="N", verdict="NOISSUE", feedback="agreed, minor", origin="incidental"
    )
    # All three judgments now postdate the flag; the incidental row is the
    # newest of them by insertion order, and must still not be the one the
    # predicate reads.
    _shift_created_at(store, "node_review_judgments", "N", 5)
    suggestion = store.get_node_full("N").clear_suggestion_judgment
    assert suggestion is not None
    assert (suggestion.verdict, suggestion.origin) == ("MINOR", "review")
    assert store.sweep_agent_clearable_flags() == {"cleared": ["N"]}


def test_sweep_audits_the_net_release_once_when_tips_share_a_cone(project_root):
    import json

    store = ensure_project(project_root)
    _seed(store, label="A")
    _seed(store, label="B", dependencies=["A"])
    _seed(store, label="C", dependencies=["B"])
    for label in ("A", "B"):
        store.judge_node(label=label, verdict="WARNING", feedback="own concern")
        store.judge_node(label=label, verdict="NOISSUE", feedback="fixed")
        store.judge_node(label=label, verdict="MINOR", feedback="incidental", origin="incidental")
        _pin_created_at(store, label)
    assert store.sweep_agent_clearable_flags() == {"cleared": ["A", "B"]}
    (change,) = store.get_change_log(operations=["unflag_cascade"])
    payload = json.loads(change.new_value)
    uids = {node.label: node.uid for node in store.list_nodes()}
    assert (payload["cause"], payload["anchor_uid"]) == ("sweep", uids["A"])
    assert payload["cleared_tip_uids"] == [uids["A"], uids["B"]]
    assert {member["label"]: member["old_source_uid"] for member in payload["cleared"]} == {
        "B": uids["A"], "C": uids["B"],
    }
    assert payload["repointed"] == []


def test_verdict_clear_receipt_counts_the_frontier_after_its_own_review(project_root):
    store = ensure_project(project_root)
    _seed(store, label="A")
    _seed(store, label="B", dependencies=["A"])
    store.flag_node(label="A", reason="suspect", actor="human")
    result = store.judge_node(label="A", verdict="NOISSUE", feedback="checked", actor="human")
    assert result["node"].status == "verified"
    assert result["clear"].reopened == ["B"]
