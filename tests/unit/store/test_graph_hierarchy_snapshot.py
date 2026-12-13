from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def test_graph_hierarchy_snapshot_is_owned_and_deterministic(
    project_root: Path, make_curatable) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    goal = service.store.target_create(
        label="Hierarchy goal",
        target_id="target-0123456789abcdef",
        actor="human",
    )

    # Insert in reverse canonical order.  The store read method must provide a
    # stable source snapshot independent of draft/node insertion order.
    for stem in ("zeta stage", "alpha stage"):
        draft_result = service.store.store_prenode(
            label_stem=stem,
            description=f"{stem} description",
            content=r"\alpha",
            target=goal["id"],
            actor="human",
        )
        assert draft_result.draft is not None
        make_curatable(service.store, draft_result.draft.draft_handle)
        label = stem.split()[0].upper() + "_PRODUCT"
        service.store.store_node(
            label=label,
            description=label,
            content=r"\beta",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            draft_handle=draft_result.draft.draft_handle,
            actor="human",
        )
        service.store.mark_draft_resolved(
            draft_handle=draft_result.draft.draft_handle,
            resolution_state="resolved",
            actor="human",
        )

    snapshot = service.store.get_graph_hierarchy_snapshot()
    assert snapshot == service.store.get_graph_hierarchy_snapshot()
    assert set(snapshot) == {"stages", "products", "nodes"}
    assert all(type(row) is dict for rows in snapshot.values() for row in rows)
    assert [row["draft_handle"] for row in snapshot["stages"]] == [
        "draft:ALPHA_STAGE",
        "draft:ZETA_STAGE",
    ]
    assert [row["label"] for row in snapshot["nodes"]] == [
        "ALPHA_PRODUCT",
        "ZETA_PRODUCT",
    ]
    assert [row["draft_handle"] for row in snapshot["products"]] == [
        "draft:ALPHA_STAGE",
        "draft:ZETA_STAGE",
    ]
    assert all(row["target_id"] == goal["id"] for row in snapshot["stages"])
    assert [row["current_label"] for row in snapshot["products"]] == [
        "ALPHA_PRODUCT",
        "ZETA_PRODUCT",
    ]
