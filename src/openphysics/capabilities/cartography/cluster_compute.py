"""Cluster-graph derived state.

Pure compute over the store: no writes. Cache invalidation is signaled by
the ``cluster_graph`` revision in ``project_state_revisions``, which is
bumped by both base-DAG mutations
(``store/changelog.py:_log_graph_change``) and cluster writes
(``store/clusters.py``).

Outputs:

- :class:`ClusterEdge` — derived cluster-to-cluster edge with forward/reverse counts.
- :func:`compute_derived_edges` — aggregate base-DAG edges across cluster boundaries.
- :func:`recently_changed_members` — `change_log` intersected with cluster membership.
- :func:`derive_quality_warnings` — non-blocking per-cluster warnings.
- :func:`compute_cluster_graph_state` — packaged snapshot for the panel + render.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Any

from ...revision_cache import RevisionCache


@dataclass(frozen=True)
class ClusterEdge:
    """A derived cluster-to-cluster edge.

    ``forward_count`` counts base-DAG edges from ``from_cluster_id``'s members
    to ``to_cluster_id``'s members. ``reverse_count`` counts the opposite
    direction. ``direction`` is ``"forward"``, ``"reverse"``, or ``"both"``.
    """

    from_cluster_id: str
    to_cluster_id: str
    forward_count: int = 0
    reverse_count: int = 0

    @property
    def direction(self) -> str:
        if self.forward_count and self.reverse_count:
            return "both"
        if self.forward_count:
            return "forward"
        return "reverse"

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_cluster_id": self.from_cluster_id,
            "to_cluster_id": self.to_cluster_id,
            "forward_count": self.forward_count,
            "reverse_count": self.reverse_count,
            "direction": self.direction,
        }


def compute_derived_edges(store: Any, cluster_graph_id: str) -> list[ClusterEdge]:
    """Return derived cluster edges for ``cluster_graph_id``.

    Walks the base-DAG ``dependencies`` table once; for each edge, looks up
    the cluster(s) of both endpoints from the transitive membership of each
    cluster in the graph. A node may belong to multiple clusters (the
    membership model is many-to-many); each such pair contributes to the
    appropriate edge counter.
    """
    clusters = store.list_cluster_nodes(cluster_graph_id=cluster_graph_id)
    if not clusters:
        return []
    # node label -> set of cluster ids it belongs to (transitively).
    membership: dict[str, set[str]] = {}
    for cluster in clusters:
        for node_label in store.transitive_cluster_members(cluster["cluster_id"]):
            membership.setdefault(node_label, set()).add(cluster["cluster_id"])
    if not membership:
        return []
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT src.label AS src_label, dst.label AS dst_label
            FROM dependencies AS dep
            JOIN nodes AS src ON dep.node_id = src.node_id
            JOIN nodes AS dst ON dep.depends_on_node_id = dst.node_id
            """
        ).fetchall()
    edge_counts: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        src_clusters = membership.get(row["src_label"]) or set()
        dst_clusters = membership.get(row["dst_label"]) or set()
        for src_cluster in src_clusters:
            for dst_cluster in dst_clusters:
                if src_cluster == dst_cluster:
                    continue
                key = tuple(sorted((src_cluster, dst_cluster)))
                forward = 1 if key[0] == src_cluster else 0
                reverse = 1 - forward
                bucket = edge_counts.setdefault(key, [0, 0])
                bucket[0] += forward
                bucket[1] += reverse
    return [
        ClusterEdge(
            from_cluster_id=key[0],
            to_cluster_id=key[1],
            forward_count=counts[0],
            reverse_count=counts[1],
        )
        for key, counts in sorted(edge_counts.items())
    ]


def recently_changed_members(store: Any, cluster: dict[str, Any]) -> list[str]:
    """Node labels in this cluster that appear in ``change_log`` since
    ``cluster['updated_at']``.

    The result is sorted and deduped. Hierarchical membership (cluster ids
    inside ``member_ids``) is resolved transitively.
    """
    members = set(store.transitive_cluster_members(cluster["cluster_id"]))
    if not members:
        return []
    since = cluster["updated_at"]
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" * len(members))
        rows = conn.execute(
            f"""
            SELECT DISTINCT node_label_snapshot
            FROM change_log
            WHERE node_label_snapshot IN ({placeholders})
              AND created_at > ?
            """,
            (*members, since),
        ).fetchall()
    return sorted(row["node_label_snapshot"] for row in rows if row["node_label_snapshot"])


_EXCESSIVE_OVERLAP_RATIO = 0.5


def derive_quality_warnings(store: Any, cluster: dict[str, Any]) -> list[dict[str, str]]:
    """Compute the per-cluster non-blocking warnings.

    Emits ``missing_summary``, ``stale_membership_after_graph_edits``,
    and ``disconnected_membership``.
    The cross-cluster ``excessive_overlap`` warning is computed by
    :func:`derive_overlap_warnings` against the full cluster list and
    folded into each cluster's ``computed_quality_warnings`` by
    :func:`compute_cluster_graph_state`.
    """
    warnings: list[dict[str, str]] = []
    if not str(cluster["summary"] or "").strip():
        warnings.append({"kind": "missing_summary", "detail": "Cluster has no summary."})

    members = set(store.transitive_cluster_members(cluster["cluster_id"]))
    if members:
        with closing(sqlite3.connect(store.paths.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            placeholders = ",".join("?" * len(members))
            # Prenodes are excluded from cluster membership, so a
            # prenode-status row must not count
            # as a "present" stable member here.
            rows = conn.execute(
                f"SELECT label FROM nodes WHERE label IN ({placeholders}) AND status != 'prenode'",
                tuple(members),
            ).fetchall()
        present = {row["label"] for row in rows}
        missing = sorted(members - present)
        if missing:
            warnings.append(
                {
                    "kind": "stale_membership_after_graph_edits",
                    # Membership is stored by identity, so a rename cannot land
                    # here: an entry is listed when its node is gone (the entry
                    # is then the bare identity) or is no longer stable.
                    "detail": "Members with no stable node: " + ", ".join(missing),
                }
            )

        connected_members = present
        if len(connected_members) >= 2:
            components = _weakly_connected_components(store, connected_members)
            if len(components) > 1:
                summary = "; ".join(
                    "{" + ", ".join(sorted(comp)) + "}"
                    for comp in components
                )
                warnings.append(
                    {
                        "kind": "disconnected_membership",
                        "detail": (
                            f"Cluster members form {len(components)} weakly "
                            f"connected components in the base DAG: {summary}"
                        ),
                    }
                )
    return warnings


def _weakly_connected_components(store: Any, members: set[str]) -> list[set[str]]:
    """Return the weakly connected components of ``members`` in the base DAG.

    Edges are taken from ``dependencies`` (either direction). Members with
    no in-set neighbors form singleton components.
    """
    if not members:
        return []
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" * len(members))
        rows = conn.execute(
            f"""
            SELECT src.label AS src_label, dst.label AS dst_label
            FROM dependencies AS dep
            JOIN nodes AS src ON dep.node_id = src.node_id
            JOIN nodes AS dst ON dep.depends_on_node_id = dst.node_id
            WHERE src.label IN ({placeholders}) AND dst.label IN ({placeholders})
            """,
            (*members, *members),
        ).fetchall()
    adjacency: dict[str, set[str]] = {member: set() for member in members}
    for row in rows:
        adjacency[row["src_label"]].add(row["dst_label"])
        adjacency[row["dst_label"]].add(row["src_label"])
    visited: set[str] = set()
    components: list[set[str]] = []
    for start in members:
        if start in visited:
            continue
        component: set[str] = set()
        stack = [start]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            component.add(current)
            stack.extend(adjacency[current] - visited)
        components.append(component)
    components.sort(key=lambda comp: (len(comp), sorted(comp)))
    return components


def derive_overlap_warnings(
    store: Any, clusters: list[dict[str, Any]]
) -> dict[str, list[dict[str, str]]]:
    """Compute ``excessive_overlap`` warnings across the cluster set.

    Two clusters whose membership overlap exceeds
    ``_EXCESSIVE_OVERLAP_RATIO`` (50% of the smaller cluster) earn an
    ``excessive_overlap`` warning on each side that names the other
    cluster. Hierarchical pairs (one cluster is the other's
    ``parent_cluster_id``) are exempt — nesting is the expected way to
    express shared membership.

    Returns a ``{cluster_id: [warning, ...]}`` map; absent ids have no
    overlap warnings.
    """
    if len(clusters) < 2:
        return {}
    membership: dict[str, set[str]] = {
        cluster["cluster_id"]: set(store.transitive_cluster_members(cluster["cluster_id"]))
        for cluster in clusters
    }
    parent_of: dict[str, str | None] = {
        cluster["cluster_id"]: cluster.get("parent_cluster_id") for cluster in clusters
    }
    warnings: dict[str, list[dict[str, str]]] = {}
    cluster_ids = sorted(membership)
    for i, left in enumerate(cluster_ids):
        left_members = membership[left]
        if not left_members:
            continue
        for right in cluster_ids[i + 1 :]:
            right_members = membership[right]
            if not right_members:
                continue
            if parent_of.get(left) == right or parent_of.get(right) == left:
                continue
            shared = left_members & right_members
            if not shared:
                continue
            smaller = min(len(left_members), len(right_members))
            if len(shared) / smaller <= _EXCESSIVE_OVERLAP_RATIO:
                continue
            detail = (
                f"shares {len(shared)} member(s) with {right}: "
                + ", ".join(sorted(shared))
            )
            warnings.setdefault(left, []).append(
                {"kind": "excessive_overlap", "detail": detail}
            )
            mirror_detail = (
                f"shares {len(shared)} member(s) with {left}: "
                + ", ".join(sorted(shared))
            )
            warnings.setdefault(right, []).append(
                {"kind": "excessive_overlap", "detail": mirror_detail}
            )
    return warnings


def compute_cluster_graph_state(store: Any, cluster_graph_id: str) -> dict[str, Any]:
    """Packaged snapshot of a cluster graph for the panel / render layer.

    Returns ``{cluster_graph_id, revision, clusters: [...], edges: [...]}``
    where each cluster entry carries its stored fields plus computed
    ``recently_changed_members`` and ``computed_quality_warnings``.

    This is the uncached compute. Read paths should call
    :func:`cluster_graph_snapshot`, which memoizes the result on the
    ``cluster_graph`` revision.
    """
    revision = int(store.get_revision("cluster_graph"))
    clusters = store.list_cluster_nodes(cluster_graph_id=cluster_graph_id)
    overlap_warnings = derive_overlap_warnings(store, clusters)
    enriched: list[dict[str, Any]] = []
    for cluster in clusters:
        entry = dict(cluster)
        entry["recently_changed_members"] = recently_changed_members(store, cluster)
        warnings = derive_quality_warnings(store, cluster)
        warnings.extend(overlap_warnings.get(cluster["cluster_id"], []))
        entry["computed_quality_warnings"] = warnings
        enriched.append(entry)
    edges = [edge.to_dict() for edge in compute_derived_edges(store, cluster_graph_id)]
    return {
        "cluster_graph_id": cluster_graph_id,
        "revision": revision,
        "clusters": enriched,
        "edges": edges,
    }


# Per-process snapshot cache, validated on the ``cluster_graph`` revision and
# keyed by (project db path, cluster_graph_id) so several projects in one
# process (tests) do not share a revision space. The daemon recomputes
# lazily on read with cache invalidation.
_SNAPSHOT_CACHE = RevisionCache()


def cluster_graph_snapshot(store: Any, cluster_graph_id: str) -> dict[str, Any]:
    """Revision-cached :func:`compute_cluster_graph_state`.

    Serves a memoized snapshot when the ``cluster_graph`` revision is
    unchanged; recomputes and re-caches on a bump. Every read path
    (``list_cluster_graphs``, ``cluster.get_index``, ``cluster.get_cluster``)
    goes through here so a single-cluster read is an O(1) cache hit after the
    first compute, not an O(whole graph) recompute each time.
    """
    revision = int(store.get_revision("cluster_graph"))
    key = (str(store.paths.db_path), cluster_graph_id)
    return _SNAPSHOT_CACHE.get(
        key, revision, lambda: compute_cluster_graph_state(store, cluster_graph_id)
    )


def cluster_graph_snapshot_cached_revision(store: Any, cluster_graph_id: str) -> int | None:
    """The revision the cached snapshot for ``cluster_graph_id`` was computed
    at (or ``None``) — lets callers gate a disk re-render on a fresh compute."""
    key = (str(store.paths.db_path), cluster_graph_id)
    return _SNAPSHOT_CACHE.cached_revision(key)
