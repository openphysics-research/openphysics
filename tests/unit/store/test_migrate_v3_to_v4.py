"""The v3 → v4 upgrade: the judgment ledger widens, every row is bound, and the
sharing schema reaches the tables v3 already had.

A v3 database is built from the frozen v3 ``SCHEMA_SQL`` (``fixtures/schema_v3.sql``,
taken from the released baseline), stamped ``user_version = 3``, populated, and
then opened through ``ensure_project`` — never through the migrator standalone —
because the bootstrap-first order is exactly what the step has to survive:
``ensure_project`` runs the v4 DDL first, so an empty ``product_judgments`` and
its indexes already exist when the rename runs, and an index over a column the
step adds is created only after it.

What is pinned for the judgment ledger: the table is renamed **in place**, so
``rowid`` — the derivation's tiebreak — is preserved; every judgment is bound per
``(node_id, critic_role_set)``, so a critic whose last look predates an edit
lapses even when a later critic judged the edited content; a round still open at
migration time is bound on its own account; and the Stage watermark is stamped
from the ``change_log`` rather than from the rule being retired.

What is pinned for the sharing schema (``data-model.md`` § Schema Version): the
migrated database's physical schema is a fresh one's — tables, columns,
indexes, foreign keys, CHECKs, collations and ``AUTOINCREMENT``; every node and
Stage belongs to a Goal under ruling H5, a verdict naming no loop follows its
bound prenode, and a Stage names each product once, each decision a
``bind_target`` change row; the travel identities are minted and references
stored by identity; each prenode verdict records the Stage its handle names, and
a verdict whose Stage is gone records none; the hashes are the live
derivation's, taken over uids; the rebuilt tables keep their rows' ``rowid``s
and their high-water marks; and a second run changes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.store.migration import SCHEMA_VERSION
from openphysics.store.product_judgments import node_judged_hash, node_unchained_hash


V3_SCHEMA = (Path(__file__).parent / "fixtures" / "schema_v3.sql").read_text(
    encoding="utf-8"
)

NOW = "2026-09-01T10:00:00Z"
LATER = "2026-09-01T11:00:00Z"


def _connect(project_root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(project_root / ".openphysics" / "graph.db")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _uid(node_id: int) -> str:
    """The travel identity v3 minted for a node: ``node-<hex:16>``."""
    return f"node-{node_id:016x}"


def _node(conn, label, *, node_id, target_id=None, revision=None, status="prenode"):
    conn.execute(
        """
        INSERT INTO nodes (
            node_id, uid, label, description, content, status, created_at,
            created_by, updated_at, status_changed_at, status_changed_by,
            paper_references, target_id, revision
        ) VALUES (?, ?, ?, 'd', 'c', ?, ?, 'agent', ?, ?, 'agent', '[]', ?, ?)
        """,
        (node_id, _uid(node_id), label, status, NOW, NOW, NOW, target_id, revision),
    )
    if label.startswith("draft:"):
        conn.execute(
            """
            INSERT INTO draft_handles (
                draft_handle, origin_node_id, resolution_state, description,
                declared_dependencies, created_at
            ) VALUES (?, ?, 'open', 'd', '[]', ?)
            """,
            (label, node_id, NOW),
        )


def _judgment(conn, *, judgment_id, node_id, handle, critic, created_at,
              report_id=None, verdict="NOISSUE", target_id=None, revision=0):
    conn.execute(
        """
        INSERT INTO prenode_judgments (
            judgment_id, node_id, draft_handle_snapshot, node_label_snapshot,
            round, target_id, revision, report_id, critic_role_set, verdict,
            feedback, created_at
        ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'f', ?)
        """,
        (judgment_id, node_id, handle, handle, target_id, revision, report_id,
         critic, verdict, created_at),
    )


def _change(conn, *, uid, node_id, label, operation, created_at, field=None):
    conn.execute(
        """
        INSERT INTO change_log (
            uid, node_id, node_label_snapshot, target_kind, target_id,
            target_label_snapshot, operation, actor, field, created_at
        ) VALUES (?, ?, ?, 'node', ?, ?, ?, 'agent', ?, ?)
        """,
        (uid, node_id, label, str(node_id), label, operation, field, created_at),
    )


def _target(conn, *, target_id, label, state):
    conn.execute(
        """
        INSERT INTO targets (
            id, label, label_key, state, revision, created_at, last_modified_at
        ) VALUES (?, ?, ?, ?, 0, ?, ?)
        """,
        (target_id, label, label.lower(), state, NOW, NOW),
    )


def _report(conn, *, comm_id, target_id, role_set):
    conn.execute(
        """
        INSERT INTO communications (
            id, kind, target_id, revision, round, role_set, payload_json,
            created_at
        ) VALUES (?, 'report', ?, 0, 1, ?, '{}', ?)
        """,
        (comm_id, target_id, role_set, NOW),
    )


def _build_v3(project_root: Path) -> None:
    """A populated v3 database, stamped v3, carrying every case the step meets."""
    (project_root / ".openphysics").mkdir(parents=True, exist_ok=True)
    (project_root / ".openphysics" / "config.json").write_text("{}", encoding="utf-8")
    conn = _connect(project_root)
    conn.executescript(V3_SCHEMA)

    _target(conn, target_id="target-done", label="Completed loop", state="completed")
    _target(conn, target_id="target-live", label="Inflight loop", state="inflight")

    # 1. Untouched since its verdict -> hashed.
    _node(conn, "draft:CLEAN", node_id=1, target_id="target-done", revision=0)
    # 2. Edited after its verdict -> lapsed.
    _node(conn, "draft:EDITED", node_id=2, target_id="target-done", revision=0)
    # 3. Judged by two critics with an edit between them.
    _node(conn, "draft:TWO_CRITICS", node_id=3, target_id="target-done", revision=0)
    # 4. A dependent whose dependency was edited after its verdict.
    _node(conn, "draft:DEPENDENT", node_id=4, target_id="target-done", revision=0)
    _node(conn, "draft:UPSTREAM", node_id=5, target_id="target-done", revision=0)
    conn.execute(
        "INSERT INTO dependencies (node_id, depends_on_node_id) VALUES (4, 5)"
    )
    # 5. A critic round still open at migration time, over a closed row.
    _node(conn, "draft:MID_ROUND", node_id=6, target_id="target-live", revision=0)
    # 6. A judgment whose node row is gone (ON DELETE SET NULL).
    _node(conn, "draft:DELETED", node_id=7, target_id="target-done", revision=0)

    _report(conn, comm_id="report-1", target_id="target-done", role_set="calculator-critic")
    _report(conn, comm_id="report-2", target_id="target-done", role_set="coder-critic")
    _report(conn, comm_id="report-3", target_id="target-live", role_set="calculator-critic")

    # The judgments and the edits, inserted in the order they happened: the
    # backfill orders a verdict against an edit by ``change_log`` insertion, which
    # is the only record a v3 database keeps of that sequence.
    judged = [
        ("j-clean", 1, "draft:CLEAN", "calculator-critic", NOW, "report-1", "target-done"),
        ("j-edited", 2, "draft:EDITED", "calculator-critic", NOW, "report-1", "target-done"),
        ("j-early", 3, "draft:TWO_CRITICS", "calculator-critic", NOW, "report-1", "target-done"),
        ("j-late", 3, "draft:TWO_CRITICS", "coder-critic", LATER, "report-2", "target-done"),
        ("j-dependent", 4, "draft:DEPENDENT", "calculator-critic", NOW, "report-1", "target-done"),
        ("j-closed-under", 6, "draft:MID_ROUND", "calculator-critic", NOW, "report-3", "target-live"),
        ("j-open", 6, "draft:MID_ROUND", "calculator-critic", LATER, None, "target-live"),
        ("j-gone", 7, "draft:DELETED", "calculator-critic", NOW, "report-1", "target-done"),
    ]
    by_id = {row[0]: row for row in judged}

    def _cast(judgment_id: str) -> None:
        judgment_id, node_id, handle, critic, created_at, report_id, target_id = by_id[
            judgment_id
        ]
        _judgment(
            conn, judgment_id=judgment_id, node_id=node_id, handle=handle,
            critic=critic, created_at=created_at, report_id=report_id,
            target_id=target_id,
        )
        _change(
            conn, uid=f"cl-{judgment_id}", node_id=node_id, label=handle,
            operation="judge_prenode", created_at=created_at, field="verdict",
        )

    def _edit(node_id: int, label: str, created_at: str) -> None:
        _change(conn, uid=f"cl-edit-{node_id}", node_id=node_id, label=label,
                operation="update", created_at=created_at, field="content")

    _cast("j-clean")
    _cast("j-gone")
    _cast("j-edited")
    _edit(2, "draft:EDITED", LATER)          # after its only verdict -> lapsed
    _cast("j-early")
    _edit(3, "draft:TWO_CRITICS", NOW)       # between the two critics
    _cast("j-late")                          # judged the edited content -> stands
    _cast("j-dependent")
    _edit(5, "draft:UPSTREAM", LATER)        # a direct dependency, after the verdict
    _cast("j-closed-under")
    _cast("j-open")                          # the round still open at migration time

    # The husk and its two resolution products: one the change_log rule calls
    # moved, one it does not.
    _node(conn, "draft:HUSK", node_id=8, status="prenode")
    conn.execute(
        "UPDATE draft_handles SET resolution_state = 'resolved', resolved_at = ? "
        "WHERE draft_handle = 'draft:HUSK'",
        (NOW,),
    )
    _node(conn, "STILL_TRUE", node_id=9, status="provisional")
    _node(conn, "MOVED_ON", node_id=10, status="provisional")
    for order, (node_id, label) in enumerate(((9, "STILL_TRUE"), (10, "MOVED_ON"))):
        conn.execute(
            "INSERT INTO draft_resolution_targets ("
            "  draft_handle, resolved_node_id, resolved_label_snapshot, sort_order"
            ") VALUES ('draft:HUSK', ?, ?, ?)",
            (node_id, label, order),
        )
    _change(conn, uid="cl-edit-10", node_id=10, label="MOVED_ON",
            operation="update", created_at=LATER, field="content")

    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()


def _rowids(project_root: Path, table: str) -> dict[str, int]:
    conn = _connect(project_root)
    try:
        return {
            row["judgment_id"]: row["rowid"]
            for row in conn.execute(f"SELECT rowid, judgment_id FROM {table}")
        }
    finally:
        conn.close()


def _hashes(project_root: Path) -> dict[str, str | None]:
    conn = _connect(project_root)
    try:
        return {
            row["judgment_id"]: row["judged_hash"]
            for row in conn.execute(
                "SELECT judgment_id, judged_hash FROM product_judgments"
            )
        }
    finally:
        conn.close()


def test_the_upgrade_renames_in_place_and_binds_every_row(project_root: Path) -> None:
    _build_v3(project_root)
    before = _rowids(project_root, "prenode_judgments")
    conn = _connect(project_root)
    conn.execute("DELETE FROM nodes WHERE node_id = 7")  # FK nulls j-gone's node_id
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    with store._connect() as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prenode_judgments'"
        ).fetchone() is None
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(product_judgments)")
        }
    assert {"product_kind", "product_ref", "judged_hash"} <= columns
    assert "draft_handle_snapshot" not in columns

    # Renamed, never rebuilt: the derivation's tiebreak is the rowid.
    assert _rowids(project_root, "product_judgments") == before

    hashes = _hashes(project_root)
    with store._connect() as conn:
        expected = {node_id: node_judged_hash(conn, node_id) for node_id in (1, 3, 6)}

    # Untouched since its verdict: bound to the prenode's current hash.
    assert hashes["j-clean"] == expected[1]
    # Edited after the verdict: lapsed.
    assert hashes["j-edited"] is None
    # Two critics, an edit between them: the earlier lapses, the later stands.
    assert hashes["j-early"] is None
    assert hashes["j-late"] == expected[3]
    # A direct dependency edited after the verdict lapses the dependent.
    assert hashes["j-dependent"] is None
    # The node row is gone, so no hash can be established.
    assert hashes["j-gone"] is None
    # A round open at migration time is bound on its own account, with the
    # closed row beneath it read as the pair's latest closed row.
    assert hashes["j-open"] == expected[6]
    assert hashes["j-closed-under"] == expected[6]

    # Every prenode row keeps its kind and its ref.
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT product_kind, product_ref FROM product_judgments"
        ).fetchall()
    assert {row["product_kind"] for row in rows} == {"prenode"}
    assert "draft:CLEAN" in {row["product_ref"] for row in rows}


def test_the_upgrade_stamps_the_stage_watermark_per_the_change_log(
    project_root: Path,
) -> None:
    """The retiring rule fires on a verification; the upgrade reads the same
    question off the ``change_log`` instead, so a Stage flagged for a
    verification alone comes back clean."""
    _build_v3(project_root)
    store = ensure_project(project_root)

    with store._connect() as conn:
        rows = {
            row["resolved_label_snapshot"]: row["resolved_hash"]
            for row in conn.execute(
                "SELECT resolved_label_snapshot, resolved_hash "
                "FROM draft_resolution_targets"
            )
        }
        unmoved = node_unchained_hash(conn, 9)
    assert rows["STILL_TRUE"] == unmoved
    assert rows["MOVED_ON"] is None

    # The v4 hash snapshots retain their historical meaning. The subsequent v5
    # content-dirty migration begins fresh, independently of those snapshots.
    assert store.stage_staleness()["draft:HUSK"] == {
        "stale": False, "stale_products": [],
    }


def test_the_lapses_surface_on_a_completed_target_and_not_an_inflight_one(
    project_root: Path,
) -> None:
    """No table records the upgrade's lapses: the attention derivation shows them
    live, for a target whose loop will not re-judge them on its own."""
    _build_v3(project_root)
    service = BackendService(project_root)
    service.initialize_project()

    items = {item["id"]: item for item in service.get_attention()["items"]}
    lapsed = [
        item for item in items.values() if item["type"] == "approvals_lapsed"
    ]
    assert len(lapsed) == 1
    item = lapsed[0]
    assert item["id"].startswith("approvals_lapsed:target-done:")
    assert item["tier"] == 4
    assert item["ackable"] is True
    assert item["deep_link"] == {"kind": "target", "target_id": "target-done"}
    # Every prenode of the completed target whose standing approval no longer
    # counts — and nothing from the inflight one, whose loop still holds the gate.
    # TWO_CRITICS is not among them: the earlier critic's approval lapsed, and
    # the later critic's, cast on the edited content, stands over it and counts.
    assert item["meta"]["refs"] == ["draft:DEPENDENT", "draft:EDITED"]
    assert "Resume" in item["body"]

    acked = service.ack_attention_item(item["id"])
    assert all(row["id"] != item["id"] for row in acked["items"])


def test_the_kind_check_is_the_same_in_fresh_ddl_and_in_the_migrator(
    project_root: Path,
) -> None:
    """SQLite cannot widen a CHECK after creation, so the fresh schema and the
    migrator's frozen literal have to name the same kinds or a migrated database
    refuses a row a fresh one accepts."""
    import inspect

    from openphysics.store import migrations
    from openphysics.store.migration import SCHEMA_SQL
    from openphysics.vocab import PRODUCT_KIND

    kinds = ", ".join(f"'{member}'" for member in PRODUCT_KIND.members)
    assert f"CHECK (product_kind IN ({kinds}))" in SCHEMA_SQL
    frozen = inspect.getsource(migrations.migrate_v3_to_v4)
    literal = ",".join(f"'{member}'" for member in PRODUCT_KIND.members)
    assert f"CHECK(product_kind IN ({literal}))" in frozen


def test_a_fresh_v4_and_a_migrated_v3_both_accept_a_target_completion_row(
    project_root: Path, tmp_path: Path
) -> None:
    """The kind widened in place in the unreleased v4, so both paths to a v4
    database carry the same constraint."""
    _build_v3(project_root)
    migrated = ensure_project(project_root)

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)

    for store in (migrated, fresh):
        with store._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO product_judgments (
                    judgment_id, product_kind, product_ref, node_id,
                    node_label_snapshot, judged_hash, round, target_id, revision,
                    brief_id, report_id, critic_role_set, verdict, suggested_diff,
                    feedback, created_at
                ) VALUES ('j-tc', 'target_completion', 'target-x', NULL, 'Some target',
                          'abc', 0, NULL, 0, NULL, NULL, 'writer-critic', 'NOISSUE',
                          NULL, 'f', ?)
                """,
                (NOW,),
            )
        with store._connect() as conn:
            assert conn.execute(
                "SELECT product_kind FROM product_judgments WHERE judgment_id = 'j-tc'"
            ).fetchone()["product_kind"] == "target_completion"


def _judgment_indexes(store) -> set[str]:
    with store._connect() as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'product_judgments' "
                "AND name NOT LIKE 'sqlite_autoindex_%'"
            )
        }


_EXPECTED_INDEXES = {
    "idx_product_judgments_node",
    "idx_product_judgments_report",
    "idx_product_judgments_round",
    "idx_product_judgments_brief",
    "idx_product_judgments_created",
}


def test_a_migrated_database_carries_one_index_family(project_root: Path) -> None:
    """The rename carries the v3 index names along and the next bootstrap adds
    the v4 ones, so the migrator drops the old five and creates the new five on
    the same columns. Idempotent: a second ``ensure_project`` changes nothing."""
    _build_v3(project_root)
    store = ensure_project(project_root)
    assert _judgment_indexes(store) == _EXPECTED_INDEXES

    store = ensure_project(project_root)
    assert _judgment_indexes(store) == _EXPECTED_INDEXES


def test_a_fresh_v4_database_carries_the_same_one_family(tmp_path: Path) -> None:
    """The rename step returns early where there is nothing to rename, so a
    database this checkout created is untouched by it."""
    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    assert _judgment_indexes(ensure_project(fresh_root)) == _EXPECTED_INDEXES


# --- the sharing schema on the v3 tables ----------------------------------
#
# The same frozen v3 database, carrying what the sharing schema changed: nodes
# and a Stage with no Goal, a product of a Goal's Stage that carries none, a
# null revision, a deleted product, a dependency chain under a verdict, a
# proposal, cluster membership and Goal dependencies written in names, and an
# AUTOINCREMENT high-water mark above the live rows.


def _extend_v3(project_root: Path) -> None:
    conn = _connect(project_root)
    conn.execute(
        """
        INSERT INTO targets (
            id, label, label_key, state, revision, created_at, last_modified_at
        ) VALUES ('target-later', 'Later loop', 'later loop', 'inflight', 2, ?, ?)
        """,
        (NOW, NOW),
    )
    # A Stage of a Goal whose product carries no Goal, and one whose product
    # was deleted.
    _node(conn, "draft:CURATED", node_id=11, target_id="target-later", revision=2)
    conn.execute(
        "UPDATE draft_handles SET resolution_state = 'resolved', resolved_at = ? "
        "WHERE draft_handle = 'draft:CURATED'",
        (NOW,),
    )
    _node(conn, "LEMMA", node_id=12, status="provisional")
    conn.executemany(
        "INSERT INTO draft_resolution_targets ("
        "  draft_handle, resolved_node_id, resolved_label_snapshot, sort_order"
        ") VALUES ('draft:CURATED', ?, ?, ?)",
        [(12, "LEMMA", 0), (None, "GONE_PRODUCT", 1)],
    )
    # A node with a Goal and no revision.
    _node(conn, "NO_REVISION", node_id=16, target_id="target-later", status="provisional")
    # A dependency chain, TOP -> MIDDLE -> BASE, with a closed verdict on TOP.
    _node(conn, "BASE", node_id=13, status="provisional")
    _node(conn, "MIDDLE", node_id=14, target_id="target-done", revision=0, status="provisional")
    _node(conn, "draft:TOP", node_id=15, target_id="target-done", revision=0)
    conn.executemany(
        "INSERT INTO dependencies (node_id, depends_on_node_id) VALUES (?, ?)",
        [(14, 13), (15, 14)],
    )
    _judgment(
        conn, judgment_id="j-top", node_id=15, handle="draft:TOP",
        critic="calculator-critic", created_at=NOW, report_id="report-1",
        target_id="target-done",
    )
    _change(
        conn, uid="cl-j-top", node_id=15, label="draft:TOP",
        operation="judge_prenode", created_at=NOW, field="verdict",
    )
    conn.execute(
        """
        INSERT INTO node_edit_proposals (
            subject_node_id, subject_label_snapshot, content, base_hash,
            rationale, proposer, created_at
        ) VALUES (13, 'BASE', 'B, revised', 'digest', 'a sharper base', 'agent', ?)
        """,
        (NOW,),
    )
    conn.execute(
        "INSERT INTO cluster_graphs (cluster_graph_id, label, created_at, updated_at) "
        "VALUES ('cluster_graph:default', 'Default', ?, ?)",
        (NOW, NOW),
    )
    conn.executemany(
        """
        INSERT INTO cluster_nodes (
            cluster_id, cluster_graph_id, label, member_ids, created_at, updated_at
        ) VALUES (?, 'cluster_graph:default', ?, ?, ?, ?)
        """,
        [
            ("cluster:inner", "Inner", '["BASE"]', NOW, NOW),
            ("cluster:outer", "Outer", '["MIDDLE", "cluster:inner", "NO_SUCH_NODE"]', NOW, NOW),
        ],
    )
    conn.execute(
        "UPDATE targets SET dependencies = ?, pending_edit = ? WHERE id = 'target-live'",
        (
            '["Completed loop"]',
            '{"actor": "agent", "fields": {"dependencies": ["completed  LOOP"]}, '
            '"proposed_at": "2026-09-01T10:00:00Z"}',
        ),
    )
    _node(conn, "TRANSIENT", node_id=99, status="provisional")
    conn.execute("DELETE FROM nodes WHERE node_id = 99")
    conn.commit()
    conn.close()


def _migrated(project_root: Path):
    _build_v3(project_root)
    _extend_v3(project_root)
    return ensure_project(project_root)


def _checks(sql: str) -> list[str]:
    """Every CHECK expression of a table's DDL, whitespace removed."""
    import re

    sql = re.sub(r"--[^\n]*", "", sql)
    found = []
    for match in re.finditer(r"CHECK\s*\(", sql, re.IGNORECASE):
        index, depth = match.end(), 1
        while depth:
            depth += {"(": 1, ")": -1}.get(sql[index], 0)
            index += 1
        found.append(re.sub(r"\s+", "", sql[match.end() : index - 1]))
    return sorted(found)


def _normalized_sql(sql: str | None) -> str:
    """A statement with its comments, whitespace and identifier quotes removed."""
    import re

    return re.sub(r"\s+", "", re.sub(r"--[^\n]*", "", sql or "")).replace('"', "")


def _clauses(sql: str | None) -> list[str]:
    """A ``CREATE TABLE``'s column and constraint clauses, sorted: its whole
    declaration — collations and ``AUTOINCREMENT`` included — with column order
    aside."""
    text = _normalized_sql(sql)
    body = text[text.index("(") + 1 : text.rindex(")")]
    clauses, depth, start = [], 0, 0
    for index, character in enumerate(body):
        depth += {"(": 1, ")": -1}.get(character, 0)
        if character == "," and depth == 0:
            clauses.append(body[start:index])
            start = index + 1
    clauses.append(body[start:])
    return sorted(clauses)


def _physical_schema(store) -> dict:
    """Tables, columns, indexes, foreign keys, CHECKs, collations and
    ``AUTOINCREMENT``; column order aside."""
    with store._connect(check_install_marker=False) as conn:
        schema: dict = {"user_version": conn.execute("PRAGMA user_version").fetchone()[0]}
        schema["index_sql"] = {
            name: _normalized_sql(sql)
            for name, sql in conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'index' AND sql IS NOT NULL"
            )
        }
        for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall():
            schema[name] = {
                "declaration": _clauses(sql),
                "columns": {
                    row[1]: (str(row[2]).upper(), row[3], row[4], row[5])
                    for row in conn.execute(f"PRAGMA table_info({name})")
                },
                "indexes": {
                    row[1]: (
                        row[2],
                        row[3],
                        row[4],
                        tuple(
                            (column[2], column[4], column[3])
                            for column in conn.execute(f"PRAGMA index_xinfo('{row[1]}')")
                            if column[5]
                        ),
                    )
                    for row in conn.execute(f"PRAGMA index_list({name})")
                },
                "foreign_keys": sorted(
                    tuple(row[2:7])
                    for row in conn.execute(f"PRAGMA foreign_key_list({name})")
                ),
                "checks": _checks(sql),
            }
    return schema


def _fresh(tmp_path: Path):
    root = tmp_path / "fresh"
    root.mkdir()
    (root / ".git").mkdir()
    return ensure_project(root)


def test_a_migrated_v3_database_has_a_fresh_databases_physical_schema(
    project_root: Path, tmp_path: Path
) -> None:
    store = _migrated(project_root)
    migrated = _physical_schema(store)
    fresh = _physical_schema(_fresh(tmp_path))
    assert sorted(migrated) == sorted(fresh)
    for name in fresh:
        assert migrated[name] == fresh[name], name
    # Every high-water mark the migrated database keeps is an AUTOINCREMENT
    # table's, and the rebuilt ones kept theirs.
    autoincrement = {
        name
        for name, entry in fresh.items()
        if isinstance(entry, dict)
        and any("AUTOINCREMENT" in clause for clause in entry.get("declaration", ()))
    }
    with store._connect() as conn:
        sequences = {row[0] for row in conn.execute("SELECT name FROM sqlite_sequence")}
    assert {"nodes", "node_edit_proposals", "change_log"} <= sequences <= autoincrement


def _goal_of(conn, label: str) -> tuple[str, int]:
    row = conn.execute(
        "SELECT target_id, revision FROM nodes WHERE label = ?", (label,)
    ).fetchone()
    return row["target_id"], row["revision"]


def test_every_node_and_stage_belongs_to_a_goal_after_the_upgrade(
    project_root: Path,
) -> None:
    """H5: a Stage takes its prenode's Goal and revision; a node without a Goal
    takes its Stage's; everything else is bound to one draft Goal the step
    creates at revision 0; a null revision becomes the Goal's; and every
    binding is one change row."""
    from openphysics.store import migrations

    store = _migrated(project_root)
    with store._connect() as conn:
        created = conn.execute(
            "SELECT id, label, state, revision FROM targets "
            "WHERE id NOT IN ('target-done', 'target-live', 'target-later')"
        ).fetchall()
        assert len(created) == 1
        unbound = created[0]["id"]
        assert created[0]["label"] == migrations._UNBOUND_GOAL_LABEL
        assert (created[0]["state"], created[0]["revision"]) == ("draft", 0)

        for label in ("draft:HUSK", "STILL_TRUE", "MOVED_ON", "BASE"):
            assert _goal_of(conn, label) == (unbound, 0), label
        assert _goal_of(conn, "LEMMA") == ("target-later", 2)
        assert _goal_of(conn, "NO_REVISION") == ("target-later", 2)
        assert _goal_of(conn, "draft:TOP") == ("target-done", 0)

        stages = {
            row["draft_handle"]: (row["target_id"], row["revision"])
            for row in conn.execute(
                "SELECT draft_handle, target_id, revision FROM draft_handles"
            )
        }
        assert stages["draft:HUSK"] == (unbound, 0)
        assert stages["draft:CURATED"] == ("target-later", 2)
        assert stages["draft:MID_ROUND"] == ("target-live", 0)
        assert stages["draft:CLEAN"] == ("target-done", 0)

        bindings = conn.execute(
            "SELECT target_kind, target_id, node_id, node_label_snapshot, field, "
            "new_value, actor FROM change_log WHERE operation = 'bind_target' "
            "ORDER BY id"
        ).fetchall()
    by_subject = {
        row["node_label_snapshot"]: dict(row)
        for row in bindings
        if row["target_kind"] == "node"
    }
    assert len(by_subject) == 5 and len(bindings) == 6
    assert {row["actor"] for row in bindings} == {"system"}
    for label, goal in (
        ("draft:HUSK", unbound),
        ("STILL_TRUE", unbound),
        ("MOVED_ON", unbound),
        ("BASE", unbound),
        ("LEMMA", "target-later"),
    ):
        row = by_subject[label]
        assert (row["target_kind"], row["field"], row["new_value"]) == (
            "node", "target_id", goal
        ), label
    stage_rows = [row for row in bindings if row["target_kind"] == "target"]
    assert [dict(row) for row in stage_rows] == [
        {
            "target_kind": "target",
            "target_id": unbound,
            "node_id": 8,
            "node_label_snapshot": "draft:HUSK",
            "field": "stage",
            "new_value": "draft:HUSK",
            "actor": "system",
        }
    ]


def test_the_upgrade_mints_identities_and_stores_references_by_identity(
    project_root: Path,
) -> None:
    store = _migrated(project_root)
    with store._connect() as conn:
        for table, prefix in (
            ("draft_handles", "stage-"),
            ("cluster_graphs", "cg-"),
            ("cluster_nodes", "cl-"),
            ("node_edit_proposals", "prop-"),
        ):
            uids = [row[0] for row in conn.execute(f"SELECT uid FROM {table}")]
            assert uids and all(uid.startswith(prefix) for uid in uids), table
            assert len(set(uids)) == len(uids), table
        products = {
            row["resolved_label_snapshot"]: row["resolved_node_uid"]
            for row in conn.execute(
                "SELECT resolved_label_snapshot, resolved_node_uid "
                "FROM draft_resolution_targets"
            )
        }
        node_uids = {row[0] for row in conn.execute("SELECT uid FROM nodes")}
        clusters = {
            row["cluster_id"]: (row["uid"], json.loads(row["member_ids"]))
            for row in conn.execute("SELECT cluster_id, uid, member_ids FROM cluster_nodes")
        }
        live = conn.execute(
            "SELECT dependencies, pending_edit FROM targets WHERE id = 'target-live'"
        ).fetchone()
    assert products["LEMMA"] == _uid(12)
    assert products["STILL_TRUE"] == _uid(9)
    # The deleted product's uid is unrecoverable: a fresh node uid, naming no node.
    assert products["GONE_PRODUCT"].startswith("node-")
    assert products["GONE_PRODUCT"] not in node_uids

    assert clusters["cluster:inner"][1] == [_uid(13)]
    assert clusters["cluster:outer"][1] == [
        _uid(14), clusters["cluster:inner"][0], "NO_SUCH_NODE"
    ]
    assert store.get_cluster_node("cluster:outer")["member_ids"] == [
        "MIDDLE", "cluster:inner", "NO_SUCH_NODE"
    ]
    assert json.loads(live["dependencies"]) == ["target-done"]
    assert json.loads(live["pending_edit"])["fields"]["dependencies"] == ["target-done"]
    assert store.target_get("target-live")["dependencies"] == ["Completed loop"]


def test_the_upgraded_hashes_are_the_live_derivations(project_root: Path) -> None:
    """Computed after the uids exist: the verdict on the head of a dependency
    chain carries the prenode's live judged hash, taken over its dependencies'
    uids, and counts; a resolution row carries its product's live unchained hash."""
    from openphysics.store.product_judgments import Product

    store = _migrated(project_root)
    with store._connect() as conn:
        judged = conn.execute(
            "SELECT judged_hash FROM product_judgments WHERE judgment_id = 'j-top'"
        ).fetchone()["judged_hash"]
        resolved = conn.execute(
            "SELECT resolved_hash FROM draft_resolution_targets "
            "WHERE resolved_label_snapshot = 'LEMMA'"
        ).fetchone()["resolved_hash"]
        unchained = node_unchained_hash(conn, 12)
    assert judged is not None and judged == store.prenode_live_hash("draft:TOP")
    assert resolved is not None and resolved == unchained
    assert store.is_critic_approved(
        product=Product.prenode(node_id=15),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


def test_the_rebuilt_tables_keep_their_rows_rowids_and_high_water_mark(
    project_root: Path,
) -> None:
    _build_v3(project_root)
    _extend_v3(project_root)
    conn = _connect(project_root)
    before = {
        table: sorted(tuple(row) for row in conn.execute(f"SELECT rowid, {key} FROM {table}"))
        for table, key in (
            ("nodes", "label"),
            ("draft_handles", "draft_handle"),
            ("draft_resolution_targets", "resolved_label_snapshot"),
            ("node_edit_proposals", "subject_label_snapshot"),
            ("cluster_graphs", "cluster_graph_id"),
            ("cluster_nodes", "cluster_id"),
        )
    }
    conn.close()

    store = ensure_project(project_root)
    with store._connect() as conn:
        for table, rows in before.items():
            key = {
                "nodes": "label",
                "draft_handles": "draft_handle",
                "draft_resolution_targets": "resolved_label_snapshot",
                "node_edit_proposals": "subject_label_snapshot",
                "cluster_graphs": "cluster_graph_id",
                "cluster_nodes": "cluster_id",
            }[table]
            after = sorted(
                tuple(row) for row in conn.execute(f"SELECT rowid, {key} FROM {table}")
            )
            assert after == rows, table
        assert conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'nodes'"
        ).fetchone()[0] == 99
    # A node written after the upgrade never takes a deleted node's id.
    store.store_node(
        label="AFTER_UPGRADE", description="d", content="c", variables_introduced=[],
        variables_used=[], assumptions=[], target="Inflight loop", actor="human",
    )
    with store._connect() as conn:
        assert conn.execute(
            "SELECT node_id FROM nodes WHERE label = 'AFTER_UPGRADE'"
        ).fetchone()[0] == 100


def test_the_step_is_a_no_op_on_a_migrated_database(project_root: Path) -> None:
    from openphysics.store.migrations import apply_migrations

    store = _migrated(project_root)
    # Exercise this historical step on its own v4 result, before the v5
    # content-dirty migration. Re-running v3→v4 on a newer schema is not an
    # upgrade path and its frozen table rebuilds deliberately produce v4.
    with store._connect() as conn:
        conn.execute("ALTER TABLE draft_resolution_targets DROP COLUMN content_dirty")
        conn.execute("PRAGMA user_version = 4")
    schema = _physical_schema(store)

    def contents() -> dict:
        with store._connect(check_install_marker=False) as conn:
            return {
                table: sorted(repr(tuple(row)) for row in conn.execute(f"SELECT * FROM {table}"))
                for table in (
                    "targets", "nodes", "draft_handles", "draft_resolution_targets",
                    "node_edit_proposals", "cluster_graphs", "cluster_nodes",
                    "change_log", "product_judgments",
                )
            }

    rows = contents()
    with store._connect(check_install_marker=False) as conn:
        assert apply_migrations(conn, from_version=3, to_version=4) == [4]
    assert _physical_schema(store) == schema
    assert contents() == rows


def test_a_verdict_naming_no_loop_follows_its_bound_prenode(project_root: Path) -> None:
    """An untargeted prenode's closed-round verdict that names no loop takes the
    loop the step binds the prenode to, as the writer records a verdict that
    names none, so the approval keeps counting. A verdict naming another loop is
    left as written and stays lapsed."""
    from openphysics.store.product_judgments import Product

    _build_v3(project_root)
    conn = _connect(project_root)
    _node(conn, "draft:LOOPLESS", node_id=20)
    _node(conn, "draft:ELSEWHERE", node_id=21)
    for judgment_id, node_id, handle, target_id, revision in (
        ("j-loopless", 20, "draft:LOOPLESS", None, None),
        ("j-elsewhere", 21, "draft:ELSEWHERE", "target-done", 0),
    ):
        _judgment(
            conn, judgment_id=judgment_id, node_id=node_id, handle=handle,
            critic="calculator-critic", created_at=NOW, report_id="report-1",
            target_id=target_id, revision=revision,
        )
        _change(
            conn, uid=f"cl-{judgment_id}", node_id=node_id, label=handle,
            operation="judge_prenode", created_at=NOW, field="verdict",
        )
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    def approved(node_id: int) -> bool:
        return store.is_critic_approved(
            product=Product.prenode(node_id=node_id),
            critic_role_set="calculator-critic",
            verdict_threshold="WARNING",
        )

    with store._connect() as conn:
        pairs = {
            row["judgment_id"]: (row["target_id"], row["revision"])
            for row in conn.execute(
                "SELECT judgment_id, target_id, revision FROM product_judgments "
                "WHERE judgment_id IN ('j-loopless', 'j-elsewhere')"
            )
        }
        loopless_goal = _goal_of(conn, "draft:LOOPLESS")
        bindings = conn.execute(
            "SELECT node_id, new_value, actor FROM change_log "
            "WHERE operation = 'bind_target' AND field = 'judgment'"
        ).fetchall()
    assert pairs["j-loopless"] == loopless_goal
    assert pairs["j-elsewhere"] == ("target-done", 0)
    assert [tuple(row) for row in bindings] == [(20, "j-loopless", "system")]
    assert approved(20)
    assert not approved(21)


def _twice_curated(conn, *, handle: str, prenode: int, product: int, labels, current: str):
    """A Stage curated into one product under two labels, as the v3 writer
    leaves it.

    v3 keyed a resolution row on its label snapshot. Curating the Stage into
    ``labels[0]``, renaming the product to ``labels[1]``, curating the same Stage
    into it again and renaming it to ``current`` leaves two rows for one node,
    ``(labels[0], 0)`` then ``(labels[1], 1)`` — the rows the released writer
    (`2a42b5c5`) produces for that sequence, written here as it writes them.
    """
    _node(conn, handle, node_id=prenode, target_id="target-done", revision=0)
    conn.execute(
        "UPDATE draft_handles SET resolution_state = 'resolved', resolved_at = ? "
        "WHERE draft_handle = ?",
        (NOW, handle),
    )
    _node(conn, current, node_id=product, target_id="target-done", revision=0,
          status="provisional")
    conn.executemany(
        "INSERT INTO draft_resolution_targets ("
        "  draft_handle, resolved_node_id, resolved_label_snapshot, sort_order"
        ") VALUES (?, ?, ?, ?)",
        [(handle, product, labels[0], 0), (handle, product, labels[1], 1)],
    )


def test_a_stage_holding_one_product_under_two_labels_names_it_once(
    project_root: Path,
) -> None:
    """The row whose snapshot is the product's current label is kept, or where
    none is, the row with the highest ``rowid``; the kept row keeps its own
    ``sort_order`` and ``rowid``, each dropped row is one change row on the
    Stage's Goal, and the rebuild under ``UNIQUE (draft_handle,
    resolved_node_uid)`` then succeeds."""
    _build_v3(project_root)
    conn = _connect(project_root)
    # Renamed back: the current label is the earlier row's.
    _twice_curated(conn, handle="draft:BACK", prenode=30, product=31,
                   labels=("FIRST", "SECOND"), current="FIRST")
    # Renamed onward: no row carries the current label.
    _twice_curated(conn, handle="draft:ONWARD", prenode=32, product=33,
                   labels=("EARLIER", "LATER"), current="LATEST")
    before = {
        (row["draft_handle"], row["resolved_label_snapshot"]): row["rowid"]
        for row in conn.execute(
            "SELECT rowid, draft_handle, resolved_label_snapshot "
            "FROM draft_resolution_targets WHERE draft_handle IN ('draft:BACK', 'draft:ONWARD')"
        )
    }
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    with store._connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        kept = {
            row["draft_handle"]: tuple(row)[1:]
            for row in conn.execute(
                "SELECT draft_handle, rowid, resolved_label_snapshot, sort_order, "
                "resolved_node_uid, resolved_hash FROM draft_resolution_targets "
                "WHERE draft_handle IN ('draft:BACK', 'draft:ONWARD')"
            )
        }
        dropped = [
            dict(row)
            for row in conn.execute(
                "SELECT target_kind, target_id, node_id, node_label_snapshot, "
                "old_value, new_value, actor FROM change_log "
                "WHERE operation = 'bind_target' AND field = 'resolution' ORDER BY id"
            )
        ]
        unchained = {node: node_unchained_hash(conn, node) for node in (31, 33)}
    assert kept["draft:BACK"] == (
        before[("draft:BACK", "FIRST")], "FIRST", 0, _uid(31), unchained[31]
    )
    assert kept["draft:ONWARD"] == (
        before[("draft:ONWARD", "LATER")], "LATER", 1, _uid(33), unchained[33]
    )
    assert dropped == [
        {
            "target_kind": "target", "target_id": "target-done", "node_id": 30,
            "node_label_snapshot": "draft:BACK", "old_value": "SECOND",
            "new_value": "FIRST", "actor": "system",
        },
        {
            "target_kind": "target", "target_id": "target-done", "node_id": 32,
            "node_label_snapshot": "draft:ONWARD", "old_value": "EARLIER",
            "new_value": "LATER", "actor": "system",
        },
    ]
    assert store.stage_staleness()["draft:BACK"]["stale"] is False


def _goal(conn, *, target_id: str, label: str, revision: int) -> None:
    conn.execute(
        """
        INSERT INTO targets (
            id, label, label_key, state, revision, created_at, last_modified_at
        ) VALUES (?, ?, ?, 'inflight', ?, ?, ?)
        """,
        (target_id, label, label.lower(), revision, NOW, NOW),
    )


def test_each_binding_rule_takes_its_own_source(project_root: Path) -> None:
    """H5 as clarified with M1, on the cases that tell each source apart.

    A Stage takes its prenode's revision, not its Goal's current one. A node
    produced by several Stages takes the Goal of the earliest resolution row
    whose Stage has one, not a later one and not the created Goal. A verdict
    naming no loop is re-bound only on a prenode the step bound: one on a
    prenode that already had a Goal keeps its null pair, writes no binding row,
    and does not count."""
    from openphysics.store.product_judgments import Product

    _build_v3(project_root)
    conn = _connect(project_root)
    _goal(conn, target_id="g-five", label="Five", revision=5)
    _goal(conn, target_id="g-two", label="Two", revision=0)
    _goal(conn, target_id="g-three", label="Three", revision=0)
    # A prenode two revisions behind its Goal.
    _node(conn, "draft:OLD_REV", node_id=40, target_id="g-five", revision=2)
    # One untargeted product of three Stages, in resolution-row order: the
    # first Stage's prenode has no Goal, the next two have different ones.
    _node(conn, "draft:S1", node_id=41)
    _node(conn, "draft:S2", node_id=42, target_id="g-two", revision=0)
    _node(conn, "draft:S3", node_id=43, target_id="g-three", revision=0)
    _node(conn, "SHARED", node_id=44, status="provisional")
    for handle in ("draft:S1", "draft:S2", "draft:S3"):
        conn.execute(
            "INSERT INTO draft_resolution_targets ("
            "  draft_handle, resolved_node_id, resolved_label_snapshot, sort_order"
            ") VALUES (?, 44, 'SHARED', 0)",
            (handle,),
        )
    # A closed-round verdict naming no loop, on a prenode that had a Goal.
    _node(conn, "draft:HAD_GOAL", node_id=45, target_id="target-done", revision=0)
    _judgment(
        conn, judgment_id="j-had-goal", node_id=45, handle="draft:HAD_GOAL",
        critic="calculator-critic", created_at=NOW, report_id="report-1",
        target_id=None, revision=None,
    )
    _change(
        conn, uid="cl-j-had-goal", node_id=45, label="draft:HAD_GOAL",
        operation="judge_prenode", created_at=NOW, field="verdict",
    )
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    with store._connect() as conn:
        stage = conn.execute(
            "SELECT target_id, revision FROM draft_handles WHERE draft_handle = 'draft:OLD_REV'"
        ).fetchone()
        shared = _goal_of(conn, "SHARED")
        pair = conn.execute(
            "SELECT target_id, revision FROM product_judgments WHERE judgment_id = 'j-had-goal'"
        ).fetchone()
        verdict_bindings = conn.execute(
            "SELECT new_value FROM change_log "
            "WHERE operation = 'bind_target' AND field = 'judgment'"
        ).fetchall()
    assert tuple(stage) == ("g-five", 2)
    assert shared == ("g-two", 0)
    assert tuple(pair) == (None, None)
    assert "j-had-goal" not in {row[0] for row in verdict_bindings}
    assert not store.is_critic_approved(
        product=Product.prenode(node_id=45),
        critic_role_set="calculator-critic",
        verdict_threshold="WARNING",
    )


_REBUILT = (
    "nodes", "draft_handles", "draft_resolution_targets",
    "node_edit_proposals", "cluster_graphs", "cluster_nodes",
)


def _step_tables(project_root: Path) -> dict:
    """The tables the step changes, each with its columns and its rows."""
    conn = _connect(project_root)
    try:
        out = {"user_version": conn.execute("PRAGMA user_version").fetchone()[0]}
        for table in (*_REBUILT, "prenode_judgments", "node_annotations"):
            out[table] = (
                [row[1] for row in conn.execute(f"PRAGMA table_info({table})")],
                sorted(tuple(row) for row in conn.execute(f"SELECT rowid, * FROM {table}")),
            )
        return out
    finally:
        conn.close()


def test_an_unmet_foreign_key_refuses_the_step_and_changes_nothing(
    project_root: Path,
) -> None:
    """The step checks every foreign key before it commits (data-model.md
    § Schema Version): a row naming a node that does not exist refuses the
    upgrade, and the step's tables are left as v3 had them. The bootstrap's
    new tables are created before the step's transaction and are not its."""
    import pytest

    _build_v3(project_root)
    conn = sqlite3.connect(project_root / ".openphysics" / "graph.db")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO node_annotations (uid, node_id, content, actor, created_at, updated_at) "
        "VALUES ('ann-orphan', 99999, 'orphan', 'human', ?, ?)",
        (NOW, NOW),
    )
    conn.commit()
    conn.close()
    before = _step_tables(project_root)

    with pytest.raises(RuntimeError, match="node_annotations"):
        ensure_project(project_root)

    assert _step_tables(project_root) == before
    assert before["user_version"] == 3


def test_references_resolve_as_the_live_writers_resolve_them(project_root: Path) -> None:
    """A member label resolves as authored or under ``normalize_label``, a
    repeated member once; a Goal dependency by label first — a Goal whose label
    is another Goal's id names itself — then by a ``target-<hex>`` id naming a
    Goal, a repeated one once; and the created Goal takes the next numbered
    label when a Goal already holds the placeholder."""
    from openphysics.store import migrations

    _build_v3(project_root)
    _extend_v3(project_root)
    conn = _connect(project_root)
    _goal(conn, target_id="target-00000000000000aa", label="Hex named", revision=0)
    _goal(conn, target_id="target-00000000000000bb", label="target-00000000000000aa", revision=0)
    _goal(conn, target_id="target-00000000000000cc", label="Plain", revision=0)
    _goal(conn, target_id="target-holder", label=migrations._UNBOUND_GOAL_LABEL, revision=0)
    conn.execute(
        "UPDATE targets SET dependencies = ? WHERE id = 'target-later'",
        (
            '["target-00000000000000aa", "target-00000000000000cc", '
            '"Completed loop", "completed loop"]',
        ),
    )
    conn.execute(
        "UPDATE cluster_nodes SET member_ids = ? WHERE cluster_id = 'cluster:inner'",
        ('["base", "BASE", "Middle"]',),
    )
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    with store._connect() as conn:
        members = json.loads(
            conn.execute(
                "SELECT member_ids FROM cluster_nodes WHERE cluster_id = 'cluster:inner'"
            ).fetchone()[0]
        )
        dependencies = json.loads(
            conn.execute(
                "SELECT dependencies FROM targets WHERE id = 'target-later'"
            ).fetchone()[0]
        )
        created = conn.execute(
            "SELECT label FROM targets WHERE id NOT IN ("
            "  'target-done', 'target-live', 'target-later', 'target-holder',"
            "  'target-00000000000000aa', 'target-00000000000000bb',"
            "  'target-00000000000000cc')"
        ).fetchall()
    assert members == [_uid(13), _uid(14)]
    assert dependencies == [
        "target-00000000000000bb", "target-00000000000000cc", "target-done"
    ]
    assert [row[0] for row in created] == [f"{migrations._UNBOUND_GOAL_LABEL} 2"]


def _published_product_ref(store, judgment_id: str):
    from openphysics.sharing.families import family_for
    from openphysics.sharing.types import CaptureContext

    context = CaptureContext(store=store, paths=store.paths)
    return family_for("product_judgment").serialize(context, judgment_id)["product_ref"]


def test_each_prenode_verdict_records_the_stage_its_handle_names(project_root: Path) -> None:
    """Ruling R56 at the upgrade (data-model.md § Schema Version): each prenode
    verdict takes the ``uid`` of the Stage its handle names, once the Stages
    hold theirs, and publishes that Stage. A verdict whose Stage is gone — here
    removed at v3 with its prenode, as a target delete removes an abandoned
    husk — takes none and publishes none; a Stage that takes its handle after
    the upgrade is not its Stage, and a second run of the step binds nothing."""
    from openphysics.store.migrations import apply_migrations

    _build_v3(project_root)
    _extend_v3(project_root)
    conn = _connect(project_root)
    conn.execute("DELETE FROM nodes WHERE node_id = 7")
    conn.execute("DELETE FROM draft_handles WHERE draft_handle = 'draft:DELETED'")
    conn.commit()
    conn.close()

    store = ensure_project(project_root)

    with store._connect() as conn:
        stages = {
            row["draft_handle"]: row["uid"]
            for row in conn.execute("SELECT draft_handle, uid FROM draft_handles")
        }
        verdicts = {
            row["judgment_id"]: (row["product_ref"], row["stage_uid"])
            for row in conn.execute(
                "SELECT judgment_id, product_ref, stage_uid FROM product_judgments"
            )
        }
    assert "draft:DELETED" not in stages
    assert verdicts.pop("j-gone") == ("draft:DELETED", None)
    assert verdicts and all(
        stage_uid == stages[handle] for handle, stage_uid in verdicts.values()
    ), verdicts
    assert _published_product_ref(store, "j-top") == stages["draft:TOP"]
    assert _published_product_ref(store, "j-gone") is None

    store.store_prenode(
        label_stem="deleted", description="d", content="another claim",
        target="Inflight loop", role_set="calculator", actor="agent",
    )
    with store._connect() as conn:
        assert apply_migrations(conn, from_version=3, to_version=4) == [4]
        conn.commit()
        assert conn.execute(
            "SELECT stage_uid FROM product_judgments WHERE judgment_id = 'j-gone'"
        ).fetchone()[0] is None
    assert _published_product_ref(store, "j-gone") is None
