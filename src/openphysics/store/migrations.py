"""Forward migrations between released OpenPhysics database schemas.

The canonical fresh-database schema lives in :mod:`openphysics.store.migration`.
When the release build detects that it changed, this module gains one
``migrate_v<old>_to_v<new>`` step per schema version. Each step is idempotent:
bootstrap DDL may already have added new tables and a database may carry any
intermediate v1 shape released before the version bump.

A step changes an existing table in place wherever ``ALTER TABLE`` can make
the change, so a migrated database may retain obsolete columns, which current
readers ignore. Where a change needs a constraint ``ALTER TABLE`` cannot add, the
step rebuilds the table into its own frozen copy of the new shape, every row it
carries keeping its ``rowid`` and the table its ``AUTOINCREMENT`` high-water
mark.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from typing import Any

from ..common import normalize_label, utc_now
from ..logging import ProjectLogger
from ._internal import new_uid, normalize_ordered_text_list


_LOGGER = logging.getLogger(__name__)
_PROJECT_LOGGER: ContextVar[ProjectLogger | None] = ContextVar("migration_project_logger", default=None)


def _migration_warning(event: str, message: str, **context: Any) -> None:
    logger = _PROJECT_LOGGER.get()
    if logger is None:
        _LOGGER.warning(message)
    else:
        logger.warning("migration", event, message, context=context)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row[1])
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }


def _index_columns(conn: sqlite3.Connection, index: str) -> list[str]:
    return [
        str(row[2])
        for row in conn.execute(f"PRAGMA index_info({index})").fetchall()
    ]


def _migrate_staffing_snapshots(conn: sqlite3.Connection) -> None:
    """Content-address the roster previously repeated on every session row."""

    columns = _columns(conn, "agent_sessions")
    if "staffing_snapshot_hash" not in columns:
        conn.execute(
            "ALTER TABLE agent_sessions ADD COLUMN staffing_snapshot_hash TEXT"
        )
        columns.add("staffing_snapshot_hash")

    if "staffing_snapshot" in columns:
        rows = conn.execute(
            """
            SELECT session_id, staffing_snapshot, staffing_snapshot_hash,
                   started_at
            FROM agent_sessions
            WHERE staffing_snapshot_hash IS NULL
            """
        ).fetchall()
        for session_id, snapshot, _snapshot_hash, started_at in rows:
            snapshot_text = str(snapshot) if snapshot is not None else "{}"
            snapshot_hash = hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT OR IGNORE INTO staffing_snapshots (
                    snapshot_hash, snapshot_json, first_recorded_at
                ) VALUES (?, ?, ?)
                """,
                (snapshot_hash, snapshot_text, str(started_at)),
            )
            conn.execute(
                "UPDATE agent_sessions SET staffing_snapshot_hash = ? "
                "WHERE session_id = ?",
                (snapshot_hash, session_id),
            )

    orphaned = conn.execute(
        """
        SELECT COUNT(*)
        FROM agent_sessions AS sessions
        LEFT JOIN staffing_snapshots AS snapshots
          ON snapshots.snapshot_hash = sessions.staffing_snapshot_hash
        WHERE snapshots.snapshot_hash IS NULL
        """
    ).fetchone()[0]
    if orphaned:
        raise RuntimeError(
            f"cannot migrate {orphaned} session roster reference(s)"
        )

    if "staffing_snapshot" in columns:
        # Unlike the other retained columns this one is NOT NULL, and the
        # current writers no longer supply it — kept, it rejects every new
        # session row.
        conn.execute("ALTER TABLE agent_sessions DROP COLUMN staffing_snapshot")


def _migrate_attention_acks(conn: sqlite3.Connection) -> None:
    """Remove the required timestamp from the presence-only acknowledgement set."""

    if "acked_at" not in _columns(conn, "attention_acks"):
        return
    conn.execute("DROP TABLE IF EXISTS attention_acks_v2")
    conn.execute("CREATE TABLE attention_acks_v2 (item_id TEXT PRIMARY KEY)")
    conn.execute(
        "INSERT OR IGNORE INTO attention_acks_v2 (item_id) "
        "SELECT item_id FROM attention_acks"
    )
    conn.execute("DROP TABLE attention_acks")
    conn.execute("ALTER TABLE attention_acks_v2 RENAME TO attention_acks")


#: The columns a database stamped 1 can lack, each with its declaration as
#: ``SCHEMA_SQL`` makes it: every one entered its table after the v1 baseline
#: without a version bump, and every one is a column ``ALTER TABLE`` can add.
_V2_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("agent_sessions", "current_turn_started_at", "TEXT"),
    ("agent_sessions", "full_snapshot_served_at", "TEXT"),
    ("agent_sessions", "composed_bundle_hash", "TEXT"),
    ("agent_sessions", "last_served_revisions", "TEXT"),
    ("agent_sessions", "last_served_settings", "TEXT"),
    ("agent_sessions", "last_served_at", "TEXT"),
    ("agent_sessions", "last_served_instructions", "TEXT"),
    ("agent_sessions", "last_served_digest", "TEXT"),
    ("targets", "suggested_stages", "TEXT NOT NULL DEFAULT '[]'"),
    (
        "papers",
        "build_policy",
        "TEXT NOT NULL DEFAULT 'buildable' "
        "CHECK (build_policy IN ('buildable', 'do_not_build'))",
    ),
    ("papers", "eq_index_status", "TEXT"),
    (
        "flag_history",
        "judgment_id",
        "TEXT REFERENCES node_review_judgments(judgment_id) ON DELETE SET NULL",
    ),
)


def _add_v2_columns(conn: sqlite3.Connection) -> None:
    """Add each of :data:`_V2_ADDED_COLUMNS` its table lacks."""

    columns: dict[str, set[str]] = {}
    for table, column, declaration in _V2_ADDED_COLUMNS:
        present = columns.setdefault(table, _columns(conn, table))
        if column not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
            present.add(column)


#: A step as the store wrote it into ``targets.steps``: a Markdown task-list
#: item, ``- [ ] text`` open or ``- [x] text`` done.
_STEP_MARKER = re.compile(r"^-\s*\[\s*[ xX]\s*\]\s*(.*)$", re.DOTALL)


def _stages_from_steps(raw: object) -> list[str]:
    """A ``targets.steps`` value as a ``suggested_stages`` list: each item
    without its task-list marker, then trimmed, the empty and the repeated
    dropped, in order."""
    try:
        items = json.loads(raw) if isinstance(raw, str) and raw.strip() else []
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []
    texts = []
    for item in items:
        text = str(item).strip()
        marked = _STEP_MARKER.match(text)
        texts.append(marked.group(1) if marked else text)
    return normalize_ordered_text_list(texts)


def _carry_steps(conn: sqlite3.Connection) -> None:
    """Carry each target's ``steps`` into ``suggested_stages``, its new name.

    Wherever ``targets`` still holds ``steps``, each row whose
    ``suggested_stages`` holds the column's default ``'[]'`` takes the
    :func:`_stages_from_steps` list of its ``steps``. Whether a step was ticked
    is not carried: ``suggested_stages`` has no place for it. A row
    whose ``suggested_stages`` holds anything else is not touched, and nothing
    is written where the list comes out empty, so a run after a complete one
    writes nothing. ``steps`` stays, as the other obsolete columns do.
    """

    if "steps" not in _columns(conn, "targets"):
        return
    rows = conn.execute(
        "SELECT rowid, steps FROM targets WHERE suggested_stages = '[]'"
    ).fetchall()
    for rowid, steps in rows:
        stages = _stages_from_steps(steps)
        if stages:
            conn.execute(
                "UPDATE targets SET suggested_stages = ? WHERE rowid = ?",
                (json.dumps(stages), rowid),
            )


def add_unversioned_columns(conn: sqlite3.Connection) -> None:
    """The columns that entered the schema with no version bump, for a database
    of any stamp that lacks them (:data:`_V2_ADDED_COLUMNS`), with a target's
    ``steps`` carried into ``suggested_stages`` (:func:`_carry_steps`).

    The v1 -> v2 step makes both changes for a database stamped 1. A database
    an earlier build took past v2 without them takes them here, on its way to
    the current schema and ahead of the full schema's indexes, one of which is
    over ``flag_history.judgment_id``. Where nothing is lacking it writes
    nothing.
    """

    _add_v2_columns(conn)
    _carry_steps(conn)


def migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """The changes a database stamped 1 takes on its way to v2.

    New tables and indexes are created by the canonical bootstrap before this
    function runs. The step makes the changes to existing tables that the
    bootstrap cannot: it normalizes session rosters, adds the session, target,
    paper and flag-history columns a v1 table can lack
    (:data:`_V2_ADDED_COLUMNS`), carries a target's ``steps`` into
    ``suggested_stages`` (:func:`_carry_steps`), adds judgment origin,
    simplifies acknowledgement rows, and replaces the provider-manifest index
    whose name stayed stable while its column set narrowed.
    """

    _migrate_staffing_snapshots(conn)
    _add_v2_columns(conn)
    _carry_steps(conn)

    if "origin" not in _columns(conn, "node_review_judgments"):
        conn.execute(
            "ALTER TABLE node_review_judgments ADD COLUMN origin TEXT NOT NULL "
            "DEFAULT 'review' CHECK (origin IN ('review','incidental'))"
        )

    _migrate_attention_acks(conn)

    provider_index = "idx_provider_artifact_manifests_provider"
    if _index_columns(conn, provider_index) != ["provider"]:
        conn.execute(f"DROP INDEX IF EXISTS {provider_index}")
        conn.execute(
            f"CREATE INDEX {provider_index} "
            "ON provider_artifact_manifests(provider)"
        )


def migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Carry every schema change made since the released v2 baseline.

    The whole delta is additive: the ``node_edit_proposals`` vestibule table
    and its subject index. Bootstrap DDL creates both before this step runs;
    the step carries its own frozen copy of that v3-era DDL so the chain is
    also complete when driven standalone.
    """

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS node_edit_proposals (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_node_id         INTEGER NOT NULL
                REFERENCES nodes(node_id) ON DELETE CASCADE,
            subject_label_snapshot  TEXT NOT NULL,
            content                 TEXT,
            description             TEXT,
            dependencies            TEXT,
            variables_introduced    TEXT,
            variables_used          TEXT,
            assumptions             TEXT,
            base_hash               TEXT NOT NULL,
            rationale               TEXT NOT NULL,
            proposer                TEXT NOT NULL,
            created_at              TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_node_edit_proposals_subject "
        "ON node_edit_proposals(subject_node_id)"
    )


#: The substantive node fields whose edit changes a judged hash. A `change_log`
#: `update` row on one of these is what the v4 backfill reads as "the product
#: moved after the verdict".
_SUBSTANTIVE_FIELDS = ("content", "description", "dependencies", "paper_references")


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


#: The judgment ledger's index suffixes and the column each covers, frozen here
#: as the migrator's own copy of the v4 DDL's index set.
_JUDGMENT_INDEXES: dict[str, str] = {
    "node": "node_id",
    "report": "report_id",
    "round": "round",
    "brief": "brief_id",
    "created": "created_at",
}


def _rename_judgments_table(conn: sqlite3.Connection) -> None:
    """Rename ``prenode_judgments`` in place — never rebuild it.

    The APPROVED derivation tiebreaks on ``rowid``, so a
    ``CREATE``/``INSERT SELECT``/``DROP`` migration would reassign rowids and
    silently change the tiebreak for every historical judgment.

    ``ensure_project`` runs the bootstrap DDL before this step, so on a v3 file
    an empty ``product_judgments`` and its indexes already exist. They are
    dropped — asserting emptiness first, so a real table is never discarded —
    and the v3 table takes the name.

    The rename carries the v3 index names along, so a migrated database would
    otherwise hold two index families: ``idx_prenode_judgments_*`` from the
    rename and ``idx_product_judgments_*`` from the next bootstrap. The five old
    names are dropped and the five new ones created on the same columns, so the
    bootstrap is a no-op and a migrated database ends up with the one family a
    fresh v4 has. No rowid moves: an index is not the table.
    """
    if not _table_exists(conn, "prenode_judgments"):
        return
    if _table_exists(conn, "product_judgments"):
        occupied = conn.execute(
            "SELECT COUNT(*) FROM product_judgments"
        ).fetchone()[0]
        if occupied:
            raise RuntimeError(
                "cannot migrate prenode_judgments: product_judgments already "
                f"holds {occupied} row(s)"
            )
        for index in _JUDGMENT_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS idx_product_judgments_{index}")
        conn.execute("DROP TABLE product_judgments")
    conn.execute("ALTER TABLE prenode_judgments RENAME TO product_judgments")
    for index, column in _JUDGMENT_INDEXES.items():
        conn.execute(f"DROP INDEX IF EXISTS idx_prenode_judgments_{index}")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_product_judgments_{index} "
            f"ON product_judgments({column})"
        )


def _backfill_judged_hashes(conn: sqlite3.Connection) -> int:
    """Bind every judgment the v3 ledger holds to a hash, or to NULL.

    Per ``(node_id, critic_role_set)`` pair — per critic, not per node, because
    the curation path promotes when *any* critic that ever judged the node is
    APPROVED, so a critic whose last look predates an edit must lapse even when a
    later critic judged the edited content.

    ``J`` is the pair's latest **closed** row: the one the derivation reads. A row
    still open at migration time (a critic round in flight) is bound on its own
    account, since ``close_round_judgments`` will make it the latest. Every closed
    row older than ``J`` gets NULL: the derivation never consults it, and the hash
    it was cast against cannot be established.

    The watermark is the ``change_log`` row ``judge_prenode`` wrote with the
    judgment's own ``created_at`` (one ``now`` for both), so the join is exact;
    where several judge rows share the second, the smallest id is taken, which can
    only lapse more. No watermark — the pre-logging era — is read optimistically
    and logged. Insertion order is correct for this historical question and is not
    used for anything going forward.

    The row is *edited after* where the node or a node it depends on has a
    substantive ``update`` row newer than the watermark. ``change_log`` is read
    twice, before the loop: each node's newest substantive ``update`` row, and
    each node's watermark per second; the loop answers from the two maps.
    """
    from .product_judgments import node_judged_hash

    pairs = conn.execute(
        """
        SELECT DISTINCT node_id, critic_role_set
        FROM product_judgments
        WHERE node_id IS NOT NULL
        """
    ).fetchall()
    if not pairs:
        return 0
    placeholders = ",".join("?" for _ in _SUBSTANTIVE_FIELDS)
    newest_edit: dict[int, int] = {
        int(node_id): int(newest)
        for node_id, newest in conn.execute(
            f"""
            SELECT node_id, MAX(id) FROM change_log
            WHERE node_id IS NOT NULL
              AND operation = 'update'
              AND field IN ({placeholders})
            GROUP BY node_id
            """,
            _SUBSTANTIVE_FIELDS,
        )
    }
    watermarks: dict[tuple[int, Any], int] = {
        (int(node_id), created_at): int(smallest)
        for node_id, created_at, smallest in conn.execute(
            """
            SELECT node_id, created_at, MIN(id) FROM change_log
            WHERE node_id IS NOT NULL AND operation = 'judge_prenode'
            GROUP BY node_id, created_at
            """
        )
    }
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
        # Every closed row beneath the latest is beyond establishing.
        for row in closed[1:]:
            conn.execute(
                "UPDATE product_judgments SET judged_hash = NULL WHERE rowid = ?",
                (row[0],),
            )
        for row in ([latest_closed] if latest_closed is not None else []) + open_rows:
            watermark = watermarks.get((int(node_id), row[1]))
            if watermark is None:
                unwatermarked += 1
                edited_after = False
            else:
                dependency_ids = [
                    int(dep[0])
                    for dep in conn.execute(
                        "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
                        (node_id,),
                    ).fetchall()
                ]
                edited_after = any(
                    newest_edit.get(subject, 0) > watermark
                    for subject in (int(node_id), *dependency_ids)
                )
            digest = None if edited_after else node_judged_hash(conn, int(node_id))
            conn.execute(
                "UPDATE product_judgments SET judged_hash = ? WHERE rowid = ?",
                (digest, row[0]),
            )
    return unwatermarked


def _foreign_target_judgments(conn: sqlite3.Connection) -> list[tuple[Any, Any, Any]]:
    """Find each judgment cast under a target other than its node's.

    The derivation now scopes a prenode's standing verdict to the prenode's own
    current target, so such a row stops counting at the upgrade. It is left
    exactly as written — the ledger is append-only evidence — and named in the
    log the way an unwatermarked row is.
    """
    return conn.execute(
        """
        SELECT j.judgment_id, j.target_id AS judged_target, n.target_id AS node_target
        FROM product_judgments j
        JOIN nodes n ON n.node_id = j.node_id
        WHERE j.node_id IS NOT NULL AND j.target_id IS NOT n.target_id
        """
    ).fetchall()


def _backfill_resolved_hashes(conn: sqlite3.Connection) -> None:
    """Stamp every resolution row's watermark, or leave it NULL for a moved one.

    The retiring rule compared a raw ``nodes.updated_at`` against
    ``max(resolved_at, husk.updated_at)``, which fires on a lifecycle-only
    transition — verifying a product marked its Stage stale. The upgrade reads
    the same question off the ``change_log`` instead: a product is *moved* when a
    substantive ``update`` row for it is later than that old watermark. Where not
    moved the row takes the product's current unchained hash; where moved it stays
    NULL, which the staleness derivation reads as moved. A Stage the old rule
    flagged for a verification alone comes back clean.
    """
    from .product_judgments import node_unchained_hash

    rows = conn.execute(
        """
        SELECT
            resolution.rowid AS resolution_rowid,
            resolution.resolved_node_id AS resolved_node_id,
            MAX(
                COALESCE(handle.resolved_at, ''),
                COALESCE(husk.updated_at, '')
            ) AS watermark
        FROM draft_resolution_targets AS resolution
        JOIN draft_handles AS handle
            ON handle.draft_handle = resolution.draft_handle
        LEFT JOIN nodes AS husk ON husk.node_id = handle.origin_node_id
        WHERE resolution.resolved_node_id IS NOT NULL
        """
    ).fetchall()
    placeholders = ",".join("?" for _ in _SUBSTANTIVE_FIELDS)
    for resolution_rowid, node_id, watermark in rows:
        moved = (
            conn.execute(
                f"""
                SELECT 1 FROM change_log
                WHERE node_id = ?
                  AND operation = 'update'
                  AND field IN ({placeholders})
                  AND created_at > ?
                LIMIT 1
                """,
                (node_id, *_SUBSTANTIVE_FIELDS, watermark or ""),
            ).fetchone()
            is not None
        )
        if moved:
            continue
        conn.execute(
            "UPDATE draft_resolution_targets SET resolved_hash = ? WHERE rowid = ?",
            (node_unchained_hash(conn, int(node_id)), resolution_rowid),
        )


#: The v4 shape of the tables the sharing schema changed in ways ``ALTER TABLE``
#: cannot make — a ``NOT NULL`` column with no default, a ``UNIQUE`` column, a
#: foreign key that now restricts — with their indexes, in the order their
#: foreign keys run. Frozen here as the migrator's own copy: a table is rebuilt
#: under ``{name}`` and then takes its own name, so a self-reference names the
#: table itself.
_V4_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "nodes": (
        """
        CREATE TABLE {name} (
            node_id         INTEGER PRIMARY KEY AUTOINCREMENT,
            uid             TEXT NOT NULL UNIQUE,
            label           TEXT NOT NULL UNIQUE,
            description     TEXT NOT NULL,
            content         TEXT NOT NULL,
            status          TEXT NOT NULL
                            CHECK (status IN ('prenode', 'provisional', 'verified', 'locked')),
            review_state    TEXT NOT NULL DEFAULT 'unreviewed'
                            CHECK (review_state IN ('unreviewed', 'local_verified')),
            reviewed_at     TEXT,
            reviewed_by     TEXT CHECK (reviewed_by IN ('agent', 'human')),
            flagged         INTEGER NOT NULL DEFAULT 0 CHECK (flagged IN (0, 1)),
            flag_reason     TEXT,
            flag_source_node_id INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
            created_at      TEXT NOT NULL,
            created_by      TEXT NOT NULL CHECK (created_by IN ('agent', 'human', 'system')),
            author_user     TEXT NOT NULL DEFAULT '',
            updated_at      TEXT NOT NULL,
            status_changed_at TEXT NOT NULL,
            status_changed_by TEXT NOT NULL CHECK (status_changed_by IN ('agent', 'human', 'system')),
            notes           TEXT NOT NULL DEFAULT '',
            paper_references TEXT NOT NULL DEFAULT '[]',
            provenance_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
            origin_report_id TEXT REFERENCES communications(id) ON DELETE SET NULL,
            target_id       TEXT NOT NULL REFERENCES targets(id) ON DELETE RESTRICT,
            revision        INTEGER NOT NULL,
            origin_role_set TEXT
        )
        """,
        (
            "CREATE INDEX IF NOT EXISTS idx_nodes_target ON nodes(target_id)",
            "CREATE INDEX IF NOT EXISTS idx_nodes_flag_source ON nodes(flag_source_node_id)",
        ),
    ),
    "draft_handles": (
        """
        CREATE TABLE {name} (
            draft_handle           TEXT PRIMARY KEY CHECK (draft_handle LIKE 'draft:%'),
            uid                    TEXT NOT NULL UNIQUE,
            origin_node_id         INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
            target_id              TEXT NOT NULL REFERENCES targets(id) ON DELETE RESTRICT,
            revision               INTEGER NOT NULL,
            resolution_state       TEXT NOT NULL DEFAULT 'open'
                                   CHECK (resolution_state IN ('open', 'resolved', 'abandoned')),
            description            TEXT NOT NULL DEFAULT '',
            declared_dependencies  TEXT NOT NULL DEFAULT '[]',
            resolution_note        TEXT,
            created_at             TEXT NOT NULL,
            updated_at             TEXT,
            resolved_at            TEXT,
            resolved_by            TEXT CHECK (resolved_by IN ('agent', 'human', 'system'))
        )
        """,
        (
            "CREATE INDEX IF NOT EXISTS idx_draft_handles_target "
            "ON draft_handles(target_id)",
        ),
    ),
    "draft_resolution_targets": (
        """
        CREATE TABLE {name} (
            draft_handle            TEXT NOT NULL REFERENCES draft_handles(draft_handle) ON DELETE CASCADE,
            resolved_node_id        INTEGER REFERENCES nodes(node_id) ON DELETE SET NULL,
            resolved_node_uid       TEXT NOT NULL,
            resolved_label_snapshot TEXT NOT NULL,
            sort_order              INTEGER NOT NULL DEFAULT 0,
            resolved_hash           TEXT,
            PRIMARY KEY (draft_handle, resolved_label_snapshot),
            UNIQUE (draft_handle, resolved_node_uid)
        )
        """,
        (
            "CREATE INDEX IF NOT EXISTS idx_draft_resolution_targets_node "
            "ON draft_resolution_targets(resolved_node_id)",
        ),
    ),
    "node_edit_proposals": (
        """
        CREATE TABLE {name} (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            uid                     TEXT NOT NULL UNIQUE,
            subject_node_id         INTEGER NOT NULL REFERENCES nodes(node_id) ON DELETE CASCADE,
            subject_label_snapshot  TEXT NOT NULL,
            content                 TEXT,
            description             TEXT,
            dependencies            TEXT,
            variables_introduced    TEXT,
            variables_used          TEXT,
            assumptions             TEXT,
            base_hash               TEXT NOT NULL,
            rationale               TEXT NOT NULL,
            proposer                TEXT NOT NULL,
            created_at              TEXT NOT NULL
        )
        """,
        (
            "CREATE INDEX IF NOT EXISTS idx_node_edit_proposals_subject "
            "ON node_edit_proposals(subject_node_id)",
        ),
    ),
    "cluster_graphs": (
        """
        CREATE TABLE {name} (
            cluster_graph_id    TEXT PRIMARY KEY,
            uid                 TEXT NOT NULL UNIQUE,
            label               TEXT NOT NULL,
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL
        )
        """,
        (),
    ),
    "cluster_nodes": (
        """
        CREATE TABLE {name} (
            cluster_id          TEXT PRIMARY KEY,
            uid                 TEXT NOT NULL UNIQUE,
            cluster_graph_id    TEXT NOT NULL REFERENCES cluster_graphs(cluster_graph_id)
                                               ON DELETE CASCADE,
            label               TEXT NOT NULL,
            summary             TEXT NOT NULL DEFAULT '',
            member_ids          TEXT NOT NULL DEFAULT '[]',
            parent_cluster_id   TEXT REFERENCES cluster_nodes(cluster_id) ON DELETE SET NULL,
            quality_warnings    TEXT NOT NULL DEFAULT '[]',
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL
        )
        """,
        (
            "CREATE INDEX IF NOT EXISTS idx_cluster_nodes_graph "
            "ON cluster_nodes(cluster_graph_id)",
            "CREATE INDEX IF NOT EXISTS idx_cluster_nodes_parent "
            "ON cluster_nodes(parent_cluster_id)",
        ),
    ),
}

#: The travel-identity column each rebuilt table gains, and its prefix
#: (``store/_internal.py`` ``new_uid``).
_TRAVEL_IDENTITIES: tuple[tuple[str, str], ...] = (
    ("draft_handles", "stage"),
    ("node_edit_proposals", "prop"),
    ("cluster_graphs", "cg"),
    ("cluster_nodes", "cl"),
)

#: The label of the Goal the v3 -> v4 step binds pre-existing work without a
#: Goal to, and the reasons the step's change rows carry.
_UNBOUND_GOAL_LABEL = "Work before Goals were required"
_BINDING_REASON = (
    "Set at the v3 -> v4 upgrade, which binds every node and Stage to a Goal."
)
_COLLAPSE_REASON = (
    "Dropped at the v3 -> v4 upgrade: a Stage names each product once, and this "
    "row named it under an earlier label."
)


@contextmanager
def _foreign_keys_checked_at_the_end(
    conn: sqlite3.Connection, *, step: str = "v3 -> v4",
) -> Iterator[None]:
    """Run the body in one transaction with foreign-key enforcement suspended.

    Rebuilding a table is dropping it and renaming a copy into its place; with
    enforcement on, the drop would cascade into every child row. SQLite reads
    ``PRAGMA foreign_keys`` only outside a transaction, so work the chain has
    already done is committed first. Every foreign key is checked before the
    commit, so a step that orphaned a row changes nothing.
    """
    if conn.in_transaction:
        conn.commit()
    enforced = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        try:
            yield
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(
                    f"the {step} step would leave foreign keys unmet: "
                    + ", ".join(
                        f"{row[0]} rowid {row[1]} -> {row[2]}" for row in violations
                    )
                )
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
    finally:
        if enforced:
            conn.execute("PRAGMA foreign_keys = ON")


def _add_columns(conn: sqlite3.Connection, table: str, columns: Mapping[str, str]) -> None:
    """Add each column the table lacks, nullable, so the step can fill it."""
    existing = _columns(conn, table)
    for column, declared in columns.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declared}")


def _mint_uids(conn: sqlite3.Connection, table: str, column: str, prefix: str) -> None:
    """Give every row whose ``column`` is empty a fresh ``<prefix>-`` uid."""
    rows = conn.execute(f"SELECT rowid FROM {table} WHERE {column} IS NULL").fetchall()
    conn.executemany(
        f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
        [(new_uid(prefix), row[0]) for row in rows],
    )


def _log_binding(
    conn: sqlite3.Connection,
    *,
    now: str,
    target_kind: str,
    target_id: str | None,
    target_label: str,
    node_id: int | None,
    node_label: str,
    field: str,
    new_value: str,
    old_value: str | None = None,
    reason: str = _BINDING_REASON,
) -> None:
    """One ``bind_target`` change row: a decision the step took for the owner
    to review."""
    conn.execute(
        """
        INSERT INTO change_log (
            uid, node_id, node_label_snapshot, target_kind, target_id,
            target_label_snapshot, operation, actor, field, old_value, new_value,
            reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'bind_target', 'system', ?, ?, ?, ?, ?)
        """,
        (
            new_uid("chg"),
            node_id,
            node_label,
            target_kind,
            target_id,
            target_label,
            field,
            old_value,
            new_value,
            reason,
            now,
        ),
    )


def _unbound_goal(conn: sqlite3.Connection, now: str) -> tuple[str, str]:
    """Create the one Goal the step binds work without a Goal to.

    ``draft`` so no loop dispatches on it, at revision 0. Its label is a
    placeholder for the owner; a Goal already holding it pushes the new one to
    the next free numbered form, since labels are unique.
    """
    from .targets import _target_label_key

    label = _UNBOUND_GOAL_LABEL
    ordinal = 2
    while conn.execute(
        "SELECT 1 FROM targets WHERE label_key = ?", (_target_label_key(label),)
    ).fetchone():
        label = f"{_UNBOUND_GOAL_LABEL} {ordinal}"
        ordinal += 1
    goal_id = new_uid("target")
    conn.execute(
        """
        INSERT INTO targets (
            id, label, label_key, state, revision, created_at, last_modified_at
        ) VALUES (?, ?, ?, 'draft', 0, ?, ?)
        """,
        (goal_id, label, _target_label_key(label), now, now),
    )
    return goal_id, label


def _bind_goals(conn: sqlite3.Connection) -> None:
    """Every node and Stage belongs to a Goal (ruling H5).

    A Stage takes the Goal and revision of the prenode it was minted for, the
    pair its stored loop is written from at mint. A node without a Goal takes
    the Goal of the earliest Stage it is a resolution product of that has one.
    Every other node or Stage without a Goal is bound to one Goal this step
    creates. A null ``revision`` becomes its Goal's. A verdict on a prenode the
    step bound that names no loop (null ``target_id`` and ``revision``) takes the
    prenode's bound pair, as ``judge_product`` records a verdict that names no
    loop, so an approval earned before the upgrade keeps counting; a verdict
    naming another loop is left as written. Each binding is recorded as one
    ``change_log`` row, so the owner can review what the step bound.
    """
    _add_columns(
        conn,
        "draft_handles",
        {"uid": "TEXT", "target_id": "TEXT", "revision": "INTEGER"},
    )
    conn.execute(
        """
        UPDATE draft_handles SET
            target_id = (
                SELECT prenode.target_id FROM nodes AS prenode
                JOIN targets AS goal ON goal.id = prenode.target_id
                WHERE prenode.node_id = draft_handles.origin_node_id
            ),
            revision = (
                SELECT prenode.revision FROM nodes AS prenode
                JOIN targets AS goal ON goal.id = prenode.target_id
                WHERE prenode.node_id = draft_handles.origin_node_id
            )
        WHERE target_id IS NULL
        """
    )
    nodes = [
        (int(row[0]), str(row[1]), row[2])
        for row in conn.execute(
            """
            SELECT node.node_id, node.label, (
                SELECT stage.target_id
                FROM draft_resolution_targets AS resolution
                JOIN draft_handles AS stage
                  ON stage.draft_handle = resolution.draft_handle
                WHERE resolution.resolved_node_id = node.node_id
                  AND stage.target_id IS NOT NULL
                ORDER BY resolution.rowid
                LIMIT 1
            )
            FROM nodes AS node
            WHERE node.target_id IS NULL
            ORDER BY node.node_id
            """
        ).fetchall()
    ]
    stages = conn.execute(
        """
        SELECT rowid, draft_handle, origin_node_id FROM draft_handles
        WHERE target_id IS NULL ORDER BY rowid
        """
    ).fetchall()
    now = utc_now()
    unbound_id, unbound_label = (
        _unbound_goal(conn, now)
        if stages or any(goal is None for _, _, goal in nodes)
        else ("", "")
    )
    for node_id, label, stage_goal in nodes:
        goal_id = stage_goal if stage_goal is not None else unbound_id
        conn.execute(
            "UPDATE nodes SET target_id = ? WHERE node_id = ?", (goal_id, node_id)
        )
        _log_binding(
            conn, now=now, target_kind="node", target_id=str(node_id),
            target_label=label, node_id=node_id, node_label=label,
            field="target_id", new_value=goal_id,
        )
    for rowid, handle, origin_node_id in stages:
        conn.execute(
            "UPDATE draft_handles SET target_id = ? WHERE rowid = ?", (unbound_id, rowid)
        )
        _log_binding(
            conn, now=now, target_kind="target", target_id=unbound_id,
            target_label=unbound_label, node_id=origin_node_id,
            node_label=str(handle), field="stage", new_value=str(handle),
        )
    for table in ("nodes", "draft_handles"):
        conn.execute(
            f"""
            UPDATE {table} SET revision = (
                SELECT goal.revision FROM targets AS goal
                WHERE goal.id = {table}.target_id
            )
            WHERE revision IS NULL
            """
        )
    bound = {node_id for node_id, _, _ in nodes}
    verdicts = conn.execute(
        """
        SELECT judgment.judgment_id, node.node_id, node.label, node.target_id,
               node.revision
        FROM product_judgments AS judgment
        JOIN nodes AS node ON node.node_id = judgment.node_id
        WHERE judgment.product_kind = 'prenode'
          AND judgment.target_id IS NULL
          AND judgment.revision IS NULL
        ORDER BY judgment.rowid
        """
    ).fetchall()
    for judgment_id, node_id, label, goal_id, revision in verdicts:
        if int(node_id) not in bound:
            continue
        conn.execute(
            "UPDATE product_judgments SET target_id = ?, revision = ? "
            "WHERE judgment_id = ?",
            (goal_id, revision, judgment_id),
        )
        _log_binding(
            conn, now=now, target_kind="node", target_id=str(node_id),
            target_label=str(label), node_id=int(node_id), node_label=str(label),
            field="judgment", new_value=str(judgment_id),
        )


def _resolution_rows_by_identity(conn: sqlite3.Connection) -> None:
    """A resolution row names its product by the node's ``uid``.

    Where the product was deleted the uid it had is unrecoverable, so the row
    takes a fresh one, which names no node here as a deleted product's uid does.
    """
    _add_columns(conn, "draft_resolution_targets", {"resolved_node_uid": "TEXT"})
    conn.execute(
        """
        UPDATE draft_resolution_targets SET resolved_node_uid = (
            SELECT node.uid FROM nodes AS node
            WHERE node.node_id = draft_resolution_targets.resolved_node_id
        )
        WHERE resolved_node_uid IS NULL
        """
    )
    _mint_uids(conn, "draft_resolution_targets", "resolved_node_uid", "node")


def _collapse_resolution_rows(conn: sqlite3.Connection) -> None:
    """A Stage names each product once (ruling H5, as clarified).

    v3 keyed a resolution row on its label snapshot, so a Stage re-curated into
    a product renamed since its last curation holds one row per label the
    product carried, which ``UNIQUE (draft_handle, resolved_node_uid)`` refuses.
    Of one Stage's rows naming one node, the row whose snapshot is the node's
    current label is kept, or where none is, the row with the highest
    ``rowid``; it keeps its own ``sort_order`` and ``rowid``. Each dropped row is
    one ``change_log`` row on the Stage's Goal, naming the handle, the dropped
    snapshot and the kept one.
    """
    rows = conn.execute(
        """
        SELECT resolution.rowid, resolution.draft_handle,
               resolution.resolved_node_uid, resolution.resolved_label_snapshot,
               node.label, stage.target_id, stage.origin_node_id, goal.label
        FROM draft_resolution_targets AS resolution
        JOIN draft_handles AS stage ON stage.draft_handle = resolution.draft_handle
        LEFT JOIN nodes AS node ON node.node_id = resolution.resolved_node_id
        LEFT JOIN targets AS goal ON goal.id = stage.target_id
        ORDER BY resolution.rowid
        """
    ).fetchall()
    products: dict[tuple[str, str], list[tuple]] = {}
    for row in rows:
        products.setdefault((str(row[1]), str(row[2])), []).append(tuple(row))
    now = utc_now()
    for named in products.values():
        if len(named) < 2:
            continue
        current = [row for row in named if row[3] == row[4]]
        kept = current[0] if current else named[-1]
        for rowid, handle, _, snapshot, _, goal_id, prenode, goal_label in named:
            if rowid == kept[0]:
                continue
            conn.execute(
                "DELETE FROM draft_resolution_targets WHERE rowid = ?", (rowid,)
            )
            _log_binding(
                conn, now=now, target_kind="target", target_id=goal_id,
                target_label=str(goal_label), node_id=prenode, node_label=handle,
                field="resolution", old_value=str(snapshot), new_value=str(kept[3]),
                reason=_COLLAPSE_REASON,
            )


def _identity_list(entries: list, resolve: Callable[[str], str | None]) -> list:
    """``entries`` with each resolvable name replaced by its identity, deduped in
    order; an entry naming nothing live stays as written."""
    out: list = []
    seen: set = set()
    for entry in entries:
        identity = (resolve(entry) or entry) if isinstance(entry, str) else entry
        key = json.dumps(identity, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        out.append(identity)
    return out


def _json_list(raw: object) -> list | None:
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return value if isinstance(value, list) else None


def _membership_by_identity(conn: sqlite3.Connection) -> None:
    """Cluster membership holds node ``uid``s and nested cluster ``uid``s.

    A member label resolves as authored or under ``normalize_label``, and a
    ``cluster:<slug>`` id to that cluster row's ``uid``, as
    ``store/clusters.py`` resolves an authored entry at write.
    """
    nodes = {str(row[0]): str(row[1]) for row in conn.execute("SELECT label, uid FROM nodes")}
    clusters = {
        str(row[0]): str(row[1])
        for row in conn.execute("SELECT cluster_id, uid FROM cluster_nodes")
    }

    def resolve(entry: str) -> str | None:
        if entry.startswith(("node-", "cl-")):
            return entry
        if entry.startswith("cluster:"):
            return clusters.get(entry)
        return nodes.get(entry) or nodes.get(normalize_label(entry))

    for cluster_id, raw in conn.execute(
        "SELECT cluster_id, member_ids FROM cluster_nodes"
    ).fetchall():
        members = _json_list(raw)
        if members is None:
            continue
        resolved = _identity_list(members, resolve)
        if resolved != members:
            conn.execute(
                "UPDATE cluster_nodes SET member_ids = ? WHERE cluster_id = ?",
                (json.dumps(resolved), cluster_id),
            )


def _goal_dependencies_by_identity(conn: sqlite3.Connection) -> None:
    """A Goal's dependencies, stored and staged, hold Goal ids.

    Label first, matched on ``label_key``, then a ``target-<hex>`` id naming a
    Goal: the precedence ``store/targets.py`` resolves an authored dependency by.
    """
    from .targets import _TARGET_ID_RE, _target_label_key

    goals = conn.execute("SELECT id, label_key FROM targets").fetchall()
    by_key = {str(row[1]): str(row[0]) for row in goals}
    ids = {str(row[0]) for row in goals}

    def resolve(entry: str) -> str | None:
        found = by_key.get(_target_label_key(entry))
        if found is None and _TARGET_ID_RE.fullmatch(entry) and entry in ids:
            found = entry
        return found

    for goal_id, raw, raw_pending in conn.execute(
        "SELECT id, dependencies, pending_edit FROM targets"
    ).fetchall():
        dependencies = _json_list(raw)
        if dependencies is not None:
            resolved = _identity_list(dependencies, resolve)
            if resolved != dependencies:
                conn.execute(
                    "UPDATE targets SET dependencies = ? WHERE id = ?",
                    (json.dumps(resolved), goal_id),
                )
        try:
            pending = json.loads(raw_pending) if raw_pending else None
        except ValueError:
            pending = None
        fields = pending.get("fields") if isinstance(pending, dict) else None
        staged = fields.get("dependencies") if isinstance(fields, dict) else None
        if isinstance(staged, list):
            resolved = _identity_list(staged, resolve)
            if resolved != staged:
                pending["fields"] = {**fields, "dependencies": resolved}
                conn.execute(
                    "UPDATE targets SET pending_edit = ? WHERE id = ?",
                    (json.dumps(pending, sort_keys=True), goal_id),
                )


def table_shape(conn: sqlite3.Connection, table: str) -> tuple:
    """What a table's constraints come to, read through the pragmas: columns
    with their type, nullability, default and key position, foreign keys, and
    unique column sets. Column order and the statement's text aside, so a table
    rebuilt under another name and renamed, or one a column was appended to,
    has a freshly created one's shape."""
    columns = tuple(
        sorted(
            (str(row[1]), str(row[2]).upper(), int(row[3]), row[4], int(row[5]))
            for row in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))
        )
    )
    foreign_keys = tuple(
        sorted(
            (str(row[2]), str(row[3]), str(row[4]), str(row[6]).upper())
            for row in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,))
        )
    )
    uniques = tuple(
        sorted(
            tuple(
                str(column[2])
                for column in conn.execute("SELECT * FROM pragma_index_info(?)", (row[1],))
            )
            for row in conn.execute("SELECT * FROM pragma_index_list(?)", (table,))
            if row[2]
        )
    )
    return columns, foreign_keys, uniques


def _v4_shape(table: str) -> tuple:
    with closing(sqlite3.connect(":memory:")) as scratch:
        scratch.execute(_V4_TABLES[table][0].format(name=table))
        return table_shape(scratch, table)


def _rebuild(conn: sqlite3.Connection, table: str) -> None:
    """Move ``table`` into its v4 shape, keeping every row, its ``rowid`` and the
    ``AUTOINCREMENT`` high-water mark.

    A copy takes the frozen DDL, every v4 column is copied across, the original
    is dropped and the copy renamed into its place; the drop removed the
    table's indexes, so the v4 ones are created again. A no-op on a table
    already in its v4 shape.
    """
    if table_shape(conn, table) == _v4_shape(table):
        return
    ddl, indexes = _V4_TABLES[table]
    if table == "nodes" and "flag_source_node_id" not in _columns(conn, table):
        ddl = _nodes_ddl_without_flag_source()
        indexes = tuple(index for index in indexes if "flag_source_node_id" not in index)
    copy = f"{table}_v4"
    conn.execute(f"DROP TABLE IF EXISTS {copy}")
    conn.execute(ddl.format(name=copy))
    columns = ", ".join(
        str(row[1]) for row in conn.execute(f"PRAGMA table_info({copy})")
    )
    conn.execute(
        f"INSERT INTO {copy} (rowid, {columns}) SELECT rowid, {columns} FROM {table}"
    )
    sequence = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
    ).fetchone() if _table_exists(conn, "sqlite_sequence") else None
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {copy} RENAME TO {table}")
    if sequence is not None:
        conn.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
            (int(sequence[0]), table),
        )
    for index in indexes:
        conn.execute(index)


def _migrate_sharing_schema(conn: sqlite3.Connection) -> None:
    """The sharing schema's changes to the tables v3 already had.

    Fill first, while every new column is nullable: the travel identities, the
    Goal each node and Stage belongs to, the resolution rows' product uids (one
    row per product and Stage), and membership and Goal dependencies by
    identity. Then constrain: each changed table is rebuilt into its v4 shape,
    in the order its foreign keys run.
    """
    _bind_goals(conn)
    _resolution_rows_by_identity(conn)
    _collapse_resolution_rows(conn)
    for table, prefix in _TRAVEL_IDENTITIES:
        _add_columns(conn, table, {"uid": "TEXT"})
        _mint_uids(conn, table, "uid", prefix)
    _membership_by_identity(conn)
    _goal_dependencies_by_identity(conn)
    for table in _V4_TABLES:
        _rebuild(conn, table)


def _bind_verdicts_to_stages(conn: sqlite3.Connection) -> None:
    """Each prenode verdict records the Stage it was cast on (ruling R56).

    The Stage its handle names at the upgrade, by that Stage's ``uid``, so the
    Stages must hold theirs. A verdict whose handle names no Stage keeps a null
    ``stage_uid``: its Stage is gone, and a Stage taking the handle later is
    not its Stage. Run once, by the step that adds the column.
    """
    conn.execute(
        """
        UPDATE product_judgments SET stage_uid = (
            SELECT stage.uid FROM draft_handles AS stage
            WHERE stage.draft_handle = product_judgments.product_ref
        )
        WHERE product_kind = 'prenode'
        """
    )


def migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Carry every schema change made since the released v3 baseline.

    A Critic verdict becomes bound to the content it certified: the judgment
    ledger widens to every product kind and gains the hash the verdict was cast
    at, and a Stage's staleness watermark becomes a hash rather than a timestamp.
    The sharing schema gives every node and Stage a Goal and the Stage, cluster
    and proposal rows a travel identity (:func:`_migrate_sharing_schema`); a
    verdict naming no loop on a prenode the step bound takes the prenode's bound
    pair (:func:`_bind_goals`); and a prenode verdict records the Stage its
    handle names by that Stage's new ``uid`` (:func:`_bind_verdicts_to_stages`).
    The hashes are computed last, over the uids and the bound pairs.

    The step runs in one transaction with foreign-key enforcement suspended and
    every foreign key checked before it commits. It carries its own frozen copy
    of the DDL of the tables it changes, and guards every change with the shape
    it finds, so a second run is a no-op. It runs **after** the bootstrap DDL,
    which creates the tables the release adds — the sharing bookkeeping tables
    among them — and on a v3 file has already created an empty
    ``product_judgments``; :func:`_rename_judgments_table` is what reconciles
    that.
    """

    with _foreign_keys_checked_at_the_end(conn):
        _rename_judgments_table(conn)

        judgment_columns = _columns(conn, "product_judgments")
        if "draft_handle_snapshot" in judgment_columns:
            conn.execute(
                "ALTER TABLE product_judgments "
                "RENAME COLUMN draft_handle_snapshot TO product_ref"
            )
            judgment_columns = _columns(conn, "product_judgments")
        if "product_kind" not in judgment_columns:
            conn.execute(
                "ALTER TABLE product_judgments ADD COLUMN product_kind TEXT NOT NULL "
                "DEFAULT 'prenode' "
                "CHECK(product_kind IN ('prenode','file','directory','target_completion'))"
            )
        if "judged_hash" not in judgment_columns:
            conn.execute("ALTER TABLE product_judgments ADD COLUMN judged_hash TEXT")
        binding_stages = "stage_uid" not in judgment_columns
        if binding_stages:
            conn.execute("ALTER TABLE product_judgments ADD COLUMN stage_uid TEXT")

        if "resolved_hash" not in _columns(conn, "draft_resolution_targets"):
            conn.execute(
                "ALTER TABLE draft_resolution_targets ADD COLUMN resolved_hash TEXT"
            )

        _migrate_sharing_schema(conn)
        if binding_stages:
            _bind_verdicts_to_stages(conn)

        unwatermarked = _backfill_judged_hashes(conn)
        foreign = _foreign_target_judgments(conn)
        _backfill_resolved_hashes(conn)

    if unwatermarked:
        _migration_warning(
            "schema_migration_optimistic_judgments",
            f"The v3 to v4 migration bound {unwatermarked} "
            f"judgment{'s' if unwatermarked != 1 else ''} to current product hashes "
            "because there was no change-log watermark.",
            count=unwatermarked,
        )
    for judgment_id, judged_target, node_target in foreign:
        _migration_warning(
            "schema_migration_foreign_target_judgment",
            f"Judgment {judgment_id} no longer counts after the v3 to v4 migration. "
            f"It was cast under target {judged_target}, and its prenode belongs "
            f"to target {node_target}.",
            judgment_id=judgment_id,
            judged_target=judged_target,
            node_target=node_target,
        )


def migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Add the per-resolution content-dirty flag.

    The v4 ``resolved_hash`` remains the resolution-time watermark. Existing
    links start clean at upgrade, and the new default also covers an interrupted
    or retried migration without rewriting any hash or established flag value.
    The table guard lets this step run against subset fixtures; canonical
    bootstrap creates the table on a normal project or checkpoint conversion.
    """

    if not _table_exists(conn, "draft_resolution_targets"):
        return
    if "content_dirty" not in _columns(conn, "draft_resolution_targets"):
        conn.execute(
            "ALTER TABLE draft_resolution_targets ADD COLUMN content_dirty "
            "INTEGER NOT NULL DEFAULT 0 CHECK (content_dirty IN (0, 1))"
        )


def migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """Keep own concerns, discard inherited stamps and remove their storage."""
    if "flag_source_node_id" in _columns(conn, "nodes"):
        conn.execute(
            "UPDATE nodes SET flagged = 0, flag_reason = NULL WHERE flag_source_node_id IS NOT NULL"
        )
        conn.execute("DROP INDEX IF EXISTS idx_nodes_flag_source")
        if sqlite3.sqlite_version_info >= (3, 35, 0):
            conn.execute("ALTER TABLE nodes DROP COLUMN flag_source_node_id")
        else:
            _rebuild_nodes_for_v6(conn)
    if _table_exists(conn, "project_state_revisions"):
        conn.execute("DELETE FROM project_state_revisions WHERE revision_key = 'capability'")


def _nodes_ddl_without_flag_source() -> str:
    ddl, _ = _V4_TABLES["nodes"]
    return re.sub(r"^.*flag_source_node_id.*\n", "", ddl, flags=re.MULTILINE)


def _rebuild_nodes_for_v6(conn: sqlite3.Connection) -> None:
    """Fallback under the upgrade transaction with foreign keys suspended."""
    indexes = conn.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = 'nodes' AND type = 'index' AND sql IS NOT NULL"
    ).fetchall()
    sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'nodes'").fetchone()
    conn.execute(_nodes_ddl_without_flag_source().format(name="nodes_v6"))
    columns = ", ".join(sorted(_columns(conn, "nodes_v6")))
    conn.execute(f"INSERT INTO nodes_v6 ({columns}) SELECT {columns} FROM nodes")
    conn.execute("DROP TABLE nodes")
    conn.execute("ALTER TABLE nodes_v6 RENAME TO nodes")
    if sequence is not None:
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'nodes'")
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('nodes', ?)", (sequence[0],))
    for (sql,) in indexes:
        conn.execute(sql)


#: One entry per version step, keyed by the version being migrated from.
MIGRATORS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
    3: migrate_v3_to_v4,
    4: migrate_v4_to_v5,
    5: migrate_v5_to_v6,
}


def apply_migrations(
    conn: sqlite3.Connection,
    *,
    from_version: int,
    to_version: int,
    logger: ProjectLogger | None = None,
) -> list[int]:
    """Run the migration chain with the caller's project log, if it has one."""
    applied: list[int] = []
    token = _PROJECT_LOGGER.set(logger)
    try:
        for version in range(from_version, to_version):
            try:
                migrator = MIGRATORS[version]
            except KeyError:
                raise KeyError(
                    f"no migrator for schema v{version} -> v{version + 1}"
                ) from None
            migrator(conn)
            applied.append(version + 1)
    finally:
        _PROJECT_LOGGER.reset(token)
    return applied


__all__ = [
    "MIGRATORS",
    "add_unversioned_columns",
    "apply_migrations",
    "migrate_v1_to_v2",
    "migrate_v2_to_v3",
    "migrate_v3_to_v4",
    "migrate_v4_to_v5",
    "migrate_v5_to_v6",
]
