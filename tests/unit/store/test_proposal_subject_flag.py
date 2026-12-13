"""A pending proposal's entry carries its subject's flag.

``subject_flag`` is the subject's ``flag_source`` (``direct``, ``inherited`` or
null), null for a prenode whatever its row holds; ``subject_flag_reason`` is
the flag's reason where the flag is the subject's own, null otherwise.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.store import ensure_project


def _node(store, label: str, **overrides) -> None:
    payload = {
        "description": "d",
        "content": "c",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    payload.update(overrides)
    store.store_node(label=label, actor="human", **payload)


def _entries(store) -> dict[str, dict]:
    return {entry["subject"]: entry for entry in store.list_node_edit_proposals()}


def _flag_fields(entry: dict) -> tuple:
    return (entry["subject_flag"], entry["subject_flag_reason"])


def test_each_subject_carries_its_flag_and_the_reason_of_its_own(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "TIP")
    _node(store, "BELOW", dependencies=["TIP"])
    _node(store, "DUAL", dependencies=["TIP"])
    _node(store, "CLEAN")
    store.flag_node(label="TIP", reason="sign error in (3)", actor="human")
    store.flag_node(label="DUAL", reason="distinct concern", actor="human")
    for label in ("TIP", "BELOW", "DUAL", "CLEAN"):
        store.propose_node_edit(label=label, content="corrected", rationale="r")

    entries = _entries(store)
    assert _flag_fields(entries["TIP"]) == ("direct", "sign error in (3)")
    assert _flag_fields(entries["BELOW"]) == ("inherited", None)
    assert entries["BELOW"]["subject_flag_inherited_from"] == "TIP"
    assert _flag_fields(entries["DUAL"]) == ("direct", "distinct concern")
    assert entries["DUAL"]["subject_flag_inherited_from"] == "TIP"
    assert _flag_fields(entries["CLEAN"]) == (None, None)


def test_a_tip_whose_flag_has_no_reason_is_direct_with_no_reason(project_root: Path) -> None:
    store = ensure_project(project_root)
    _node(store, "TIP")
    store.flag_node(label="TIP", reason="x", actor="human")
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE nodes SET flag_reason = NULL WHERE label = 'TIP'")
    store.propose_node_edit(label="TIP", content="corrected", rationale="r")

    assert _flag_fields(_entries(store)["TIP"]) == ("direct", None)


def test_a_prenode_whose_row_an_older_build_flagged_carries_no_flag(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_prenode(label_stem="HUSK", description="draft d", content="draft c")
    handle = store._normalize_draft_handle("HUSK")
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "UPDATE nodes SET flagged = 1, flag_reason = 'old flag' WHERE label = ?",
            (handle,),
        )
    store.propose_node_edit(label=handle, content="new draft", rationale="r")

    entry = _entries(store)[handle]
    assert entry["subject_kind"] == "prenode"
    assert _flag_fields(entry) == (None, None)
