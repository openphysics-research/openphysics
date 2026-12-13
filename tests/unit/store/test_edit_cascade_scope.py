"""What a substantive edit does downstream: the flag, the reason, and the reach.

Three properties, all of them about the cascade rather than about who was
allowed to start it (`test_verified_node_refusal.py` owns the permission):

- **The flag.** Only a node the edit found *flagged* becomes a tip. An
  unflagged subject — verified or provisional, agent-edited or human-edited —
  is demoted and left unflagged, which is what puts it on the verification
  frontier where a node awaiting a review pass belongs.
- **The reason.** The detail the flag used to carry rides the `unverify`
  `change_log` row now, and the recursive demotion walk names the *immediate*
  upstream at each depth rather than whatever triggered it.
- **The reach.** A review pass covers a node's own content and its *declared*
  dependencies, so the cascade clears it on the direct dependents only. Status
  demotion and the flag overlay still walk the whole cone.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from openphysics.navigation import NavigationEngine
from openphysics.store import ensure_project


def _mk(store, label: str, deps: tuple[str, ...] = ()) -> None:
    store.store_node(
        label=label,
        description=label.lower(),
        content=rf"${label.lower()}$",
        dependencies=list(deps),
        variables_introduced=[label.lower()],
        variables_used=[],
        assumptions=[],
    )


def _chain(store, *labels: str) -> None:
    """Build `labels[0] -> labels[1] -> ...` and review every node, so each is
    `verified` with a live `local_verified` review pass underneath it."""
    previous: tuple[str, ...] = ()
    for label in labels:
        _mk(store, label, previous)
        previous = (label,)
    for label in labels:
        store.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
        assert store.get_node(label).node.status == "verified"


def _enable(project_root: Path, leaf: str) -> None:
    config_path = project_root / ".openphysics" / "config.json"
    config = json.loads(config_path.read_text())
    config.setdefault("workflow", {})[leaf] = True
    config_path.write_text(json.dumps(config))


def _change_rows(store, operation: str) -> list[tuple[str, str | None]]:
    """`(label, reason)` for every `change_log` row of one operation, in order."""
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [
            (row["node_label_snapshot"], row["reason"])
            for row in conn.execute(
                "SELECT node_label_snapshot, reason FROM change_log "
                "WHERE operation = ? ORDER BY id",
                (operation,),
            ).fetchall()
        ]


def _states(store, *labels: str) -> dict[str, tuple[str, str, bool]]:
    out = {}
    for label in labels:
        node = store.get_node(label).node
        out[label] = (node.status, node.review_state, bool(node.flagged))
    return out


# --------------------------------------------------------------------------
# Part B — the flag the edit no longer stamps
# --------------------------------------------------------------------------


def test_an_agent_edit_of_an_unflagged_verified_node_raises_no_flag(
    project_root: Path,
) -> None:
    """The one case the change is for. The node was just corrected, so there is
    no defect to warn about: the demotion is the whole record, and nothing
    downstream inherits an overlay."""
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "A", "B", "C")

    store.store_node(label="A", content=r"$a + 1$", actor="agent", may_update=True)

    edited = store.get_node("A").node
    assert edited.status == "provisional"
    assert edited.review_state == "unreviewed"
    assert edited.flagged is False
    assert edited.flag_reason is None
    assert store.list_flag_tips() == []
    for label in ("B", "C"):
        downstream = store.get_node(label).node
        assert downstream.flagged is False
        assert downstream.flag_source_label is None


def test_the_unflagged_edited_node_joins_the_verification_frontier(
    project_root: Path,
) -> None:
    """The decisive claim, asserted against the frontier itself rather than
    against the flag that keeps a node off it.

    `get_frontier(kind="verification")` skips any node where `flagged` is set,
    so before this stage an agent-edited node was routed *out* of the review
    queue by the flag the edit stamped. The contrast is in one test on purpose:
    the same edit on a flagged subject still leaves it off the frontier, so what
    is being pinned is the flag's effect and not the demotion's.
    """
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "CLEAN", "CLEAN_D")
    _chain(store, "MARKED", "MARKED_D")
    store.flag_node(label="MARKED", reason="sign flip suspected", actor="human")

    store.store_node(label="CLEAN", content=r"$clean + 1$", actor="agent", may_update=True)
    store.store_node(label="MARKED", content=r"$marked + 1$", actor="agent", may_update=True)

    frontier = {entry.label for entry in NavigationEngine(store).get_frontier(kind="verification")}
    assert "CLEAN" in frontier
    assert "MARKED" not in frontier
    assert store.get_node("CLEAN").node.flagged is False
    assert store.get_node("MARKED").node.flagged is True


def test_a_human_edit_of_an_unflagged_verified_node_raises_no_flag_either(
    project_root: Path,
) -> None:
    """The tip test is the edit's subject, not its actor: `_validate_editable`
    gates agents, `becomes_tip` reads neither the actor nor the status. A human
    correcting a verified node leaves the same unflagged provisional node."""
    store = ensure_project(project_root)
    _chain(store, "H", "H_D")

    store.store_node(label="H", content=r"$h + 1$", actor="human", may_update=True)

    edited = store.get_node("H").node
    assert edited.status == "provisional"
    assert edited.flagged is False
    assert store.list_flag_tips() == []
    assert store.get_node("H_D").node.flagged is False


def test_a_flagged_subject_still_owns_the_region_below_it(project_root: Path) -> None:
    """The regression that matters most: the mechanism was built for this case.

    A repair edit preserves the existing own flag and the cone that derives
    inheritance from it. Its own re-promotion still waits for the clear.
    """
    store = ensure_project(project_root)
    _enable(project_root, "flag_repair_mode")
    _chain(store, "R", "R1", "R2")
    store.flag_node(label="R", reason="sign flip suspected", actor="human")

    store.store_node(label="R", content=r"$-r$", actor="agent", may_update=True)

    repaired = store.get_node("R").node
    assert repaired.status == "provisional"
    assert repaired.flagged is True
    # A node already a direct tip keeps the human's own reason.
    assert repaired.flag_reason == "sign flip suspected"
    assert [tip.label for tip in store.list_flag_tips()] == ["R"]
    for label in ("R1", "R2"):
        downstream = store.get_node(label).node
        assert downstream.flagged is True
        assert downstream.flag_source_label == "R"

    # Re-promotion waits on the flag, not only on the review pass.
    store.judge_node(verdict="NOISSUE", feedback="reviewed again", label="R")
    assert store.get_node("R").node.status == "provisional"
    store.flag_node(label="R", flagged=False, actor="human")
    assert store.get_node("R").node.status == "verified"


def test_an_inherited_flag_stays_inherited_after_edit(project_root: Path) -> None:
    """A text edit keeps inherited state and mints no own concern."""
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "U", "M", "L")
    store.flag_node(label="U", reason="upstream doubt", actor="human")

    store.store_node(label="M", content=r"$m + 1$", actor="agent", may_update=True)

    middle = store.get_node("M").node
    assert middle.flag_source_label == "U"
    assert middle.flag_reason == "upstream flagged: U"
    assert [tip.label for tip in store.list_flag_tips()] == ["U"]
    store.flag_node(label="U", flagged=False, actor="human")
    assert store.get_node("L").node.flagged is False
    assert store.get_node("M").node.flagged is False


# --------------------------------------------------------------------------
# Part B.3 — the reason the demotion records instead
# --------------------------------------------------------------------------


def test_the_self_edit_unverify_row_names_the_fields_the_edit_changed(
    project_root: Path,
) -> None:
    """`substantive edit: <fields>` used to live only in `nodes.flag_reason`, on
    the flag this edit no longer stamps. It rides the demotion's own
    `change_log` row now, so the detail survives on every substantive edit
    rather than only on the ones that flag."""
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "S")

    store.store_node(
        label="S", content=r"$s + 1$", description="corrected", actor="agent", may_update=True
    )

    assert _change_rows(store, "unverify") == [
        ("S", "substantive edit: content, description")
    ]


def test_the_cascade_unverify_rows_name_the_upstream_that_was_modified(
    project_root: Path,
) -> None:
    """Downstream demotions carry the same reason their overlay would have."""
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "E", "E1", "E2")

    store.store_node(label="E", content=r"$e + 1$", actor="agent", may_update=True)

    assert _change_rows(store, "unverify") == [
        ("E", "substantive edit: content"),
        ("E1", "upstream modified: E"),
        ("E2", "upstream modified: E"),
    ]


def test_the_demotion_walk_names_the_immediate_upstream_at_every_depth(
    project_root: Path,
) -> None:
    """The closure walk recurses, and a node past the first ring lost its
    closure against a parent this walk has just demoted — not against the node
    that was unlocked. The chain is three deep because a two-deep one cannot
    tell the two readings apart: at depth 1 the immediate upstream *is* the
    trigger.

    The cascade mark still anchors the whole fan-out on the unlocked node, so
    grouping does not depend on the reason.
    """
    store = ensure_project(project_root)
    _chain(store, "T0", "T1", "T2", "T3")
    store.lock_node(label="T0", actor="human")
    # A flag on the locked node is what stops `unlock_node` re-promoting it
    # immediately; without that the closure never breaks and the walk never runs.
    store.flag_node(label="T0", reason="held for review", actor="human")

    store.unlock_node(label="T0", actor="human")

    assert _change_rows(store, "unverify") == [
        ("T1", "upstream no longer verified: T0"),
        ("T2", "upstream no longer verified: T1"),
        ("T3", "upstream no longer verified: T2"),
    ]
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        anchors = {
            row["cascade_anchor_label"]
            for row in conn.execute(
                "SELECT cascade_anchor_label FROM change_log WHERE operation = 'unverify'"
            ).fetchall()
        }
    assert anchors == {"T0"}


def test_a_delete_records_why_each_dependent_lost_its_status(
    project_root: Path,
) -> None:
    """A demotion the delete cascade causes says what caused it.

    One writer is exercised, not both: the row here comes from the cone walk
    (`_invalidate_downstream`), and the dependent's own `_invalidate_self_review`
    writes no `unverify` row, because `MID` is provisional. The delete of a
    verified node, whose dependents' own demotions that arm writes, is pinned in
    `test_verified_node_deletion.py`.
    """
    store = ensure_project(project_root)
    _chain(store, "GONE", "MID", "KEPT", "BELOW")
    # A demotion normally takes the whole cone with it — the lock is what
    # leaves a verified node standing below a provisional one, which is the
    # shape this row is written in. A locked node a step below the deleted one
    # would refuse the delete, so the lock sits two steps down.
    store.lock_node(label="KEPT", actor="human")
    store.store_node(label="GONE", content=r"$gone + 1$", actor="human", may_update=True)
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="BELOW")
    assert store.get_node("BELOW").node.status == "verified"
    before = len(_change_rows(store, "unverify"))

    store.delete_node(label="GONE", actor="human", repair=True)

    assert _change_rows(store, "unverify")[before:] == [
        ("BELOW", "upstream deleted: GONE"),
    ]


# --------------------------------------------------------------------------
# Part C — the review passes the cascade does not clear
# --------------------------------------------------------------------------


def test_the_edit_cascade_clears_the_review_pass_of_direct_dependents_only(
    project_root: Path,
) -> None:
    """A review pass covers the node's own content and its *declared*
    dependencies, so only a direct dependent's pass was taken against what
    changed. The deeper nodes keep theirs and re-promote on their own as the
    chain heals — no human sees them again."""
    store = ensure_project(project_root)
    _enable(project_root, "auto_node_edits")
    _chain(store, "P0", "P1", "P2", "P3")

    store.store_node(label="P0", content=r"$p0 + 1$", actor="agent", may_update=True)

    assert _states(store, "P0", "P1", "P2", "P3") == {
        "P0": ("provisional", "unreviewed", False),
        "P1": ("provisional", "unreviewed", False),
        "P2": ("provisional", "local_verified", False),
        "P3": ("provisional", "local_verified", False),
    }
    # Both review-pass clears carry the reason for the event that caused them:
    # which rows a descendant produces depends on the shape of the graph, and the
    # pulse reads the cascade's kind off whichever rows it finds.
    assert _change_rows(store, "clear_review_pass") == [
        ("P0", "substantive edit: content"),
        ("P1", "upstream modified: P0"),
    ]

    # Healing takes exactly two review passes, the edited node's and its direct
    # dependent's; the rest of the cone promotes through the closure machinery.
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="P0")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="P1")
    assert [store.get_node(label).node.status for label in ("P0", "P1", "P2", "P3")] == [
        "verified",
        "verified",
        "verified",
        "verified",
    ]


def test_the_delete_cascade_clears_the_review_pass_of_direct_dependents_only(
    project_root: Path,
) -> None:
    """The second live caller of the shared walk. The node that lost an edge
    loses its pass; the node below it kept its own inputs and keeps its pass,
    even though the whole cone is demoted and flagged."""
    store = ensure_project(project_root)
    _mk(store, "X")
    _mk(store, "X1", ("X",))
    _mk(store, "X2", ("X1",))
    _mk(store, "X3", ("X2",))
    # Review everything below the target but leave the target itself
    # unreviewed: the cone holds its passes, nothing closes, and X stays
    # provisional.
    for label in ("X1", "X2", "X3"):
        store.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
    assert _states(store, "X", "X1", "X2", "X3") == {
        "X": ("provisional", "unreviewed", False),
        "X1": ("provisional", "local_verified", False),
        "X2": ("provisional", "local_verified", False),
        "X3": ("provisional", "local_verified", False),
    }

    store.delete_node(label="X", actor="human", repair=True)

    assert _states(store, "X1", "X2", "X3") == {
        "X1": ("provisional", "unreviewed", True),
        "X2": ("provisional", "unreviewed", True),
        "X3": ("provisional", "local_verified", True),
    }


def test_a_prenode_re_emission_stamps_no_overlay_and_leaves_its_dependents(
    project_root: Path,
) -> None:
    """The third caller of the shared walk, pinned for what it actually does.

    It sits in `store_prenode`, not in draft promotion: a prenode's dependents
    can only be prenodes, which never carry `local_verified` or `verified`, so
    both arms of the walk are no-ops here and no test can reach them through
    this site. What the site *does* guarantee is that re-emitting a draft stamps
    nothing on the drafts below it.
    """
    store = ensure_project(project_root)
    store.store_prenode(label_stem="base", description="draft", content="sketch")
    store.store_prenode(
        label_stem="rider", description="draft", content="builds on it",
        dependencies=["draft:BASE"],
    )

    store.store_prenode(label_stem="base", description="draft", content="sketch, corrected")

    with store._connect() as conn:
        rows = {
            row["label"]: (row["status"], bool(row["flagged"]))
            for row in conn.execute(
                "SELECT label, status, flagged FROM nodes WHERE label LIKE 'draft:%'"
            ).fetchall()
        }
    assert rows == {"draft:BASE": ("prenode", False), "draft:RIDER": ("prenode", False)}
    assert store.list_flag_tips() == []
    assert _change_rows(store, "unverify") == []
    assert _change_rows(store, "clear_review_pass") == []
