"""Cluster-graph pipeline end-to-end.

Covers:
- Cluster writes (the ``store_cluster_node`` upsert) bump the
  ``cluster_graph`` revision (the SSE invalidation signal that ``daemon.py``
  already emits).
- ``compute_cluster_graph_state`` returns derived edges from base-DAG
  dependencies crossing cluster boundaries.
- ``recently_changed_members`` reflects ``change_log`` deltas since the
  cluster's ``updated_at``.
- ``render_cluster_graph`` writes the snapshot under
  ``.openphysics/generated/cluster_graphs/``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from openphysics.capabilities.cartography import (
    compute_cluster_graph_state,
    compute_derived_edges,
    recently_changed_members,
    render_cluster_graph,
)
from openphysics.store import ensure_project


def _make_nodes(store, labels: list[str]) -> dict[str, int]:
    """Insert stable nodes via the store helper.

    Uses the canonicalized (uppercase) labels everywhere so the
    cluster-membership lookups match what's stored.
    """
    result: dict[str, int] = {}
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
        result[label] = 0  # node_id not needed; the test asserts on labels
    return result


def _add_dependency(store, label_from: str, label_to: str) -> None:
    """Re-write `label_from` to declare a dependency on `label_to`."""
    store.store_node(
        label=label_from,
        description=f"{label_from} description",
        content=f"{label_from} content",
        dependencies=[label_to],
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
        may_update=True,
    )


def _set_parent_cluster_id(store, cluster_id: str, parent_cluster_id: str) -> None:
    """Set a cluster's ``parent_cluster_id`` directly.

    Hierarchy is deferred from the v0.1 write surface (cluster-graph-design.md §12), so
    the ``store_cluster_node`` upsert never sets a parent. The overlap-warning
    compute still exempts hierarchical pairs, so this drops a parent link in
    via SQL to exercise that dormant-but-present compute branch.
    """
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "UPDATE cluster_nodes SET parent_cluster_id = ? WHERE cluster_id = ?",
            (parent_cluster_id, cluster_id),
        )
        conn.commit()


def test_cluster_graph_state_end_to_end(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA", "BETA", "GAMMA", "DELTA"])
    # base-DAG: alpha -> gamma (cross-cluster), beta -> alpha (in-cluster)
    _add_dependency(store, "ALPHA", "GAMMA")
    _add_dependency(store, "BETA", "ALPHA")

    store.store_cluster_node(
        cluster_id="cluster:left",
        summary="Left side.",
        member_ids=["ALPHA", "BETA"],
    )
    store.store_cluster_node(
        cluster_id="cluster:right",
        summary="Right side.",
        member_ids=["GAMMA", "DELTA"],
    )

    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster_ids = {c["cluster_id"] for c in snapshot["clusters"]}
    assert cluster_ids == {"cluster:left", "cluster:right"}

    # One cross-cluster edge: alpha (left) -> gamma (right). Stored
    # canonically with the cluster ids sorted, so check both orderings.
    edges = snapshot["edges"]
    assert len(edges) == 1
    edge = edges[0]
    assert {edge["from_cluster_id"], edge["to_cluster_id"]} == {
        "cluster:left",
        "cluster:right",
    }
    assert edge["forward_count"] + edge["reverse_count"] == 1
    assert edge["direction"] in {"forward", "reverse"}

    # Revision must be > 0 because cluster writes bumped it.
    assert snapshot["revision"] >= 1


def test_recently_changed_members_reflects_changelog(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA", "BETA"])
    cluster = store.store_cluster_node(
        cluster_id="cluster:left",
        summary="L.",
        member_ids=["ALPHA", "BETA"],
    )
    # No changes since updated_at → empty list.
    assert recently_changed_members(store, cluster) == []

    # Force a base-DAG mutation after the cluster's updated_at; cluster's
    # `updated_at` snapshot stays at creation time, so a subsequent
    # change_log entry against ALPHA is "recent" relative to it.
    time.sleep(1.1)  # ensure created_at strings differ at second resolution
    store.store_node(
        label="ALPHA",
        description="alpha updated",
        content="alpha v2",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
        may_update=True,
    )
    assert "ALPHA" in recently_changed_members(store, cluster)


def test_derived_edges_handle_no_clusters(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    store.ensure_default_cluster_graph()
    assert compute_derived_edges(store, "cluster_graph:default") == []


def test_render_cluster_graph_writes_json(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA", "BETA"])
    store.store_cluster_node(
        cluster_id="cluster:left",
        summary="L.",
        member_ids=["ALPHA", "BETA"],
    )
    path = render_cluster_graph(store, store.paths, "cluster_graph:default")
    assert path.is_file()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["cluster_graph_id"] == "cluster_graph:default"
    assert any(c["cluster_id"] == "cluster:left" for c in payload["clusters"])


def test_quality_warning_missing_summary(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    store.store_cluster_node(
        cluster_id="cluster:no-summary",
        summary="",
        member_ids=["ALPHA"],
    )
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster = next(
        c for c in snapshot["clusters"] if c["cluster_id"] == "cluster:no-summary"
    )
    kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
    assert "missing_summary" in kinds


def test_store_cluster_create_path_bumps_cluster_graph_revision(
    project_root: Path,
) -> None:
    """cluster-graph-design.md §5 SSE contract: every cluster write must bump
    the ``cluster_graph`` revision so the panel re-renders. The create path of
    the ``store_cluster`` upsert is one such write."""
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    before = int(store.get_revision("cluster_graph"))
    store.store_cluster_node(
        cluster_id="cluster:fresh",
        summary="just created",
        member_ids=["ALPHA"],
    )
    after = int(store.get_revision("cluster_graph"))
    assert after > before, f"store_cluster create must bump revision; {before=} {after=}"


def test_store_cluster_summary_update_bumps_cluster_graph_revision(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    store.store_cluster_node(
        cluster_id="cluster:edit",
        summary="initial",
        member_ids=["ALPHA"],
    )
    before = int(store.get_revision("cluster_graph"))
    store.store_cluster_node(cluster_id="cluster:edit", summary="updated text")
    after = int(store.get_revision("cluster_graph"))
    assert after > before, (
        f"store_cluster summary update must bump revision; {before=} {after=}"
    )


def test_store_cluster_membership_update_bumps_cluster_graph_revision(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA", "BETA"])
    store.store_cluster_node(
        cluster_id="cluster:grow",
        summary="initial",
        member_ids=["ALPHA"],
    )
    before = int(store.get_revision("cluster_graph"))
    store.store_cluster_node(cluster_id="cluster:grow", member_ids=["ALPHA", "BETA"])
    after = int(store.get_revision("cluster_graph"))
    assert after > before, (
        f"store_cluster membership update must bump revision; {before=} {after=}"
    )


def test_delete_cluster_bumps_cluster_graph_revision(project_root: Path) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    store.store_cluster_node(
        cluster_id="cluster:doomed", summary="bye", member_ids=["ALPHA"]
    )
    before = int(store.get_revision("cluster_graph"))
    store.delete_cluster_node("cluster:doomed")
    after = int(store.get_revision("cluster_graph"))
    assert after > before, f"delete_cluster must bump revision; {before=} {after=}"


def test_base_dag_mutation_bumps_cluster_graph_revision(project_root: Path) -> None:
    """SSE invalidation contract: any base-DAG mutation must bump
    the ``cluster_graph`` revision so the daemon emits ``cluster_graph_changed``.

    The revision is the wakeup signal for the standalone cluster-graph
    panel and the base-DAG bounding-box overlay
    (``cluster-graph-design.md`` §5).
    """
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    before = int(store.get_revision("cluster_graph"))

    # Base-DAG mutation: introduce a new node. This is a write through
    # ``store_node`` which logs a `_log_change` row; that path calls
    # ``_bump_revision_in_conn(..., "cluster_graph", ...)``.
    _make_nodes(store, ["BETA"])
    after = int(store.get_revision("cluster_graph"))
    assert after > before, (
        f"cluster_graph revision must bump on base-DAG mutation; before={before} after={after}"
    )


def test_cluster_tag_filter_search_restricts_to_cluster_members(
    project_root: Path,
) -> None:
    """Search-tag integration: ``cluster:<slug>`` in the search
    query resolves through the store's transitive-member resolver and
    constrains results to that cluster.
    """
    from openphysics.search import SearchEngine

    from openphysics.service import StoreNavigationView

    store = ensure_project(project_root)
    _make_nodes(store, ["IN_CLUSTER_A", "IN_CLUSTER_B", "OUTSIDE_CLUSTER"])
    store.store_cluster_node(
        cluster_id="cluster:demo",
        summary="d",
        member_ids=["IN_CLUSTER_A", "IN_CLUSTER_B"],
    )

    engine = SearchEngine(StoreNavigationView(store))
    results = engine.search_graph("cluster:demo")
    labels = {r.label for r in results}
    assert labels == {"IN_CLUSTER_A", "IN_CLUSTER_B"}
    assert "OUTSIDE_CLUSTER" not in labels


def test_quality_warning_stale_membership(project_root: Path) -> None:
    """cluster-graph-design.md §2: membership is stored by identity, so a rename
    cannot strand it — a member whose node was deleted is what remains, and it
    still has to surface for repair rather than silently shrink the cluster."""
    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA", "GONE"])
    store.store_cluster_node(
        cluster_id="cluster:stale",
        summary="present-but-stale",
        member_ids=["ALPHA", "GONE"],
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("DELETE FROM nodes WHERE label = 'GONE'")
        conn.commit()
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster = next(c for c in snapshot["clusters"] if c["cluster_id"] == "cluster:stale")
    kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
    assert "stale_membership_after_graph_edits" in kinds


def test_quality_warning_disconnected_membership(project_root: Path) -> None:
    """cluster-graph-design.md §2: members usually weakly connected in
    the base DAG; disconnected membership produces a quality_warning."""
    store = ensure_project(project_root)
    # Two pairs with internal edges but no edge crossing the pairs ->
    # two weakly connected components inside one cluster.
    _make_nodes(store, ["A1", "A2", "B1", "B2"])
    _add_dependency(store, "A2", "A1")
    _add_dependency(store, "B2", "B1")
    store.store_cluster_node(
        cluster_id="cluster:split",
        summary="two disjoint pieces",
        member_ids=["A1", "A2", "B1", "B2"],
    )
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster = next(c for c in snapshot["clusters"] if c["cluster_id"] == "cluster:split")
    kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
    assert "disconnected_membership" in kinds


def test_quality_warning_excessive_overlap_fires_above_threshold(
    project_root: Path,
) -> None:
    """cluster-graph-design.md §2: two non-hierarchical clusters whose
    shared membership exceeds 50% of the smaller cluster earn an
    ``excessive_overlap`` warning on each side."""
    store = ensure_project(project_root)
    _make_nodes(store, ["A", "B", "C", "D"])
    # Clusters share 2/3 of "left" and 2/2 of "right" (smaller side).
    store.store_cluster_node(
        cluster_id="cluster:left",
        summary="L",
        member_ids=["A", "B", "C"],
    )
    store.store_cluster_node(
        cluster_id="cluster:right",
        summary="R",
        member_ids=["A", "B"],
    )
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    by_id = {c["cluster_id"]: c for c in snapshot["clusters"]}
    for side, other in (("cluster:left", "cluster:right"), ("cluster:right", "cluster:left")):
        kinds = [w["kind"] for w in by_id[side]["computed_quality_warnings"]]
        assert "excessive_overlap" in kinds, (
            f"excessive_overlap missing on {side}; got {kinds}"
        )
        detail = next(
            w["detail"]
            for w in by_id[side]["computed_quality_warnings"]
            if w["kind"] == "excessive_overlap"
        )
        assert other in detail, f"detail must name the overlapping cluster ({other})"


def test_quality_warning_excessive_overlap_silent_below_threshold(
    project_root: Path,
) -> None:
    """A single shared member out of three each is 1/3 — below the 50%
    threshold; no excessive_overlap warning fires."""
    store = ensure_project(project_root)
    _make_nodes(store, ["A", "B", "C", "D", "E"])
    store.store_cluster_node(
        cluster_id="cluster:left",
        summary="L",
        member_ids=["A", "B", "C"],
    )
    store.store_cluster_node(
        cluster_id="cluster:right",
        summary="R",
        member_ids=["C", "D", "E"],
    )
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    for cluster in snapshot["clusters"]:
        kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
        assert "excessive_overlap" not in kinds


def test_quality_warning_excessive_overlap_skips_hierarchical_pairs(
    project_root: Path,
) -> None:
    """Hierarchy (one cluster is the other's parent) is the expected
    way to share membership — no excessive_overlap warning fires.

    Hierarchy is deferred from the v0.1 write surface, so the parent link is
    set directly to exercise the compute-layer exemption (cluster-graph-design.md §12).
    """
    store = ensure_project(project_root)
    _make_nodes(store, ["A", "B"])
    store.store_cluster_node(
        cluster_id="cluster:parent",
        summary="parent",
        member_ids=["A", "B"],
    )
    store.store_cluster_node(
        cluster_id="cluster:child",
        summary="child",
        member_ids=["A", "B"],
    )
    _set_parent_cluster_id(store, "cluster:child", "cluster:parent")
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    for cluster in snapshot["clusters"]:
        kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
        assert "excessive_overlap" not in kinds, (
            f"hierarchical pair must not fire excessive_overlap; got {kinds}"
        )


def test_quality_warning_disconnected_membership_absent_when_connected(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _make_nodes(store, ["X", "Y", "Z"])
    _add_dependency(store, "Y", "X")
    _add_dependency(store, "Z", "Y")
    store.store_cluster_node(
        cluster_id="cluster:connected",
        summary="path X<-Y<-Z",
        member_ids=["X", "Y", "Z"],
    )
    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster = next(
        c for c in snapshot["clusters"] if c["cluster_id"] == "cluster:connected"
    )
    kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
    assert "disconnected_membership" not in kinds


def test_list_cluster_graphs_refreshes_render_after_base_dag_mutation(
    project_root: Path,
) -> None:
    """cluster-graph-design.md §1: rendered files under
    ``.openphysics/generated/cluster_graphs/`` are daemon-rendered derived
    artifacts and must stay consistent with the cluster-graph revision.
    A base-DAG mutation followed by a panel refresh (the daemon's
    ``list_cluster_graphs`` endpoint) must update the rendered JSON.
    """
    from openphysics.capabilities.cartography import render_root
    from openphysics.service import BackendService

    store = ensure_project(project_root)
    _make_nodes(store, ["A", "B"])
    store.store_cluster_node(
        cluster_id="cluster:tracked",
        summary="track me",
        member_ids=["A", "B"],
    )

    backend = BackendService(project_root, process="daemon")
    first = backend.list_cluster_graphs()
    rendered = render_root(backend.paths) / "cluster_graph__default.json"
    assert rendered.is_file()
    revision_before = first["cluster_graphs"][0]["revision"]
    initial_payload = json.loads(rendered.read_text(encoding="utf-8"))
    assert initial_payload["revision"] == revision_before

    # Base-DAG mutation — bumps cluster_graph revision in changelog._log_change.
    _make_nodes(store, ["C"])

    refreshed = backend.list_cluster_graphs()
    rendered_after = json.loads(rendered.read_text(encoding="utf-8"))
    revision_after = refreshed["cluster_graphs"][0]["revision"]
    assert revision_after > revision_before
    assert rendered_after["revision"] == revision_after


def test_prenode_member_counts_as_stale(project_root: Path) -> None:
    """cluster-graph-design.md §2: prenodes are excluded from cluster
    membership. A prenode identity that somehow lives in ``member_ids``
    (e.g., from legacy data predating the store-level rejection) must be
    surfaced as ``stale_membership_after_graph_edits``, not silently counted
    as a "present" stable member.
    """
    from openphysics.common import utc_now

    store = ensure_project(project_root)
    _make_nodes(store, ["STABLE_NODE"])
    now = utc_now()
    # The row is written directly to give it a `prenode` status under a plain
    # label, which no writer produces; every node belongs to a target, so it
    # carries the one the stable node above was created for.
    target_id = store.get_node("STABLE_NODE").node.target_id
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            """
            INSERT INTO nodes (
                uid, label, description, content, status, review_state,
                reviewed_at, reviewed_by, flagged, flag_reason,
                created_at, created_by, updated_at,
                status_changed_at, status_changed_by, notes,
                target_id, revision
            ) VALUES (?, ?, 'd', 'c', 'prenode', 'unreviewed',
                      NULL, NULL, 0, NULL,
                      ?, 'agent', ?, ?, 'agent', '',
                      ?, 0)
            """,
            ("node-test-draft", "DRAFT_NODE", now, now, now, target_id),
        )
        conn.commit()

    store.store_cluster_node(
        cluster_id="cluster:mixed",
        summary="ok",
        member_ids=["STABLE_NODE"],
    )
    # Backfill the prenode's identity into the member_ids list to simulate
    # legacy data that predates the store-level prenode rejection.
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        stable_uid = conn.execute(
            "SELECT uid FROM nodes WHERE label = 'STABLE_NODE'"
        ).fetchone()["uid"]
        conn.execute(
            "UPDATE cluster_nodes SET member_ids = ? WHERE cluster_id = ?",
            (json.dumps([stable_uid, "node-test-draft"]), "cluster:mixed"),
        )
        conn.commit()

    snapshot = compute_cluster_graph_state(store, "cluster_graph:default")
    cluster = next(c for c in snapshot["clusters"] if c["cluster_id"] == "cluster:mixed")
    kinds = [w["kind"] for w in cluster["computed_quality_warnings"]]
    detail = next(
        (w["detail"] for w in cluster["computed_quality_warnings"]
         if w["kind"] == "stale_membership_after_graph_edits"),
        "",
    )
    assert "stale_membership_after_graph_edits" in kinds
    assert "DRAFT_NODE" in detail


def test_cluster_graph_snapshot_caches_on_revision(project_root: Path, monkeypatch) -> None:
    """cluster-graph-design.md §5: reads serve a memoized snapshot keyed on the
    ``cluster_graph`` revision. Two reads with no write between recompute once;
    a write (revision bump) forces a recompute."""
    from openphysics.capabilities.cartography import cluster_compute

    store = ensure_project(project_root)
    _make_nodes(store, ["ALPHA"])
    store.store_cluster_node(cluster_id="cluster:c", summary="s", member_ids=["ALPHA"])

    calls = {"n": 0}
    real = cluster_compute.compute_cluster_graph_state

    def counting(s, gid):
        calls["n"] += 1
        return real(s, gid)

    monkeypatch.setattr(cluster_compute, "compute_cluster_graph_state", counting)

    s1 = cluster_compute.cluster_graph_snapshot(store, "cluster_graph:default")
    s2 = cluster_compute.cluster_graph_snapshot(store, "cluster_graph:default")
    assert calls["n"] == 1, "two reads with no write must recompute once"
    assert s1["revision"] == s2["revision"]

    # A cluster write bumps the cluster_graph revision -> next read recomputes.
    store.store_cluster_node(cluster_id="cluster:c", summary="changed")
    s3 = cluster_compute.cluster_graph_snapshot(store, "cluster_graph:default")
    assert calls["n"] == 2, "a revision bump must force a recompute"
    assert s3["revision"] > s1["revision"]


def test_list_cluster_graphs_skips_render_when_revision_unchanged(
    project_root: Path, monkeypatch
) -> None:
    """The disk artifact is rewritten only when the revision changed, not on
    every read (cluster-graph-design.md §5)."""
    import openphysics.capabilities.cartography as cartography
    from openphysics.service import BackendService

    store = ensure_project(project_root)
    _make_nodes(store, ["A"])
    store.store_cluster_node(cluster_id="cluster:r", summary="s", member_ids=["A"])

    renders = {"n": 0}
    real_render = cartography.render_cluster_graph

    def counting_render(*args, **kwargs):
        renders["n"] += 1
        return real_render(*args, **kwargs)

    monkeypatch.setattr(cartography, "render_cluster_graph", counting_render)

    backend = BackendService(project_root, process="daemon")
    backend.list_cluster_graphs()
    backend.list_cluster_graphs()
    assert renders["n"] == 1, "second read at the same revision must not re-render"

    store.store_cluster_node(cluster_id="cluster:r", summary="changed")
    backend.list_cluster_graphs()
    assert renders["n"] == 2, "a revision bump must re-render the artifact"
