"""Verify the cluster-graph panel renders the cluster layout.

The extension owns the cluster-graph UI surface
and ``cluster-graph-design.md`` §8. The panel must:

- Subscribe to the typed SSE channels ``cluster_graph_changed`` and
  ``nodes_changed`` so cartographer-side mutations re-render the panel
  without a manual refresh.
- Fetch cluster-graph read state via the ``GET /clusters`` route
  (``daemon-api-contract.md`` §"Cluster Graph"), so the layout renders
  against the locked data shape rather than a stub placeholder.
- Implement a layout algorithm that consumes the
  ``cluster-graph-design.md`` §3-4 contract (cluster nodes + weighted
  directed edges) — the cluster-graph design doc explicitly assigns
  layout-algorithm finalization to the UI layer.
- Provide a useful empty-state when no clusters have been populated yet,
  so a freshly-opened project (no Cartographer dispatch yet) reads
  clearly rather than as a broken panel.
- Offer the ``cluster:<slug>`` tag filter as a base-DAG pass-through via
  the existing /search route.

The Cartographer pipeline fills the ``cluster.*`` write surface against the schema
contract; this file pins the panel-side rendering against that data
shape.
"""

from __future__ import annotations

from .conftest import EXTENSION_SRC


CLUSTER_PANEL = EXTENSION_SRC / "panels" / "clusterGraphPanel.ts"
GRAPH_PANEL = EXTENSION_SRC / "panels" / "graphPanel.ts"


def test_cluster_panel_subscribes_to_cluster_graph_changed() -> None:
    source = CLUSTER_PANEL.read_text(encoding="utf-8")
    assert 'subscribe("cluster_graph_changed"' in source, (
        "Cluster panel must subscribe to cluster_graph_changed so the "
        "SSE wiring routes cartographer recompute notifications to it."
    )
    assert 'subscribe("nodes_changed"' in source, (
        "Cluster panel must subscribe to nodes_changed (base-DAG "
        "mutation invalidates cluster graph lazily per "
        "cluster-graph-design.md §5)."
    )


def test_cluster_panel_fetches_cluster_graphs_via_client() -> None:
    """Per daemon-api-contract.md §"Cluster Graph", the panel reads from
    ``GET /clusters`` via the typed client surface."""
    source = CLUSTER_PANEL.read_text(encoding="utf-8")
    assert "client.clusters()" in source, (
        "Cluster panel must consume the GET /clusters read surface via "
        "BackendClient.clusters(); without it the layout has no data "
        "path when Cartographer ships."
    )


def test_cluster_panel_implements_svg_layout_algorithm() -> None:
    """The extension is the close point for the cluster-graph layout
    algorithm (cluster-graph-design.md §8). The panel must contain the
    layout primitives — SVG element creation, edge weighting, member
    counts — so the contract renders end-to-end against the data
    Cartographer publishes.
    """
    source = CLUSTER_PANEL.read_text(encoding="utf-8")
    for marker in (
        "createElementNS",
        "createElementNS(svgNs, 'circle')",
        "createElementNS(svgNs, 'line')",
        "forward_count",
        "reverse_count",
        "from_cluster_id",
        "to_cluster_id",
        "member_ids",
    ):
        assert marker in source, (
            f"Cluster panel layout is missing required primitive '{marker}'. "
            f"cluster-graph-design.md §8 places the layout algorithm in the panel."
        )


def test_cluster_panel_renders_useful_empty_state() -> None:
    """A freshly-opened project (no Cartographer dispatch yet) must
    render an empty state that names the next step rather than leaving
    the canvas blank.
    """
    source = CLUSTER_PANEL.read_text(encoding="utf-8")
    assert "No clusters yet" in source, (
        "Cluster panel empty state must read clearly so a user opening "
        "it before any Cartographer dispatch understands no clusters "
        "exist (vs. broken panel)."
    )
    assert "Cartographer" in source, (
        "Empty state should name-check the Cartographer pipeline so the "
        "user can grep for it in the roadmap."
    )


def test_cluster_panel_uses_existing_search_pass_through() -> None:
    """The ``cluster:<slug>`` filter is a base-DAG tag, so the panel
    just calls the existing search endpoint."""
    source = CLUSTER_PANEL.read_text(encoding="utf-8")
    assert "client.search" in source, (
        "Cluster panel should re-use the existing /search endpoint for "
        "its cluster:<slug> tag filter (no new daemon route required)."
    )
    assert "cluster:" in source, (
        "Cluster panel must construct the cluster:<slug> tag-prefix "
        "query when filtering — that is what backend search_graph "
        "tag-matches against."
    )


def test_graph_panel_renders_cluster_membership_overlay() -> None:
    """The cluster overlay on the base-DAG view (cluster-graph-design.md §8):
    the graph viewer's Regions lens renders per-cluster hull washes hugging
    member strata (graph-viewer-design.md §1/§3). The panel subscribes to
    cartographer recomputes and serves cluster data; the webview builds the
    hull geometry and paints it on the camera-synced underlay.
    """
    source = GRAPH_PANEL.read_text(encoding="utf-8")
    assert 'subscribe("cluster_graph_changed"' in source, (
        "Graph panel must subscribe to cluster_graph_changed so the "
        "overlay invalidates on cartographer recomputes."
    )
    assert "client.clusters()" in source, (
        "Graph panel must fetch cluster data through the typed client "
        "surface for the membership overlay."
    )
    webview = GRAPH_PANEL.parent.parent / "webview" / "graph"
    scene = (webview / "scene.ts").read_text(encoding="utf-8")
    assert "bandExtents" in scene and '"cluster"' in scene, (
        "The webview scene must build per-cluster hull extents "
        "(graph-viewer-design.md §1: soft washes hugging member strata)."
    )
    adapter = (webview / "adapter.ts").read_text(encoding="utf-8")
    assert "outlineD" in adapter, (
        "The adapter must paint region hull outlines on the underlay."
    )
