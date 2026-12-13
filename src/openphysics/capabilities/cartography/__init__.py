"""Cartographer pipeline.

Cluster-graph state is computed from the base-DAG plus the cluster-membership
storage owned by :mod:`openphysics.store.clusters`. This package is pure
read+compute over the store; writes go through the store-owner mixin.

Submodules:

- :mod:`cluster_compute`  — derived-edges, recently-changed-members, quality
                            warnings derived from base graph + change_log.
- :mod:`cluster_render`   — write rendered JSON artifacts under
                            ``.openphysics/generated/cluster_graphs/`` for the
                            extension panel to consume.
"""

from .capability import (
    CARTOGRAPHY_TOOL_NAMES,
    CartographyCapability,
    CartographyConfig,
)
from .cluster_compute import (
    ClusterEdge,
    cluster_graph_snapshot,
    cluster_graph_snapshot_cached_revision,
    compute_cluster_graph_state,
    compute_derived_edges,
    derive_overlap_warnings,
    derive_quality_warnings,
    recently_changed_members,
)
from .cluster_render import render_cluster_graph, render_root


__all__ = [
    "CARTOGRAPHY_TOOL_NAMES",
    "CartographyCapability",
    "CartographyConfig",
    "ClusterEdge",
    "cluster_graph_snapshot",
    "cluster_graph_snapshot_cached_revision",
    "compute_cluster_graph_state",
    "compute_derived_edges",
    "derive_overlap_warnings",
    "derive_quality_warnings",
    "recently_changed_members",
    "render_cluster_graph",
    "render_root",
]
