"""The history a flag cascade leaves behind.

The graph derives inherited flags. Its audit writes one ``flag_cascade`` / ``unflag_cascade`` change-log row
per cascade listing the members, and no per-descendant ``flag_history`` row.
A descendant's inherited events are derived from those rows on read.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.changelog import flag_cascade_members


def _seed(store, label: str, dependencies: list[str] | None = None) -> None:
    store.store_node(
        label=label,
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=dependencies or [],
    )


def _rows(store, sql: str, *params):
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def _cascade_rows(store, operation: str):
    return _rows(
        store,
        "SELECT node_id, node_label_snapshot, reason, new_value, cascade_id, actor, field "
        "FROM change_log WHERE operation = ? ORDER BY id",
        operation,
    )


def _uid(store, label: str) -> str:
    return _rows(store, "SELECT uid FROM nodes WHERE label = ?", label)[0]["uid"]


def _flag_history_count(store) -> int:
    return _rows(store, "SELECT COUNT(*) AS n FROM flag_history")[0]["n"]


def _history(store, label: str):
    return [
        (e.action, e.reason, e.source_label, e.actor, e.flag_event_id)
        for e in store.get_node_full(label).flag_history
    ]


def _chain(store) -> None:
    # A ← B ← C, and D ← A: three descendants in A's cone.
    _seed(store, "A")
    _seed(store, "B", ["A"])
    _seed(store, "C", ["B"])
    _seed(store, "D", ["A"])


def test_flag_cascade_writes_one_row_and_no_descendant_history(project_root: Path) -> None:
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")

    # The whole cone inherits from A without storing flags.
    for label in ("B", "C", "D"):
        node = store.get_node(label).node
        assert (node.flagged, node.flag_source_label) == (True, "A")

    # One tip row, one cascade row anchored on the tip, nothing per descendant.
    assert [r["node_label_snapshot"] for r in _cascade_rows(store, "flag")] == ["A"]
    rows = _cascade_rows(store, "flag_cascade")
    assert len(rows) == 1
    row = rows[0]
    assert row["node_label_snapshot"] == "A"
    assert row["reason"] == "upstream flagged: A"
    assert row["field"] == "flag_overlay"
    assert row["actor"] == "system"
    assert row["cascade_id"] is not None
    payload = json.loads(row["new_value"])
    assert set(payload) == {"stamped", "cause", "anchor_uid"}
    assert (payload["cause"], payload["anchor_uid"]) == ("flag", _uid(store, "A"))
    assert sorted(m["label"] for m in payload["stamped"]) == ["B", "C", "D"]
    assert {m["uid"] for m in payload["stamped"]} == {_uid(store, label) for label in "BCD"}
    assert {m["source_uid"] for m in payload["stamped"]} == {_uid(store, "A")}
    assert {m["reason"] for m in payload["stamped"]} == {"upstream flagged: A"}
    assert _flag_history_count(store) == 1

    # A descendant's inherited history is derived from the cascade row; the
    # tip's own event is a real row.
    assert _history(store, "C") == [("flagged", "upstream flagged: A", "A", "system", None)]
    (tip_event,) = _history(store, "A")
    assert tip_event[:4] == ("flagged", "suspect", None, "human")
    assert tip_event[4] is not None


def test_unflag_cascade_lists_cleared_members_and_derives_unflag_events(project_root: Path) -> None:
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")
    store.flag_node(label="A", flagged=False, actor="human")

    for label in ("B", "C", "D"):
        assert store.get_node(label).node.flagged is False
    assert [r["node_label_snapshot"] for r in _cascade_rows(store, "unflag")] == ["A"]
    rows = _cascade_rows(store, "unflag_cascade")
    assert len(rows) == 1
    assert rows[0]["node_label_snapshot"] == "A"
    assert rows[0]["field"] == "flag_overlay"
    payload = json.loads(rows[0]["new_value"])
    assert sorted(m["label"] for m in payload["cleared"]) == ["B", "C", "D"]
    assert {m["reason"] for m in payload["cleared"]} == {"upstream flagged: A"}
    assert payload["repointed"] == []
    assert _flag_history_count(store) == 2  # A flagged, A unflagged
    assert _history(store, "C") == [
        ("flagged", "upstream flagged: A", "A", "system", None),
        ("unflagged", "upstream flagged: A", None, "system", None),
    ]


def test_nearer_flag_writes_a_cascade_even_over_covered_nodes(project_root: Path) -> None:
    """A nearer flag changes a descendant's source, including under another tip."""
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")
    store.flag_node(label="B", reason="own doubt", actor="human")
    assert store.get_node("B").node.flag_inherited_from == "A"
    first, second = _cascade_rows(store, "flag_cascade")
    payload = json.loads(second["new_value"])
    assert payload["anchor_uid"] == _uid(store, "B")
    member, = payload["stamped"]
    assert (member["label"], member["source_uid"], member["old_source_uid"]) == (
        "C", _uid(store, "B"), _uid(store, "A")
    )
    store.flag_node(label="B", reason="own doubt", actor="human")
    assert len(_cascade_rows(store, "flag_cascade")) == 2


def test_an_edit_of_an_unflagged_node_or_over_a_covered_cone_writes_no_row(
    project_root: Path,
) -> None:
    """Text edits, with or without an own flag, leave inheritance and its audit alone."""
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B", ["A"])
    _seed(store, "C", ["B"])
    store.judge_node(label="A", verdict="NOISSUE", feedback="ok")
    assert store.get_node("A").node.status == "verified"

    # Unflagged subject: no tip, no stamp, no row.
    store.store_node(label="A", content="c2", actor="human", may_update=True)
    assert store.get_node("A").node.flag_source is None
    assert store.get_node("C").node.flagged is False
    assert _cascade_rows(store, "flag_cascade") == []

    # Flagged subject: the flag stamps the cone and rides its own row; the edit
    # that follows finds the cone covered and adds none.
    store.flag_node(label="A", reason="suspect", actor="human")
    assert len(_cascade_rows(store, "flag_cascade")) == 1
    store.store_node(label="A", content="c3", actor="human", may_update=True)
    assert store.get_node("A").node.flag_source == "direct"
    assert len(_cascade_rows(store, "flag_cascade")) == 1


def test_an_edit_of_an_inheriting_node_writes_no_flag_rows(project_root: Path) -> None:
    """A text edit keeps the upstream source of both the edited node and its child."""
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")
    store.store_node(label="B", content="c2", actor="human", may_update=True)
    assert store.get_node("B").node.flag_source == "inherited"
    assert store.get_node("C").node.flag_inherited_from == "A"
    assert len(_cascade_rows(store, "flag_cascade")) == 1
    assert _cascade_rows(store, "unflag_cascade") == []
    assert _flag_history_count(store) == 1


def test_delete_cascade_keeps_tip_rows_and_rides_the_cone_on_one_row(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B", ["A"])
    _seed(store, "C", ["B"])
    a_uid = _uid(store, "A")
    store.delete_node(label="A", actor="human", repair=True)

    b = store.get_node("B").node
    c = store.get_node("C").node
    assert (b.flagged, b.flag_source) == (True, "direct")
    assert (c.flagged, c.flag_source_label) == (True, "B")
    # The direct dependent became a tip and keeps its own row (its source
    # nulled with the deleted node); the rest of the cone rides one row.
    (b_event,) = _history(store, "B")
    assert b_event[:4] == ("flagged", "upstream deleted: A", None, "system")
    assert b_event[4] is not None
    assert _flag_history_count(store) == 1
    rows = _cascade_rows(store, "flag_cascade")
    assert len(rows) == 1
    assert rows[0]["node_label_snapshot"] == "A"
    assert rows[0]["node_id"] is None
    assert rows[0]["reason"] == "upstream flagged: B"
    payload = json.loads(rows[0]["new_value"])
    assert (payload["cause"], payload["anchor_uid"]) == ("delete", a_uid)
    assert [m["label"] for m in payload["stamped"]] == ["C"]
    assert _history(store, "C") == [("flagged", "upstream flagged: B", "B", "system", None)]


def test_arrival_under_a_flagged_tip_rides_one_row(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed(store, "A")
    store.flag_node(label="A", reason="suspect", actor="human")
    assert _cascade_rows(store, "flag_cascade") == []  # nothing below A yet
    _seed(store, "B", ["A"])
    _seed(store, "C", ["B"])

    rows = _cascade_rows(store, "flag_cascade")
    assert [r["node_label_snapshot"] for r in rows] == ["B", "C"]
    assert [json.loads(r["new_value"])["cause"] for r in rows] == ["dependency", "dependency"]
    assert [
        [m["label"] for m in json.loads(r["new_value"])["stamped"]] for r in rows
    ] == [["B"], ["C"]]
    assert _history(store, "C") == [("flagged", "upstream flagged: A", "A", "system", None)]
    assert _flag_history_count(store) == 1


def test_diff_lists_cascade_members_as_flagged(project_root: Path) -> None:
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")
    diff = store.get_diff_since("2000-01-01T00:00:00Z")
    assert diff["flagged"] == ["A", "B", "C", "D"]


def test_clear_lists_cleared_and_repointed_members_together(project_root: Path) -> None:
    """One clear can release some descendants and re-point others: both ride
    the same row, and each descendant's derived history reads its own path."""
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B")
    _seed(store, "C", ["A"])
    _seed(store, "D", ["A", "B"])
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE nodes SET uid = 'node-0000000000000001' WHERE label = 'A'")
        conn.execute("UPDATE nodes SET uid = 'node-0000000000000002' WHERE label = 'B'")
    store.flag_node(label="A", reason="a doubt", actor="human")
    store.flag_node(label="B", reason="b doubt", actor="human")
    store.flag_node(label="A", flagged=False, actor="human")

    assert store.get_node("C").node.flagged is False
    d = store.get_node("D").node
    assert (d.flagged, d.flag_source_label) == (True, "B")
    rows = _cascade_rows(store, "unflag_cascade")
    assert len(rows) == 1
    assert rows[0]["node_label_snapshot"] == "A"
    payload = json.loads(rows[0]["new_value"])
    assert [(m["label"], m["reason"]) for m in payload["cleared"]] == [("C", "upstream flagged: A")]
    assert [
        (m["label"], m["source_uid"], m["old_source_uid"], m["reason"], m["old_reason"])
        for m in payload["repointed"]
    ] == [("D", _uid(store, "B"), _uid(store, "A"), "upstream flagged: B", "upstream flagged: A")]
    assert _history(store, "C") == [
        ("flagged", "upstream flagged: A", "A", "system", None),
        ("unflagged", "upstream flagged: A", None, "system", None),
    ]
    assert _history(store, "D") == [
        ("flagged", "upstream flagged: A", "A", "system", None),
        ("flagged", "upstream flagged: B", "B", "system", None),
    ]
    store.flag_node(label="B", flagged=False, actor="human")
    assert _history(store, "D")[-1] == ("unflagged", "upstream flagged: B", None, "system", None)


def test_audit_source_label_is_snapshotted_across_rename_and_delete(project_root: Path) -> None:
    """The inherited event retains its source label when the source is renamed and deleted."""
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B", ["A"])
    store.flag_node(label="A", reason="suspect", actor="human")
    store.update_labels_locked(False)
    store.rename_node(label="A", new_label="A2", actor="human")
    assert _history(store, "B") == [("flagged", "upstream flagged: A", "A", "system", None)]

    store.flag_node(label="A2", flagged=False, actor="human")
    store.delete_node(label="A2", actor="human", repair=True)
    assert _history(store, "B")[0] == ("flagged", "upstream flagged: A", "A", "system", None)


def test_descendant_change_history_and_blame_include_the_cascade_row(project_root: Path) -> None:
    """A node-scoped read of the log sees the cascade rows that list the node,
    so a descendant's change history and blame reflect the flag that reached it."""
    store = ensure_project(project_root)
    _chain(store)
    _seed(store, "Z")  # outside the cone: neither trigger nor member
    store.flag_node(label="A", reason="suspect", actor="human")
    history = store.get_node_full("C").change_history
    assert history[-1].operation == "flag_cascade"
    assert history[-1].node_label_snapshot == "A"
    assert store.get_blame("C")["last_modified"]["change"]["operation"] == "flag_cascade"

    store.flag_node(label="A", flagged=False, actor="human")
    ops = [entry.operation for entry in store.get_node_full("C").change_history]
    assert ops[-2:] == ["flag_cascade", "unflag_cascade"]
    assert store.get_blame("C")["last_modified"]["change"]["operation"] == "unflag_cascade"
    # The trigger's own history carries the rows anchored on it; a node the
    # cascade neither triggered nor reached sees none of them.
    assert [entry.operation for entry in store.get_node_full("A").change_history][-4:] == [
        "flag", "flag_cascade", "unflag", "unflag_cascade"
    ]
    assert not {"flag_cascade", "unflag_cascade"} & {
        entry.operation for entry in store.get_node_full("Z").change_history
    }


def test_flag_history_orders_by_write_sequence_within_one_second(project_root: Path) -> None:
    """Tip and overlay events share the change-log id as their order, so a
    sequence that spans transactions inside one second still reads in the
    order it happened."""
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B")
    _seed(store, "X", ["A", "B"])
    store.flag_node(label="A", reason="a doubt", actor="human")  # X inherits from A
    store.judge_node(label="X", verdict="FATAL", feedback="bad", actor="human")  # X becomes a tip
    store.flag_node(label="A", flagged=False, actor="human")  # X is direct now: untouched
    store.flag_node(label="X", flagged=False, actor="human")  # X cleared
    store.flag_node(label="B", reason="b doubt", actor="human")  # X inherits from B
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE flag_history SET created_at = '2026-01-01T00:00:00Z'")
        conn.execute("UPDATE change_log SET created_at = '2026-01-01T00:00:00Z'")

    assert [event[:3] for event in _history(store, "X")] == [
        ("flagged", "upstream flagged: A", "A"),
        ("flagged", "bad", None),
        ("unflagged", "upstream flagged: A", None),
        ("unflagged", "bad", None),
        ("flagged", "upstream flagged: B", "B"),
    ]


def test_malformed_cascade_payload_is_skipped(project_root: Path) -> None:
    store = ensure_project(project_root)
    _chain(store)
    store.flag_node(label="A", reason="suspect", actor="human")
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            """
            INSERT INTO change_log (uid, node_label_snapshot, target_kind, target_id,
                                    operation, actor, field, new_value, created_at)
            VALUES ('chg-broken0000000001', 'A', 'node', '1', 'flag_cascade', 'system',
                    'flag_overlay', 'not json', '2026-01-01T00:00:00Z')
            """
        )
    assert flag_cascade_members("not json") == []
    assert _history(store, "C") == [("flagged", "upstream flagged: A", "A", "system", None)]
    ops = [entry.operation for entry in store.get_node_full("C").change_history]
    assert ops.count("flag_cascade") == 1


def test_deleting_a_live_tip_repoints_its_inherited_descendants(project_root: Path) -> None:
    """A deleted node's overlay is cleared like any tip's: descendants that had
    inherited from it re-point at the tip the delete made of their nearest
    surviving ancestor, and clear with it. None is left as a tip of its own."""
    store = ensure_project(project_root)
    _seed(store, "A")
    _seed(store, "B", ["A"])
    _seed(store, "C", ["B"])
    _seed(store, "E", ["C"])
    store.flag_node(label="A", reason="suspect", actor="human")
    a_uid = _uid(store, "A")
    store.delete_node(label="A", actor="human", repair=True)

    b = store.get_node("B").node
    assert (b.flag_source, b.flag_reason) == ("direct", "upstream deleted: A")
    for label in ("C", "E"):
        node = store.get_node(label).node
        assert (node.flagged, node.flag_source, node.flag_source_label, node.flag_reason) == (
            True, "inherited", "B", "upstream flagged: B"
        )
    assert [tip.label for tip in store.list_flag_tips()] == ["B"]

    # The only stamp row is the original flag's; the delete stamped nothing
    # new, and its re-pointing rides its clear row.
    stamps = _cascade_rows(store, "flag_cascade")
    assert len(stamps) == 1
    assert sorted(m["label"] for m in json.loads(stamps[0]["new_value"])["stamped"]) == ["B", "C", "E"]
    rows = _cascade_rows(store, "unflag_cascade")
    assert len(rows) == 1
    assert (rows[0]["node_label_snapshot"], rows[0]["node_id"]) == ("A", None)
    payload = json.loads(rows[0]["new_value"])
    assert [member["label"] for member in payload["cleared"]] == ["B"]
    assert sorted(
        (m["label"], m["source_uid"], m["old_source_uid"], m["reason"], m["old_reason"])
        for m in payload["repointed"]
    ) == [
        ("C", _uid(store, "B"), a_uid, "upstream flagged: B", "upstream flagged: A"),
        ("E", _uid(store, "B"), a_uid, "upstream flagged: B", "upstream flagged: A"),
    ]
    assert _history(store, "C") == [
        ("flagged", "upstream flagged: A", "A", "system", None),
        ("flagged", "upstream flagged: B", "B", "system", None),
    ]

    store.flag_node(label="B", flagged=False, actor="human")
    assert not any(store.get_node(label).node.flagged for label in ("B", "C", "E"))
    assert store.list_flag_tips() == []
