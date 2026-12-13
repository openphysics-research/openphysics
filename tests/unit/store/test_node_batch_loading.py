"""Whole-graph node reads: batched loading, and the narrow flagged-label read.

``list_nodes`` (and the ``/graph`` snapshot beside it) reads each satellite
table once and assembles in Python. These tests pin the two properties that
make it a safe substitute for the per-node loader: the records are equal
field-for-field, and the query count no longer grows with the graph. The same
holds for ``flagged_node_labels``, which answers from the `nodes` table what
filtering a hydrated ``list_nodes`` answered.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.store import OpenPhysicsStore, ensure_project


def _counting(
    store: OpenPhysicsStore, monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], list[str]]:
    """Separate transaction control from the exact product-query budget."""
    statements: list[str] = []
    transactions: list[str] = []
    real_connect = store._connect

    def record(sql: str) -> None:
        if sql.strip().upper().split()[0] in {"BEGIN", "COMMIT", "ROLLBACK"}:
            transactions.append(sql)
        else:
            statements.append(sql)

    def connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(record)
        return conn

    monkeypatch.setattr(store, "_connect", connect)
    return statements, transactions


def _fixture_graph(project_root: Path) -> OpenPhysicsStore:
    """A graph exercising every satellite in both its empty and populated form."""
    store = ensure_project(project_root)
    store.upsert_paper_metadata(
        {"inspire_texkey": "Smith:2024ab", "title": "Suspect", "authors": ["S. Smith"]}
    )
    store.update_paper({"inspire_texkey": "Smith:2024ab"}, set_build_policy="do_not_build")
    store.upsert_paper_metadata(
        {"inspire_texkey": "Jones:2023xy", "title": "Trusted", "authors": ["J. Jones"]}
    )

    # Bare: no dependencies, tags, variables, assumptions, or references.
    store.store_node(
        label="BARE",
        description="bare",
        content="nothing",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    # Full: every satellite populated, including a do-not-build reference.
    store.store_node(
        label="FULL",
        description="full",
        content="everything",
        dependencies=["BARE"],
        tags=["zeta", "alpha"],
        variables_introduced=["y", "b"],
        variables_used=["x", "a"],
        assumptions=["weak coupling", "flat space"],
        notes="human note",
        paper_references=[
            "Smith:2024ab:main.tex:12",
            "Jones:2023xy:p.tex:7",
            "Unregistered:2020zz:f.tex:1",
        ],
    )
    # Two dependencies, so the per-node dependency ordering is observable.
    store.store_node(
        label="DOWNSTREAM",
        description="downstream",
        content="derived",
        dependencies=["FULL", "BARE"],
        tags=["alpha"],
        variables_introduced=["c"],
        variables_used=["y"],
        assumptions=["flat space"],
    )
    # A prenode: `list_nodes` returns it alongside the stable rows.
    store.store_prenode(
        label_stem="candidate",
        description="prenode",
        content="S1) sketch",
        dependencies=["BARE"],
        paper_references=["Smith:2024ab:main.tex:12"],
    )
    # A direct flag on FULL leaves DOWNSTREAM carrying an inherited one.
    store.flag_node(label="FULL", reason="units off", actor="human")
    return store


def _per_node_load(store: OpenPhysicsStore) -> list:
    """What ``list_nodes`` returned before it was batched."""
    with store._connect() as conn:
        rows = conn.execute("SELECT node_id FROM nodes ORDER BY label ASC").fetchall()
        return [store._load_node(conn, row["node_id"]) for row in rows]


def test_batched_list_nodes_matches_per_node_load(project_root: Path) -> None:
    store = _fixture_graph(project_root)
    batched = store.list_nodes()
    expected = _per_node_load(store)

    assert [node.label for node in batched] == [node.label for node in expected]
    assert [node.to_dict() for node in batched] == [node.to_dict() for node in expected]

    # The fixture really does cover the satellites the parity claim rests on.
    by_label = {node.label: node for node in batched}
    assert by_label["BARE"].dependencies == []
    assert by_label["BARE"].tags == []
    assert by_label["BARE"].variables_introduced == []
    assert by_label["BARE"].assumptions == []
    assert by_label["BARE"].paper_references == []
    assert by_label["DOWNSTREAM"].dependencies == ["BARE", "FULL"]
    assert by_label["FULL"].tags == ["alpha", "zeta"]
    assert by_label["FULL"].variables_introduced == ["b", "y"]
    assert by_label["FULL"].variables_used == ["a", "x"]
    assert by_label["FULL"].assumptions == ["flat space", "weak coupling"]
    assert by_label["FULL"].do_not_build_references == ["Smith:2024ab:main.tex:12"]
    assert (by_label["FULL"].flag_source, by_label["FULL"].flag_source_label) == (
        "direct",
        None,
    )
    assert (
        by_label["DOWNSTREAM"].flag_source,
        by_label["DOWNSTREAM"].flag_source_label,
    ) == ("inherited", "FULL")
    assert "draft:CANDIDATE" in by_label


def test_batched_load_resolves_a_flag_source_outside_the_batch(
    project_root: Path,
) -> None:
    """A flag source absent from the loaded rows still resolves to its label."""
    store = _fixture_graph(project_root)
    with store._connect() as conn:
        rows = [
            row
            for row in conn.execute("SELECT * FROM nodes ORDER BY label ASC").fetchall()
            if row["label"] != "FULL"
        ]
        records = store._load_nodes(conn, rows)
    downstream = next(node for node in records if node.label == "DOWNSTREAM")
    assert (downstream.flag_source, downstream.flag_source_label) == (
        "inherited",
        "FULL",
    )


def test_list_nodes_query_count_does_not_grow_with_the_graph(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _fixture_graph(project_root)
    statements, transactions = _counting(store, monkeypatch)

    store.list_nodes()
    small = len(statements)
    assert transactions == ["COMMIT"]

    for index in range(40):
        store.store_node(
            label=f"EXTRA.{index:02d}",
            description="extra",
            content="c",
            dependencies=["BARE"],
            tags=["alpha"],
            variables_introduced=[f"v{index}"],
            variables_used=[],
            assumptions=["flat space"],
            paper_references=["Jones:2023xy:p.tex:7"],
        )
    statements.clear()
    transactions.clear()
    store.list_nodes()
    large = len(statements)
    assert transactions == ["COMMIT"]

    assert small == large
    # nodes + dependencies + tags + variables + assumptions + papers.
    assert large == 6


def test_graph_view_snapshot_nodes_match_the_per_node_load(project_root: Path) -> None:
    store = _fixture_graph(project_root)
    snapshot = store.get_graph_view_snapshot()
    assert [node.to_dict() for node in snapshot["nodes"]] == [
        node.to_dict() for node in _per_node_load(store)
    ]


def test_flagged_node_labels_matches_the_hydrated_filter(project_root: Path) -> None:
    """The narrow read answers what filtering a full ``list_nodes`` answered."""
    store = _fixture_graph(project_root)
    store.store_node(
        label="CLEAN",
        description="clean",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    # Written past `flag_node`, which refuses a prenode subject: the filter this
    # test pins exists for exactly this row — one an older build left behind.
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE nodes SET flagged = 1, flag_reason = 'prenode flag' WHERE label = ?",
            ("draft:CANDIDATE",),
        )

    def hydrated() -> list[str]:
        return [
            node.label
            for node in store.list_nodes()
            if node.status != "prenode" and node.flagged
        ]

    assert store.flagged_node_labels() == hydrated()
    assert store.flagged_node_labels() == ["DOWNSTREAM", "FULL"]

    store.flag_node(label="FULL", flagged=False, actor="human")
    assert store.flagged_node_labels() == hydrated()

    store.flag_node(label="CLEAN", reason="late doubt", actor="human")
    assert store.flagged_node_labels() == hydrated()


def test_flagged_node_labels_reads_one_query(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _fixture_graph(project_root)
    statements, transactions = _counting(store, monkeypatch)
    store.flagged_node_labels()
    assert len(statements) == 1
    assert transactions == ["COMMIT"]
