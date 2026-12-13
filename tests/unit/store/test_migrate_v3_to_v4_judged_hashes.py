"""The v3 → v4 step's judged-hash backfill reads ``change_log`` twice.

The step binds every judgment to the product's hash, or to NULL where the
product was edited after the verdict (``_backfill_judged_hashes``). It once asked
``change_log`` two questions per judgment, the second of which SQLite plans as a
walk over every later ``update`` row, so the step's time grew with the square of
the project. It now reads each node's newest substantive ``update`` row and the
judge rows' watermarks once, before its loop.

What is pinned: over a v3 fixture holding every case the answer turns on, each
``judged_hash`` is what a copy of the earlier function, kept here, writes; and
the step reads ``change_log`` in two statements wherever a judgment is to be
filled, and in none where there is none.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from test_migrate_v3_to_v4 import (
    LATER,
    NOW,
    V3_SCHEMA,
    _build_v3,
    _change,
    _connect,
    _hashes,
    _judgment,
    _node,
)

from openphysics.store import ensure_project
from openphysics.store import migrations
from openphysics.store.migrations import _SUBSTANTIVE_FIELDS
from openphysics.store.product_judgments import node_judged_hash

_LOGGER = logging.getLogger(__name__)

EARLIER = "2026-09-01T09:00:00Z"


def _unfixed_backfill_judged_hashes(conn: sqlite3.Connection) -> None:
    """``_backfill_judged_hashes`` as it stood before it read ``change_log``
    once: a watermark query and an "edited after" query per judgment."""
    pairs = conn.execute(
        """
        SELECT DISTINCT node_id, critic_role_set
        FROM product_judgments
        WHERE node_id IS NOT NULL
        """
    ).fetchall()
    unwatermarked = 0
    for node_id, critic_role_set in pairs:
        rows = conn.execute(
            """
            SELECT rowid, created_at, report_id
            FROM product_judgments
            WHERE node_id = ? AND critic_role_set = ?
            ORDER BY created_at DESC, rowid DESC
            """,
            (node_id, critic_role_set),
        ).fetchall()
        closed = [row for row in rows if row[2] is not None]
        open_rows = [row for row in rows if row[2] is None]
        latest_closed = closed[0] if closed else None
        for row in closed[1:]:
            conn.execute(
                "UPDATE product_judgments SET judged_hash = NULL WHERE rowid = ?",
                (row[0],),
            )
        for row in ([latest_closed] if latest_closed is not None else []) + open_rows:
            watermark = conn.execute(
                """
                SELECT MIN(id) FROM change_log
                WHERE node_id = ?
                  AND operation = 'judge_prenode'
                  AND created_at = ?
                """,
                (node_id, row[1]),
            ).fetchone()[0]
            if watermark is None:
                unwatermarked += 1
                edited_after = False
            else:
                placeholders = ",".join("?" for _ in _SUBSTANTIVE_FIELDS)
                dependency_ids = [
                    int(dep[0])
                    for dep in conn.execute(
                        "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
                        (node_id,),
                    ).fetchall()
                ]
                subjects = [int(node_id), *dependency_ids]
                subject_placeholders = ",".join("?" for _ in subjects)
                edited_after = (
                    conn.execute(
                        f"""
                        SELECT 1 FROM change_log
                        WHERE node_id IN ({subject_placeholders})
                          AND operation = 'update'
                          AND field IN ({placeholders})
                          AND id > ?
                        LIMIT 1
                        """,
                        (*subjects, *_SUBSTANTIVE_FIELDS, watermark),
                    ).fetchone()
                    is not None
                )
            digest = None if edited_after else node_judged_hash(conn, int(node_id))
            conn.execute(
                "UPDATE product_judgments SET judged_hash = ? WHERE rowid = ?",
                (digest, row[0]),
            )
    if unwatermarked:
        _LOGGER.warning("%d judgment(s) had no change_log watermark", unwatermarked)


def _build_v3_with_every_case(project_root: Path) -> None:
    """The step's v3 fixture — edited after, untouched, edited through a
    dependency, two critics, an open round, a deleted prenode — and five
    more: a judgment with no watermark; two judge rows in one second with an
    edit between them; an annotation's update of ``content`` after the
    verdict, a row of another operation on a substantive field name; an
    ``update`` of a field that is not substantive after the verdict; and two
    substantive edits round one verdict, one before it and one after."""
    _build_v3(project_root)
    conn = _connect(project_root)
    _node(conn, "draft:UNWATERMARKED", node_id=11, target_id="target-done", revision=0)
    _node(conn, "draft:SAME_SECOND", node_id=12, target_id="target-done", revision=0)
    _node(conn, "draft:ANNOTATED", node_id=13, target_id="target-done", revision=0)
    _judgment(conn, judgment_id="j-unwatermarked", node_id=11, handle="draft:UNWATERMARKED",
              critic="calculator-critic", created_at=NOW, report_id="report-1", target_id="target-done")
    _judgment(conn, judgment_id="j-same-second", node_id=12, handle="draft:SAME_SECOND",
              critic="calculator-critic", created_at=LATER, report_id="report-1", target_id="target-done")
    _change(conn, uid="cl-same-1", node_id=12, label="draft:SAME_SECOND",
            operation="judge_prenode", created_at=LATER, field="verdict")
    _change(conn, uid="cl-same-edit", node_id=12, label="draft:SAME_SECOND",
            operation="update", created_at=LATER, field="content")
    _change(conn, uid="cl-same-2", node_id=12, label="draft:SAME_SECOND",
            operation="judge_prenode", created_at=LATER, field="verdict")
    _judgment(conn, judgment_id="j-annotated", node_id=13, handle="draft:ANNOTATED",
              critic="calculator-critic", created_at=NOW, report_id="report-1", target_id="target-done")
    _change(conn, uid="cl-annotated", node_id=13, label="draft:ANNOTATED",
            operation="judge_prenode", created_at=NOW, field="verdict")
    _change(conn, uid="cl-annotation", node_id=13, label="draft:ANNOTATED",
            operation="update_annotation", created_at=LATER, field="content")
    _node(conn, "draft:UNSUBSTANTIVE", node_id=14, target_id="target-done", revision=0)
    _judgment(conn, judgment_id="j-unsubstantive", node_id=14, handle="draft:UNSUBSTANTIVE",
              critic="calculator-critic", created_at=NOW, report_id="report-1", target_id="target-done")
    _change(conn, uid="cl-unsubstantive", node_id=14, label="draft:UNSUBSTANTIVE",
            operation="judge_prenode", created_at=NOW, field="verdict")
    _change(conn, uid="cl-unsubstantive-edit", node_id=14, label="draft:UNSUBSTANTIVE",
            operation="update", created_at=LATER, field="tags")
    _node(conn, "draft:STRADDLED", node_id=15, target_id="target-done", revision=0)
    _change(conn, uid="cl-straddled-before", node_id=15, label="draft:STRADDLED",
            operation="update", created_at=EARLIER, field="content")
    _judgment(conn, judgment_id="j-straddled", node_id=15, handle="draft:STRADDLED",
              critic="calculator-critic", created_at=NOW, report_id="report-1", target_id="target-done")
    _change(conn, uid="cl-straddled", node_id=15, label="draft:STRADDLED",
            operation="judge_prenode", created_at=NOW, field="verdict")
    _change(conn, uid="cl-straddled-after", node_id=15, label="draft:STRADDLED",
            operation="update", created_at=LATER, field="description")
    conn.commit()
    conn.close()


def _build_v3_with_no_judgment(project_root: Path) -> None:
    (project_root / ".openphysics").mkdir(parents=True, exist_ok=True)
    (project_root / ".openphysics" / "config.json").write_text("{}", encoding="utf-8")
    conn = _connect(project_root)
    conn.executescript(V3_SCHEMA)
    _node(conn, "draft:UNJUDGED", node_id=1)
    _change(conn, uid="cl-edit", node_id=1, label="draft:UNJUDGED",
            operation="update", created_at=NOW, field="content")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()


def _change_log_reads(
    monkeypatch: pytest.MonkeyPatch, step: Callable[[sqlite3.Connection], None]
) -> list[str]:
    """Run ``step`` in the place of the backfill and gather every statement it
    makes that reads ``change_log``."""
    reads: list[str] = []

    def traced(conn: sqlite3.Connection) -> None:
        conn.set_trace_callback(
            lambda sql: reads.append(sql)
            if "change_log" in sql and sql.lstrip().upper().startswith("SELECT")
            else None
        )
        try:
            step(conn)
        finally:
            conn.set_trace_callback(None)

    monkeypatch.setattr(migrations, "_backfill_judged_hashes", traced)
    return reads


def test_every_judgment_is_bound_as_the_unfixed_backfill_bound_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the two answer alike before and after the change. A read that
    drops the ``update`` test, and counts the annotation's row, fails it; so
    does one that drops the test of the field, and counts the ``tags`` edit,
    and one that takes a node's earliest edit for its newest."""
    fixed, unfixed = tmp_path / "fixed", tmp_path / "unfixed"
    _build_v3_with_every_case(fixed)
    _build_v3_with_every_case(unfixed)
    for root in (fixed, unfixed):
        conn = _connect(root)
        conn.execute("DELETE FROM nodes WHERE node_id = 7")
        conn.commit()
        conn.close()

    ensure_project(fixed)
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "_backfill_judged_hashes", _unfixed_backfill_judged_hashes)
        ensure_project(unfixed)

    expected = _hashes(unfixed)
    assert _hashes(fixed) == expected
    # The fixture does what it is for.
    assert expected["j-unwatermarked"] is not None
    assert expected["j-same-second"] is None
    assert expected["j-annotated"] is not None
    assert expected["j-unsubstantive"] is not None
    assert expected["j-straddled"] is None
    assert expected["j-edited"] is None and expected["j-clean"] is not None


@pytest.mark.parametrize(
    ("build", "statements"),
    [(_build_v3_with_every_case, 2), (_build_v3_with_no_judgment, 0)],
    ids=["judgments to fill", "no judgment"],
)
def test_the_backfill_reads_the_change_log_in_two_statements_however_many_judgments(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[Path], None],
    statements: int,
) -> None:
    """Fails where the backfill asks ``change_log`` once or twice for each
    judgment it binds."""
    build(project_root)
    reads = _change_log_reads(monkeypatch, migrations._backfill_judged_hashes)

    ensure_project(project_root)

    assert len(reads) == statements, reads


def test_the_upgrade_records_both_judgment_warnings_in_the_project_log(
    project_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from openphysics.logging import read_log_records

    _build_v3_with_every_case(project_root)
    with closing(_connect(project_root)) as conn, conn:
        conn.execute(
            "UPDATE prenode_judgments SET target_id = 'target-live' "
            "WHERE judgment_id = 'j-unwatermarked'"
        )
    store = ensure_project(project_root)

    warnings = {row["event"]: row for row in read_log_records(store.paths)
                if row["component"] == "migration" and row["level"] == "warning"}
    assert "schema_migration_optimistic_judgments" in warnings, caplog.text
    optimistic = warnings["schema_migration_optimistic_judgments"]
    assert optimistic["context"]["count"] == 1
    assert warnings["schema_migration_foreign_target_judgment"]["context"] == {
        "judgment_id": "j-unwatermarked", "judged_target": "target-live",
        "node_target": "target-done",
    }


def test_a_rolled_back_upgrade_does_not_log_judgment_decisions(project_root: Path) -> None:
    from openphysics.logging import read_log_records
    from openphysics.project import ProjectPaths

    _build_v3_with_every_case(project_root)
    with closing(_connect(project_root)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("UPDATE prenode_judgments SET target_id = 'target-live' WHERE judgment_id = 'j-unwatermarked'")
        conn.execute("UPDATE communications SET brief_id = 'absent-brief' WHERE id = 'report-1'")

    with pytest.raises(RuntimeError, match="foreign keys unmet"):
        ensure_project(project_root)

    with closing(_connect(project_root)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert not [row for row in read_log_records(ProjectPaths(project_root)) if row["component"] == "migration"]
