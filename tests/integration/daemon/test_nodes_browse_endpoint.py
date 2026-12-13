"""`GET /nodes` — the documented filtered browse over the stable graph.

Query params `status`, `flagged`, `tag`, `limit`, and `sort_by` compose.
Status filters operate on stable graph nodes: prenodes never appear, and
`status=prenode` is rejected because prenode discovery is `GET /prenode-queue`.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.store import ensure_project


def _client(project_root: Path) -> TestClient:
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root input",
        content=r"\alpha",
        tags=["FOUNDATION"],
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="MIDDLE",
        description="Depends on root",
        content=r"\beta = \alpha",
        dependencies=["ROOT"],
        tags=["STEP"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    store.store_prenode(
        label_stem="PENDING_IDEA", description="a draft", content=r"\delta",
        dependencies=[],
    )
    # ROOT has no dependencies, so the review pass promotes it to verified.
    store.judge_node(label="ROOT", verdict="NOISSUE", feedback="ok", actor="human")
    store.flag_node(label="MIDDLE", reason="units off", actor="human")
    return TestClient(create_app(project_root=project_root))


def _labels(response) -> list[str]:
    return [row["label"] for row in response.json()]


def test_unfiltered_browse_returns_stable_rows_label_ordered(
    project_root: Path,
) -> None:
    client = _client(project_root)

    response = client.get("/nodes")

    assert response.status_code == 200
    # The prenode draft is absent: prenode discovery is GET /prenode-queue.
    assert _labels(response) == ["MIDDLE", "ROOT"]
    row = response.json()[0]
    assert row["status"] == "provisional"
    assert row["flagged"] is True
    assert row["flag_reason"] == "units off"
    assert row["tags"] == ["STEP"]
    assert row["description"] == "Depends on root"
    assert row["created_at"] and row["updated_at"]


def test_status_and_flag_filters_browse_the_stable_graph(project_root: Path) -> None:
    client = _client(project_root)

    assert _labels(client.get("/nodes", params={"status": "verified"})) == ["ROOT"]
    assert _labels(client.get("/nodes", params={"status": "provisional"})) == ["MIDDLE"]
    assert _labels(client.get("/nodes", params={"flagged": "true"})) == ["MIDDLE"]
    assert _labels(client.get("/nodes", params={"flagged": "false"})) == ["ROOT"]
    # Filters compose.
    combined = client.get("/nodes", params={"status": "verified", "flagged": "true"})
    assert _labels(combined) == []


def test_tag_filter_narrows_to_one_tag(project_root: Path) -> None:
    client = _client(project_root)

    assert _labels(client.get("/nodes", params={"tag": "FOUNDATION"})) == ["ROOT"]
    assert _labels(client.get("/nodes", params={"tag": "NO_SUCH_TAG"})) == []


def test_sort_by_and_limit_give_the_recent_nodes_view(
    project_root: Path, monkeypatch
) -> None:
    # Stored timestamps have second resolution, so the clock is stepped
    # explicitly to make "most recently modified" well-defined.
    store = ensure_project(project_root)
    for index, label in enumerate(("OLDEST", "MIDDLE_AGED", "NEWEST")):
        monkeypatch.setattr(
            "openphysics.store.node_writes.utc_now",
            lambda i=index: f"2026-04-2{i + 1}T10:00:00Z",
        )
        store.store_node(
            label=label,
            description=label,
            content=r"\alpha",
            variables_introduced=[label.lower()],
            variables_used=[],
            assumptions=[],
        )
    client = TestClient(create_app(project_root=project_root))

    recent = client.get("/nodes", params={"sort_by": "updated_at", "limit": 2})

    assert recent.status_code == 200
    assert _labels(recent) == ["NEWEST", "MIDDLE_AGED"]
    # created_at sorts the same way here, and limit caps the page.
    created = client.get("/nodes", params={"sort_by": "created_at", "limit": 1})
    assert _labels(created) == ["NEWEST"]
    # Without a limit the recency view still returns everything.
    assert _labels(client.get("/nodes", params={"sort_by": "updated_at"})) == [
        "NEWEST",
        "MIDDLE_AGED",
        "OLDEST",
    ]


def test_prenode_status_is_rejected_toward_the_prenode_queue(
    project_root: Path,
) -> None:
    client = _client(project_root)

    response = client.get("/nodes", params={"status": "prenode"})

    assert response.status_code == 400
    assert "prenode-queue" in response.json()["detail"]


def test_unknown_sort_by_is_a_typed_error(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/nodes", params={"sort_by": "score"})

    assert response.status_code == 400
    assert "sort_by" in response.json()["detail"]
