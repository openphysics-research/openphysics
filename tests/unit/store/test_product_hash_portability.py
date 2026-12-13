"""A node's hash is the same in every workspace holding the same content.

A node's hash takes each dependency by ``uid``, the travel identity a node
keeps wherever it is held; its ``node_id`` is local to one database. Two stores
holding the same nodes and dependencies under different ``node_id``s — their
rows inserted in another order, a label renamed on one side — give every node
the same unchained and judged hash.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.store.product_judgments import node_judged_hash, node_unchained_hash


STABLE_FIELDS = {
    "description": "a stable premise",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}

#: Every node the two stores share, by its label in the first store: stable
#: ``BASE``; stable ``DERIVED`` on ``BASE``; ``draft:LEMMA`` on ``BASE``;
#: ``draft:CLAIM`` on ``draft:LEMMA`` and ``DERIVED``.
NODES = ("BASE", "DERIVED", "draft:LEMMA", "draft:CLAIM")


def _open(root: Path):
    root.mkdir(parents=True)
    (root / ".git").mkdir()
    store = ensure_project(root)
    config = store.load_config()
    config.setdefault("workflow", {})["labels_locked"] = False
    store.save_config(config)
    return store, store.target_create(label="Portability fixture")


def _emit(store, target, stem: str, *, content: str, dependencies=()) -> None:
    store.store_prenode(
        label_stem=stem,
        description=f"{stem} claim",
        content=content,
        dependencies=list(dependencies),
        paper_references=["Wald1984:wald.pdf:446:D.9"],
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )


def _stable(store, label: str, *, content: str, dependencies=()) -> None:
    store.store_node(
        label=label,
        content=content,
        dependencies=list(dependencies),
        actor="human",
        **STABLE_FIELDS,
    )


def _prenodes_first(root: Path, *, base: str = "BASE"):
    """The graph with its rows in another order: the prenodes first, their
    edges declared once what they depend on exists."""
    store, target = _open(root)
    _emit(store, target, "claim", content="C from L and D")
    _emit(store, target, "lemma", content="L from B")
    _stable(store, base, content="B = 1")
    _stable(store, "DERIVED", content="D = 2B", dependencies=[base])
    _emit(store, target, "lemma", content="L from B", dependencies=[base])
    _emit(
        store, target, "claim", content="C from L and D",
        dependencies=["draft:LEMMA", "DERIVED"],
    )
    return store


def _in_dependency_order(root: Path):
    store, target = _open(root)
    _stable(store, "BASE", content="B = 1")
    _stable(store, "DERIVED", content="D = 2B", dependencies=["BASE"])
    _emit(store, target, "lemma", content="L from B", dependencies=["BASE"])
    _emit(
        store, target, "claim", content="C from L and D",
        dependencies=["draft:LEMMA", "DERIVED"],
    )
    return store


def _rows(store) -> dict[str, dict]:
    """Each node by label: its id, uid, dependency ids, and both hashes."""
    with store._connect() as conn:
        rows = {}
        for row in conn.execute("SELECT node_id, uid, label FROM nodes"):
            node_id = int(row["node_id"])
            rows[row["label"]] = {
                "node_id": node_id,
                "uid": row["uid"],
                "dependency_ids": {
                    int(dep[0])
                    for dep in conn.execute(
                        "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
                        (node_id,),
                    )
                },
                "hashes": (
                    node_unchained_hash(conn, node_id),
                    node_judged_hash(conn, node_id),
                ),
            }
        return rows


def _carry_uids(source, destination, labels: dict[str, str]) -> None:
    """Give each of ``destination``'s nodes the ``uid`` its counterpart holds in
    ``source``, as a node arriving from another workspace keeps its own."""
    uids = {label: row["uid"] for label, row in _rows(source).items()}
    with destination._write_transaction() as conn:
        for label, counterpart in labels.items():
            conn.execute(
                "UPDATE nodes SET uid = ? WHERE label = ?", (uids[label], counterpart)
            )


def _assert_portable(ours, theirs, labels: dict[str, str]) -> None:
    mine, yours = _rows(ours), _rows(theirs)
    for label, counterpart in labels.items():
        assert mine[label]["uid"] == yours[counterpart]["uid"]
        # Different local ids, dependency edges included, so an id-keyed hash
        # would tell the two apart wherever a node has a dependency.
        assert mine[label]["node_id"] != yours[counterpart]["node_id"]
        if mine[label]["dependency_ids"]:
            assert mine[label]["dependency_ids"] != yours[counterpart]["dependency_ids"]
        assert mine[label]["hashes"] == yours[counterpart]["hashes"], label


def test_the_same_nodes_under_other_node_ids_hash_alike(tmp_path: Path) -> None:
    ours = _in_dependency_order(tmp_path / "ours")
    theirs = _prenodes_first(tmp_path / "theirs")
    labels = {label: label for label in NODES}
    _carry_uids(ours, theirs, labels)

    _assert_portable(ours, theirs, labels)


def test_the_same_content_under_a_renamed_label_hashes_alike(tmp_path: Path) -> None:
    """Labels never enter a hash: one side holds ``BASE`` under the suffixed
    label a collision would give it, and renames ``DERIVED`` after the fact."""
    ours = _in_dependency_order(tmp_path / "ours")
    theirs = _prenodes_first(tmp_path / "theirs", base="BASE_2")
    theirs.rename_node(label="DERIVED", new_label="DERIVED_LOCAL")
    labels = {
        "BASE": "BASE_2",
        "DERIVED": "DERIVED_LOCAL",
        "draft:LEMMA": "draft:LEMMA",
        "draft:CLAIM": "draft:CLAIM",
    }
    _carry_uids(ours, theirs, labels)

    _assert_portable(ours, theirs, labels)
