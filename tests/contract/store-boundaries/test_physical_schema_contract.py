"""Physical-schema contract: per the data-model contract (data-model.md) §"Physical Schema (SQLite)".

Per the docs: "The implementation DDL must preserve these table names, key
columns, enum checks, FK behaviors, uniqueness constraints, and index families.
Column order is not meaningful; column presence and semantics are."

This contract test creates a fresh database from `SCHEMA_SQL`, then asserts:

- every required table exists;
- every required column is present on the right table;
- FK behaviors named in the docs (`ON DELETE CASCADE`, `ON DELETE RESTRICT`,
  `ON DELETE SET NULL`) appear on the documented relationships;
- the required uniqueness constraints are in place;
- the required indexes are in place.

When the docs add or rename a column / index, this test fails on the next run
unless the implementation tracks the change. This is the gate that catches
mismatches between documented physical contract and DDL.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store.migration import SCHEMA_SQL, SCHEMA_VERSION


REQUIRED_COLUMNS: dict[str, set[str]] = {
    "nodes": {
        "author_user",
        "uid",
        "node_id",
        "label",
        "description",
        "content",
        "status",
        "review_state",
        "reviewed_at",
        "reviewed_by",
        "flagged",
        "flag_reason",
        "created_at",
        "created_by",
        "updated_at",
        "status_changed_at",
        "status_changed_by",
        "notes",
        "paper_references",
        "provenance_report_id",
        "target_id",
        "revision",
        "origin_role_set",
    },
    "dependencies": {"node_id", "depends_on_node_id"},
    "tags": {"node_id", "tag"},
    "node_variables": {"node_id", "variable", "role"},
    "node_assumptions": {"node_id", "assumption"},
    "node_annotations": {"uid", "annotation_id", "node_id", "content", "actor", "created_at", "updated_at"},
    "node_layout": {"node_id", "x", "y", "updated_at"},
    "provenance": {
        "uid",
        "provenance_id",
        "node_id",
        "backend",
        "input",
        "output",
        "libraries_json",
        "session_id",
        "created_at",
    },
    "flag_history": {
        "author_user",
        "uid",
        "flag_event_id",
        "node_id",
        "action",
        "reason",
        "source_node_id",
        "actor",
        "created_at",
    },
    "draft_handles": {
        "draft_handle",
        "uid",
        "origin_node_id",
        "target_id",
        "revision",
        "resolution_state",
        "description",
        "declared_dependencies",
        "resolution_note",
        "created_at",
        "resolved_at",
        "resolved_by",
    },
    "draft_resolution_targets": {
        "draft_handle",
        "resolved_node_id",
        "resolved_node_uid",
        "resolved_label_snapshot",
        "sort_order",
        "resolved_hash",
        "content_dirty",
    },
    "node_edit_proposals": {
        "id",
        "uid",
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
    },
    "communications": {
        "author_user",
        "id",
        "kind",
        "target_id",
        "revision",
        "round",
        "role_set",
        "payload_json",
        "provenance_ids_json",
        "brief_id",
        "created_at",
    },
    "product_judgments": {
        "author_user",
        "judgment_id",
        "product_kind",
        "product_ref",
        "node_id",
        "stage_uid",
        "node_label_snapshot",
        "judged_hash",
        "round",
        "target_id",
        "revision",
        "brief_id",
        "report_id",
        "critic_role_set",
        "verdict",
        "suggested_diff",
        "feedback",
        "created_at",
    },
    "targets": {
        "author_user",
        "id",
        "label",
        "label_key",
        "type",
        "deliverables",
        "suggested_stages",
        "suggested_nodes",
        "one_off_instructions",
        "make_plan_if_none_present",
        "state",
        "active",
        "dependencies",
        "revision",
        "created_at",
        "last_modified_at",
    },
    "project_guidance_entries": {
        "author_user",
        "id",
        "content",
        "enabled",
        "ordering",
        "author_kind",
        "author_role",
        "tags",
        "created_at",
        "updated_at",
    },
    "project_state_values": {"key", "value_json", "source", "updated_at"},
    "project_state_revisions": {"revision_key", "revision", "updated_at", "updated_by"},
    "provider_artifact_manifests": {
        "manifest_id",
        "manifest_version",
        "provider",
        "provider_adapter_version",
        "staffing_snapshot",
        "settings_snapshot",
        "capability_snapshot",
        "source_inputs_hash",
        "provider_inputs_hash",
        "stale_check_hash",
        "diagnostics_json",
        "manifest_json",
        "generated_at",
    },
    "agent_sessions": {
        "session_id",
        "display_name",
        "session_kind",
        "brief_id",
        "staffing_snapshot_hash",
        "role_attribution",
        "role_attribution_confidence",
        "provider",
        "model",
        "transcript_path",
        "started_at",
        "ended_at",
    },
    "delegation_events": {
        "delegation_event_id",
        "provider",
        "parent_session_id",
        "child_session_id",
        "spawn_at",
        "observed_at",
        "provider_action",
        "prompt_hash",
        "requested_model",
        "requested_effort",
        "requested_context_policy",
        "inferred_roles",
        "inferred_targets",
        "inferred_deliverables",
        "confidence",
        "evidence_note",
    },
    "turns": {"turn_id", "session_id", "turn_index", "started_at", "ended_at", "tool_calls", "openphysics_writes"},
    "change_log": {
        "author_user",
        "uid",
        "id",
        "session_id",
        "turn_id",
        "attribution_status",
        "node_id",
        "node_label_snapshot",
        "cascade_id",
        "cascade_anchor_label",
        "target_kind",
        "target_id",
        "target_label_snapshot",
        "operation",
        "actor",
        "field",
        "old_value",
        "new_value",
        "reason",
        "created_at",
    },
    "papers": {
        "paper_id",
        "inspire_texkey",
        "arxiv_id",
        "doi",
        "folder",
        "title",
        "authors_json",
        "abstract",
        "publication_year",
        "bibtex",
        "relevance",
        "tier",
        "main_tex",
        "eq_index_status",
        "added_at",
        "updated_at",
    },
    "paper_authors": {"paper_id", "position", "name", "name_normalized"},
    "paper_tags": {"paper_id", "tag"},
    "paper_old_folders": {"paper_id", "old_folder"},
    "session_artifact_records": {
        "uid",
        "record_id",
        "subagent_session_id",
        "artifact_kind",
        "artifact_ref",
        "recorded_at",
    },
    "paper_notes": {
        "author_user",
        "note_id",
        "paper_id",
        "author_role",
        "file_path",
        "target_id",
        "created_at",
        "updated_at",
    },
    # data-model.md §Cluster Graph records the cluster table set and defers the
    # rest of their column-level schema to cluster-graph-design.md §3, so only
    # the documented travel identity is pinned here.
    "cluster_graphs": {"cluster_graph_id", "uid"},
    "cluster_nodes": {
        "cluster_id",
        "uid",
        "cluster_graph_id",
        "label",
        "summary",
        "member_ids",
        "parent_cluster_id",
        "quality_warnings",
        "created_at",
        "updated_at",
    },
    "sharing_origins": {
        "origin_id",
        "label",
        "audience",
        "format_version",
        "folder_path",
        "attached_at",
        "last_seen_at",
    },
    "sharing_drafts": {
        "origin_id",
        "base_checkpoint",
        "base_adopted_at",
        "base_scope_json",
        "scope_json",
        "updated_at",
    },
    "sharing_pending_sources": {
        "pending_source_id",
        "origin_id",
        "source_checkpoint",
        "kind",
        "scope_json",
        "revisit",
        "considered_at",
        "consideration_seq",
        "research_published",
    },
    "sharing_source_units": {
        "pending_source_id",
        "family",
        "unit_id",
        "disposition",
        "decided_at",
    },
    "sharing_identity_events": {
        "event_id",
        "pending_source_id",
        "unit_family",
        "unit_id",
        "kind",
        "member_family",
        "source_ref",
        "local_ref",
        "decision",
        "decided_at",
    },
    "sharing_publish_attempts": {
        "attempt_id",
        "origin_id",
        "checkpoint_id",
        "manifest_json",
        "state",
        "detail",
        "started_at",
        "updated_at",
    },
    "sharing_install_state": {
        "marker_id",
        "operation",
        "origin_id",
        "checkpoint_id",
        "phase",
        "holder_token",
        "staging_dir",
        "journal_path",
        "started_at",
        "updated_at",
    },
    "checkpoint_files": {"family", "anchor", "path", "object_hash"},
    "checkpoint_directory_members": {"family", "unit_id", "path", "object_hash"},
}

PROHIBITED_TABLES: frozenset[str] = frozenset({
    # Reserved-but-not-shipping per daemon-api-contract.md.
    "blocker_reports",
    # Retired schema names that must not reappear.
    "session_briefs",
    "work_plans",
})


REQUIRED_INDEXES: dict[str, set[str]] = {
    # idx-name -> table
    "idx_changelog_session": {"change_log"},
    "idx_changelog_turn": {"change_log"},
    "idx_changelog_node": {"change_log"},
    "idx_changelog_target": {"change_log"},
    "idx_changelog_time": {"change_log"},
    "idx_communications_target": {"communications"},
    "idx_communications_kind": {"communications"},
    "idx_product_judgments_node": {"product_judgments"},
    "idx_product_judgments_report": {"product_judgments"},
    "idx_product_judgments_round": {"product_judgments"},
    "idx_product_judgments_brief": {"product_judgments"},
    "idx_product_judgments_created": {"product_judgments"},
    "idx_deps_depends_on": {"dependencies"},
    "idx_tags_tag": {"tags"},
    "idx_node_edit_proposals_subject": {"node_edit_proposals"},
    "idx_nodes_target": {"nodes"},
    "idx_draft_handles_target": {"draft_handles"},
    "idx_sharing_pending_sources_origin": {"sharing_pending_sources"},
    "idx_sharing_identity_events_unit": {"sharing_identity_events"},
    "idx_sharing_publish_attempts_origin_state": {"sharing_publish_attempts"},
}


@pytest.fixture(scope="module")
def fresh_db(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    path = tmp_path_factory.mktemp("schema") / "graph.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _all_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }


def _all_indexes(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def test_schema_version_matches_pragma(fresh_db: sqlite3.Connection) -> None:
    # The literal advances when a release changes the schema; the release gate
    # ties each bump to a complete migration chain.
    pragma_value = fresh_db.execute("PRAGMA user_version").fetchone()[0]
    assert pragma_value == SCHEMA_VERSION


def test_all_required_tables_present(fresh_db: sqlite3.Connection) -> None:
    tables = _all_tables(fresh_db)
    missing = sorted(set(REQUIRED_COLUMNS) - tables)
    assert not missing, f"required tables missing from SCHEMA_SQL: {missing}"


def test_no_prohibited_tables_present(fresh_db: sqlite3.Connection) -> None:
    tables = _all_tables(fresh_db)
    present = sorted(PROHIBITED_TABLES & tables)
    assert not present, f"reserved-but-not-shipping tables must not exist: {present}"


def test_change_log_target_kind_enum_is_enforced(tmp_path: Path) -> None:
    """`change_log.target_kind` is a closed enumeration (`node`, `target`,
    `paper`) backed by a CHECK, so a writer drifting to an undocumented kind
    fails loudly instead of silently widening the column."""
    conn = sqlite3.connect(tmp_path / "enum.db")
    conn.executescript(SCHEMA_SQL)
    insert = (
        "INSERT INTO change_log (uid, target_kind, operation, actor, created_at) "
        "VALUES (?, ?, 'op', 'agent', '2026-01-01T00:00:00Z')"
    )
    for kind in ("node", "target", "paper"):
        conn.execute(insert, (f"chg-test-{kind}", kind))
    # `guidance` was documented as a valid kind but is written nowhere in code,
    # so it is intentionally excluded from the enum.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("chg-test-guidance", "guidance"))
    conn.close()


@pytest.mark.parametrize("table,required_columns", sorted(REQUIRED_COLUMNS.items()))
def test_table_has_required_columns(
    fresh_db: sqlite3.Connection, table: str, required_columns: set[str]
) -> None:
    present = _table_columns(fresh_db, table)
    missing = sorted(required_columns - present)
    assert not missing, (
        f"{table} is missing required column(s) per data-model.md: {missing}"
    )


@pytest.mark.parametrize("index_name", sorted(REQUIRED_INDEXES))
def test_required_indexes_present(
    fresh_db: sqlite3.Connection, index_name: str
) -> None:
    indexes = _all_indexes(fresh_db)
    assert index_name in indexes, (
        f"required index missing from SCHEMA_SQL per data-model.md: {index_name}"
    )


def test_dependencies_fk_behaviors(fresh_db: sqlite3.Connection) -> None:
    """`dependencies.node_id` cascades on parent delete; `depends_on_node_id` restricts."""
    rows = list(fresh_db.execute("PRAGMA foreign_key_list(dependencies)"))
    by_from = {row["from"]: row for row in rows}
    assert "node_id" in by_from
    assert by_from["node_id"]["on_delete"].upper() == "CASCADE"
    assert "depends_on_node_id" in by_from
    assert by_from["depends_on_node_id"]["on_delete"].upper() == "RESTRICT"


def test_nodes_provenance_report_id_fk_set_null(fresh_db: sqlite3.Connection) -> None:
    rows = list(fresh_db.execute("PRAGMA foreign_key_list(nodes)"))
    matches = [row for row in rows if row["from"] == "provenance_report_id"]
    assert matches, "nodes.provenance_report_id must declare an FK to communications(id)"
    fk = matches[0]
    assert fk["table"] == "communications"
    assert fk["to"] == "id"
    assert fk["on_delete"].upper() == "SET NULL"


def test_nodes_target_id_fk_restricts(fresh_db: sqlite3.Connection) -> None:
    """Every node belongs to a target, so the column is NOT NULL and the FK
    restricts: the target is the record of which loop produced the node, and the
    target-deletion guard refuses a target that still carries one."""
    rows = list(fresh_db.execute("PRAGMA foreign_key_list(nodes)"))
    matches = [row for row in rows if row["from"] == "target_id"]
    assert matches, "nodes.target_id must declare an FK to targets(id)"
    fk = matches[0]
    assert fk["table"] == "targets"
    assert fk["to"] == "id"
    assert fk["on_delete"].upper() == "RESTRICT"
    info = {row[1]: row for row in fresh_db.execute("PRAGMA table_info(nodes)")}
    assert info["target_id"][3] == 1, "nodes.target_id must be NOT NULL"
    assert info["revision"][3] == 1, "nodes.revision must be NOT NULL"


def test_draft_handles_stage_identity(fresh_db: sqlite3.Connection) -> None:
    """A Stage carries its own travel identity and its stored loop; the loop's
    target restricts deletion exactly as a node's does."""
    info = {row[1]: row for row in fresh_db.execute("PRAGMA table_info(draft_handles)")}
    for column in ("uid", "target_id", "revision"):
        assert info[column][3] == 1, f"draft_handles.{column} must be NOT NULL"
    rows = list(fresh_db.execute("PRAGMA foreign_key_list(draft_handles)"))
    matches = [row for row in rows if row["from"] == "target_id"]
    assert matches, "draft_handles.target_id must declare an FK to targets(id)"
    assert matches[0]["table"] == "targets"
    assert matches[0]["on_delete"].upper() == "RESTRICT"


def test_draft_resolution_targets_carry_the_product_uid(
    fresh_db: sqlite3.Connection,
) -> None:
    """The resolution row keeps the product's travel identity as a value, unique
    per handle, while the primary key stays on the label snapshot."""
    info = {
        row[1]: row
        for row in fresh_db.execute("PRAGMA table_info(draft_resolution_targets)")
    }
    assert info["resolved_node_uid"][3] == 1
    assert info["resolved_node_uid"][5] == 0, "the PK stays on the label snapshot"
    assert info["draft_handle"][5] == 1
    assert info["resolved_label_snapshot"][5] == 2
    assert info["content_dirty"][3] == 1
    assert info["content_dirty"][4] == "0"
    unique_sets = []
    for index in fresh_db.execute("PRAGMA index_list(draft_resolution_targets)"):
        if not index["unique"]:
            continue
        unique_sets.append(
            tuple(
                row["name"]
                for row in fresh_db.execute(f"PRAGMA index_info({index['name']})")
            )
        )
    assert ("draft_handle", "resolved_node_uid") in unique_sets


def test_product_judgments_fks(fresh_db: sqlite3.Connection) -> None:
    rows = list(fresh_db.execute("PRAGMA foreign_key_list(product_judgments)"))
    by_from = {row["from"]: row for row in rows}
    assert by_from["node_id"]["table"] == "nodes"
    assert by_from["node_id"]["on_delete"].upper() == "SET NULL"
    assert by_from["report_id"]["table"] == "communications"
    assert by_from["report_id"]["on_delete"].upper() == "SET NULL"


def test_a_prenode_verdict_holds_its_stage_by_uid_as_a_value(
    fresh_db: sqlite3.Connection,
) -> None:
    """`stage_uid` is the Stage's travel identity stored as a value: nullable,
    since only a prenode verdict carries one, and no foreign key, so the verdict
    outlives its Stage (data-model.md, `product_judgments`)."""
    info = {
        row[1]: row for row in fresh_db.execute("PRAGMA table_info(product_judgments)")
    }
    assert str(info["stage_uid"][2]).upper() == "TEXT"
    assert info["stage_uid"][3] == 0
    assert "stage_uid" not in {
        row["from"]
        for row in fresh_db.execute("PRAGMA foreign_key_list(product_judgments)")
    }


def test_targets_label_uniqueness(fresh_db: sqlite3.Connection) -> None:
    """`targets.label_key` must be UNIQUE.

    Targets are referenced by their label (the internal id is never exposed to
    agents), so the normalized label key must be unique for that reference to
    resolve to exactly one target. `label_key` carries the case/spacing-
    insensitive form; `label` stays as authored for display.
    """
    indexes = list(fresh_db.execute("PRAGMA index_list(targets)"))
    unique_indexes = [row for row in indexes if row["unique"]]
    found = False
    for index in unique_indexes:
        columns = tuple(
            row["name"]
            for row in fresh_db.execute(f"PRAGMA index_info({index['name']})").fetchall()
        )
        if set(columns) == {"label_key"}:
            found = True
            break
    assert found, "targets must have a UNIQUE(label_key) index"


def test_communications_has_no_tuple_uniqueness(fresh_db: sqlite3.Connection) -> None:
    """`communications` carries NO uniqueness constraint on the brief tuple.

    Row identity is `id` (data-model.md §Communications). Brief writes are
    governed by the application: a targeted brief's open-row lookup + pin-gate,
    targetless briefs and relays append-only, a report keyed on `brief_id`. A DB
    `UNIQUE(target_id, revision, round, role_set, kind)` would forbid the
    legitimate coexistence of same-tuple rows (a reported round and its re-run,
    two targetless dispatches) and could only raise `IntegrityError`, never the
    pin-gate's recovery message.
    """
    indexes = list(fresh_db.execute("PRAGMA index_list(communications)"))
    for index in indexes:
        if not index["unique"]:
            continue
        columns = {
            row["name"]
            for row in fresh_db.execute(f"PRAGMA index_info({index['name']})").fetchall()
        }
        assert columns != {"target_id", "revision", "round", "role_set", "kind"}, (
            "communications must NOT carry the retired brief uniqueness tuple index"
        )


def test_communications_round_is_nullable(fresh_db: sqlite3.Connection) -> None:
    """Per data-model.md §"communications", `round` is documented as nullable."""
    rows = list(fresh_db.execute("PRAGMA table_info(communications)"))
    round_col = next((row for row in rows if row["name"] == "round"), None)
    assert round_col is not None, "communications.round column missing"
    # PRAGMA table_info `notnull` column is 0 when NULL is allowed.
    assert round_col["notnull"] == 0, (
        "communications.round must be nullable per data-model.md"
    )


def test_project_guidance_entries_uses_id_and_ordering(fresh_db: sqlite3.Connection) -> None:
    """Per data-model.md, `project_guidance_entries` uses `id` PK and `ordering`."""
    cols = _table_columns(fresh_db, "project_guidance_entries")
    assert "id" in cols
    assert "ordering" in cols
    assert "entry_id" not in cols
    assert "sort_order" not in cols


def test_paper_notes_uses_note_id_and_has_updated_at(fresh_db: sqlite3.Connection) -> None:
    """Per data-model.md, `paper_notes` exposes `note_id` and `updated_at`."""
    cols = _table_columns(fresh_db, "paper_notes")
    assert "note_id" in cols
    assert "updated_at" in cols
    assert "id" not in cols


def test_project_state_revisions_seeds_documented_domains(tmp_path: Path) -> None:
    """Per data-model.md §"project_state_revisions", every documented domain must be seeded."""
    from openphysics.store import ensure_project

    project_root = tmp_path / "revision-seed-project"
    project_root.mkdir()
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        rows = conn.execute(
            "SELECT revision_key FROM project_state_revisions"
        ).fetchall()
    seeded = {row[0] for row in rows}
    required = {
        "settings",
        "staffing",
        "guidance",
        "targets",
        "graph",
        "literature",
        "adapter_bundle",
    }
    missing = sorted(required - seeded)
    assert not missing, (
        f"project_state_revisions is missing seeded rows for documented domains: {missing}"
    )


def _sharing_origin(conn: sqlite3.Connection, origin_id: str = "origin-1") -> str:
    conn.execute(
        "INSERT INTO sharing_origins (origin_id, label, audience, "
        "format_version, folder_path, attached_at) "
        "VALUES (?, 'Group', 'collaborators', 1, '/tmp/o', "
        "'2026-01-01T00:00:00Z')",
        (origin_id,),
    )
    return origin_id


def _sharing_pending(
    conn: sqlite3.Connection, origin_id: str, source: str = "cp-1"
) -> str:
    conn.execute(
        "INSERT INTO sharing_pending_sources (pending_source_id, origin_id, "
        "source_checkpoint, kind, scope_json, revisit, considered_at, "
        "consideration_seq) "
        "VALUES ('psrc-1', ?, ?, 'full', '[]', 0, '2026-01-01T00:00:00Z', 1)",
        (origin_id, source),
    )
    return "psrc-1"


def test_sharing_enum_checks_are_enforced(tmp_path: Path) -> None:
    """Per sharing.md §"Bookkeeping tables": the audience, kind, disposition,
    publish-state, install-operation and install-phase enumerations are closed
    CHECKs, written inline in `SCHEMA_SQL`."""
    conn = sqlite3.connect(tmp_path / "sharing-enums.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    origin_id = _sharing_origin(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_origins (origin_id, label, audience, "
            "format_version, attached_at) "
            "VALUES ('origin-2', 'x', 'everyone', 1, '2026-01-01T00:00:00Z')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_pending_sources (pending_source_id, origin_id, "
            "source_checkpoint, kind, considered_at, consideration_seq) "
            "VALUES ('psrc-bad', ?, 'cp-9', 'partial', '2026-01-01T00:00:00Z', 2)",
            (origin_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_pending_sources (pending_source_id, origin_id, "
            "source_checkpoint, kind, considered_at, consideration_seq, "
            "research_published) "
            "VALUES ('psrc-bad', ?, 'cp-9', 'full', '2026-01-01T00:00:00Z', 2, 2)",
            (origin_id,),
        )
    pending = _sharing_pending(conn, origin_id)
    assert conn.execute(
        "SELECT research_published FROM sharing_pending_sources "
        "WHERE pending_source_id = ?",
        (pending,),
    ).fetchone() == (0,)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_source_units (pending_source_id, family, "
            "unit_id, disposition, decided_at) "
            "VALUES (?, 'goal', 'target-1', 'ignored', '2026-01-01T00:00:00Z')",
            (pending,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_source_units (pending_source_id, family, "
            "unit_id, disposition, decided_at) "
            "VALUES (?, 'node', 'node-1', 'retained', '2026-01-01T00:00:00Z')",
            (pending,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_publish_attempts (attempt_id, origin_id, "
            "checkpoint_id, manifest_json, state, started_at, "
            "updated_at) VALUES ('push-1', ?, 'cp', '{}', 'sent', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (origin_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_install_state (marker_id, operation, "
            "origin_id, checkpoint_id, phase, holder_token, staging_dir, "
            "journal_path, started_at, updated_at) VALUES ('default', 'push', "
            "?, 'cp', 'staging', 'tok', 's', 'j', '2026-01-01T00:00:00Z', "
            "'2026-01-01T00:00:00Z')",
            (origin_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_install_state (marker_id, operation, "
            "origin_id, checkpoint_id, phase, holder_token, staging_dir, "
            "journal_path, started_at, updated_at) VALUES ('default', 'pull', "
            "?, 'cp', 'landing', 'tok', 's', 'j', '2026-01-01T00:00:00Z', "
            "'2026-01-01T00:00:00Z')",
            (origin_id,),
        )
    conn.close()


def test_a_pending_source_carries_its_consideration_sequence(
    tmp_path: Path,
) -> None:
    """Per sharing.md §"Bookkeeping tables" and ruling R46: every pending row
    carries the origin's consideration order as an integer, so no writer can
    leave two considerations unordered by omitting it."""
    conn = sqlite3.connect(tmp_path / "sharing-sequence.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    origin_id = _sharing_origin(conn)
    columns = {
        row[1]: row for row in conn.execute("PRAGMA table_info(sharing_pending_sources)")
    }
    assert columns["consideration_seq"][2].upper() == "INTEGER"
    assert columns["consideration_seq"][3] == 1, "consideration_seq is NOT NULL"
    assert columns["consideration_seq"][4] is None, "consideration_seq has no default"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_pending_sources (pending_source_id, origin_id, "
            "source_checkpoint, kind, considered_at) "
            "VALUES ('psrc-9', ?, 'cp-9', 'full', '2026-01-01T00:00:00Z')",
            (origin_id,),
        )
    conn.close()


def test_sharing_install_state_holds_at_most_one_row(tmp_path: Path) -> None:
    """`marker_id` is CHECKed to the literal `default`, so the marker table can
    hold at most one row."""
    conn = sqlite3.connect(tmp_path / "sharing-marker.db")
    conn.executescript(SCHEMA_SQL)
    insert = (
        "INSERT INTO sharing_install_state (marker_id, operation, origin_id, "
        "checkpoint_id, phase, holder_token, staging_dir, journal_path, "
        "started_at, updated_at) VALUES (?, 'pull', 'origin-1', 'cp', "
        "'staging', 'tok', 's', 'j', '2026-01-01T00:00:00Z', "
        "'2026-01-01T00:00:00Z')"
    )
    conn.execute(insert, ("default",))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("second",))
    conn.close()


def test_sharing_pending_source_is_unique_per_origin_and_source(
    tmp_path: Path,
) -> None:
    """`UNIQUE(origin_id, source_checkpoint)` is what makes a second
    consideration of one source an upsert (sharing.md §"Re-considering a
    source")."""
    conn = sqlite3.connect(tmp_path / "sharing-unique.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    origin_id = _sharing_origin(conn)
    _sharing_pending(conn, origin_id, "cp-1")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sharing_pending_sources (pending_source_id, origin_id, "
            "source_checkpoint, kind, considered_at, consideration_seq) "
            "VALUES ('psrc-2', ?, 'cp-1', 'units', '2026-01-01T00:00:00Z', 2)",
            (origin_id,),
        )
    conn.close()


def test_sharing_bookkeeping_fk_behaviors(fresh_db: sqlite3.Connection) -> None:
    """Detaching an origin takes its draft, its pending sources, and their
    source-unit and identity-event rows with it."""
    for table, column in (
        ("sharing_drafts", "origin_id"),
        ("sharing_pending_sources", "origin_id"),
        ("sharing_publish_attempts", "origin_id"),
        ("sharing_source_units", "pending_source_id"),
        ("sharing_identity_events", "pending_source_id"),
    ):
        rows = list(fresh_db.execute(f"PRAGMA foreign_key_list({table})"))
        by_from = {row["from"]: row for row in rows}
        assert column in by_from, f"{table}.{column} must be a foreign key"
        assert by_from[column]["on_delete"].upper() == "CASCADE", (
            f"{table}.{column} must cascade"
        )
    # The marker names its origin without a foreign key: it outlives a detach
    # only as a crash artifact recovery clears.
    assert not list(fresh_db.execute("PRAGMA foreign_key_list(sharing_install_state)"))


def test_sharing_source_units_family_check_is_the_contribution_unit_set(
    tmp_path: Path,
) -> None:
    """Per sharing.md §"Contribution units": "`families/__init__.py` exports the
    same set as `CONTRIBUTION_UNIT_FAMILIES`, and `sharing_source_units.family`
    carries it as a CHECK." Every family name is tried against the column, so
    the two sets are held equal in both directions."""
    from openphysics.sharing.families import (
        CONTRIBUTION_UNIT_FAMILIES,
        FAMILY_NAMES,
    )

    conn = sqlite3.connect(tmp_path / "sharing-families.db")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    origin_id = _sharing_origin(conn)
    pending = _sharing_pending(conn, origin_id)
    insert = (
        "INSERT INTO sharing_source_units (pending_source_id, family, unit_id, "
        "disposition, decided_at) "
        "VALUES (?, ?, ?, 'retained', '2026-01-01T00:00:00Z')"
    )
    accepted: set[str] = set()
    for family in FAMILY_NAMES:
        try:
            conn.execute(insert, (pending, family, f"unit-{family}"))
        except sqlite3.IntegrityError:
            continue
        accepted.add(family)
    conn.close()
    assert accepted == set(CONTRIBUTION_UNIT_FAMILIES)


def test_the_checkpoint_database_tables_key_their_rows(fresh_db: sqlite3.Connection) -> None:
    """Per data-model.md, checkpoint database tables: `checkpoint_files` keys a
    row by `(family, anchor, path)` and requires its object;
    `checkpoint_directory_members` keys one by `(family, unit_id, path)`, its
    object null on a directory root's own row."""

    def primary_key(table: str) -> list[str]:
        rows = fresh_db.execute(f"PRAGMA table_info({table})").fetchall()
        return [row[1] for row in sorted(rows, key=lambda row: row[5]) if row[5]]

    def not_null(table: str) -> set[str]:
        return {row[1] for row in fresh_db.execute(f"PRAGMA table_info({table})") if row[3]}

    assert primary_key("checkpoint_files") == ["family", "anchor", "path"]
    assert not_null("checkpoint_files") == {"family", "anchor", "path", "object_hash"}
    assert primary_key("checkpoint_directory_members") == ["family", "unit_id", "path"]
    assert not_null("checkpoint_directory_members") == {"family", "unit_id", "path"}
