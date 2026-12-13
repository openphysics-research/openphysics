"""The graph and inspector share a narrow human-only prenode text route."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.store import ensure_project


@pytest.mark.parametrize("resolved", [False, True])
def test_prenode_text_http_save_and_race_rejection(project_root: Path, resolved: bool) -> None:
    store = ensure_project(project_root)
    handle = store.store_prenode(
        label_stem="TEXT", description="before", content="body",
    ).draft.draft_handle
    if resolved:
        for label in ("FIRST", "SECOND"):
            store.store_node(
                label=label, draft_handle=handle, actor="human", override_review=True,
                description="d", content="c", variables_introduced=[], variables_used=[], assumptions=[],
            )
        store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved", note="curated")
    client = TestClient(create_app(project_root=project_root))

    saved = client.post(
        f"/draft/{handle}/text",
        json={"field": "description", "value": "after", "expected_value": "before"},
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["field"] == "description"
    assert saved.json()["value"] == "after"
    detail = saved.json()["detail"]
    assert (detail if resolved else detail["node"])["description"] == "after"
    assert store.get_prenode(handle).resolution_state == ("resolved" if resolved else "open")
    conflict = client.post(
        f"/draft/{handle}/text",
        json={"field": "description", "value": "stale", "expected_value": "before"},
    )
    assert conflict.status_code == 409
    assert "changed elsewhere" in conflict.json()["detail"]
    assert store.get_prenode(handle).description == "after"


@pytest.mark.parametrize("key,value", [("actor", "agent"), ("target", "other"), ("draft_handle", "draft:OTHER")])
def test_prenode_text_route_rejects_identity_and_actor_overrides(
    project_root: Path, key: str, value: str,
) -> None:
    store = ensure_project(project_root)
    handle = store.store_prenode(label_stem="TEXT", description="d", content="c").draft.draft_handle
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        f"/draft/{handle}/text", json={"field": "content", "value": "new", key: value},
    )
    assert response.status_code == 400
    assert key in response.json()["detail"]
    assert store.get_prenode(handle).content == "c"


def test_prenode_text_route_reports_missing_origin_as_uneditable(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = store.store_prenode(label_stem="TEXT", description="d", content="c").draft.draft_handle
    with store._write_transaction() as conn:
        conn.execute("DELETE FROM nodes WHERE label = ?", (handle,))
    client = TestClient(create_app(project_root=project_root))

    response = client.post(
        f"/draft/{handle}/text", json={"field": "content", "value": "new", "expected_value": "c"},
    )

    assert response.status_code == 400
    assert "no remaining text" in response.json()["detail"]
    assert store.get_prenode(handle).origin_label is None


def test_only_content_amendment_acknowledges_dirty_products(project_root: Path) -> None:
    store = ensure_project(project_root)
    handle = store.store_prenode(
        label_stem="NARRATIVE", description="summary", content="original narrative",
    ).draft.draft_handle
    store.store_node(
        label="PRODUCT", draft_handle=handle, actor="human", override_review=True,
        description="claim", content="P = 1", variables_introduced=[],
        variables_used=[], assumptions=[],
    )
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    store.store_node(label="PRODUCT", content="P = 2", may_update=True, actor="human")
    client = TestClient(create_app(project_root=project_root))

    response = client.post(
        f"/draft/{handle}/text",
        json={"field": "description", "value": "reworded summary"},
    )
    assert response.status_code == 200, response.text
    assert store.stage_staleness()[handle]["stale"] is True

    response = client.post(
        f"/draft/{handle}/text",
        json={"field": "content", "value": "updated narrative"},
    )
    assert response.status_code == 200, response.text
    assert store.stage_staleness()[handle] == {"stale": False, "stale_products": []}
