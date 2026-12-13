"""Hard invariant: cluster-graph state lives in its own tables.

`testing-strategy.md` §`contract/lifecycle-invariants/` enumerates the
"graph-only-mathematical-content" invariant: the `nodes` table
holds mathematical content only. Cluster-graph state — which is
substrate over the mathematical graph, not mathematical content itself
— must NOT be represented as rows in `nodes`. It lives in
`cluster_graphs` and `cluster_nodes` per `cluster-graph-design.md` §3 +
`data-model.md` §"Cluster Graph".

This contract test pins the invariant by:

1. Exercising every cluster-write entry point (`store_cluster_node`,
   `delete_cluster_node`) and asserting the `nodes` table row count stays
   at the baseline (the stable nodes seeded as cluster members).
2. Asserting the cluster `cluster_id` (`cluster:<slug>`) never appears
   as a value in `nodes.label`.
3. Asserting the cluster tables exist with the expected names.

The invariant matters because the Cartographer pipeline introduced cluster-graph state
alongside the dependency graph; the design picked separate tables
specifically so cluster operations cannot accidentally pollute the
mathematical-content surface.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.store import ensure_project


_EXPECTED_CLUSTER_TABLES = {
    "cluster_graphs",
    "cluster_nodes",
}


def _seed_stable_nodes(store, labels: list[str]) -> None:
    for label in labels:
        store.store_node(
            label=label,
            description=f"{label} description",
            content=f"{label} content",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            actor="human",
        )


def _count_nodes(store) -> int:
    with sqlite3.connect(store.paths.db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])


def _node_labels(store) -> set[str]:
    with sqlite3.connect(store.paths.db_path) as conn:
        rows = conn.execute("SELECT label FROM nodes").fetchall()
    return {row[0] for row in rows}


def test_cluster_tables_exist_with_expected_names(project_root: Path) -> None:
    """The schema declares three cluster-graph tables per
    `data-model.md`; missing any of them would push cluster state
    into another table by accident."""
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    table_names = {row[0] for row in rows}
    missing = _EXPECTED_CLUSTER_TABLES - table_names
    assert not missing, f"missing cluster tables: {missing}"


def test_cluster_create_does_not_insert_into_nodes(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed_stable_nodes(store, ["ALPHA", "BETA"])
    baseline = _count_nodes(store)

    store.store_cluster_node(
        cluster_id="cluster:demo",
        summary="d",
        member_ids=["ALPHA", "BETA"],
    )

    assert _count_nodes(store) == baseline, (
        "creating a cluster must not add a row to the nodes table"
    )
    assert "cluster:demo" not in _node_labels(store), (
        "cluster_id must not appear as a node label"
    )


def test_cluster_update_paths_do_not_insert_into_nodes(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed_stable_nodes(store, ["ALPHA", "BETA", "GAMMA"])
    store.store_cluster_node(
        cluster_id="cluster:demo",
        summary="initial",
        member_ids=["ALPHA"],
    )
    baseline = _count_nodes(store)

    store.store_cluster_node(cluster_id="cluster:demo", summary="updated summary")
    store.store_cluster_node(
        cluster_id="cluster:demo", member_ids=["ALPHA", "BETA", "GAMMA"]
    )
    store.delete_cluster_node("cluster:demo")

    assert _count_nodes(store) == baseline, (
        "cluster summary/membership updates and deletes must not add nodes rows"
    )


def test_cluster_id_namespace_is_distinct_from_node_labels(project_root: Path) -> None:
    """A node label that happened to look like ``cluster:<slug>`` would
    confuse the search-tag-list backend. The store does not currently
    reject such labels, but no cartography path creates one. This test
    pins the absence and serves as the regression gate if a future
    write path forgets the namespace separation."""
    store = ensure_project(project_root)
    _seed_stable_nodes(store, ["NODE_A", "NODE_B"])
    store.store_cluster_node(
        cluster_id="cluster:demo",
        summary="d",
        member_ids=["NODE_A", "NODE_B"],
    )
    labels = _node_labels(store)
    cluster_namespace_labels = {label for label in labels if label.startswith("cluster:")}
    assert cluster_namespace_labels == set(), (
        f"cluster:<slug> namespace must not appear in node labels; "
        f"found {cluster_namespace_labels}"
    )
