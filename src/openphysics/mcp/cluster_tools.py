"""``cluster.*`` MCP tools — the cluster-graph navigational overlay surface.

Four tools, split by who uses them:

- **read** — ``cluster.get_index`` (enumerate clusters; the map index) and
  ``cluster.get_cluster`` (read one cluster: summary, members, derived edges,
  computed warnings). Surfaced to consumer roles browsing the map.
- **author** — ``cluster.store_cluster`` (create-or-update upsert) and
  ``cluster.delete_cluster``. The Cartographer's authoring surface.

Names mirror ``graph.*`` exactly (``get_index`` / ``get_cluster`` /
``store_cluster`` / ``delete_cluster``). Each tool thin-dispatches into
``store/clusters.py`` for persistence and into
``capabilities/cartography/`` for derived state (edges,
recently-changed-members, quality warnings). Every cluster tool is owned by
the cartography capability, so ``cartography.enabled=false`` drops the whole
surface from the live MCP tool list. Each write bumps the ``cluster_graph``
revision via the store mixin, firing the ``cluster_graph_changed`` SSE event.

Cluster identity is ``cluster:<slug>``. ``member_ids`` names stable nodes on
this surface by label (hierarchy is deferred at v0.1); the store holds
membership by identity.
"""

from __future__ import annotations

from typing import Any, Callable

from ..capabilities.cartography import (
    cluster_graph_snapshot,
    render_cluster_graph,
)
from ..errors import ProjectNotInitializedError
from ._error_envelope import envelope_domain_errors
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


def _ok(payload: dict[str, Any], formatter: Callable[[dict[str, Any]], str]) -> str:
    # Each tool passes its own formatter so its rendering lives in
    # :mod:`openphysics.formatting`. The domain-error envelope routes through
    # the same per-tool formatter, so every cluster output — success or
    # failure — is the string produced by the tool's formatter.
    return formatter({"ok": True, **payload})


def _store(backend: Any) -> Any:
    store = getattr(backend, "store", None)
    if store is None:
        raise ProjectNotInitializedError("OpenPhysics store not initialized.")
    return store


# --------------------------------------------------------------------------- #
# Read surface (consumer-facing; browse the map).                             #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="cluster.get_index",
    namespace="cluster",
    classification="cluster",
    capability_owner="cartography",
    capability_tool_name="get_index",
    signature=tool_signature(optional_param("cluster_graph_id", str | None)),
    description="Enumerate clusters (the map index): id, label, summary-present, member and warning counts.",
)
@envelope_domain_errors
def cluster_get_index(backend: Any, *, cluster_graph_id: str | None = None) -> str:
    store = _store(backend)
    graph_ids = (
        [cluster_graph_id] if cluster_graph_id else store.list_cluster_graph_ids()
    )
    clusters: list[dict[str, Any]] = []
    revision = 0
    for graph_id in graph_ids:
        snapshot = cluster_graph_snapshot(store, graph_id)
        revision = snapshot["revision"]
        for cluster in snapshot["clusters"]:
            clusters.append(
                {
                    "cluster_id": cluster["cluster_id"],
                    "label": cluster["label"],
                    "has_summary": bool(str(cluster.get("summary") or "").strip()),
                    "member_count": len(cluster.get("member_ids") or []),
                    "quality_warning_count": len(
                        cluster.get("computed_quality_warnings") or []
                    ),
                }
            )
    return _ok(
        {"clusters": clusters, "revision": revision},
        backend.formatting.format_cluster_get_index,
    )


@mcp_tool(
    tool_id="cluster.get_cluster",
    namespace="cluster",
    classification="cluster",
    capability_owner="cartography",
    capability_tool_name="get_cluster",
    signature=tool_signature(required_param("cluster_id", str)),
    description="Read one cluster: summary, members, derived-edge neighborhood, computed warnings.",
)
@envelope_domain_errors
def cluster_get_cluster(backend: Any, *, cluster_id: str) -> str:
    store = _store(backend)
    cluster = store.get_cluster_node(cluster_id)
    # Derived edges from the snapshot, filtered to this cluster's neighborhood.
    snapshot = cluster_graph_snapshot(store, cluster["cluster_graph_id"])
    edges = [
        edge
        for edge in snapshot["edges"]
        if cluster_id in (edge["from_cluster_id"], edge["to_cluster_id"])
    ]
    enriched = next(
        (c for c in snapshot["clusters"] if c["cluster_id"] == cluster_id),
        cluster,
    )
    return _ok(
        {"cluster": enriched, "edges": edges, "revision": snapshot["revision"]},
        backend.formatting.format_cluster_get_cluster,
    )


# --------------------------------------------------------------------------- #
# Author surface (Cartographer-only; gated by the cartography capability).     #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="cluster.store_cluster",
    namespace="cluster",
    classification="cluster",
    capability_owner="cartography",
    capability_tool_name="store_cluster",
    signature=tool_signature(
        required_param("cluster_id", str),
        optional_param("summary", str | None),
        optional_param("member_ids", list[str] | None),
    ),
    description="Create or update a cluster (upsert): partial-merge of summary and member node-labels.",
)
@envelope_domain_errors
def cluster_store_cluster(
    backend: Any,
    *,
    cluster_id: str,
    summary: str | None = None,
    member_ids: list[str] | None = None,
) -> str:
    store = _store(backend)
    cluster = store.store_cluster_node(
        cluster_id=cluster_id,
        summary=summary,
        member_ids=member_ids,
    )
    graph_id = cluster["cluster_graph_id"]
    snapshot = cluster_graph_snapshot(store, graph_id)
    render_cluster_graph(store, store.paths, graph_id, snapshot=snapshot)
    # Return the snapshot-enriched cluster so the write confirmation surfaces the
    # computed quality warnings (missing_summary, disconnected_membership, ...);
    # the bare store row carries only the stored warnings. Same enrichment the
    # read path applies, reusing the snapshot already computed for the render.
    enriched = next(
        (c for c in snapshot["clusters"] if c["cluster_id"] == cluster_id),
        cluster,
    )
    return _ok({"cluster": enriched}, backend.formatting.format_cluster_store_cluster)


@mcp_tool(
    tool_id="cluster.delete_cluster",
    namespace="cluster",
    classification="cluster",
    capability_owner="cartography",
    capability_tool_name="delete_cluster",
    signature=tool_signature(required_param("cluster_id", str)),
    description="Delete a cluster node from the cluster graph.",
)
@envelope_domain_errors
def cluster_delete_cluster(backend: Any, *, cluster_id: str) -> str:
    store = _store(backend)
    deleted = store.delete_cluster_node(cluster_id)
    graph_id = deleted["cluster_graph_id"]
    render_cluster_graph(
        store, store.paths, graph_id, snapshot=cluster_graph_snapshot(store, graph_id)
    )
    return _ok(
        {"cluster": deleted, "deleted": True},
        backend.formatting.format_cluster_delete_cluster,
    )
