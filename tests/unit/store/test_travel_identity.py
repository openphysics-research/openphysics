"""Travel-identity uids are born-with: every writer mints them at INSERT.

Per data-model.md §Physical Column Conventions, the UID_TABLES below carry
`uid TEXT NOT NULL UNIQUE`, minted by `store/_internal.py new_uid` at INSERT
— never backfilled — so no persisted DB ever lacks one.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.store import ensure_project

UID_TABLES = {
    "nodes": "node-",
    "draft_handles": "stage-",
    "provenance": "prov-",
    "flag_history": "flagev-",
    "change_log": "chg-",
    "node_annotations": "ann-",
    "session_artifact_records": "sar-",
    "node_edit_proposals": "prop-",
    "cluster_graphs": "cg-",
    "cluster_nodes": "cl-",
}


def test_uid_columns_are_not_null_unique(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        for table in UID_TABLES:
            info = {row[1]: row for row in conn.execute(f"PRAGMA table_info({table})")}
            assert "uid" in info, f"{table} lacks uid"
            assert info["uid"][3] == 1, f"{table}.uid is nullable"
            indexes = conn.execute(f"PRAGMA index_list({table})").fetchall()
            unique_cols = set()
            for idx in indexes:
                if idx[2]:  # unique
                    unique_cols.update(
                        row[2] for row in conn.execute(f"PRAGMA index_info({idx[1]})")
                    )
            assert "uid" in unique_cols, f"{table}.uid lacks a UNIQUE constraint"


def test_graph_writers_mint_prefixed_uids(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_prenode(
        label_stem="uid stage", description="d", content="c", actor="human"
    )
    store.store_node(label="UID_A", description="d", content="c", variables_introduced=[], variables_used=[], assumptions=[], actor="agent")
    store.store_node(label="UID_B", description="d", content="c", variables_introduced=[], variables_used=[], assumptions=[], actor="agent")
    store.annotate_node(label="UID_A", content="note", actor="human")
    store.flag_node(label="UID_A", reason="probe", actor="agent")
    store.record_provenance(
        label="UID_A", backend="python", input_text="1+1", output_text="2"
    )

    checks = {
        "nodes": "node-",
        "draft_handles": "stage-",
        "node_annotations": "ann-",
        "flag_history": "flagev-",
        "provenance": "prov-",
        "change_log": "chg-",
    }
    with sqlite3.connect(store.paths.db_path) as conn:
        for table, prefix in checks.items():
            uids = [row[0] for row in conn.execute(f"SELECT uid FROM {table}").fetchall()]
            assert uids, f"expected rows in {table}"
            assert all(uid.startswith(prefix) for uid in uids), (table, uids)
            assert len(uids) == len(set(uids)), f"duplicate uids in {table}"
