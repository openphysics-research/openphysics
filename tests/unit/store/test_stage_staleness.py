"""Stage freshness follows actual product and narrative content edit events.

Each resolution link owns its dirty bit. Product content edits and deletions
set it, including edits later reverted; narrative content edits clear it. Other
fields and missing products or hash watermarks do not independently change it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.store import ensure_project
from openphysics.store.product_judgments import node_judged_hash, node_unchained_hash


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _resolved_stage(store, *, stem="s_channel", products=("PROMOTED",)):
    """One resolved Stage: a prenode husk curated into ``products``.

    The prenode carries a producing report so ``mark_draft_resolved`` also runs
    its origin-report carry. That metadata write must leave fresh links clean.
    """
    target = store.target_create(label=f"Target {stem}")
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=1, payload={"summary": "s"},
    )
    draft = store.store_prenode(
        label_stem=stem,
        description="the s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
        provenance_report_id=report["id"],
    )
    handle = draft.draft.draft_handle
    for label in products:
        store.store_node(
            label=label, draft_handle=handle, actor="human",
            override_review=True, **NODE_FIELDS,
        )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    return handle


def _uid(store, label: str) -> str:
    with store._connect() as conn:
        return store._node_uid(conn, store._resolve_node_id(conn, label, allow_drafts=False))


def _accept_husk_edit(store, handle: str, *, content: str) -> None:
    """Rewrite the Stage narrative the way the GUI does: propose, then accept."""
    proposal = store.propose_node_edit(
        label=handle, content=content, rationale="the narrative now fits the graph"
    )
    store.accept_node_edit_proposal(proposal_id=proposal["id"])


def test_a_fresh_curation_is_not_stale(project_root: Path) -> None:
    """Resolution links start clean, including after origin-report backfills."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store)

    staleness = store.stage_staleness()
    assert staleness[handle] == {"stale": False, "stale_products": []}
    assert store.count_stale_stages() == 0


def test_an_in_place_product_edit_moves_the_stage(project_root: Path) -> None:
    """The FK is intact and the label unchanged; only the body moved on. The
    narrative that described it no longer does."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store)

    store.store_node(
        label="PROMOTED", content="I(s) = 2", actor="human", may_update=True
    )

    entry = store.stage_staleness()[handle]
    assert entry["stale"] is True
    assert entry["stale_products"] == [
        {
            "uid": _uid(store, "PROMOTED"),
            "label": "PROMOTED",
            "label_snapshot": "PROMOTED",
            "reason": "moved",
        }
    ]
    assert store.count_stale_stages() == 1


@pytest.mark.parametrize("route", ["accepted_proposal", "batch"])
def test_all_product_content_write_routes_dirty_resolved_links(
    project_root: Path, route: str,
) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    if route == "accepted_proposal":
        proposal = store.propose_node_edit(
            label="PROMOTED", content="I(s) = 2", rationale="correct the integral"
        )
        store.accept_node_edit_proposal(proposal_id=proposal["id"])
    else:
        store.store_nodes_batch(
            nodes=[{"label": "PROMOTED", "content": "I(s) = 2", "may_update": True}],
            actor="human",
        )
    assert store.get_node("PROMOTED").node.content == "I(s) = 2"
    assert store.stage_staleness()[handle]["stale"] is True


def test_product_content_reverted_to_its_original_hash_stays_dirty(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    with store._connect() as conn:
        node_id = store._resolve_node_id(conn, "PROMOTED", allow_drafts=False)
        original_hash = node_unchained_hash(conn, node_id)
        resolved_hash = conn.execute(
            "SELECT resolved_hash FROM draft_resolution_targets WHERE draft_handle = ?",
            (handle,),
        ).fetchone()[0]

    for content in ("I(s) = 2", NODE_FIELDS["content"]):
        store.store_node(label="PROMOTED", content=content, may_update=True, actor="human")

    with store._connect() as conn:
        assert node_unchained_hash(conn, node_id) == original_hash == resolved_hash
        assert conn.execute(
            "SELECT resolved_hash FROM draft_resolution_targets WHERE draft_handle = ?",
            (handle,),
        ).fetchone()[0] == resolved_hash
    assert store.stage_staleness()[handle]["stale"] is True


@pytest.mark.parametrize("dirty", [False, True])
@pytest.mark.parametrize("fields", [
    {"description": "reworded claim"},
    {"dependencies": ["UPSTREAM"]},
    {"paper_references": ["Paper:paper.tex:12"]},
    {"tags": ["tag"]},
    {"variables_introduced": ["x"]},
    {"variables_used": ["y"]},
    {"assumptions": ["smooth"]},
    {"notes": "a note"},
    {},
])
def test_product_metadata_and_content_noops_preserve_dirty_flags(
    project_root: Path, dirty: bool, fields: dict,
) -> None:
    store = ensure_project(project_root)
    store.store_node(label="UPSTREAM", actor="human", **NODE_FIELDS)
    handle = _resolved_stage(store)
    content = "edited" if dirty else NODE_FIELDS["content"]
    if dirty:
        store.store_node(label="PROMOTED", content=content, may_update=True, actor="human")

    # The normal writer supplies content even for metadata-only updates. The
    # centralized hook must compare it against the stored body.
    store.store_node(
        label="PROMOTED", content=content, may_update=True, actor="human", **fields,
    )
    assert store.stage_staleness()[handle]["stale"] is dirty


@pytest.mark.parametrize("resolved_hash", [None, "a-different-hash"])
def test_hash_watermarks_do_not_independently_make_a_stage_stale(
    project_root: Path, resolved_hash: str | None,
) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE draft_resolution_targets SET resolved_hash = ? WHERE draft_handle = ?",
            (resolved_hash, handle),
        )
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}


def test_content_change_and_dirty_flag_roll_back_together(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    with pytest.raises(RuntimeError, match="abort"):
        with store._write_transaction() as conn:
            node_id = store._resolve_node_id(conn, "PROMOTED", allow_drafts=False)
            store._update_node_columns(conn, node_id, content="changed in failed transaction")
            assert store._load_stage_staleness(conn)[handle]["stale"] is True
            raise RuntimeError("abort")

    assert store.get_node("PROMOTED").node.content == NODE_FIELDS["content"]
    assert store.stage_staleness()[handle]["stale"] is False

    store.store_node(label="PROMOTED", content="edited", may_update=True, actor="human")
    with pytest.raises(RuntimeError, match="abort"):
        with store._write_transaction() as conn:
            prenode_id = store._resolve_node_id(conn, handle, allow_drafts=True)
            store._update_node_columns(conn, prenode_id, content="failed narrative edit")
            assert store._load_stage_staleness(conn)[handle]["stale"] is False
            raise RuntimeError("abort")
    assert store.get_prenode(handle).content == "I(s) at one loop"
    assert store.stage_staleness()[handle]["stale"] is True


def test_a_description_edit_changes_hashes_without_moving_the_stage(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    with store._connect() as conn:
        node_id = store._resolve_node_id(conn, "PROMOTED", allow_drafts=False)
        hashes_before = (node_unchained_hash(conn, node_id), node_judged_hash(conn, node_id))

    store.store_node(
        label="PROMOTED", description="a different claim entirely",
        actor="human", may_update=True,
    )

    assert store.stage_staleness()[handle]["stale"] is False
    with store._connect() as conn:
        hashes_after = (node_unchained_hash(conn, node_id), node_judged_hash(conn, node_id))
    assert all(before != after for before, after in zip(hashes_before, hashes_after))


def test_verifying_a_product_does_not_move_the_stage(project_root: Path) -> None:
    """Verification changes trust and timestamps while leaving content alone."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store)

    store.judge_node(
        label="PROMOTED", verdict="NOISSUE", feedback="checked", actor="human"
    )
    with store._connect() as conn:
        status = conn.execute(
            "SELECT status, review_state FROM nodes WHERE label = 'PROMOTED'"
        ).fetchone()
    assert (status["status"], status["review_state"]) == (
        "verified", "local_verified",
    )

    assert store.stage_staleness()[handle]["stale"] is False
    assert store.count_stale_stages() == 0


def test_renaming_a_product_does_not_move_the_stage(project_root: Path) -> None:
    """Labels are not substantive: a rename is bookkeeping, not an edit to what
    the narrative described."""
    store = ensure_project(project_root)
    config = store.load_config()
    config.setdefault("workflow", {})["labels_locked"] = False
    store.save_config(config)
    handle = _resolved_stage(store)

    store.rename_node(label="PROMOTED", new_label="PROMOTED_RENAMED")

    assert store.stage_staleness()[handle]["stale"] is False


def test_a_recuration_clears_the_stage_whether_or_not_the_product_was_renamed(
    project_root: Path,
) -> None:
    """Every resolution-recording branch starts the open Stage's link clean,
    including a repeated curation after a product edit or rename."""
    store = ensure_project(project_root)
    config = store.load_config()
    config.setdefault("workflow", {})["labels_locked"] = False
    store.save_config(config)
    for stem, label, renamed in (("kept", "KEPT", None), ("moved", "MOVED", "RENAMED")):
        target = store.target_create(label=f"Target {stem}")
        handle = store.store_prenode(
            label_stem=stem, description="the s-channel loop integral",
            content="I(s) at one loop", target=target["id"],
            revision=target["revision"], role_set="calculator",
        ).draft.draft_handle
        store.store_node(
            label=label, draft_handle=handle, actor="human", override_review=True,
            **NODE_FIELDS,
        )
        # An edit outside the curation, which the Stage has not narrated yet.
        store.store_node(
            label=label, may_update=True, actor="agent",
            **{**NODE_FIELDS, "content": "I(s) = 2"},
        )
        if renamed is not None:
            store.rename_node(label=label, new_label=renamed)
            label = renamed
        # The Stage curates the product as it now stands.
        store.store_node(
            label=label, draft_handle=handle, may_update=True, actor="human",
            override_review=True, **{**NODE_FIELDS, "content": "I(s) = 2"},
        )
        store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
        assert store.stage_staleness()[handle]["stale"] is False, label


def test_a_dependency_edit_does_not_move_the_stage(project_root: Path) -> None:
    """Neither changing dependencies nor their content edits the product body."""
    store = ensure_project(project_root)
    store.store_node(label="UPSTREAM", actor="human", **NODE_FIELDS)
    handle = _resolved_stage(store)
    store.store_node(
        label="PROMOTED", dependencies=["UPSTREAM"], actor="human", may_update=True
    )
    assert store.stage_staleness()[handle]["stale"] is False

    store.store_node(
        label="UPSTREAM", content="upstream moved on", actor="human", may_update=True
    )

    assert store.stage_staleness()[handle]["stale"] is False


@pytest.mark.parametrize("dirty_before_delete", [False, True])
@pytest.mark.parametrize("route", ["local", "shared"])
def test_deleting_a_product_dirties_its_resolved_links(
    project_root: Path, dirty_before_delete: bool, route: str,
) -> None:
    """Deleting a clean or dirty product leaves a dirty link with reason vanished."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    product_uid = _uid(store, "PROMOTED")
    if dirty_before_delete:
        store.store_node(label="PROMOTED", content="edited", actor="human", may_update=True)

    if route == "local":
        store.delete_node(label="PROMOTED", actor="human", repair=True)
    else:
        with store._connect() as conn:
            node_id = store._resolve_node_id(conn, "PROMOTED", allow_drafts=False)
            node_uid = store._node_uid(conn, node_id)
        store.delete_shared_nodes([node_uid])

    entry = store.stage_staleness()[handle]
    assert entry["stale"] is True
    assert entry["stale_products"] == [
        {
            "uid": product_uid,
            "label": None,
            "label_snapshot": "PROMOTED",
            "reason": "vanished",
        }
    ]

    _accept_husk_edit(store, handle, content="the narrative without its deleted product")
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}
    with store._connect() as conn:
        link = conn.execute(
            "SELECT resolved_node_id, content_dirty FROM draft_resolution_targets "
            "WHERE draft_handle = ?", (handle,),
        ).fetchone()
    assert tuple(link) == (None, 0)


def test_deleting_the_narrative_does_not_clear_dirty_product_links(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    store.store_node(label="PROMOTED", content="edited", actor="human", may_update=True)
    before = store.stage_staleness()[handle]

    with store._write_transaction() as conn:
        prenode_id = store._resolve_node_id(conn, handle, allow_drafts=True)
        store._delete_node_row(conn, prenode_id)

    assert store.get_prenode(handle).origin_label is None
    assert store.stage_staleness()[handle] == before


def test_product_deletion_and_dirty_links_roll_back_together(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    product_uid = _uid(store, "PROMOTED")
    with pytest.raises(RuntimeError, match="abort"):
        with store._write_transaction() as conn:
            node_id = store._resolve_node_id(conn, "PROMOTED", allow_drafts=False)
            store._delete_node_row(conn, node_id)
            assert store._load_stage_staleness(conn)[handle] == {
                "stale": True,
                "stale_products": [
                    {
                        "uid": product_uid,
                        "label": None,
                        "label_snapshot": "PROMOTED",
                        "reason": "vanished",
                    }
                ],
            }
            raise RuntimeError("abort")

    assert store.get_node("PROMOTED").node.content == NODE_FIELDS["content"]
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}


def test_accepting_a_husk_edit_clears_the_drift(project_root: Path) -> None:
    """Repairing the narrative clears every product link's dirty flag."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store)
    store.store_node(
        label="PROMOTED", content="I(s) = 2", actor="human", may_update=True
    )
    assert store.stage_staleness()[handle]["stale"] is True

    _accept_husk_edit(store, handle, content="I(s) = 2, and here is why")

    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}
    assert store.count_stale_stages() == 0


def test_open_and_abandoned_drafts_are_never_stale(project_root: Path) -> None:
    """Neither has curated anything, so neither has a narrative-to-graph
    contract to break."""
    store = ensure_project(project_root)
    target = store.target_create(label="T")
    for stem, state in (("open_one", None), ("abandoned_one", "abandoned")):
        draft = store.store_prenode(
            label_stem=stem, description="d", content="c",
            target=target["id"], revision=target["revision"],
            role_set="calculator",
        )
        if state == "abandoned":
            store.mark_draft_resolved(
                draft_handle=draft.draft.draft_handle,
                resolution_state="abandoned", note="superseded",
            )

    assert store.stage_staleness() == {}
    assert store.count_stale_stages() == 0


def test_a_stage_with_two_drifted_products_counts_once(project_root: Path) -> None:
    """The count is of Stages behind the graph, not of products that moved."""
    store = ensure_project(project_root)
    handle = _resolved_stage(store, products=("PROMOTED_A", "PROMOTED_B"))
    for label in ("PROMOTED_A", "PROMOTED_B"):
        store.store_node(
            label=label, content="moved on", actor="human", may_update=True
        )

    entry = store.stage_staleness()[handle]
    assert [product["label_snapshot"] for product in entry["stale_products"]] == [
        "PROMOTED_A", "PROMOTED_B"
    ]
    assert store.count_stale_stages() == 1


def test_one_stale_stage_does_not_make_its_neighbour_stale(project_root: Path) -> None:
    store = ensure_project(project_root)
    drifted = _resolved_stage(store, stem="drifted", products=("MOVED_ON",))
    current = _resolved_stage(store, stem="current", products=("STILL_TRUE",))
    store.store_node(
        label="MOVED_ON", content="moved on", actor="human", may_update=True
    )

    staleness = store.stage_staleness()
    assert staleness[drifted]["stale"] is True
    assert staleness[current]["stale"] is False
    assert store.count_stale_stages() == 1


def test_two_stages_into_one_node_clear_their_drift_separately(
    project_root: Path,
) -> None:
    """A husk edit on one Stage leaves the other stale.

    Two Stages may curate into the same node — each carries its own narrative of
    it — so the dirty bit a husk edit clears is that handle's own row, not
    every row naming the node.
    """
    store = ensure_project(project_root)
    first = _resolved_stage(store, stem="first", products=("SHARED",))
    second = _second_stage_into(store, "SHARED", stem="second")

    store.store_node(
        label="SHARED", content="I(s) = 2", actor="human", may_update=True
    )
    assert store.stage_staleness()[first]["stale"] is True
    assert store.stage_staleness()[second]["stale"] is True

    _accept_husk_edit(store, first, content="I(s) = 2, and here is why")

    staleness = store.stage_staleness()
    assert staleness[first]["stale"] is False
    assert staleness[second]["stale"] is True


def _second_stage_into(store, product: str, *, stem: str) -> str:
    """A second resolved Stage whose one product is the existing node ``product``."""
    target = store.target_create(label=f"Target {stem}")
    draft = store.store_prenode(
        label_stem=stem,
        description="the same integral, from the other side",
        content="I(s) again",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    handle = draft.draft.draft_handle
    store.store_node(
        label=product, draft_handle=handle, actor="human",
        override_review=True, may_update=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    return handle


def test_renaming_a_drifted_product_leaves_the_stage_stale(project_root: Path) -> None:
    """A rename stamps nothing: a Stage that drifted before the rename still
    reads stale after it."""
    store = ensure_project(project_root)
    config = store.load_config()
    config.setdefault("workflow", {})["labels_locked"] = False
    store.save_config(config)
    handle = _resolved_stage(store)
    store.store_node(
        label="PROMOTED", content="I(s) = 2", actor="human", may_update=True
    )
    assert store.stage_staleness()[handle]["stale"] is True

    store.rename_node(label="PROMOTED", new_label="PROMOTED_RENAMED")

    assert store.stage_staleness()[handle] == {
        "stale": True,
        "stale_products": [
            {
                "uid": _uid(store, "PROMOTED_RENAMED"),
                "label": "PROMOTED_RENAMED",
                "label_snapshot": "PROMOTED",
                "reason": "moved",
            }
        ],
    }


def _open_stage(store, stem: str) -> str:
    target = store.target_create(label=f"Target {stem}")
    return store.store_prenode(
        label_stem=stem,
        description="the s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    ).draft.draft_handle


def test_product_edits_while_the_draft_is_open_do_not_dirty_its_curation(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    handle = _open_stage(store, "open_edit")
    store.store_node(
        label="PROMOTED", draft_handle=handle, actor="human", override_review=True,
        **NODE_FIELDS,
    )
    store.store_node(label="PROMOTED", content="edited before resolution", may_update=True)
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")

    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}


def test_a_curation_that_updates_an_existing_node_stamps_what_it_wrote(
    project_root: Path,
) -> None:
    """The update branch records the resolution before the new content lands.
    Its still-open link stays clean when the curation updates the node."""
    store = ensure_project(project_root)
    store.store_node(label="UPSTREAM", actor="human", **NODE_FIELDS)
    store.store_node(label="EXISTING", actor="human", **NODE_FIELDS)
    handle = _open_stage(store, "update")

    result = store.store_node(
        label="EXISTING", draft_handle=handle, may_update=True, actor="human",
        override_review=True,
        **{
            **NODE_FIELDS,
            "content": "I(s) = 2",
            "description": "curated, with its premise",
            "dependencies": ["UPSTREAM"],
        },
    )
    assert result.operation == "update"
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")

    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}
    assert store.count_stale_stages() == 0


def test_a_curation_that_updates_a_node_clears_only_its_own_stage(
    project_root: Path,
) -> None:
    """The curating handle starts clean; another resolved Stage narrating the
    node becomes dirty when the curation writes new content."""
    store = ensure_project(project_root)
    first = _resolved_stage(store, stem="first", products=("SHARED",))
    second = _open_stage(store, "second")

    store.store_node(
        label="SHARED", draft_handle=second, may_update=True, actor="human",
        override_review=True, **{**NODE_FIELDS, "content": "I(s) = 2"},
    )
    store.mark_draft_resolved(draft_handle=second, resolution_state="resolved")

    staleness = store.stage_staleness()
    assert staleness[second]["stale"] is False
    assert staleness[first]["stale"] is True
    assert store.count_stale_stages() == 1
