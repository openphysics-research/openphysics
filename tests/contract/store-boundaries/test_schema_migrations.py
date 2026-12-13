"""Forward-migration contract for databases persisted by earlier releases."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from openphysics.store import OpenPhysicsStore
from openphysics.store.migration import (
    SCHEMA_SQL,
    SCHEMA_VERSION,
    expected_schema_shape,
    schema_shape,
    upgrade_schema,
)
from openphysics.store.migrations import MIGRATORS, apply_migrations


_V1_AFFECTED_TABLES = """
CREATE TABLE provider_artifact_manifests (
    manifest_id TEXT PRIMARY KEY,
    manifest_version INTEGER NOT NULL,
    provider TEXT NOT NULL,
    provider_adapter_version TEXT NOT NULL,
    project_fingerprint TEXT,
    staffing_snapshot TEXT NOT NULL,
    settings_snapshot TEXT NOT NULL,
    capability_snapshot TEXT NOT NULL,
    source_inputs_hash TEXT NOT NULL,
    provider_inputs_hash TEXT NOT NULL,
    stale_check_hash TEXT NOT NULL,
    diagnostics_json TEXT,
    manifest_json TEXT NOT NULL,
    generated_at TEXT NOT NULL
);
CREATE INDEX idx_provider_artifact_manifests_provider
    ON provider_artifact_manifests(provider, generated_at);

CREATE TABLE agent_sessions (
    session_id TEXT PRIMARY KEY,
    display_name TEXT,
    session_kind TEXT NOT NULL,
    brief_id TEXT,
    staffing_snapshot TEXT NOT NULL,
    role_attribution TEXT,
    role_attribution_confidence TEXT NOT NULL DEFAULT 'unattributed',
    role_attribution_note TEXT,
    provider TEXT,
    model TEXT,
    transcript_path TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    session_id_from_transcript TEXT,
    role_attribution_from_transcript TEXT,
    attribution_drift_diagnostic TEXT,
    current_turn_started_at TEXT,
    full_snapshot_served_at TEXT,
    composed_bundle_hash TEXT,
    last_served_revisions TEXT,
    last_served_settings TEXT,
    last_served_at TEXT,
    last_served_instructions TEXT,
    last_served_digest TEXT
);

CREATE TABLE attention_acks (
    item_id TEXT PRIMARY KEY,
    acked_at TEXT NOT NULL
);

CREATE TABLE node_review_judgments (
    judgment_id TEXT PRIMARY KEY,
    node_id INTEGER,
    node_label_snapshot TEXT NOT NULL,
    role_set TEXT,
    actor TEXT NOT NULL,
    author_user TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL,
    suggested_diff TEXT,
    feedback TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_node_review_judgments_node
    ON node_review_judgments(node_id);
CREATE INDEX idx_node_review_judgments_created
    ON node_review_judgments(created_at);
"""


def _seed_v1_database(store: OpenPhysicsStore) -> None:
    store.paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.executescript(_V1_AFFECTED_TABLES)
        conn.execute(
            """
            INSERT INTO agent_sessions (
                session_id, session_kind, staffing_snapshot,
                role_attribution_confidence, started_at
            ) VALUES ('session-old', 'main', '{"assistant": "assistant"}',
                      'unattributed', '2026-08-01T00:00:00Z')
            """
        )
        conn.execute(
            "INSERT INTO attention_acks VALUES "
            "('ack-old', '2026-08-01T00:00:00Z')"
        )
        conn.execute(
            """
            INSERT INTO node_review_judgments (
                judgment_id, node_label_snapshot, actor, verdict, feedback,
                created_at
            ) VALUES ('judgment-old', 'N', 'agent', 'NOISSUE', 'sound',
                      '2026-08-01T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO provider_artifact_manifests (
                manifest_id, manifest_version, provider,
                provider_adapter_version, staffing_snapshot, settings_snapshot,
                capability_snapshot, source_inputs_hash, provider_inputs_hash,
                stale_check_hash, manifest_json, generated_at
            ) VALUES ('manifest-old', 1, 'codex', '1', '{}', '{}', '{}',
                      'source', 'provider', 'stale', '{}',
                      '2026-08-01T00:00:00Z')
            """
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()


def test_a_migrator_exists_for_every_version_step() -> None:
    missing = [version for version in range(1, SCHEMA_VERSION) if version not in MIGRATORS]
    assert not missing, f"missing schema migration step(s): {missing}"


def test_apply_migrations_raises_on_a_missing_step() -> None:
    with sqlite3.connect(":memory:") as conn:
        with pytest.raises(KeyError, match="no migrator"):
            apply_migrations(
                conn,
                from_version=SCHEMA_VERSION,
                to_version=SCHEMA_VERSION + 1,
            )


def test_v1_database_upgrades_without_losing_live_rows(tmp_path) -> None:
    project = tmp_path / "upgrade"
    project.mkdir()
    store = OpenPhysicsStore(project)
    _seed_v1_database(store)

    store.ensure_project()

    roster = '{"assistant": "assistant"}'
    expected_hash = hashlib.sha256(roster.encode("utf-8")).hexdigest()
    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        session = conn.execute(
            "SELECT staffing_snapshot_hash FROM agent_sessions "
            "WHERE session_id = 'session-old'"
        ).fetchone()
        assert session == (expected_hash,)
        snapshot = conn.execute(
            "SELECT snapshot_json FROM staffing_snapshots WHERE snapshot_hash = ?",
            (expected_hash,),
        ).fetchone()
        assert snapshot == (roster,)
        judgment = conn.execute(
            "SELECT origin FROM node_review_judgments "
            "WHERE judgment_id = 'judgment-old'"
        ).fetchone()
        assert judgment == ("review",)
        provider_index = [
            row[2]
            for row in conn.execute(
                "PRAGMA index_info(idx_provider_artifact_manifests_provider)"
            )
        ]
        assert provider_index == ["provider"]
        assert conn.execute(
            "SELECT COUNT(*) FROM provider_artifact_manifests "
            "WHERE manifest_id = 'manifest-old'"
        ).fetchone()[0] == 1

        # The release step is safe to retry even against the retained v1-only
        # columns: every material change above is already present and is left
        # untouched on the second pass.
        assert apply_migrations(conn, from_version=1, to_version=2) == [2]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    assert store.list_acked_attention_ids() == {"ack-old"}
    store.ack_attention_item("ack-new")
    assert store.list_acked_attention_ids() == {"ack-old", "ack-new"}

    # The writers only bind the content-addressed roster hash, so a migrated
    # database must accept a brand-new session row through the real writer.
    store.upsert_session_record(
        {
            "session_id": "session-new",
            "session_kind": "main",
            "staffing_snapshot": {"assistant": "assistant"},
            "started_at": "2026-08-23T00:00:00Z",
        }
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT staffing_snapshot_hash FROM agent_sessions "
            "WHERE session_id = 'session-new'"
        ).fetchone()
    assert row is not None and row[0]


def test_v2_database_gains_the_proposal_vestibule(tmp_path) -> None:
    project = tmp_path / "v2-upgrade"
    project.mkdir()
    store = OpenPhysicsStore(project)
    store.ensure_project()

    # A released-v2 database is the current shape minus the vestibule: the
    # only schema change since the v2 baseline is this table and its index.
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("DROP INDEX idx_node_edit_proposals_subject")
        conn.execute("DROP TABLE node_edit_proposals")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()

    store.ensure_project()

    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(node_edit_proposals)")
        }
        assert {
            "id",
            "subject_node_id",
            "subject_label_snapshot",
            "content",
            "description",
            "dependencies",
            "variables_introduced",
            "variables_used",
            "assumptions",
            "base_hash",
            "rationale",
            "proposer",
            "created_at",
        } <= columns
        index_columns = [
            row[2]
            for row in conn.execute(
                "PRAGMA index_info(idx_node_edit_proposals_subject)"
            )
        ]
        assert index_columns == ["subject_node_id"]

        # The release step is safe to retry against a database that already
        # carries the vestibule.
        assert apply_migrations(conn, from_version=2, to_version=3) == [3]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_migrate_v2_to_v3_creates_the_vestibule_standalone() -> None:
    with sqlite3.connect(":memory:") as conn:
        conn.execute(
            "CREATE TABLE nodes (node_id INTEGER PRIMARY KEY AUTOINCREMENT)"
        )
        assert apply_migrations(conn, from_version=2, to_version=3) == [3]
        columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(node_edit_proposals)")
        }
        assert "subject_node_id" in columns


def test_current_shape_with_v1_stamp_migrates_idempotently(tmp_path) -> None:
    project = tmp_path / "current-shape"
    project.mkdir()
    store = OpenPhysicsStore(project)
    store.ensure_project()
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()

    store.ensure_project()
    store.ensure_project()

    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_newer_database_is_not_downgraded(tmp_path) -> None:
    project = tmp_path / "newer"
    project.mkdir()
    store = OpenPhysicsStore(project)
    store.ensure_project()
    future_version = SCHEMA_VERSION + 1
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(f"PRAGMA user_version = {future_version}")
        conn.commit()

    with pytest.raises(RuntimeError, match="newer than this OpenPhysics build"):
        store.ensure_project()

    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == future_version


def test_v4_upgrade_adds_content_dirty_without_rewriting_hashes() -> None:
    """Upgrade an actual v4 table shape and compare it with a fresh v5 schema."""
    fresh = sqlite3.connect(":memory:")
    upgraded = sqlite3.connect(":memory:")
    try:
        fresh.executescript(SCHEMA_SQL)
        upgraded.executescript(SCHEMA_SQL)
        upgraded.execute(
            "ALTER TABLE draft_resolution_targets DROP COLUMN content_dirty"
        )
        upgraded.execute(
            "INSERT INTO targets (id, label, label_key, created_at, last_modified_at) "
            "VALUES ('target-v4', 'Target', 'target', 'created', 'updated')"
        )
        upgraded.execute(
            "INSERT INTO draft_handles (draft_handle, uid, target_id, revision, created_at) "
            "VALUES ('draft:v4', 'stage-v4', 'target-v4', 3, 'created')"
        )
        resolved_hash = "a" * 64
        upgraded.execute(
            "INSERT INTO draft_resolution_targets (draft_handle, resolved_node_uid, "
            "resolved_label_snapshot, resolved_hash) VALUES (?, ?, ?, ?)",
            ("draft:v4", "node-v4", "Product", resolved_hash),
        )
        upgraded.execute("PRAGMA user_version = 4")

        upgrade_schema(upgraded, 4)

        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert schema_shape(upgraded) == schema_shape(fresh)
        assert upgraded.execute(
            "SELECT resolved_hash, content_dirty FROM draft_resolution_targets"
        ).fetchone() == (resolved_hash, 0)
        dirty_column = {
            row[1]: row
            for row in upgraded.execute(
                "PRAGMA table_info(draft_resolution_targets)"
            )
        }["content_dirty"]
        assert dirty_column[3] == 1
        assert dirty_column[4] == "0"

        # A retry leaves state established after the initial upgrade alone.
        upgraded.execute(
            "UPDATE draft_resolution_targets SET content_dirty = 1"
        )
        assert apply_migrations(upgraded, from_version=4, to_version=5) == [5]
        assert upgraded.execute(
            "SELECT resolved_hash, content_dirty FROM draft_resolution_targets"
        ).fetchone() == (resolved_hash, 1)
        with pytest.raises(sqlite3.IntegrityError):
            upgraded.execute(
                "UPDATE draft_resolution_targets SET content_dirty = 2"
            )
    finally:
        fresh.close()
        upgraded.close()


def test_v4_migrator_tolerates_a_subset_without_resolution_targets() -> None:
    with sqlite3.connect(":memory:") as conn:
        assert apply_migrations(conn, from_version=4, to_version=5) == [5]
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'draft_resolution_targets'"
        ).fetchone() is None


#: The frozen v3 `SCHEMA_SQL` the v3 -> v4 step's own tests build from.
_V3_SCHEMA = Path(__file__).parents[2] / "unit" / "store" / "fixtures" / "schema_v3.sql"

#: The tables a project's initialization seeds, and the local state a checkpoint's
#: database leaves empty.
_LOCAL_TABLES = (
    "project_state_revisions",
    "project_guidance",
    "project_state_values",
    "staffing_snapshots",
    "version_transitions",
    "provider_artifact_manifests",
    "turns",
)


def test_the_migrators_run_on_a_database_whose_local_tables_are_empty(tmp_path) -> None:
    """Per data-model.md §"Schema Version": a checkpoint's database is created
    from `SCHEMA_SQL` alone and a receiver converts one stamped below its own
    version with `upgrade_schema` alone, so the migrators run on a database that
    holds family rows and none of a project's initialization rows. The chain
    completes, stamps the current version, keeps the rows, seeds nothing, and
    leaves the shape of a database this build creates, which a checkpoint's
    converted database is compared against (sharing.md § Reading a checkpoint,
    step 3)."""
    conn = sqlite3.connect(tmp_path / "checkpoint.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_V3_SCHEMA.read_text(encoding="utf-8"))
    now = "2026-09-01T10:00:00Z"
    conn.execute(
        "INSERT INTO targets (id, label, label_key, state, revision, created_at, "
        "last_modified_at) VALUES ('target-a', 'A', 'a', 'ready', 1, ?, ?)",
        (now, now),
    )
    for node_id, label, status in ((1, "draft:P", "prenode"), (2, "B", "provisional")):
        conn.execute(
            "INSERT INTO nodes (node_id, uid, label, description, content, status, "
            "created_at, created_by, updated_at, status_changed_at, "
            "status_changed_by, paper_references, target_id, revision) "
            "VALUES (?, ?, ?, 'd', 'c', ?, ?, 'agent', ?, ?, 'agent', '[]', "
            "'target-a', 1)",
            (node_id, f"node-{node_id:016x}", label, status, now, now, now),
        )
    conn.execute(
        "INSERT INTO draft_handles (draft_handle, origin_node_id, resolution_state, "
        "description, declared_dependencies, created_at) "
        "VALUES ('draft:P', 1, 'open', 'd', '[]', ?)",
        (now,),
    )
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    for table in _LOCAL_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table

    upgrade_schema(conn, 3)
    conn.commit()

    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    for table in _LOCAL_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert conn.execute("SELECT label, target_id FROM nodes ORDER BY node_id").fetchall() == [
        ("draft:P", "target-a"),
        ("B", "target-a"),
    ]
    stage = conn.execute(
        "SELECT uid, target_id, revision FROM draft_handles WHERE draft_handle = 'draft:P'"
    ).fetchone()
    assert stage[0].startswith("stage-") and stage[1:] == ("target-a", 1)
    assert schema_shape(conn) == expected_schema_shape()
    conn.close()
