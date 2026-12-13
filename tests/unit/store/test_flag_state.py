"""Live overlay histories and an independent ancestor-walk oracle."""

from __future__ import annotations

import sqlite3
from collections import deque
from contextlib import closing
from pathlib import Path
from random import Random

import pytest

from openphysics.errors import ConflictError
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store.flag_state import flag_states, flagged_node_ids


def _check_graph(conn, parents, statuses, uids, own):
    """Compare the downstream multi-source walk with a BFS up from each node."""
    conn.execute("DELETE FROM dependencies")
    conn.execute("DELETE FROM nodes")
    conn.executemany(
        "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?)",
        [
            (node, uids[node], f"N{node}", statuses[node], node in own, own.get(node))
            for node in parents
        ],
    )
    conn.executemany(
        "INSERT INTO dependencies VALUES (?, ?)",
        [(node, parent) for node, deps in parents.items() for parent in deps],
    )
    actual = flag_states(conn)
    assert actual.keys() == parents.keys()
    for node, flag in actual.items():
        queue = deque([(node, 0)])
        seen = {node}
        candidates = []
        while queue:
            current, distance = queue.popleft()
            if statuses[current] == "prenode":
                continue
            if current != node and current in own:
                candidates.append((distance, uids[current], current))
            for parent in parents[current]:
                if parent not in seen:
                    seen.add(parent)
                    queue.append((parent, distance + 1))
        source = min(candidates)[2] if candidates else None
        source_label = f"N{source}" if source is not None else None
        assert flag.inherited_from_id == source
        assert flag.inherited_from_label == source_label
        assert flag.own == (node in own)
        assert flag.flagged == (node in own or source is not None)
        if node in own:
            assert (flag.source, flag.source_label, flag.reason) == ("direct", None, own[node])
        elif source is not None:
            assert (flag.source, flag.source_label, flag.reason) == (
                "inherited", source_label, f"upstream flagged: {source_label}"
            )
        else:
            assert (flag.source, flag.source_label, flag.reason) == (None, None, None)

    sample = list(parents)[::3]
    assert flag_states(conn, sample) == {node: actual[node] for node in sample}
    for node in sample[:2]:
        assert flag_states(conn, [node]) == {node: actual[node]}


def test_guard_derived_overlay_matches_independent_ancestor_walk() -> None:
    rng = Random(6067)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE nodes (
                node_id INTEGER PRIMARY KEY, uid TEXT, label TEXT, status TEXT,
                flagged INTEGER, flag_reason TEXT
            );
            CREATE TABLE dependencies (node_id INTEGER, depends_on_node_id INTEGER);
            """
        )
        examples = [
            # Diamond, competing paths with a shortcut, one- and two-tip cycles,
            # and a prenode separating a stable tip from a locked node.
            ({0: [], 1: [0], 2: [0], 3: [1, 2]}, {0: "tip"}, {}),
            ({0: [], 1: [], 2: [0], 3: [0, 1, 2]}, {0: "a", 1: "b"}, {}),
            ({0: [1], 1: [0]}, {0: "a"}, {}),
            ({0: [1], 1: [0]}, {0: "a", 1: "b"}, {}),
            ({0: [], 1: [0], 2: [1], 3: [2]}, {0: "a", 1: "legacy"}, {1: "prenode", 2: "locked"}),
        ]
        for parents, own, overrides in examples:
            statuses = {node: overrides.get(node, "provisional") for node in parents}
            uids = {node: f"node-{len(parents) - node}" for node in parents}
            _check_graph(conn, parents, statuses, uids, own)

        for _ in range(600):
            nodes = list(range(rng.randrange(1, 23)))
            parents = {node: [other for other in nodes if rng.random() < 0.17] for node in nodes}
            statuses = {
                node: rng.choice(["provisional", "verified", "locked", "prenode"])
                for node in nodes
            }
            uids = {
                node: f"node-{value}"
                for node, value in zip(nodes, rng.sample(range(100, 999), len(nodes)))
            }
            own = {node: f"reason {node}" for node in nodes if rng.random() < 0.4}
            _check_graph(conn, parents, statuses, uids, own)


@pytest.fixture
def store(project_root: Path) -> OpenPhysicsStore:
    return ensure_project(project_root)


def _put(store, label, *parents):
    store.store_node(
        label=label, description=label, content="$x$", dependencies=list(parents),
        variables_introduced=[], variables_used=[], assumptions=[],
        actor="human", may_update=True,
    )


def _raise_flag(store, label):
    store.flag_node(label=label, reason=f"concern {label}", actor="human")


def _clear(store, label):
    store.flag_node(label=label, flagged=False, actor="human")


_CLEAR = (False, False, None, None)


def _own(label, inherited_from=None, *, reason=None):
    return True, True, inherited_from, reason or f"concern {label}"


def _inherited(label, *, reason=None):
    return True, False, label, reason or f"upstream flagged: {label}"


def _flag_values(flags):
    return {
        state.label: (state.flagged, state.own, state.inherited_from_label, state.reason)
        for state in flags.values()
    }


def _assert_states(store, expected):
    """Assert the whole-graph and point reads against the same expected states."""
    def served(node):
        inherited = getattr(node, "flag_inherited_from", node.flag_source_label)
        return node.flagged, node.flag_source == "direct", inherited, node.flag_reason

    nodes = store.list_nodes()
    assert {node.label: served(node) for node in nodes} == expected
    for node in nodes:
        assert served(store.get_node(node.label).node) == expected[node.label]
    with store.read_transaction() as conn:
        flags = flag_states(conn)
        assert _flag_values(flags) == expected
        ids = {state.label: state.node_id for state in flags.values()}
        for state in flags.values():
            assert state.inherited_from_id == ids.get(state.inherited_from_label)
            assert flag_states(conn, [state.node_id]) == {state.node_id: state}
        assert flagged_node_ids(conn) == {ids[label] for label, state in expected.items() if state[0]}


def test_guard_stored_and_derived_exactly_match_on_single_source_histories(store) -> None:
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "SIDE")
    _assert_states(store, dict(A=_CLEAR, B=_CLEAR, SIDE=_CLEAR))
    _raise_flag(store, "A")
    _assert_states(store, dict(A=_own("A"), B=_inherited("A"), SIDE=_CLEAR))
    _put(store, "C", "B")
    _assert_states(store, dict(A=_own("A"), B=_inherited("A"), C=_inherited("A"), SIDE=_CLEAR))
    _put(store, "D", "SIDE")
    flagged = dict(A=_own("A"), B=_inherited("A"), C=_inherited("A"), SIDE=_CLEAR, D=_CLEAR)
    _assert_states(store, flagged)
    store.store_node(label="SIDE", content="$y$", actor="human", may_update=True)
    _assert_states(store, flagged)
    store.delete_node(label="C", actor="human")
    _assert_states(store, {label: state for label, state in flagged.items() if label != "C"})
    _clear(store, "A")
    _assert_states(store, dict(A=_CLEAR, B=_CLEAR, SIDE=_CLEAR, D=_CLEAR))
    _raise_flag(store, "B")
    _assert_states(store, dict(A=_CLEAR, B=_own("B"), SIDE=_CLEAR, D=_CLEAR))
    _clear(store, "B")
    _assert_states(store, dict(A=_CLEAR, B=_CLEAR, SIDE=_CLEAR, D=_CLEAR))


def test_guard_disjoint_tips_and_single_source_diamond_agree(store) -> None:
    expected = {}
    for label, deps in [
        ("A", ()), ("B", ()), ("L", ("A",)), ("M", ("A",)),
        ("N", ("B",)), ("X", ("L", "M")),
    ]:
        _put(store, label, *deps)
        expected[label] = _CLEAR
        _assert_states(store, expected)
    _raise_flag(store, "B")
    expected.update(B=_own("B"), N=_inherited("B"))
    _assert_states(store, expected)
    _raise_flag(store, "A")
    expected.update(A=_own("A"), L=_inherited("A"), M=_inherited("A"), X=_inherited("A"))
    _assert_states(store, expected)
    for label in ("N", "X"):
        store.delete_node(label=label, actor="human")
        del expected[label]
        _assert_states(store, expected)
    _clear(store, "A")
    expected.update(A=_CLEAR, L=_CLEAR, M=_CLEAR)
    _assert_states(store, expected)
    _clear(store, "B")
    _assert_states(store, dict(expected, B=_CLEAR))


def test_guard_clearing_own_flag_under_another_tip(store) -> None:
    _put(store, "UP")
    _put(store, "MID", "UP")
    _put(store, "LOW", "MID")
    _raise_flag(store, "MID")
    _assert_states(store, dict(UP=_CLEAR, MID=_own("MID"), LOW=_inherited("MID")))
    _raise_flag(store, "UP")
    both = dict(UP=_own("UP"), MID=_own("MID", "UP"), LOW=_inherited("MID"))
    _assert_states(store, both)
    result = store.flag_node(label="MID", flagged=False, actor="human")
    assert result.clear.flag_inherited_from == "UP"
    assert result.clear.released == []
    _assert_states(store, dict(UP=_own("UP"), MID=_inherited("UP"), LOW=_inherited("UP")))


def test_inherited_only_clear_is_refused_and_install_is_read_equivalent(store) -> None:
    _put(store, "A")
    _put(store, "B", "A")
    under_tip = dict(A=_own("A"), B=_inherited("A"))
    _raise_flag(store, "A")
    with pytest.raises(ConflictError, match="B inherits its flag from A"):
        _clear(store, "B")
    _assert_states(store, under_tip)
    store.apply_shared_derived_state(reason="test install")
    _assert_states(store, under_tip)
    store.store_node(label="A", content="$y$", actor="human", may_update=True)
    _assert_states(store, under_tip)


def test_guard_tf_i_o2_fresh_cut_and_second_delete_keep_only_inheritance(store) -> None:
    _put(store, "T")
    _put(store, "A", "T")
    _put(store, "B", "A")
    _put(store, "C", "B")
    _raise_flag(store, "T")
    _assert_states(store, dict(T=_own("T"), A=_inherited("T"), B=_inherited("T"), C=_inherited("T")))
    store.delete_node(label="A", actor="human", repair=True)
    after_cut = dict(B=_own("B", reason="upstream deleted: A"), C=_inherited("B"))
    _assert_states(store, dict(after_cut, T=_own("T")))
    store.delete_node(label="T", actor="human")
    _assert_states(store, after_cut)


@pytest.mark.parametrize("changes_edges", [False, True], ids=["content-edit", "rewire"])
def test_guard_tf_i_o2_fresh_edit_leaves_the_own_concerns_unchanged(store, changes_edges) -> None:
    _put(store, "T")
    _put(store, "Y")
    _put(store, "X", "T")
    _put(store, "Z", "X")
    _raise_flag(store, "T")
    _assert_states(store, dict(T=_own("T"), Y=_CLEAR, X=_inherited("T"), Z=_inherited("T")))
    fields = {"dependencies": ["Y"]} if changes_edges else {"content": "$y$"}
    store.store_node(label="X", actor="human", may_update=True, **fields)
    expected = _CLEAR if changes_edges else _inherited("T")
    _assert_states(store, dict(T=_own("T"), Y=_CLEAR, X=expected, Z=expected))


def test_guard_nearer_tip_and_direct_flag_under_an_existing_tip(store) -> None:
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "X", "B")
    _raise_flag(store, "A")
    _assert_states(store, dict(A=_own("A"), B=_inherited("A"), X=_inherited("A")))
    _raise_flag(store, "B")
    assert store.get_node("X").node.flag_source_label == "B"
    _assert_states(store, dict(A=_own("A"), B=_own("B", "A"), X=_inherited("B")))


def test_guard_two_independent_tips_tie_by_uid_even_when_flagged_in_reverse_order(store) -> None:
    _put(store, "A")
    _put(store, "B")
    _put(store, "X", "A", "B")
    with store.read_transaction() as conn:
        lower, higher = [
            row["label"]
            for row in conn.execute("SELECT label FROM nodes WHERE label != 'X' ORDER BY uid")
        ]
    _raise_flag(store, higher)
    _assert_states(store, {higher: _own(higher), lower: _CLEAR, "X": _inherited(higher)})
    _raise_flag(store, lower)
    assert store.get_node("X").node.flag_source_label == lower
    expected = {higher: _own(higher), lower: _own(lower), "X": _inherited(lower)}
    _assert_states(store, expected)
    store.apply_shared_derived_state(reason="test install")
    _assert_states(store, expected)


def test_guard_rename_updates_live_source_label_and_inherited_reason(store) -> None:
    _put(store, "A")
    _put(store, "B", "A")
    _raise_flag(store, "A")
    _assert_states(store, dict(A=_own("A"), B=_inherited("A")))
    store.update_labels_locked(False)
    store.rename_node(label="A", new_label="NEW")
    assert store.get_node("B").node.flag_reason == "upstream flagged: NEW"
    own = _own("A")
    _assert_states(store, dict(NEW=own, B=_inherited("NEW")))


def test_mixed_flag_state_selectors_are_refused(store) -> None:
    _put(store, "A")
    with store.read_transaction() as conn:
        (row,) = conn.execute("SELECT * FROM nodes").fetchall()
        with pytest.raises(ValueError):
            flag_states(conn, [], rows=[row])
        with pytest.raises(ValueError, match="mutually exclusive"):
            flag_states(conn, rows=[row], dependency_ids={}, dependency_labels={})


def test_derivation_on_a_plain_connection_holds_one_snapshot(store) -> None:
    _put(store, "A")
    _put(store, "B")
    _raise_flag(store, "A")
    committed = []

    def interleave(sql):
        if "FROM dependencies" in sql and not committed:
            with store._write_transaction() as writer:
                writer.execute("UPDATE nodes SET flagged = 0, flag_reason = NULL WHERE label = 'A'")
                writer.execute(
                    """
                    INSERT INTO dependencies
                    SELECT b.node_id, a.node_id FROM nodes a, nodes b
                    WHERE a.label = 'A' AND b.label = 'B'
                    """
                )
            committed.append(True)

    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.set_trace_callback(interleave)
        observed = _flag_values(flag_states(conn))
        assert committed == [True]
        assert observed == dict(A=_own("A"), B=_CLEAR)
        assert not conn.in_transaction
        assert _flag_values(flag_states(conn)) == dict(A=_CLEAR, B=_CLEAR)


def test_clear_reports_released_unflagged_and_frontier_without_faking_counts(store):
    _put(store, "T")
    _put(store, "C", "T")
    _put(store, "D", "C")
    _put(store, "OWN", "T")
    store.judge_node(label="T", verdict="NOISSUE", feedback="checked", actor="human")
    _raise_flag(store, "T")
    _raise_flag(store, "OWN")
    original_times = {n.label: n.updated_at for n in store.list_nodes()}
    result = store.flag_node(label="T", flagged=False, actor="human")
    assert result.clear.outcome == "cleared"
    assert result.clear.released == ["C", "D", "OWN"]
    assert result.clear.unflagged == ["C", "D"]
    assert result.clear.reopened == ["C"]
    assert {node.label: node.updated_at for node in store.list_nodes() if node.label != "T"} == {
        label: stamp for label, stamp in original_times.items() if label != "T"
    }
    assert store.flag_node(label="T", flagged=False, actor="human").clear.outcome == "noop"


def test_rewire_releases_a_reviewed_node_across_a_locked_bridge(store):
    _put(store, "T")
    _put(store, "X", "T")
    _put(store, "K", "X")
    _put(store, "Y", "K")
    for label in ("T", "X", "K"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked", actor="human")
    store.lock_node(label="K")
    _raise_flag(store, "T")
    passed = store.judge_node(label="Y", verdict="NOISSUE", feedback="checked", actor="human")
    assert passed["clear"] is None
    assert passed["node"].review_state == "local_verified"
    assert passed["node"].status == "provisional"
    assert passed["node"].flag_inherited_from == "T"
    store.store_node(label="X", dependencies=[], actor="human", may_update=True)
    assert store.get_node("Y").node.status == "verified"
    assert store.get_node("K").node.status == "locked"
    assert store.flagged_node_labels() == ["T"]


def test_sign_off_checks_the_post_clear_closure_in_both_directions(store):
    _put(store, "A")
    _put(store, "K", "A")
    for label in ("A", "K"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked", actor="human")
    store.lock_node(label="K")
    _raise_flag(store, "A")
    store.store_node(label="A", dependencies=["K"], actor="human", may_update=True)
    store.judge_node(label="A", verdict="NOISSUE", feedback="checked again", actor="agent")
    assert store.list_flag_tips()[0].repair_pending is True
    assert store.flag_node(label="A", flagged=False, actor="human").node.status == "verified"

    _put(store, "UNREVIEWED")
    _raise_flag(store, "A")
    store.store_node(label="A", dependencies=["UNREVIEWED"], actor="human", may_update=True)
    store.judge_node(label="A", verdict="NOISSUE", feedback="checked again", actor="agent")
    assert store.list_flag_tips()[0].repair_pending is False
    assert store.flag_node(label="A", flagged=False, actor="human").node.status == "provisional"


def test_sign_off_can_promote_a_reviewed_parent_through_a_locked_cycle(store):
    _put(store, "A")
    _put(store, "K", "A")
    for label in ("A", "K"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked", actor="human")
    store.lock_node(label="K")
    _put(store, "P", "K")
    _raise_flag(store, "A")
    _put(store, "A", "P")
    for label in ("P", "A"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked again", actor="agent")

    (tip,) = store.list_flag_tips()
    assert tip.repair_pending is True
    assert store.flag_node(label="A", flagged=False, actor="human").node.status == "verified"
    assert store.get_node("P").node.status == "verified"
