"""Freshness travels with a Stage's final narrative/product content pair."""

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing import operations
from openphysics.sharing.families import family_for
from openphysics.sharing.reconcile import apply_choices
from openphysics.sharing.types import CaptureContext

from install_lab import Share
from sharing_lab import goal, node, uid

pytestmark = pytest.mark.explicit_node_target


def _stage(store):
    target = goal(store, "G")
    handle = store.store_prenode(
        label_stem="NARRATIVE", description="the narrative", content="n0",
        target=target, role_set="calculator", actor="agent",
    ).draft.draft_handle
    store.store_node(
        label="P", content="p0", description="the product", draft_handle=handle,
        variables_introduced=[], variables_used=[], assumptions=[],
        actor="human", override_review=True,
    )
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    with store.read_transaction() as connection:
        stage_uid = connection.execute(
            "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
        ).fetchone()[0]
    return target, handle, stage_uid


def _published(store, stage_uid):
    return family_for("stage").serialize(
        CaptureContext(store=store, paths=store.paths), stage_uid
    )


def _products(store, stage_uid):
    return {product["node"]: product for product in _published(store, stage_uid)["products"]}


def _edit_narrative(store, handle, content):
    store.update_prenode_text(draft_handle=handle, field="content", value=content)


def _pair(tmp_path):
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target, handle, stage_uid = _stage(theirs)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    return share, ours, theirs, target, handle, stage_uid


@pytest.mark.parametrize("dirty", [False, True])
def test_stage_flag_and_exact_saved_hash_round_trip(tmp_path: Path, dirty: bool):
    share = Share(tmp_path)
    source = share.workspace("source")
    target, handle, stage_uid = _stage(source)
    if dirty:
        node(source, "P", "p1", target, update=True)
    expected = _products(source, stage_uid)
    checkpoint = share.push(source)
    destination = share.workspace("destination")

    share.pull(destination, checkpoint)

    assert _products(destination, stage_uid) == expected
    assert destination.stage_staleness()[handle]["stale"] is dirty


def test_a_product_joined_after_resolution_travels_marked_with_its_row(tmp_path: Path):
    """A product recorded on the resolved Stage arrives on the other side with
    its link, its marker and the `join_stage` row that recorded it; the
    narrative edit that answers it, pushed and pulled, clears the mark there."""
    share, ours, theirs, _, handle, stage_uid = _pair(tmp_path)
    theirs.store_node(
        label="P2", content="p2", description="the replacement", draft_handle=handle,
        variables_introduced=[], variables_used=[], assumptions=[], actor="agent",
    )
    joined_uid = uid(theirs, "P2")

    share.pull(ours, share.push(theirs))

    products = _products(ours, stage_uid)
    assert products[uid(ours, "P")]["content_dirty"] is False
    assert products[joined_uid]["content_dirty"] is True
    assert ours.stage_staleness()[handle]["stale"] is True
    with ours.read_transaction() as connection:
        rows = connection.execute(
            "SELECT node_label_snapshot, field, old_value, new_value, actor "
            "FROM change_log WHERE operation = 'join_stage'"
        ).fetchall()
    assert [tuple(row) for row in rows] == [("P2", "draft_handle", None, handle, "agent")]

    _edit_narrative(theirs, handle, "n1, with the replacement")
    share.pull(ours, share.push(theirs))

    assert _products(ours, stage_uid)[joined_uid]["content_dirty"] is False
    assert ours.stage_staleness()[handle]["stale"] is False


def test_a_joined_products_carried_origin_report_travels_with_its_row(tmp_path: Path):
    """Where the Stage's prenode has a producing report, a product joined after
    resolution takes it, and the other side receives the product with that
    origin report and the `carry_origin_report` row that recorded the carry."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target = goal(theirs, "G")
    report_id = theirs.upsert_communication(
        kind="report", role_set="calculator", target_id=target, revision=0, round=0,
        payload={"summary": "the narrative's work"},
    )["id"]
    handle = theirs.store_prenode(
        label_stem="NARRATIVE", description="the narrative", content="n0",
        target=target, role_set="calculator", provenance_report_id=report_id,
        actor="agent",
    ).draft.draft_handle
    theirs.store_node(
        label="P", content="p0", description="the product", draft_handle=handle,
        variables_introduced=[], variables_used=[], assumptions=[],
        actor="human", override_review=True,
    )
    theirs.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    theirs.store_node(
        label="P2", content="p2", description="the replacement", draft_handle=handle,
        variables_introduced=[], variables_used=[], assumptions=[], actor="agent",
    )

    share.pull(ours, share.push(theirs))

    with ours.read_transaction() as connection:
        origin = connection.execute(
            "SELECT origin_report_id FROM nodes WHERE label = 'P2'"
        ).fetchone()[0]
        carries = connection.execute(
            "SELECT node_label_snapshot, field, old_value, new_value, actor "
            "FROM change_log WHERE operation = 'carry_origin_report' "
            "AND node_label_snapshot = 'P2'"
        ).fetchall()
    assert origin == report_id
    assert [tuple(row) for row in carries] == [
        ("P2", "origin_report_id", None, report_id, "system")
    ]
    assert ours.stage_staleness()[handle]["stale"] is True


def test_legacy_product_payload_defaults_clean_and_flag_requires_boolean(tmp_path: Path):
    share = Share(tmp_path)
    source = share.workspace("source")
    _, _, stage_uid = _stage(source)
    payload = dict(_published(source, stage_uid))
    payload["products"] = [dict(product) for product in payload["products"]]
    payload["products"][0].pop("content_dirty")
    row = family_for("stage").deserialize(payload)
    assert row["products"][0]["content_dirty"] == 0
    payload["products"][0]["content_dirty"] = 1
    with pytest.raises(ValidationError, match="content_dirty"):
        family_for("stage").deserialize(payload)


def test_product_import_dirties_an_unwritten_retained_stage(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    node(theirs, "P", "p1", target, update=True)
    # A migrated checkpoint starts with clean flags regardless of prior edit
    # history. Its product import must still dirty our retained narrative.
    theirs.apply_shared_stage_freshness({stage_uid: {uid(theirs, "P"): False}})
    assert theirs.stage_staleness()[handle]["stale"] is False
    saved_hash = next(iter(_products(ours, stage_uid).values()))["resolved_hash"]
    checkpoint = share.push(theirs)
    preview = share.preview_pull(ours, checkpoint)
    assert f"stage:{stage_uid}" not in preview.plan.writes

    assert operations.apply_preview(ours, ours.paths, preview) is None

    product = _products(ours, stage_uid)[uid(ours, "P")]
    assert product["content_dirty"] is True
    assert product["resolved_hash"] == saved_hash


def test_product_deletion_import_dirties_an_unwritten_retained_stage(tmp_path: Path):
    share, ours, theirs, _, handle, stage_uid = _pair(tmp_path)
    product_uid = uid(theirs, "P")
    saved_hash = _products(ours, stage_uid)[product_uid]["resolved_hash"]
    theirs.delete_node(label="P", actor="human", repair=True)
    # A checkpoint migrated from before freshness tracking can carry a clean
    # flag despite its deletion. Importing that deletion is a fresh local event.
    theirs.apply_shared_stage_freshness({stage_uid: {product_uid: False}})
    checkpoint = share.push(theirs)
    preview = share.preview_pull(ours, checkpoint)
    choices = {f"removal:node:{product_uid}": "deleted"}
    answered = apply_choices(preview.plan, choices)
    assert f"stage:{stage_uid}" not in answered.writes
    assert answered.stage_content_dirty[stage_uid][product_uid] is True

    assert operations.apply_preview(ours, ours.paths, preview, choices) is None

    product = _products(ours, stage_uid)[product_uid]
    assert product["content_dirty"] is True
    assert product["resolved_hash"] == saved_hash
    assert ours.stage_staleness()[handle]["stale"] is True
    with ours.read_transaction() as connection:
        assert connection.execute(
            "SELECT resolved_node_id, resolved_node_uid FROM draft_resolution_targets "
            "WHERE draft_handle = ?", (handle,),
        ).fetchone()[:] == (None, product_uid)


@pytest.mark.parametrize("incoming_dirty", [False, True])
def test_incoming_narrative_uses_its_final_product_pair_flag(
    tmp_path: Path, incoming_dirty: bool,
):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    node(theirs, "P", "p1", target, update=True)
    _edit_narrative(theirs, handle, "n1")
    if incoming_dirty:
        node(theirs, "P", "p2", target, update=True)
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    assert _products(ours, stage_uid)[uid(ours, "P")]["content_dirty"] is incoming_dirty


def test_incoming_narrative_with_retained_divergent_product_is_dirty(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    node(ours, "P", "p ours", target, update=True)
    node(theirs, "P", "p theirs", target, update=True)
    _edit_narrative(theirs, handle, "n1")
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint, {f"unit:node:{uid(ours, 'P')}": "workspace"})

    assert ours.get_prenode(handle).content == "n1"
    assert ours.get_node("P").node.content == "p ours"
    assert _products(ours, stage_uid)[uid(ours, "P")]["content_dirty"] is True


def test_incoming_clean_flag_cannot_clear_dirty_unchanged_narrative(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    node(ours, "P", "temporary edit", target, update=True)
    node(ours, "P", "p0", target, update=True)
    theirs.update_prenode_text(
        draft_handle=handle, field="description", value="a clearer description"
    )
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    assert ours.get_prenode(handle).content == "n0"
    assert _products(ours, stage_uid)[uid(ours, "P")]["content_dirty"] is True


def test_local_dirty_flag_does_not_change_saved_hash_or_membership_selection(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    ours.store_node(label="P", content="temporary edit", may_update=True, actor="human")
    ours.store_node(label="P", content="p0", may_update=True, actor="human")
    node(theirs, "P", "p1", target, update=True)
    _edit_narrative(theirs, handle, "n1")
    expected = _products(theirs, stage_uid)
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    assert _products(ours, stage_uid) == expected


def test_kept_both_products_compare_their_rebound_source_contents(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    product_uid = uid(ours, "P")
    node(ours, "P", "p ours", target, update=True)
    node(theirs, "P", "p theirs", target, update=True)
    _edit_narrative(theirs, handle, "n1")
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint, {f"unit:node:{product_uid}": "keep_both"})

    products = _products(ours, stage_uid)
    assert len(products) == 2
    assert products[product_uid]["content_dirty"] is True
    copied_uid, = products.keys() - {product_uid}
    assert products[copied_uid]["content_dirty"] is False
    with ours.read_transaction() as connection:
        assert connection.execute(
            "SELECT content FROM nodes WHERE uid = ?", (copied_uid,)
        ).fetchone()[0] == "p theirs"


def test_kept_both_prenode_stage_uses_its_own_narrative_and_products(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    prenode_uid = uid(ours, handle)
    _edit_narrative(ours, handle, "n ours")
    node(theirs, "P", "p theirs", target, update=True)
    _edit_narrative(theirs, handle, "n theirs")
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint, {f"unit:node:{prenode_uid}": "keep_both"})

    with ours.read_transaction() as connection:
        copy_uid, = [row[0] for row in connection.execute(
            "SELECT uid FROM draft_handles WHERE uid != ?", (stage_uid,)
        )]
    assert next(iter(_products(ours, stage_uid).values()))["content_dirty"] is True
    assert next(iter(_products(ours, copy_uid).values()))["content_dirty"] is False


def test_incoming_narrative_can_acknowledge_a_missing_dirty_product(tmp_path: Path):
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target, handle, stage_uid = _stage(theirs)
    product_uid = uid(theirs, "P")
    node(theirs, "P", "p1", target, update=True)
    theirs.delete_node(label="P", actor="human", repair=True)
    dirty = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, dirty)
    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is True
    _edit_narrative(theirs, handle, "the product was removed")
    clean = share.push(theirs)

    share.pull(ours, clean)

    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is False
    assert ours.stage_staleness()[handle]["stale"] is False


def test_incoming_narrative_with_retained_local_deletion_stays_dirty(tmp_path: Path):
    share, ours, theirs, _, handle, stage_uid = _pair(tmp_path)
    product_uid = uid(ours, "P")
    ours.delete_node(label="P", actor="human", repair=True)
    _edit_narrative(theirs, handle, "a rewritten narrative about the existing product")
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    assert ours.get_prenode(handle).content == "a rewritten narrative about the existing product"
    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is True


def test_incoming_dirty_missing_product_flag_survives_retained_membership(tmp_path: Path):
    share, ours, theirs, target, handle, stage_uid = _pair(tmp_path)
    product_uid = uid(theirs, "P")
    theirs.delete_node(label="P", actor="human", repair=True)
    _edit_narrative(theirs, handle, "the product was removed")
    checkpoint = share.push(theirs)
    share.pull(ours, checkpoint, {f"removal:node:{product_uid}": "deleted"})
    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is False
    # Record an incoming dirty missing link, as a dirty product deleted before
    # this checkpoint would carry. Only the boolean changes; membership stays.
    theirs.apply_shared_stage_freshness({stage_uid: {product_uid: True}})
    dirty = share.push(theirs)

    share.pull(ours, dirty)

    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is True


def test_importing_narrative_deletion_cannot_clear_local_dirty(tmp_path: Path):
    share, ours, theirs, _, handle, stage_uid = _pair(tmp_path)
    product_uid = uid(ours, "P")
    prenode_uid = uid(theirs, handle)
    ours.store_node(label="P", content="temporary edit", may_update=True, actor="human")
    ours.store_node(label="P", content="p0", may_update=True, actor="human")
    theirs.delete_node(label=handle, actor="human", repair=True)
    assert _products(theirs, stage_uid)[product_uid]["content_dirty"] is False
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint, {f"removal:node:{prenode_uid}": "deleted"})

    assert _published(ours, stage_uid)["prenode"] is None
    assert _products(ours, stage_uid)[product_uid]["content_dirty"] is True


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_product_changes_dirty_a_stage_with_no_narrative_on_either_side(
    tmp_path: Path, change: str,
):
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target, handle, stage_uid = _stage(theirs)
    product_uid = uid(theirs, "P")
    theirs.delete_node(label=handle, actor="human", repair=True)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    saved_hash = _products(ours, stage_uid)[product_uid]["resolved_hash"]
    choices = None
    if change == "edit":
        node(theirs, "P", "p1", target, update=True)
    else:
        theirs.delete_node(label="P", actor="human", repair=True)
        choices = {f"removal:node:{product_uid}": "deleted"}
    # Even a migrated clean source cannot conceal an edit/deletion observed
    # against our existing product merely because its narrative is absent.
    theirs.apply_shared_stage_freshness({stage_uid: {product_uid: False}})
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint, choices)

    assert _published(ours, stage_uid)["prenode"] is None
    product = _products(ours, stage_uid)[product_uid]
    assert product["content_dirty"] is True
    assert product["resolved_hash"] == saved_hash
