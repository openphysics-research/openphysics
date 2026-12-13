"""The three documented navigation graph reads over a real backend.

`GET /node/{label}/neighborhood`, `GET /chain`, and `GET /grep-upstream` are
thin routes over the navigation engine that also backs the equivalent MCP
tools. Human-facing responses are structured JSON; a missing node or a missing
path raises the read family's `{"detail": ...}` error.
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
        content=r"the \alpha body",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=["D = 4"],
    )
    store.store_node(
        label="MIDDLE",
        description="Depends on root",
        content=r"\beta = \alpha",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    store.store_node(
        label="LEAF",
        description="Depends on middle",
        content=r"\gamma = \beta",
        dependencies=["MIDDLE"],
        tags=["FINAL"],
        variables_introduced=["gamma"],
        variables_used=["beta"],
        assumptions=[],
    )
    store.store_node(
        label="SIBLING",
        description="Other child of root",
        content=r"\delta = \alpha",
        dependencies=["ROOT"],
        variables_introduced=["delta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    return TestClient(create_app(project_root=project_root))


def test_neighborhood_returns_center_with_direct_edges(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/node/MIDDLE/neighborhood")

    assert response.status_code == 200
    payload = response.json()
    assert payload["center"]["label"] == "MIDDLE"
    assert payload["center"]["status"] == "provisional"
    assert payload["center"]["flagged"] is False
    assert [entry["label"] for entry in payload["upstream"]] == ["ROOT"]
    assert [entry["label"] for entry in payload["downstream"]] == ["LEAF"]
    # Each entry carries the documented per-node fields.
    assert payload["downstream"][0]["tags"] == ["FINAL"]
    assert payload["downstream"][0]["description"] == "Depends on middle"


def test_neighborhood_unknown_label_is_a_typed_error(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/node/NO_SUCH_NODE/neighborhood")

    assert response.status_code == 400
    assert "NO_SUCH_NODE" in response.json()["detail"]


def test_chain_returns_the_shortest_downstream_path(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/chain", params={"from_label": "ROOT", "to_label": "LEAF"})

    assert response.status_code == 200
    payload = response.json()
    assert [entry["label"] for entry in payload["chain"]] == ["ROOT", "MIDDLE", "LEAF"]
    assert payload["chain"][0]["description"] == "Root input"
    assert payload["cycle_warnings"] == []


def test_chain_without_a_path_is_a_typed_error(project_root: Path) -> None:
    client = _client(project_root)

    # SIBLING and LEAF are both below ROOT with no edge between them.
    response = client.get("/chain", params={"from_label": "SIBLING", "to_label": "LEAF"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "SIBLING" in detail and "LEAF" in detail


def test_grep_upstream_orders_matches_by_graph_distance(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/grep-upstream", params={"label": "LEAF", "q": "alpha"})

    assert response.status_code == 200
    payload = response.json()
    # The base node is distance 0; matches climb the upstream cone from there.
    distances = [match["distance"] for match in payload["matches"]]
    assert distances == sorted(distances)
    assert {match["label"] for match in payload["matches"]} == {"MIDDLE", "ROOT"}
    assert payload["cycle_warnings"] == []
    # SIBLING is downstream of ROOT, not upstream of LEAF, so it is out of scope.
    assert "SIBLING" not in {match["label"] for match in payload["matches"]}


def test_grep_upstream_fields_narrow_the_search(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get(
        "/grep-upstream",
        params={"label": "LEAF", "q": "alpha", "fields": "variables_introduced"},
    )

    assert response.status_code == 200
    matches = response.json()["matches"]
    assert [(match["label"], match["field"]) for match in matches] == [
        ("ROOT", "variables_introduced")
    ]


def test_grep_upstream_unknown_label_is_a_typed_error(project_root: Path) -> None:
    client = _client(project_root)

    response = client.get("/grep-upstream", params={"label": "NO_SUCH_NODE", "q": "x"})

    assert response.status_code == 400
    assert "NO_SUCH_NODE" in response.json()["detail"]
