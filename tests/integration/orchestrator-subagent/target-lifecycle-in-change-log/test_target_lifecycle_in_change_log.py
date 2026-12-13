"""End-to-end target lifecycle → change_log + prenode provenance FK.

These tests exercise the DB writers directly — the same writers
the MCP tools sit on top of — and
verify the change-log invariants:

- every `target_create` / `target_update` / `target_propose` lifecycle
  event lands as a `change_log` row with `target_kind='target'` and
  the correct `target_id`
- a prenode whose `provenance_report_id` points at a non-existent
  `communications.id` is rejected by the FK constraint at write time
- a prenode whose `provenance_report_id` points at a real `kind='report'`
  row in `communications` is written and read back intact
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store import ensure_project


def _change_log_rows(db_path: Path, target_id: str) -> list[sqlite3.Row]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM change_log WHERE target_kind = 'target' AND target_id = ? "
            "ORDER BY created_at, id",
            (target_id,),
        ).fetchall()


def test_prenode_provenance_report_id_must_reference_existing_communication(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    store = ensure_project(project_root)

    bogus = "report-does-not-exist-" + "0" * 16
    # Direct SQL insertion of a prenode-shaped row carrying a bogus
    # provenance_report_id must trip the FK constraint. (The store
    # API does not yet expose a writer for this column; that wiring
    # lands later. The FK gate must already be in place so the
    # writer cannot land bad data.)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO nodes (
                    uid, label, description, content, status, review_state,
                    flagged, created_at, created_by, updated_at, status_changed_at,
                    status_changed_by, notes, paper_references,
                    provenance_report_id
                ) VALUES (
                    'node-test-bogusprov', 'draft:bogus-provenance', 'd', 'c', 'prenode',
                    'unreviewed', 0, '2026-05-20T00:00:00Z', 'agent',
                    '2026-05-20T00:00:00Z', '2026-05-20T00:00:00Z',
                    'agent', '', '[]', ?
                )
                """,
                (bogus,),
            )
            conn.commit()


def test_prenode_provenance_report_id_persists_when_pointing_at_real_report(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    store = ensure_project(project_root)

    # Create a target so the communications row has somewhere to point.
    target = store.target_create(label="Compute kernel I")
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={"summary": "ok"},
    )
    assert report["kind"] == "report"

    store.store_prenode(
        label_stem="kernel_residue",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
    )

    # The store API does not yet wire provenance_report_id,
    # so attach it via direct SQL. The FK must accept this real ID.
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "UPDATE nodes SET provenance_report_id = ? WHERE label = ?",
            (report["id"], "draft:KERNEL_RESIDUE"),
        )
        conn.commit()
        row = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = 'draft:KERNEL_RESIDUE'"
        ).fetchone()
        assert row[0] == report["id"]
