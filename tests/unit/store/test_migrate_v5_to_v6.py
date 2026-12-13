"""Upgrade the released v5 schema and its historical flag ownership."""

import json
import sqlite3
from pathlib import Path

import pytest

from openphysics.store import OpenPhysicsStore
from openphysics.store.migration import expected_schema_shape, schema_shape, upgrade_schema

_SCHEMA = Path(__file__).with_name("fixtures") / "schema_v5.sql"
_NOW = "2026-01-01T00:00:00Z"


def _seed(db):
    db.executescript(_SCHEMA.read_text())
    db.execute(
        "INSERT INTO targets (id, label, label_key, created_at, last_modified_at) "
        "VALUES ('g', 'Goal', 'goal', ?, ?)", (_NOW, _NOW),
    )
    for node_id, label, status, review in [
        (1, "T", "verified", "local_verified"),
        (2, "HAND_CLEARED", "provisional", "unreviewed"),
        (3, "STALE", "provisional", "local_verified"),
        (4, "EDIT_TIP", "provisional", "unreviewed"),
        (5, "OWNERLESS", "provisional", "unreviewed"),
        (6, "STAMPED", "provisional", "unreviewed"),
        (7, "REWIRE_TIP", "provisional", "unreviewed"),
        (8, "UNRELATED_REVIEW", "provisional", "local_verified"),
        (9, "REPOINTED", "provisional", "unreviewed"),
    ]:
        db.execute(
            """
            INSERT INTO nodes (node_id, uid, label, description, content, status,
                review_state, target_id, revision, created_at, created_by,
                updated_at, status_changed_at, status_changed_by)
            VALUES (?, ?, ?, 'd', 'c', ?, ?, 'g', 1, ?, 'human', ?, ?, 'human')
            """,
            (node_id, f"node-{node_id:016x}", label, status, review, _NOW, _NOW, _NOW),
        )
    db.executemany("INSERT INTO dependencies (node_id, depends_on_node_id) VALUES (?, ?)", [(2, 1), (6, 1), (9, 1)])
    db.execute("UPDATE nodes SET flagged = 1, flag_reason = 'standing concern' WHERE node_id = 1")
    db.execute(
        "UPDATE nodes SET flagged = 1, flag_reason = 'upstream flagged: T', "
        "flag_source_node_id = 1 WHERE node_id IN (3, 6)"
    )
    db.execute("UPDATE nodes SET flagged = 1, flag_reason = 'substantive edit: content' WHERE node_id = 4")
    db.execute("UPDATE nodes SET flagged = 1, flag_reason = 'upstream flagged: missing tip' WHERE node_id = 5")
    db.execute("UPDATE nodes SET flagged = 1, flag_reason = 'substantive edit: dependencies' WHERE node_id = 7")
    db.execute(
        "UPDATE nodes SET flagged = 1, flag_reason = 'upstream flagged: EDIT_TIP', "
        "flag_source_node_id = 4 WHERE node_id = 9"
    )
    db.execute(
        "INSERT INTO project_state_revisions (revision_key, revision, updated_at, updated_by) "
        "VALUES ('capability', 9, ?, 'system')", (_NOW,),
    )
    db.execute("UPDATE sqlite_sequence SET seq = 31 WHERE name = 'nodes'")
    db.commit()


@pytest.fixture
def old_workspace(project_root):
    store = OpenPhysicsStore(project_root)
    store.paths.ensure_dirs()
    store.paths.save_config(store.paths.load_config())
    with sqlite3.connect(store.paths.db_path) as db:
        _seed(db)
    return store


@pytest.mark.parametrize("fallback", [False, True])
def test_workspace_promotes_once_and_keeps_real_and_v5_orphan_concerns(old_workspace, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    old_workspace.ensure_project()
    old_workspace.ensure_project()
    expected = {
        "T": ("verified", "direct", None, "standing concern"),
        "HAND_CLEARED": ("provisional", "inherited", "T", "upstream flagged: T"),
        "STALE": ("verified", None, None, None),
        "EDIT_TIP": ("provisional", "direct", None, "substantive edit: content"),
        "OWNERLESS": ("provisional", "direct", None, "upstream flagged: missing tip"),
        "STAMPED": ("provisional", "inherited", "T", "upstream flagged: T"),
        "REWIRE_TIP": ("provisional", "direct", None, "substantive edit: dependencies"),
        "UNRELATED_REVIEW": ("provisional", None, None, None),
        "REPOINTED": ("provisional", "inherited", "T", "upstream flagged: T"),
    }
    assert {node.label: (node.status, node.flag_source, node.flag_inherited_from, node.flag_reason)
            for node in old_workspace.list_nodes()} == expected
    with sqlite3.connect(old_workspace.paths.db_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'nodes'").fetchone()[0] == 31
        assert db.execute("SELECT revision FROM project_state_revisions WHERE revision_key = 'capability'").fetchone() is None
        audit, verify = db.execute(
            "SELECT operation, node_label_snapshot, new_value FROM change_log ORDER BY id"
        ).fetchall()
        assert audit[:2] == ("flag_cascade", "Schema migration")
        payload = json.loads(audit[2])
        assert payload["cause"] == "migration"
        assert [(member["label"], member["source_label"]) for member in payload["stamped"]] == [
            ("HAND_CLEARED", "T"),
        ]
        assert [(member["label"], member["old_source_label"]) for member in payload["cleared"]] == [
            ("STALE", "T"),
        ]
        assert [
            (member["label"], member["old_source_label"], member["source_label"])
            for member in payload["repointed"]
        ] == [("REPOINTED", "EDIT_TIP", "T")]
        assert verify[:2] == ("verify", "STALE")
        assert schema_shape(db) == expected_schema_shape()
    for label, action, source in (
        ("HAND_CLEARED", "flagged", "T"), ("STALE", "unflagged", None), ("REPOINTED", "flagged", "T"),
    ):
        (history,) = old_workspace.get_node_full(label).flag_history
        assert (history.action, history.source_label) == (action, source)


def test_version_and_promotions_roll_back_together(old_workspace, monkeypatch):
    cls = type(old_workspace)
    promote = cls._promote_after_flag_migration

    def stop_after_promotion(self, db, before):
        promote(self, db, before)
        with sqlite3.connect(self.paths.db_path) as observer:
            assert observer.execute("PRAGMA user_version").fetchone()[0] == 5
            assert observer.execute("SELECT status FROM nodes WHERE label = 'STALE'").fetchone()[0] == "provisional"
            assert observer.execute("SELECT operation FROM change_log").fetchall() == []
        raise RuntimeError("interrupted inside the version transaction")

    monkeypatch.setattr(cls, "_promote_after_flag_migration", stop_after_promotion)
    with pytest.raises(RuntimeError, match="interrupted inside"):
        old_workspace.ensure_project()
    with sqlite3.connect(old_workspace.paths.db_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.execute("SELECT flag_source_node_id FROM nodes WHERE label = 'STALE'").fetchone()[0] == 1
        assert db.execute("SELECT operation FROM change_log").fetchall() == []
    monkeypatch.setattr(cls, "_promote_after_flag_migration", promote)
    old_workspace.ensure_project()
    assert old_workspace.get_node("STALE").node.status == "verified"


def test_v5_checkpoint_converts_without_workspace_promotions(tmp_path):
    with sqlite3.connect(tmp_path / "checkpoint.db") as db:
        _seed(db)
        upgrade_schema(db, 5)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert schema_shape(db) == expected_schema_shape()
        assert db.execute("SELECT operation FROM change_log").fetchall() == []
        assert db.execute("SELECT flagged, status FROM nodes WHERE label = 'STALE'").fetchone() == (0, "provisional")


def test_v5_clear_breaks_a_same_wording_replacement_binding(old_workspace):
    with sqlite3.connect(old_workspace.paths.db_path) as db:
        db.executemany(
            """
            INSERT INTO node_review_judgments (
                judgment_id, node_id, node_label_snapshot, actor, origin, verdict, feedback, created_at
            ) VALUES (?, 1, 'T', 'human', 'review', ?, ?, ?)
            """,
            [("judge-defect", "WARNING", "standing concern", _NOW),
             ("judge-pass", "NOISSUE", "first concern settled", _NOW)],
        )
        db.executemany(
            """
            INSERT INTO flag_history (uid, node_id, action, actor, reason, judgment_id, created_at)
            VALUES (?, 1, ?, 'human', 'standing concern', ?, ?)
            """,
            [("old-flag", "flagged", "judge-defect", _NOW),
             ("old-clear", "unflagged", "judge-pass", _NOW)],
        )
    # The v5 Pull installed the same concern words with no new flag event.
    old_workspace.ensure_project()
    detail = old_workspace.get_node_full("T")
    assert detail.node.flagged
    assert detail.active_flag_judgment is None
    assert detail.clear_suggestion_judgment is None
    assert old_workspace.sweep_agent_clearable_flags() == {"cleared": []}


def test_recovery_discards_a_stale_install_before_promoting(old_workspace, monkeypatch):
    from openphysics.sharing.install import install_activity_lock, new_locked_install_holder

    staging = ".openphysics/sharing/staging/failed-install"
    (old_workspace.paths.root / staging).mkdir(parents=True)
    with install_activity_lock(old_workspace.paths).acquire(), old_workspace._schema_bootstrap():
        token = new_locked_install_holder()
        old_workspace.begin_sharing_install(
            operation="pull", origin_id="origin-legacy", checkpoint_id="checkpoint-legacy",
            holder_token=token, staging_dir=staging, journal_path=f"{staging}/journal.jsonl",
        )
        old_workspace.set_sharing_install_phase("committing", holder_token=token)
    cls = type(old_workspace)
    promote = cls._promote_after_flag_migration

    def check_recovery(self, conn, before):
        assert conn.execute("SELECT COUNT(*) FROM sharing_install_state").fetchone()[0] == 0
        assert not (self.paths.root / staging).exists()
        promote(self, conn, before)

    monkeypatch.setattr(cls, "_promote_after_flag_migration", check_recovery)
    old_workspace.ensure_project()
    assert old_workspace.get_node("STALE").node.status == "verified"
