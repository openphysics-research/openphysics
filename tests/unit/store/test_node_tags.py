"""The user's edit of a stable node's tags (`edit_node_tags`).

The node's tags plus `add`, less `remove`, normalized as a node write
normalizes them. It is the user's, written as `human`; it is allowed on a locked
node and is lifecycle-neutral (`dependency-graph-model.md` § Annotations And
Notes); where the tags change it writes one `update` row (`field='tags'`) and the
node's `updated_at`, and where they do not it writes nothing
(`daemon-api-contract.md` § Graph Writes).
"""

from __future__ import annotations

import threading
import time

import pytest

from openphysics.errors import ConflictError
from openphysics.store import ensure_project

NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}
BACKDATED = "2000-01-01T00:00:00Z"


def _node(store, label: str, *, tags: list[str] | None = None, dependencies: list[str] | None = None):
    store.store_node(
        label=label,
        description=f"{label} description",
        content=rf"\alpha_{{{label}}}",
        dependencies=dependencies or [],
        tags=tags or [],
        actor="human",
        **NODE_FIELDS,
    )


def _verified(store, label: str, **fields) -> None:
    _node(store, label, **fields)
    store.judge_node(label=label, verdict="NOISSUE", feedback="stands")
    assert store.get_node(label).node.status == "verified"


def _locked(store, label: str, **fields) -> None:
    _verified(store, label, **fields)
    store.lock_node(label=label)
    assert store.get_node(label).node.status == "locked"


def _backdate(store, label: str) -> None:
    with store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET updated_at = ? WHERE label = ?", (BACKDATED, label))


def _updated_at(store, label: str) -> str:
    with store._connect() as conn:
        return conn.execute("SELECT updated_at FROM nodes WHERE label = ?", (label,)).fetchone()[0]


def _tag_rows(store, label: str) -> list[dict]:
    with store._connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT operation, field, old_value, new_value, actor, cascade_id FROM change_log "
                "WHERE target_label_snapshot = ? AND field = 'tags' ORDER BY id",
                (label,),
            )
        ]


def _row_count(store) -> int:
    with store._connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]


def _revisions(store) -> dict[str, int]:
    return {
        key: value["revision"]
        for key, value in store.get_project_state_revision_snapshot().items()
    }


def _state(store, label: str) -> tuple:
    node = store.get_node(label).node
    return (node.status, node.review_state, node.flagged, node.flag_reason)


@pytest.mark.parametrize("make", [_node, _verified, _locked], ids=["provisional", "verified", "locked"])
def test_an_add_and_a_remove_land_on_a_stable_node_of_each_status(project_paths, make) -> None:
    store = ensure_project(project_paths)
    make(store, "SUBJECT", tags=["keep", "drop"])
    status = store.get_node("SUBJECT").node.status
    _backdate(store, "SUBJECT")

    added = store.edit_node_tags(label="SUBJECT", add=["  new ", "new", "", "Keep"])

    assert added["operation"] == "update"
    # Trimmed, blanks and exact duplicates gone, sorted by code point, the case
    # variant a tag of its own; the tags it had are still there.
    assert added["node"].tags == ["Keep", "drop", "keep", "new"]
    assert _updated_at(store, "SUBJECT") > BACKDATED
    assert store.get_node("SUBJECT").node.status == status

    _backdate(store, "SUBJECT")
    removed = store.edit_node_tags(label="SUBJECT", remove=["drop", "absent"])

    assert removed["operation"] == "update"
    assert removed["node"].tags == ["Keep", "keep", "new"]
    assert store.get_node("SUBJECT").node.tags == ["Keep", "keep", "new"]
    assert _updated_at(store, "SUBJECT") > BACKDATED
    assert _tag_rows(store, "SUBJECT")[-2:] == [
        {"operation": "update", "field": "tags", "old_value": "drop,keep",
         "new_value": "Keep,drop,keep,new", "actor": "human", "cascade_id": None},
        {"operation": "update", "field": "tags", "old_value": "Keep,drop,keep,new",
         "new_value": "Keep,keep,new", "actor": "human", "cascade_id": None},
    ]


def test_each_edit_writes_one_row(project_paths) -> None:
    store = ensure_project(project_paths)
    _locked(store, "SUBJECT", tags=["a"])
    before = _row_count(store)

    store.edit_node_tags(label="SUBJECT", add=["b", "c"], remove=["a"])

    assert _row_count(store) == before + 1


def test_the_edit_changes_no_trust_and_starts_no_cascade(project_paths) -> None:
    store = ensure_project(project_paths)
    _verified(store, "BASE", tags=["t"])
    _verified(store, "CHILD", dependencies=["BASE"])
    _verified(store, "GRANDCHILD", dependencies=["CHILD"])
    states = {label: _state(store, label) for label in ("BASE", "CHILD", "GRANDCHILD")}
    before = _row_count(store)

    store.edit_node_tags(label="BASE", add=["u"], remove=["t"])

    assert {label: _state(store, label) for label in states} == states
    assert states["BASE"][0] == "verified" and states["CHILD"][0] == "verified"
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT operation, field, cascade_id FROM change_log ORDER BY id LIMIT -1 OFFSET ?",
            (before,),
        ).fetchall()
    assert [tuple(row) for row in rows] == [("update", "tags", None)]


@pytest.mark.parametrize(
    "lists",
    [{}, {"add": []}, {"add": ["a", " b "]}, {"remove": ["absent"]}, {"add": ["", "  "]}],
    ids=["neither", "an-empty-add", "tags-it-has", "a-tag-it-lacks", "blanks"],
)
def test_a_change_of_nothing_writes_nothing(project_paths, lists) -> None:
    store = ensure_project(project_paths)
    _locked(store, "SUBJECT", tags=["a", "b"])
    _backdate(store, "SUBJECT")
    rows, revisions = _row_count(store), _revisions(store)

    answer = store.edit_node_tags(label="SUBJECT", **lists)

    assert answer["operation"] == "noop"
    assert answer["node"].tags == ["a", "b"]
    assert _row_count(store) == rows
    assert _revisions(store) == revisions
    assert _updated_at(store, "SUBJECT") == BACKDATED


def test_a_tag_in_both_lists_ends_absent(project_paths) -> None:
    store = ensure_project(project_paths)
    _node(store, "HOLDS", tags=["x", "y"])
    _node(store, "LACKS", tags=["y"])

    held = store.edit_node_tags(label="HOLDS", add=["x"], remove=["x"])
    lacked = store.edit_node_tags(label="LACKS", add=["x"], remove=["x"])

    assert (held["operation"], held["node"].tags) == ("update", ["y"])
    assert (lacked["operation"], lacked["node"].tags) == ("noop", ["y"])


def test_the_tags_are_read_inside_the_write_transaction(project_paths, monkeypatch) -> None:
    """The edit is a read of the node's tags and a write of the new list; both
    on the write transaction's connection, so no other write can land between
    them."""
    store = ensure_project(project_paths)
    _node(store, "SUBJECT", tags=["a"])
    loads: list[tuple[object, bool]] = []
    replaced_on: list[object] = []
    load_tags, replace_tags = store._load_tags, store._replace_tags

    def recording_load(conn, node_id):
        loads.append((conn, conn.in_transaction))
        return load_tags(conn, node_id)

    def recording_replace(conn, node_id, tags):
        replaced_on.append(conn)
        return replace_tags(conn, node_id, tags)

    monkeypatch.setattr(store, "_load_tags", recording_load)
    monkeypatch.setattr(store, "_replace_tags", recording_replace)

    store.edit_node_tags(label="SUBJECT", add=["b"])

    assert len(replaced_on) == 1
    assert loads, "the edit read the node's tags"
    assert all(conn is replaced_on[0] and in_transaction for conn, in_transaction in loads)


def test_eight_adds_made_together_all_land(project_paths, monkeypatch) -> None:
    """Eight threads add a tag each at once. Each thread's read of the tags is
    held open a little, so that a read made outside the write transaction
    would be made by every thread before any wrote; inside it, the edits
    follow one another and each sees the one before."""
    store = ensure_project(project_paths)
    _node(store, "SUBJECT", tags=["a"])
    rows = len(_tag_rows(store, "SUBJECT"))
    load_tags = store._load_tags
    local = threading.local()

    def slow_first_load(conn, node_id):
        tags = load_tags(conn, node_id)
        if not getattr(local, "read", False):
            local.read = True
            time.sleep(0.02)
        return tags

    monkeypatch.setattr(store, "_load_tags", slow_first_load)
    barrier = threading.Barrier(8)
    failures: list[BaseException] = []

    def add(index: int) -> None:
        barrier.wait()
        try:
            store.edit_node_tags(label="SUBJECT", add=[f"t{index}"])
        except BaseException as exc:  # noqa: BLE001 - reported by the assertion below
            failures.append(exc)

    threads = [threading.Thread(target=add, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert failures == []
    assert store.get_node("SUBJECT").node.tags == ["a", *(f"t{index}" for index in range(8))]
    assert len(_tag_rows(store, "SUBJECT")) == rows + 8


def test_a_pending_proposal_stays_fresh(project_paths) -> None:
    store = ensure_project(project_paths)
    _node(store, "SUBJECT", tags=["a"])
    store.propose_node_edit(label="SUBJECT", content=r"\beta", rationale="a better statement")
    assert [proposal["stale"] for proposal in store.list_node_edit_proposals()] == [False]

    store.edit_node_tags(label="SUBJECT", add=["b"], remove=["a"])

    assert [proposal["stale"] for proposal in store.list_node_edit_proposals()] == [False]


def test_a_node_write_that_changes_a_locked_nodes_tags_is_refused_as_before(project_paths) -> None:
    store = ensure_project(project_paths)
    _locked(store, "SUBJECT", tags=["a"])

    for actor in ("agent", "human"):
        with pytest.raises(ConflictError) as excinfo:
            store.store_node(label="SUBJECT", tags=["a", "b"], may_update=True, actor=actor)
        assert str(excinfo.value) == "Locked nodes are immutable."
    assert store.get_node("SUBJECT").node.tags == ["a"]
