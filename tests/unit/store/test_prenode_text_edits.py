"""Human text amendments preserve the Stage identity and its authoring loop."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError, ValidationError
from openphysics.store import ensure_project


NODE_FIELDS = {
    "description": "product description", "content": "product statement",
    "variables_introduced": [], "variables_used": [], "assumptions": [],
}


def _stage(store, *, resolved: bool = False) -> str:
    target = store.target_create(label="Text editing target")
    store.store_node(label="UPSTREAM", target=target["id"], **NODE_FIELDS)
    handle = store.store_prenode(
        label_stem="NARRATIVE", description="original description",
        content="original statement", dependencies=["UPSTREAM"],
        target=target["id"], revision=target["revision"], role_set="calculator",
    ).draft.draft_handle
    if resolved:
        for label in ("FIRST", "SECOND"):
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


def _metadata(store, handle: str) -> tuple:
    with store._connect() as conn:
        draft = dict(conn.execute(
            "SELECT * FROM draft_handles WHERE draft_handle = ?", (handle,)
        ).fetchone())
        for field in ("description", "updated_at"):
            draft.pop(field)
        node = conn.execute(
            "SELECT target_id, revision, origin_role_set, status FROM nodes WHERE label = ?",
            (handle,),
        ).fetchone()
        dependencies = store._load_dependency_labels(conn, draft["origin_node_id"])
    return draft, tuple(node), dependencies


@pytest.mark.parametrize("resolved", [False, True])
@pytest.mark.parametrize("field", ["description", "content"])
def test_text_edit_preserves_stage_identity_and_metadata(
    project_root: Path, resolved: bool, field: str,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store, resolved=resolved)
    before = _metadata(store, handle)
    original = getattr(store.get_prenode(handle), field)

    result = store.update_prenode_text(
        draft_handle=handle, field=field, value="updated text", expected_value=original,
    )

    assert result["field"] == field
    assert result["value"] == "updated text"
    assert getattr(store.get_prenode(handle), field) == "updated text"
    assert _metadata(store, handle) == before
    with store._connect() as conn:
        row = conn.execute(
            "SELECT actor, field, old_value, new_value FROM change_log "
            "WHERE node_label_snapshot = ? AND operation = 'update' ORDER BY id DESC LIMIT 1",
            (handle,),
        ).fetchone()
        assert tuple(row) == ("human", field, original, "updated text")
        assert conn.execute(
            f"SELECT {field} FROM nodes WHERE label = ?", (handle,)
        ).fetchone()[0] == "updated text"


def test_expected_value_conflict_is_atomic(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = _stage(store)
    store.update_prenode_text(draft_handle=handle, field="content", value="first edit")
    with store._connect() as conn:
        changes_before = conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]

    with pytest.raises(ConflictError, match="changed elsewhere"):
        store.update_prenode_text(
            draft_handle=handle, field="content", value="stale edit",
            expected_value="original statement",
        )

    assert store.get_prenode(handle).content == "first edit"
    with store._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == changes_before


@pytest.mark.parametrize("via_proposal", [False, True])
def test_open_content_edit_clears_self_and_direct_dependent_reviews(
    project_root: Path, via_proposal: bool,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store)
    store.store_prenode(
        label_stem="DOWNSTREAM", description="d", content="c", dependencies=[handle],
        target=store.get_prenode(handle).origin_target_id,
    )
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE nodes SET review_state = 'local_verified', reviewed_at = '2026-01-01', "
            "reviewed_by = 'agent' WHERE label IN (?, 'draft:DOWNSTREAM')", (handle,),
        )

    if via_proposal:
        proposal = store.propose_node_edit(label=handle, content="new statement", rationale="typo")
        store.accept_node_edit_proposal(proposal_id=proposal["id"])
    else:
        store.update_prenode_text(draft_handle=handle, field="content", value="new statement")

    with store._connect() as conn:
        states = conn.execute(
            "SELECT review_state FROM nodes WHERE label IN (?, 'draft:DOWNSTREAM')", (handle,),
        ).fetchall()
    assert [row[0] for row in states] == ["unreviewed", "unreviewed"]


@pytest.mark.parametrize("via_proposal", [False, True])
def test_resolved_narrative_edit_clears_staleness_without_changing_product_trust(
    project_root: Path, via_proposal: bool,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store, resolved=True)
    store.store_node(label="FIRST", content="changed product", may_update=True, actor="human")
    assert store.stage_staleness()[handle]["stale"] is True
    products_before = [store.get_node(label).node for label in ("FIRST", "SECOND")]
    # An unchanged save does not claim the researcher rewrote the narrative.
    store.update_prenode_text(draft_handle=handle, field="content", value="original statement")
    assert store.stage_staleness()[handle]["stale"] is True

    if via_proposal:
        proposal = store.propose_node_edit(
            label=handle, content="revised narrative", rationale="amend narrative"
        )
        store.accept_node_edit_proposal(proposal_id=proposal["id"])
    else:
        store.update_prenode_text(draft_handle=handle, field="content", value="revised narrative")

    assert store.stage_staleness()[handle]["stale"] is False
    assert [store.get_node(label).node for label in ("FIRST", "SECOND")] == products_before
    with pytest.raises(ConflictError, match="already resolved"):
        store.store_prenode(
            label_stem=handle, description="d", content="c",
            target=store.get_prenode(handle).origin_target_id,
        )


@pytest.mark.parametrize("via_proposal", [False, True])
@pytest.mark.parametrize("field,value", [
    ("description", "reworded narrative description"),
    ("content", "original statement"),
])
def test_description_edits_and_content_noops_do_not_clear_resolved_links(
    project_root: Path, via_proposal: bool, field: str, value: str,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store, resolved=True)
    uids = {label: _uid(store, label) for label in ("FIRST", "SECOND")}
    store.store_node(label="FIRST", content="changed product", may_update=True, actor="human")
    store.store_node(label="SECOND", content="other changed product", may_update=True, actor="human")
    store.delete_node(label="SECOND", actor="human", repair=True)
    before = store.stage_staleness()[handle]

    if via_proposal:
        proposal = store.propose_node_edit(label=handle, rationale="amend text", **{field: value})
        store.accept_node_edit_proposal(proposal_id=proposal["id"])
    else:
        store.update_prenode_text(draft_handle=handle, field=field, value=value)

    assert store.stage_staleness()[handle] == before
    assert before == {
        "stale": True,
        "stale_products": [
            {"uid": uids["FIRST"], "label": "FIRST", "label_snapshot": "FIRST", "reason": "moved"},
            {"uid": uids["SECOND"], "label": None, "label_snapshot": "SECOND", "reason": "vanished"},
        ],
    }


@pytest.mark.parametrize("resolved", [False, True])
def test_accepted_description_proposal_updates_both_stage_descriptions(
    project_root: Path, resolved: bool,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store, resolved=resolved)
    proposal = store.propose_node_edit(label=handle, description="amended", rationale="typo")

    node = store.accept_node_edit_proposal(proposal_id=proposal["id"])

    assert node.description == store.get_prenode(handle).description == "amended"


def test_legacy_description_drift_reads_the_editable_body_for_compare_and_save(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store, resolved=True)
    # Older accepted proposals changed only the origin node's description.
    with store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET description = 'legacy edit' WHERE label = ?", (handle,))
    assert store.get_prenode(handle).description == "legacy edit"
    assert store.get_node_full(handle).description == "legacy edit"

    store.update_prenode_text(
        draft_handle=handle, field="description", value="current edit", expected_value="legacy edit",
    )

    assert store.get_prenode(handle).description == "current edit"
    with store._connect() as conn:
        assert conn.execute(
            "SELECT description FROM draft_handles WHERE draft_handle = ?", (handle,),
        ).fetchone()[0] == "current edit"


def test_a_missing_origin_retains_its_description_but_cannot_be_recreated_by_edit(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    handle = _stage(store)
    with store._write_transaction() as conn:
        conn.execute("DELETE FROM nodes WHERE label = ?", (handle,))
    assert store.get_prenode(handle).description == "original description"
    with pytest.raises(ValidationError, match="no remaining text"):
        store.update_prenode_text(draft_handle=handle, field="description", value="new")
    assert store.get_prenode(handle).origin_label is None


@pytest.mark.parametrize("field,value", [("notes", "text"), ([], "text"), ("content", 5), ("content", " ")])
def test_invalid_edits_are_domain_validation_errors(project_root: Path, field, value) -> None:
    store = ensure_project(project_root)
    handle = _stage(store)
    with pytest.raises(ValidationError):
        store.update_prenode_text(draft_handle=handle, field=field, value=value)
