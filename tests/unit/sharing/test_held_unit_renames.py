"""A Pull that gives a held unit another local name installs.

Two collaborators whose Stages share a label stem, or who both use the default
cluster graph, each disambiguate the other's unit on install. When the first
pulls the second's checkpoint back, the result gives the first's own Stage (and
its prenode) or cluster graph the name the second chose, and the second's the
name the first's held: a held unit changes its name while another unit takes the
one it leaves, with product rows, verdicts and clusters naming it
(sharing.md §"Bulk helpers and their order").
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import OpenPhysicsStore

from install_lab import Share
from sharing_lab import goal, node


def _resolved_stage(store: OpenPhysicsStore, target: str, stem: str, product: str) -> str:
    handle = store.store_prenode(
        label_stem=stem, description="d", content="c", dependencies=[],
        target=target, role_set="calculator", actor="agent",
    ).draft.draft_handle
    store.store_node(
        label=product, description="p", content=product, dependencies=[],
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle=handle, actor="human", override_review=True,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="n", actor="human"
    )
    return handle


def _rows(store: OpenPhysicsStore, sql: str) -> set[tuple]:
    with store.read_transaction() as conn:
        return {tuple(row) for row in conn.execute(sql)}


def test_a_pull_back_of_a_disambiguated_stage_installs(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    handle = _resolved_stage(ours, goal(ours, "G"), "entropy bound", "P_OURS")
    ((ours_uid,),) = _rows(ours, "SELECT uid FROM draft_handles")
    theirs = share.workspace("theirs")
    _resolved_stage(theirs, goal(theirs, "H"), "entropy bound", "P_THEIRS")
    share.pull(theirs, share.push(ours))
    renamed = {
        uid: name for uid, name in _rows(theirs, "SELECT uid, draft_handle FROM draft_handles")
    }[ours_uid]
    assert renamed != handle

    share.pull(ours, share.push(theirs))

    handles = dict(_rows(ours, "SELECT uid, draft_handle FROM draft_handles"))
    assert handles[ours_uid] == renamed
    assert len(set(handles.values())) == 2 and handle in handles.values()
    assert _rows(
        ours,
        "SELECT h.uid, r.resolved_label_snapshot FROM draft_resolution_targets r "
        "JOIN draft_handles h ON h.draft_handle = r.draft_handle",
    ) >= {(ours_uid, "P_OURS")}
    assert {renamed, handle} <= {
        label for (label,) in _rows(ours, "SELECT label FROM nodes WHERE status = 'prenode'")
    }


def _revision(store: OpenPhysicsStore, key: str) -> int:
    return int(store.get_project_state_revision_snapshot()[key]["revision"])


def test_a_pull_that_renames_a_held_stage_moves_briefs_with_its_verdicts(
    tmp_path: Path,
) -> None:
    """A verdict cast here on the Stage's prenode is not in the checkpoint, so
    the install writes no `product_judgment`; the Stage's helper moves the
    verdict to the handle the Stage takes, which changes the verdict's
    published `product_ref_snapshot`, and `briefs` moves in the same install."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    ours_goal = goal(ours, "G")
    handle = _resolved_stage(ours, ours_goal, "entropy bound", "P_OURS")
    theirs = share.workspace("theirs")
    _resolved_stage(theirs, goal(theirs, "H"), "entropy bound", "P_THEIRS")
    share.pull(theirs, share.push(ours))
    checkpoint = share.push(theirs)
    ours.judge_product(
        product_kind="prenode", product_ref=handle, hash=ours.prenode_live_hash(handle),
        critic_role_set="calculator-critic", verdict="MINOR", feedback="local",
        round=0, target_id=ours_goal, revision=0,
    )
    briefs = _revision(ours, "briefs")

    preview = share.preview_pull(ours, checkpoint)
    assert not [key for key in preview.plan.writes if key.startswith("product_judgment")]
    share.pull(ours, checkpoint)

    ((ref,),) = _rows(ours, "SELECT product_ref FROM product_judgments")
    assert ref != handle and ref.startswith(handle)
    assert _revision(ours, "briefs") > briefs


def test_a_pull_back_of_a_disambiguated_cluster_graph_installs(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    node(ours, "N1", "x", goal(ours, "G"))
    ours.store_cluster_node(cluster_id="cluster:c1", summary="s", member_ids=["N1"])
    ((graph_uid, graph_id),) = _rows(ours, "SELECT uid, cluster_graph_id FROM cluster_graphs")
    theirs = share.workspace("theirs")
    theirs.ensure_default_cluster_graph()
    share.pull(theirs, share.push(ours))
    renamed = dict(_rows(theirs, "SELECT uid, cluster_graph_id FROM cluster_graphs"))[graph_uid]
    assert renamed != graph_id

    share.pull(ours, share.push(theirs))

    graphs = dict(_rows(ours, "SELECT uid, cluster_graph_id FROM cluster_graphs"))
    assert graphs[graph_uid] == renamed
    assert graph_id in graphs.values()
    assert _rows(ours, "SELECT cluster_id, cluster_graph_id FROM cluster_nodes") == {
        ("cluster:c1", renamed)
    }
