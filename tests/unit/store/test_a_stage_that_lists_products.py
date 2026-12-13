"""A Stage that lists a product is not abandoned.

An abandoned Stage takes no product, so a Stage abandoned while it listed one
left that product with no way to a replacement under its handle. The abandon is
refused — through the agent's tool, the person's route and the author's delete
alike — and where the prenode of such a Stage is deleted as a node, the Stage
is resolved in its place. A Stage lists a product while one of its resolution
rows names a node that still exists.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.errors import ConflictError
from openphysics.mcp import graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _target(store) -> tuple[str, str]:
    """A target and the author report its prenodes were produced by."""
    target = store.target_create(label="Stages")
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=1, payload={"summary": "s"},
    )
    return target["id"], report["id"]


def _stage(store, target_id: str, report_id: str, stem: str, products=()) -> str:
    """An open Stage of ``target_id`` listing ``products``."""
    handle = store.store_prenode(
        label_stem=stem, description="the s-channel loop integral",
        content="I(s) at one loop", target=target_id, revision=0,
        role_set="calculator", provenance_report_id=report_id,
    ).draft.draft_handle
    for label in products:
        store.store_node(
            label=label, draft_handle=handle, actor="human",
            override_review=True, **NODE_FIELDS,
        )
    return handle


def _node_row(store, label: str):
    with store._connect() as conn:
        return conn.execute(
            "SELECT node_id, uid FROM nodes WHERE label = ?", (label,)
        ).fetchone()


def _state(store, handle: str) -> str:
    return store.get_prenode(handle).resolution_state


def _abandon(store, handle: str):
    return store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="dead branch"
    )


# --- the refusal -------------------------------------------------------------------


def test_the_agents_tool_refuses_to_abandon_a_stage_with_a_product(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target_id, report_id = _target(service.store)
    handle = _stage(service.store, target_id, report_id, "a", ["A_NODE"])

    text = graph_tools.graph_mark_draft_resolved(
        service, draft_handle=handle, resolution_state="abandoned", note="dead branch"
    )

    assert (
        f"{handle} already has nodes created from it (A_NODE), so it cannot be "
        "abandoned. Mark it resolved instead."
    ) in text
    assert _state(service.store, handle) == "open"


def test_the_persons_route_refuses_to_abandon_a_stage_with_a_product(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target_id, report_id = _target(service.store)
    handle = _stage(service.store, target_id, report_id, "a", ["A_NODE"])

    response = TestClient(create_app(service=service)).post(
        f"/draft/{handle}/resolution",
        json={"resolution_state": "abandoned", "note": "dead branch"},
    )

    assert response.status_code == 400
    assert "so it cannot be abandoned" in response.text
    assert _state(service.store, handle) == "open"


def test_the_authors_delete_refuses_in_its_own_sentence(project_root: Path) -> None:
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a", ["A_NODE"])

    with pytest.raises(ConflictError) as refusal:
        store.delete_prenode(draft_handle=handle, session_key=None, target_id=target_id)

    assert str(refusal.value) == (
        f"{handle} already has nodes created from it (A_NODE), so it cannot be deleted."
    )
    assert _state(store, handle) == "open"


def test_twelve_products_are_named_ten_and_counted(project_root: Path) -> None:
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    labels = [f"P{index:02d}" for index in range(12)]
    handle = _stage(store, target_id, report_id, "a", labels)

    with pytest.raises(ConflictError) as refusal:
        _abandon(store, handle)

    assert f"({', '.join(labels[:10])} and 2 more)" in str(refusal.value)


# --- what is abandoned as before ---------------------------------------------------


def test_a_stage_with_no_product_is_abandoned(project_root: Path) -> None:
    """A guard: it holds before and after the refusal was built."""
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a")

    _abandon(store, handle)

    assert _state(store, handle) == "abandoned"


def test_a_stage_whose_every_product_was_deleted_is_abandoned(
    project_root: Path,
) -> None:
    """A guard: a row whose product is gone lists no product."""
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a", ["A_NODE", "B_NODE"])
    store.delete_node(label="A_NODE", actor="human")
    store.delete_node(label="B_NODE", actor="human")

    _abandon(store, handle)

    assert _state(store, handle) == "abandoned"


def test_a_stage_whose_product_a_pull_removed_is_abandoned(project_root: Path) -> None:
    """A guard: a sharing install's deletion leaves the row with no node."""
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a", ["A_NODE"])
    store.delete_shared_nodes([_node_row(store, "A_NODE")["uid"]])

    _abandon(store, handle)

    assert _state(store, handle) == "abandoned"


# --- the prenode deleted as a node -----------------------------------------------


def test_deleting_the_prenode_of_a_stage_with_a_product_resolves_the_stage(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a", ["A_NODE"])
    product_id = _node_row(store, "A_NODE")["node_id"]

    store.delete_node(label=handle, actor="human")

    record = store.get_prenode(handle)
    assert record.resolution_state == "resolved"
    assert record.resolution_note == "Resolved when its prenode was deleted."
    assert record.origin_label is None
    # The prenode's report reached the product before the prenode's row went,
    # and the product still reads its Stage.
    with store._connect() as conn:
        carried = conn.execute(
            "SELECT origin_report_id FROM nodes WHERE label = 'A_NODE'"
        ).fetchone()["origin_report_id"]
    assert carried == report_id
    assert store.draft_origins_for_nodes([product_id]) == {product_id: handle}
    logged = [
        row.new_value for row in store.get_change_log(limit=50)
        if row.operation == "resolve_draft"
    ]
    assert logged == ["resolved"]

    # A replacement recorded under the handle afterwards is taken.
    store.store_node(
        label="A_REPLACEMENT", draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    assert store.draft_resolution_labels(handle) == ["A_NODE", "A_REPLACEMENT"]


def test_deleting_the_prenode_of_a_stage_with_no_product_abandons_it(
    project_root: Path,
) -> None:
    """A guard: the delete abandons a Stage that lists nothing, as before."""
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a")

    store.delete_node(label=handle, actor="human")

    assert _state(store, handle) == "abandoned"


# --- a refusal is no failed write ---------------------------------------------------


def _failed_writes(store) -> list[dict]:
    from openphysics.logging import read_log_records

    return [
        record for record in read_log_records(store.paths)
        if record["event"] == "store_write_failed"
    ]


def test_the_refusals_over_a_listed_product_are_no_failed_writes(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a", ["A_NODE"])

    with pytest.raises(ConflictError):
        _abandon(store, handle)
    with pytest.raises(ConflictError):
        store.delete_prenode(draft_handle=handle, session_key=None, target_id=target_id)

    assert _failed_writes(store) == []


def test_the_authors_delete_rechecks_products_after_the_ownership_gate(
    project_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ensure_project(project_root)
    target_id, report_id = _target(store)
    handle = _stage(store, target_id, report_id, "a")
    resolve = store._mark_draft_resolved

    def curate_before_flip(**kwargs):
        store.store_node(
            label="A_NODE", draft_handle=handle, actor="human",
            override_review=True, **NODE_FIELDS,
        )
        return resolve(**kwargs)

    monkeypatch.setattr(store, "_mark_draft_resolved", curate_before_flip)
    with pytest.raises(ConflictError, match="A_NODE"):
        store.delete_prenode(draft_handle=handle, session_key=None, target_id=target_id)
    assert _state(store, handle) == "open"
    # Ownership and the flip share the transaction. The injected write rolled back.
    assert _node_row(store, "A_NODE") is None
