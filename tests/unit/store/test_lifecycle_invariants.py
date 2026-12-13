"""Lifecycle-invariant unit tests.

These mirror the contract-tier coverage in
`tests/contract/lifecycle-invariants/` at unit granularity: a tight
single-process exercise of each invariant against the SQLite store.

- Cycle-creating writes are not rejected; cycle diagnostics
  surface at navigation/read time, not at write time.
- Lifecycle promotion is monotonic — an agent cannot demote a
  verified node by editing it.
- The `nodes` table carries no node-kind discriminator;
  the schema does not allow briefs / reports / targets / clusters /
  papers / lessons to ride into `nodes`.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, ValidationError
from openphysics.store import ensure_project


def test_multi_hop_cycle_write_does_not_raise(project_root: Path) -> None:
    """Writing a dependency edge that closes a cycle must succeed.

    The cycle diagnostic is surfaced by the navigation/read engine
    (`tests/unit/navigation/test_navigation.py`), not by the writer. The
    write path stays liberal — work-product is preserved, the agent gets a
    warning when reading.
    """
    store = ensure_project(project_root)
    store.store_node(
        label="cycle.A",
        description="A",
        content="A",
        variables_introduced=["a"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="cycle.B",
        description="B",
        content="B",
        variables_introduced=["b"],
        variables_used=[],
        assumptions=[],
        dependencies=["cycle.A"],
    )
    # Close the cycle: A now depends on B (creating A -> B -> A).
    closed = store.store_node(
        label="cycle.A",
        dependencies=["cycle.B"],
        may_update=True,
    )
    assert closed.node is not None
    # Labels are normalized (dot -> underscore, upper).
    assert "CYCLE_B" in closed.node.dependencies


def test_self_dependency_is_rejected(project_root: Path) -> None:
    """Self-loops remain a write-time error (clearly malformed).

    Multi-hop cycles tolerated per the invariant above; a single-node depending
    on itself stays a hard reject because it has no plausible audit-trail
    interpretation.
    """
    store = ensure_project(project_root)
    store.store_node(
        label="self.loop",
        description="x",
        content="x",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
    )
    with pytest.raises(ValidationError, match="depend on themselves"):
        store.store_node(label="self.loop", dependencies=["self.loop"], may_update=True)


def test_verified_node_not_demoted_by_agent_edit(project_root: Path) -> None:
    """Agent updates cannot demote verified nodes."""
    store = ensure_project(project_root)
    store.store_node(
        label="root.identity",
        description="Root identity",
        content="x = x",
        variables_introduced=["x"],
        variables_used=[],
        assumptions=[],
    )
    # Promote to verified directly via SQL (mimicking the review pipeline).
    # Labels are normalized: 'root.identity' -> 'ROOT_IDENTITY'.
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "UPDATE nodes SET status = 'verified', review_state = 'local_verified',"
            " reviewed_by = 'human', reviewed_at = '2026-05-01T00:00:00Z'"
            " WHERE label = 'ROOT_IDENTITY'"
        )
        conn.commit()
    with pytest.raises(ConflictError):
        store.store_node(
            label="root.identity",
            content="x = y",
            actor="agent",
            may_update=True,
        )


def test_nodes_schema_has_no_node_kind_discriminator(project_root: Path) -> None:
    """Single graph-node schema; no kind/type/variant discriminator."""
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(nodes)").fetchall()
        }
    forbidden = {"node_type", "node_kind", "kind", "variant"}
    assert columns.isdisjoint(forbidden)
    # The graph holds only mathematical content; supporting tables exist
    # alongside.
    assert "communications" in {
        row[0]
        for row in sqlite3.connect(store.paths.db_path)
        .execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        .fetchall()
    }


def test_nodes_table_does_not_carry_non_mathematical_state(project_root: Path) -> None:
    """Writing a brief/target/lesson must use their own tables, never nodes.

    Verified by writing the actual non-mathematical state through its
    intended path and asserting nothing landed in `nodes`.
    """
    store = ensure_project(project_root)
    initial_nodes = len(store.list_nodes())
    store.target_create(label="Some target")
    store.upsert_communication(kind="brief", role_set="calculator")
    after_nodes = len(store.list_nodes())
    assert after_nodes == initial_nodes
