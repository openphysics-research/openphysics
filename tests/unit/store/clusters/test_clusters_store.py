"""Cluster-graph storage (cluster-graph-design.md §2, §3, §10).

The write surface is a single partial-merge upsert (``store_cluster_node``)
plus ``delete_cluster_node`` — mirroring ``store_node`` / ``delete_node``
(cluster-graph-design.md §11). Authored membership is supplied and read in
stable node labels (plus nested ``cluster:<slug>`` ids) and stored by identity,
so a rename leaves the stored row untouched.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.store import ensure_project


def _insert_node_row(store: object, label: str, status: str = "verified") -> str:
    """Drop a minimal row into the ``nodes`` table for membership tests.

    Every node belongs to a target, so the row carries one: a target created
    here for the purpose, since the write bypasses the store writers that would
    otherwise resolve it. Returns the row's travel identity — the value
    membership actually stores.
    """
    from openphysics.common import utc_now

    targets = store.list_targets()  # type: ignore[attr-defined]
    target = targets[0] if targets else store.target_create(  # type: ignore[attr-defined]
        label="Membership fixture goal", actor="human"
    )
    now = utc_now()
    uid = f"node-test-{label.lower()}"
    with sqlite3.connect(store.paths.db_path) as conn:  # type: ignore[attr-defined]
        conn.execute(
            """
            INSERT INTO nodes (
                uid, label, description, content, status, review_state,
                reviewed_at, reviewed_by, flagged, flag_reason,
                created_at, created_by, updated_at,
                status_changed_at, status_changed_by, notes,
                target_id, revision
            ) VALUES (?, ?, ?, ?, ?, 'unreviewed',
                      NULL, NULL, 0, NULL,
                      ?, 'agent', ?, ?, 'agent', '',
                      ?, 0)
            """,
            (uid, label, "d", "c", status, now, now, now, target["id"]),
        )
        conn.commit()
    return uid


def _stored_member_ids(store: object, cluster_id: str) -> list[str]:
    """The raw ``member_ids`` column — the identities, not the read surface."""
    with sqlite3.connect(store.paths.db_path) as conn:  # type: ignore[attr-defined]
        row = conn.execute(
            "SELECT member_ids FROM cluster_nodes WHERE cluster_id = ?",
            (cluster_id,),
        ).fetchone()
    return json.loads(row[0])


def test_cluster_tables_present(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {
        "cluster_graphs",
        "cluster_nodes",
    }.issubset(tables)


def test_default_cluster_graph_is_idempotent(project_root: Path) -> None:
    store = ensure_project(project_root)
    first = store.ensure_default_cluster_graph()
    second = store.ensure_default_cluster_graph()
    assert first == second
    assert store.list_cluster_graph_ids() == [first]


def test_cluster_rows_carry_travel_identities(project_root: Path) -> None:
    """Both cluster tables mint a ``uid`` at INSERT (data-model.md §Physical
    Column Conventions): the ``cluster_graph:``/``cluster:`` keys are local
    naming, so they cannot identify a row across replicas."""
    store = ensure_project(project_root)
    store.ensure_default_cluster_graph()
    store.store_cluster_node(cluster_id="cluster:one")
    store.store_cluster_node(cluster_id="cluster:two")
    with sqlite3.connect(store.paths.db_path) as conn:
        graph_uids = [
            row[0] for row in conn.execute("SELECT uid FROM cluster_graphs").fetchall()
        ]
        cluster_uids = [
            row[0] for row in conn.execute("SELECT uid FROM cluster_nodes").fetchall()
        ]
    assert all(uid.startswith("cg-") for uid in graph_uids)
    assert len(set(graph_uids)) == len(graph_uids) == 1
    assert all(uid.startswith("cl-") for uid in cluster_uids)
    assert len(set(cluster_uids)) == len(cluster_uids) == 2


def test_store_cluster_rejects_unnamespaced_id(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.ensure_default_cluster_graph()
    with pytest.raises(ValidationError):
        store.store_cluster_node(cluster_id="bad-slug")


def test_store_then_read_round_trip(project_root: Path) -> None:
    store = ensure_project(project_root)
    _insert_node_row(store, "ALPHA")
    _insert_node_row(store, "BETA")
    cluster = store.store_cluster_node(
        cluster_id="cluster:thermo-loop-1",
        summary="Thermodynamic loop derivations.",
        member_ids=["ALPHA", "BETA"],
        quality_warnings=[{"kind": "missing_summary", "detail": "demo"}],
    )
    fetched = store.get_cluster_node("cluster:thermo-loop-1")
    assert fetched == cluster
    # label is derived from the cluster:<slug> id.
    assert fetched["label"] == "thermo-loop-1"
    assert fetched["member_ids"] == ["ALPHA", "BETA"]
    assert fetched["quality_warnings"] == [{"kind": "missing_summary", "detail": "demo"}]


def test_membership_is_stored_by_identity(project_root: Path) -> None:
    """The column holds node ``uid``s; labels are the read surface only."""
    store = ensure_project(project_root)
    alpha = _insert_node_row(store, "ALPHA")
    beta = _insert_node_row(store, "BETA")
    store.store_cluster_node(cluster_id="cluster:ids", member_ids=["ALPHA", "BETA"])
    assert _stored_member_ids(store, "cluster:ids") == [alpha, beta]


def test_membership_survives_a_rename(project_root: Path) -> None:
    """A label rename leaves stored membership untouched and the read surface
    follows the new label — the point of storing identities."""
    store = ensure_project(project_root)
    store.store_node(
        label="ALPHA",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    store.store_cluster_node(cluster_id="cluster:renamed", member_ids=["ALPHA"])
    before = _stored_member_ids(store, "cluster:renamed")

    store.update_labels_locked(False)
    store.rename_node(label="ALPHA", new_label="OMEGA", actor="human")

    assert _stored_member_ids(store, "cluster:renamed") == before
    assert store.get_cluster_node("cluster:renamed")["member_ids"] == ["OMEGA"]
    assert store.transitive_cluster_members("cluster:renamed") == ["OMEGA"]


def test_member_identity_of_a_deleted_node_stays_visible(project_root: Path) -> None:
    """A membership entry whose node is gone reads back as the bare identity, so
    the cartography pass still sees it as stale membership to repair."""
    store = ensure_project(project_root)
    _insert_node_row(store, "ALPHA")
    gone = _insert_node_row(store, "GONE")
    store.store_cluster_node(cluster_id="cluster:stale", member_ids=["ALPHA", "GONE"])
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("DELETE FROM nodes WHERE label = 'GONE'")
        conn.commit()
    assert store.get_cluster_node("cluster:stale")["member_ids"] == ["ALPHA", gone]
    assert store.transitive_cluster_members("cluster:stale") == ["ALPHA", gone]


def test_a_member_label_resolves_as_authored_or_canonicalized(
    project_root: Path,
) -> None:
    """A label reference resolves the two forms a node dependency reference
    resolves by (`store/node_writes.py` normalizes before its lookup), so the
    membership write is no stricter about label form than its neighbours."""
    store = ensure_project(project_root)
    store.store_node(
        label="alpha node",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    canonical = store.store_cluster_node(
        cluster_id="cluster:norm", member_ids=["ALPHA_NODE"]
    )
    assert canonical["member_ids"] == ["ALPHA_NODE"]
    as_authored = store.store_cluster_node(
        cluster_id="cluster:norm", member_ids=["alpha node"]
    )
    assert as_authored["member_ids"] == ["ALPHA_NODE"]
    assert [m.startswith("node-") for m in _stored_member_ids(store, "cluster:norm")] == [
        True
    ]


def test_a_draft_handle_member_is_refused_as_a_prenode(project_root: Path) -> None:
    """A `draft:` handle is a node label that canonicalization would mangle, so
    the exact label resolves first and the prenode exclusion names the reason."""
    store = ensure_project(project_root)
    store.store_prenode(label_stem="HUSK", description="d", content="c", actor="human")
    handle = store._normalize_draft_handle("HUSK")
    with pytest.raises(ValidationError, match="[Pp]renode"):
        store.store_cluster_node(cluster_id="cluster:draft", member_ids=[handle])


def test_store_cluster_rejects_a_member_naming_nothing(project_root: Path) -> None:
    """Membership is held by identity, so there is nothing to store for a label
    that names no live node."""
    store = ensure_project(project_root)
    _insert_node_row(store, "ALPHA")
    with pytest.raises(ValidationError, match="no such member"):
        store.store_cluster_node(
            cluster_id="cluster:typo", member_ids=["ALPHA", "MISSPELLED"]
        )


def test_store_cluster_is_partial_merge_upsert(project_root: Path) -> None:
    """A second store call updates in place; omitted fields are preserved."""
    store = ensure_project(project_root)
    for label in ("A", "B", "C"):
        _insert_node_row(store, label)
    store.store_cluster_node(
        cluster_id="cluster:y", summary="first", member_ids=["A"]
    )
    # summary only — membership preserved.
    after_summary = store.store_cluster_node(
        cluster_id="cluster:y", summary="second"
    )
    assert after_summary["summary"] == "second"
    assert after_summary["member_ids"] == ["A"]
    # membership only — summary preserved (full-list replace, like dependencies).
    after_members = store.store_cluster_node(
        cluster_id="cluster:y", member_ids=["A", "B", "C"]
    )
    assert after_members["summary"] == "second"
    assert after_members["member_ids"] == ["A", "B", "C"]


def test_delete_cluster_node(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_cluster_node(cluster_id="cluster:gone", summary="bye")
    deleted = store.delete_cluster_node("cluster:gone")
    assert deleted["cluster_id"] == "cluster:gone"
    with pytest.raises(NotFoundError):
        store.get_cluster_node("cluster:gone")


def test_delete_missing_cluster_raises_not_found(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.delete_cluster_node("cluster:never")


def test_hierarchical_membership_via_cluster_id(project_root: Path) -> None:
    store = ensure_project(project_root)
    for label in ("A", "B", "C"):
        _insert_node_row(store, label)
    store.store_cluster_node(cluster_id="cluster:inner", member_ids=["A", "B"])
    store.store_cluster_node(
        cluster_id="cluster:outer", member_ids=["cluster:inner", "C"]
    )
    members = store.transitive_cluster_members("cluster:outer")
    assert set(members) == {"A", "B", "C"}


def test_nested_membership_is_stored_by_identity(project_root: Path) -> None:
    """A nested cluster is stored by the child row's ``uid`` and reads back as
    its ``cluster:<slug>`` id."""
    store = ensure_project(project_root)
    store.store_cluster_node(cluster_id="cluster:inner", member_ids=[])
    store.store_cluster_node(cluster_id="cluster:outer", member_ids=["cluster:inner"])
    stored = _stored_member_ids(store, "cluster:outer")
    assert [entry.startswith("cl-") for entry in stored] == [True]
    assert store.get_cluster_node("cluster:outer")["member_ids"] == ["cluster:inner"]


def test_missing_cluster_raises_not_found(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.get_cluster_node("cluster:nope")


def test_store_cluster_rejects_prenode_member_label(project_root: Path) -> None:
    store = ensure_project(project_root)
    _insert_node_row(store, label="PRE_LABEL", status="prenode")
    with pytest.raises(ValidationError, match="[Pp]renode"):
        store.store_cluster_node(
            cluster_id="cluster:has-prenode",
            member_ids=["PRE_LABEL"],
        )


def test_upsert_membership_rejects_prenode_member_label(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_cluster_node(cluster_id="cluster:k", member_ids=[])
    _insert_node_row(store, label="ANOTHER_PRE", status="prenode")
    with pytest.raises(ValidationError, match="[Pp]renode"):
        store.store_cluster_node(cluster_id="cluster:k", member_ids=["ANOTHER_PRE"])


def test_stable_member_label_is_accepted(project_root: Path) -> None:
    store = ensure_project(project_root)
    _insert_node_row(store, label="STABLE_LABEL", status="verified")
    cluster = store.store_cluster_node(
        cluster_id="cluster:has-stable",
        member_ids=["STABLE_LABEL"],
    )
    assert cluster["member_ids"] == ["STABLE_LABEL"]


def test_nested_cluster_id_member_passes_through_validation(
    project_root: Path,
) -> None:
    """``cluster:<slug>`` entries refer to nested clusters and bypass the
    prenode check (they aren't node labels)."""
    store = ensure_project(project_root)
    store.store_cluster_node(cluster_id="cluster:inner", member_ids=[])
    cluster = store.store_cluster_node(
        cluster_id="cluster:outer-2",
        member_ids=["cluster:inner"],
    )
    assert cluster["member_ids"] == ["cluster:inner"]
