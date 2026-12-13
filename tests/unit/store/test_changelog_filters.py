"""Filtered change-log read (#84): filter-then-limit + time window + group-by."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _seed(store) -> None:
    """A small mixed change-log: node creates/updates (agent), a flag (human),
    and a target create (target_kind='target')."""
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$b=a$",
                     dependencies=["A"], variables_introduced=["b"],
                     variables_used=["a"], assumptions=[])
    store.flag_node(label="A", reason="suspect", actor="human")
    store.target_create(label="Target One")


def test_filter_by_operation_then_limit_surfaces_rare_type(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    # Bury the flag under many newer node updates.
    for i in range(20):
        store.store_node(
            label="B", content=rf"$b={i}$", actor="agent", may_update=True
        )

    # An unfiltered limit-1 read returns the newest (an update), not the flag.
    newest = store.get_change_log(limit=1)
    assert newest and newest[0].operation != "flag"

    # Filtering first means the rare flag still surfaces within a tiny limit.
    flags = store.get_change_log(operations=["flag"], limit=1)
    assert len(flags) == 1
    assert flags[0].operation == "flag"


def test_filter_by_target_kind_and_actor(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)

    targets = store.get_change_log(target_kinds=["target"])
    assert targets, "expected at least the target-create row"
    assert all(c.target_kind == "target" for c in targets)

    human = store.get_change_log(actors=["human"])
    assert human and all(c.actor == "human" for c in human)
    # The human-actor rows include the flag (target_create is also human-actor).
    assert "flag" in {c.operation for c in human}


def test_empty_filter_matches_nothing_none_matches_all(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    assert store.get_change_log(operations=[]) == []
    assert store.get_change_log(actors=[]) == []
    # None (omitted) is unfiltered.
    assert len(store.get_change_log(operations=None)) >= 4


def test_time_window_bounds_created_at(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store)
    entries = store.get_change_log()
    assert len(entries) >= 2
    cutoff = entries[1].created_at  # second-newest
    windowed = store.get_change_log(since=cutoff)
    assert windowed and all(e.created_at >= cutoff for e in windowed)
    before = store.get_change_log(until=cutoff)
    assert all(e.created_at < cutoff for e in before)


def test_get_changes_group_by_partitions_rows(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed(service.store)

    for group_by in ("target", "session", "time"):
        result = service.get_changes(group_by=group_by)
        rows = result["changes"]
        groups = result["groups"]
        # Groups partition the rows: every change is in exactly one group.
        assert sum(g["count"] for g in groups) == len(rows)
        all_ids = [cid for g in groups for cid in g["change_ids"]]
        assert sorted(all_ids) == sorted(r["change_id"] for r in rows)
        # Each group carries a human-facing label.
        assert all(g["label"] for g in groups)

    # 'target' grouping separates the node rows from the target-create row.
    target_groups = service.get_changes(group_by="target")["groups"]
    kinds = {g["key"].split(":", 1)[0] for g in target_groups}
    assert {"node", "target"} <= kinds


def test_get_changes_rejects_unknown_group_by(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed(service.store)
    with pytest.raises(ValidationError):
        service.get_changes(group_by="nonsense")


def test_get_changes_collapses_flag_cascade(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    s.store_node(label="A", description="a", content=r"$a$",
                 variables_introduced=["a"], variables_used=[], assumptions=[])
    s.store_node(label="B", description="b", content=r"$b=a$", dependencies=["A"],
                 variables_introduced=["b"], variables_used=["a"], assumptions=[])
    s.store_node(label="C", description="c", content=r"$c=b$", dependencies=["B"],
                 variables_introduced=["c"], variables_used=["b"], assumptions=[])
    s.flag_node(label="A", reason="suspect", actor="human")

    # Audit path (raw): the human origin flag on A, plus the one `flag_cascade`
    # row that lists the propagation to B and C — no per-descendant flag rows.
    raw = service.get_changes()["changes"]
    assert [r["operation"] for r in raw].count("flag") == 1
    assert [r["operation"] for r in raw].count("flag_cascade") == 1

    # Pulse path (collapsed): the B/C propagation folds into one entry anchored on
    # the trigger A; the whole subtree (C depends on B depends on A) anchors on A.
    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    cascades = [r for r in collapsed if r["operation"] == "cascade"]
    assert len(cascades) == 1
    entry = cascades[0]
    assert entry["node_label_snapshot"] == "A"          # anchored on the trigger
    assert entry["cascade_id"] is not None              # one per-transaction group
    assert entry["cascade_kind"] == "flag"
    assert sorted(entry["cascade_affected"]) == ["B", "C"]
    assert entry["cascade_affected_count"] == 2
    # The per-descendant system propagation rows no longer appear individually.
    assert not any(r["operation"] == "flag" and r["actor"] == "system" for r in collapsed)
    # The human origin flag on A survives as its own row (a distinct event).
    assert any(r["operation"] == "flag" and r["actor"] == "human" for r in collapsed)


def test_get_changes_collapses_invalidation_cascade(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    s.store_node(label="A", description="a", content=r"$a$",
                 variables_introduced=["a"], variables_used=[], assumptions=[])
    s.store_node(label="B", description="b", content=r"$b=a$", dependencies=["A"],
                 variables_introduced=["b"], variables_used=["a"], assumptions=[])
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="A")                              # A -> verified (no deps)
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="B")                              # B -> verified (closure holds)
    s.store_node(label="A", content=r"$a=1$", actor="human", may_update=True)   # modify A -> invalidate B

    # The unverify + clear_review_pass rows the invalidation writes on B (both
    # marked with source A) fold into a single 'modify' cascade anchored on A.
    # A was unflagged, so no overlay is stamped and no flag row joins the group
    # — the kind is read off the invalidation rows' own marker.
    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    cascades = [r for r in collapsed if r["operation"] == "cascade"]
    assert len(cascades) == 1
    entry = cascades[0]
    assert entry["cascade_kind"] == "modify"
    assert entry["node_label_snapshot"] == "A"
    assert entry["cascade_affected"] == ["B"]
    # The human modify on A is a genuinely distinct event — not folded in.
    assert any(r["operation"] == "update" and r["actor"] == "human" for r in collapsed)


def test_a_cascade_with_only_a_review_reset_still_says_what_happened(
    project_root: Path,
) -> None:
    """The pulse names a cascade by a marker its rows carry, and which rows a
    descendant produces depends on the shape of the graph.

    `D` is pending closure — provisional, locally reviewed, waiting on `W` — so
    editing `V` clears its review pass and demotes nothing. Before the marker
    rode every row, that cascade carried no readable kind and `cascadeSummary`
    fell through to its default verb, rendering "«V» flagged → 1 downstream
    affected" for an edit that flags nothing. The case became routine when a
    substantive edit stopped flagging an unflagged subject: until then an edit
    of a verified node always wrote a flag row for the reader to fall back on.
    """
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    fields = {"variables_introduced": [], "variables_used": [], "assumptions": []}
    s.store_node(label="V", description="v", content=r"$v$", **fields)
    s.store_node(label="W", description="w", content=r"$w$", **fields)
    s.store_node(label="D", description="d", content=r"$d$", dependencies=["V", "W"], **fields)
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="V")
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="D")
    assert s.get_node("D").node.status == "provisional"
    assert s.get_node("D").node.review_state == "local_verified"

    s.store_node(label="V", content=r"$v = 1$", actor="human", may_update=True)

    cascades = [
        r for r in service.get_changes(collapse_cascades=True)["changes"]
        if r["operation"] == "cascade"
    ]
    assert len(cascades) == 1
    assert cascades[0]["cascade_kind"] == "modify"
    assert cascades[0]["node_label_snapshot"] == "V"
    assert cascades[0]["cascade_affected"] == ["D"]
    # The shape the classification used to depend on: D lost its review pass and
    # kept its status, so no `unverify` row was written for the reader to find.
    rows = service.get_changes()["changes"]
    ops = {r["operation"] for r in rows if r["node_label_snapshot"] == "D"}
    assert "clear_review_pass" in ops
    assert "unverify" not in ops


def test_a_target_delete_folds_its_edge_rewrites_and_says_what_happened(
    project_root: Path,
) -> None:
    """Deleting a target takes its abandoned husks with it, and a prenode
    elsewhere that declared one loses that dependency. Those rewrites are
    consequences of one operation, so they carry the delete's cascade mark and
    fold into one entry anchored on the target.

    The kind is read off the same `upstream deleted:` marker a node delete
    writes. It has to ride these rows: a husk takes no flag and no review row
    (`flags.py` `_ensure_flag` skips prenodes), so there is no sibling row for
    the reader to fall back on, and the group would come back `None` and render
    "flagged" for a delete that flags nothing.
    """
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    holder = s.target_create(label="Horizon thermodynamics", deliverables=["d"])
    consumer_target = s.target_create(label="Entropy bounds", deliverables=["d"])
    base = s.store_prenode(
        label_stem="base sketch", description="d", content="c",
        target=holder["id"], actor="human",
    ).draft.draft_handle
    consumer = s.store_prenode(
        label_stem="consumer sketch", description="d", content="c",
        target=consumer_target["id"], dependencies=[base], actor="human",
    ).draft.draft_handle
    for handle in (base, consumer):
        s.mark_draft_resolved(
            draft_handle=handle, resolution_state="abandoned", note="x", actor="human"
        )

    s.target_delete(holder["id"], actor="human")

    cascades = [
        r for r in service.get_changes(collapse_cascades=True)["changes"]
        if r["operation"] == "cascade"
    ]
    assert len(cascades) == 1
    assert cascades[0]["cascade_kind"] == "delete"
    assert cascades[0]["node_label_snapshot"] == "Horizon thermodynamics"
    assert cascades[0]["cascade_affected"] == [consumer]
    # The husk and Stage removals are the delete's own rows, not consequences of
    # it, so they stay their own entries the way a deleted node's `delete` row
    # does: the husk, its Stage, and the target itself.
    operations = [
        r["operation"]
        for r in service.get_changes(collapse_cascades=True)["changes"]
    ]
    assert operations.count("delete_stage") == 1
    assert operations.count("delete") == 2


def test_an_unlock_cascade_is_named_by_what_it_did(project_root: Path) -> None:
    """The unlock cascade flags nothing: every row it writes is a status-only
    demotion reading `upstream no longer verified: <label>`, which matches none
    of the flag/modify/delete markers. Without a kind of its own the group came
    back `None` and the Activity Log rendered "«A» flagged → N downstream
    affected" for a cascade that flags nothing — the same shape the edit and
    delete cascades were fixed for, and the last one left.
    """
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    fields = {"variables_introduced": [], "variables_used": [], "assumptions": []}
    s.store_node(label="A", description="a", content=r"$a$", **fields)
    s.store_node(label="B", description="b", content=r"$b$", dependencies=["A"], **fields)
    s.store_node(label="C", description="c", content=r"$c$", dependencies=["B"], **fields)
    for label in ("A", "B", "C"):
        s.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
    s.lock_node(label="A", actor="human")
    # The flag is what stops `unlock_node` re-promoting A immediately; without it
    # A returns to verified, its dependents' closure never breaks, and no
    # demotion walk runs.
    s.flag_node(label="A", reason="held for review", actor="human")

    s.unlock_node(label="A", actor="human")

    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    cascades = [r for r in collapsed if r["operation"] == "cascade"]
    unlock_cascade = [
        entry for entry in cascades if entry["cascade_kind"] == "unverify"
    ]
    assert len(unlock_cascade) == 1, [entry["cascade_kind"] for entry in cascades]
    entry = unlock_cascade[0]
    assert entry["node_label_snapshot"] == "A"
    assert sorted(entry["cascade_affected"]) == ["B", "C"]
    # Every row in the group is a demotion — nothing in it flags anything.
    rows = service.get_changes()["changes"]
    grouped = {
        row["operation"]
        for row in rows
        if row.get("cascade_id") == entry["cascade_id"]
    }
    assert grouped == {"unverify"}


def test_get_changes_collapses_prenode_1_to_n_production(project_root: Path, make_curatable) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    tmp_draft = s.store_prenode(
        label_stem="tmp proof", description="scratch", content="c", dependencies=[]
    )
    make_curatable(s, tmp_draft.draft.draft_handle)
    # One prenode expands into two stable nodes, across separate store_node calls
    # (distinct transactions) — the multi-tool-call case #99 must still group.
    s.store_node(label="COEFF", description="coefficient", content=r"\alpha",
                 variables_introduced=["alpha"], variables_used=[], assumptions=[],
                 draft_handle="draft:tmp proof")
    s.store_node(label="LEMMA", description="lemma", content=r"\beta",
                 variables_introduced=["beta"], variables_used=[], assumptions=[],
                 draft_handle="draft:tmp proof")

    # Raw (audit path): a create per produced node.
    raw = service.get_changes()["changes"]
    assert sum(1 for r in raw if r["operation"] == "create"
               and r["node_label_snapshot"] in {"COEFF", "LEMMA"}) == 2

    # Pulse path: the two produced-node creates fold into one 'produce' entry
    # anchored on the prenode (draft: prefix stripped); the prenode's own create
    # stays its own row.
    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    produce = [r for r in collapsed if r.get("cascade_kind") == "produce"]
    assert len(produce) == 1
    entry = produce[0]
    assert entry["node_label_snapshot"] == "TMP_PROOF"
    assert sorted(entry["cascade_affected"]) == ["COEFF", "LEMMA"]
    assert entry["cascade_affected_count"] == 2
    assert not any(r["operation"] == "create"
                   and r["node_label_snapshot"] in {"COEFF", "LEMMA"} for r in collapsed)
    assert any(r["operation"] == "create"
               and r["node_label_snapshot"] == "draft:TMP_PROOF" for r in collapsed)


def test_get_changes_collapses_multi_field_edit(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    s.store_node(label="X", description="old", content=r"$a$",
                 variables_introduced=["a"], variables_used=[], assumptions=[])
    # One edit changing three fields writes three per-field `update` rows.
    s.store_node(label="X", description="NEW", content=r"$b$",
                 variables_introduced=["a"], variables_used=[], assumptions=["A1"], may_update=True)

    # Scoped to the node's own rows: on hosts missing a capability, the
    # fresh-init screen writes its own `update` (enabled=false) rows.
    raw = service.get_changes()["changes"]
    assert sum(
        1
        for r in raw
        if r["operation"] == "update" and r.get("node_label_snapshot") == "X"
    ) == 3

    # Collapsed: the three field-updates fold into one 'update' row listing the
    # fields; it stays an `update` (no cascade shape, no expand).
    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    updates = [
        r
        for r in collapsed
        if r["operation"] == "update" and r.get("node_label_snapshot") == "X"
    ]
    assert len(updates) == 1
    assert updates[0]["node_label_snapshot"] == "X"
    assert updates[0]["updated_fields"] == ["assumptions", "content", "description"]


def _seed_a_b(store) -> None:
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$b=a$", dependencies=["A"],
                     variables_introduced=["b"], variables_used=["a"], assumptions=[])


def test_get_changes_folds_a_judgments_promotion_into_its_entry(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    _seed_a_b(s)
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="B")   # B local_verified; A still provisional, so B waits
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="A")   # A verifies -> B auto-verifies downstream (one txn)

    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    # The promotion A's judgment released is part of that judgment's entry: no
    # cascade entry stands beside it, and B's auto-verify is no line of its own.
    assert not any(r["operation"] == "cascade" for r in collapsed)
    assert not any(r["operation"] == "verify" for r in collapsed)
    (judged_a,) = [
        r for r in collapsed
        if r["operation"] == "judgment_run" and r["node_label_snapshot"] == "A"
    ]
    assert judged_a["run_items"][0]["effect"] == "verified"
    # B was judged by another entry, not by A's, so A's counts it downstream.
    assert judged_a["run_verified_downstream"] == 1


def test_get_changes_collapses_a_promotion_no_judgment_triggered(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    _seed_a_b(s)
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="A")   # A verified
    s.flag_node(label="A", reason="suspect", actor="human")               # B inherits A's flag
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="B")   # B local_verified, held by the flag
    s.flag_node(label="A", flagged=False, actor="human")                  # the clear releases and promotes B

    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    # The clearing's cascade, which promoted B, is an entry of its own, its kind `unflag`.
    cascades = [
        r for r in collapsed if r["operation"] == "cascade" and r["cascade_kind"] == "unflag"
    ]
    assert len(cascades) == 1
    assert cascades[0]["node_label_snapshot"] == "A"
    assert cascades[0]["cascade_affected"] == ["B"]
    rows = service.get_changes()["changes"]
    grouped = {
        row["operation"] for row in rows if row.get("cascade_id") == cascades[0]["cascade_id"]
    }
    assert "verify" in grouped


def test_get_changes_collapses_unflag_propagation(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    _seed_a_b(s)
    s.flag_node(label="A", reason="suspect", actor="human")   # propagates the flag to B
    s.flag_node(label="A", flagged=False, actor="human")      # clear the tip -> cascade unflag to B

    # Scope to the clear's rows: the flag and unflag of A share a second at this
    # timestamp resolution, so this reads the clear cascade on its own. The
    # cascade's members ride its `unflag_cascade` row.
    collapsed = service.get_changes(
        collapse_cascades=True, operations=["unflag", "unflag_cascade"]
    )["changes"]
    unflag_cascades = [r for r in collapsed if r.get("cascade_kind") == "unflag"]
    assert len(unflag_cascades) == 1
    assert unflag_cascades[0]["node_label_snapshot"] == "A"
    assert unflag_cascades[0]["cascade_affected"] == ["B"]


def test_get_changes_collapses_delete_cascade(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    s.store_node(label="A", description="a", content=r"$a$",
                 variables_introduced=["a"], variables_used=[], assumptions=[])
    s.store_node(label="B", description="b", content=r"$b=a$", dependencies=["A"],
                 variables_introduced=["b"], variables_used=["a"], assumptions=[])
    s.store_node(label="C", description="c", content=r"$c=b$", dependencies=["B"],
                 variables_introduced=["c"], variables_used=["b"], assumptions=[])
    s.judge_node(verdict="NOISSUE", feedback="review pass", label="C")   # C's reset keeps the transitive hop in the fold
    # Repair-delete A: the whole downstream fan-out (direct B's flag + edge
    # rewrite, transitive C's review reset) is one cascade. The anchor A is
    # deleted in the same transaction, so this exercises the per-transaction id
    # surviving the anchor's own removal — a node-FK marker would be NULLed and
    # could never collapse here. B is flagged as a tip and C inherits from it, so
    # the flag stamps ride the same cascade as the review resets.
    s.delete_node(label="A", actor="human", repair=True)

    collapsed = service.get_changes(collapse_cascades=True)["changes"]
    delete_cascades = [r for r in collapsed if r.get("cascade_kind") == "delete"]
    assert len(delete_cascades) == 1
    entry = delete_cascades[0]
    assert entry["node_label_snapshot"] == "A"                 # snapshot outlives the node
    assert sorted(entry["cascade_affected"]) == ["B", "C"]     # whole subtree, one entry
    assert entry["cascade_affected_count"] == 2
    # A's own delete stays its own row; the transitive descendant is NOT mislabeled
    # as its own "«B» deleted" cascade (the pre-fix split anchored C on B).
    assert any(r["operation"] == "delete" and r["node_label_snapshot"] == "A" for r in collapsed)
    assert not any(r.get("cascade_kind") == "delete" and r["node_label_snapshot"] == "B"
                   for r in collapsed)
    # The transitive hop keeps its review reset and inherits B's tip.
    c_after = s.get_node("C")
    assert c_after.node.flagged is True
    assert c_after.node.flag_source_label == "B"
    assert c_after.node.review_state == "unreviewed"


def test_unmatched_operations_filter_warns_with_the_stored_vocabulary(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed(service.store)

    # `complete` / `transition` are plausible-sounding names the log never
    # records; `flag` is real. The mixed filter is the live case: matched rows
    # come back, so an unnamed miss reads as "no complete rows exist".
    result = service.get_changes(operations=["complete", "transition", "flag"])

    assert result["changes"] and {r["operation"] for r in result["changes"]} == {"flag"}
    (warning,) = result["warnings"]
    assert "complete" in warning and "transition" in warning
    vocabulary = service.store.list_change_operations()
    assert "flag" in vocabulary
    assert all(operation in warning for operation in vocabulary)


def test_all_falsy_operations_filter_is_named_not_silently_empty(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed(service.store)

    # The store drops falsy entries from the membership set, and a set that
    # empties out matches nothing — the same silent empty window a misspelled
    # operation gives, so the empty value is named like any other miss.
    result = service.get_changes(operations=[""])

    assert result["changes"] == []
    (warning,) = result["warnings"]
    assert "value(s): ''." in warning
    vocabulary = service.store.list_change_operations()
    assert all(operation in warning for operation in vocabulary)


def test_matched_operations_filter_carries_no_warning(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed(service.store)

    # A stored operation with no rows in the window is a true empty read, not a
    # filter mistake: the window says so and nothing warns.
    result = service.get_changes(operations=["flag"], since="2999-01-01T00:00:00Z")

    assert result["changes"] == []
    assert "warnings" not in result
