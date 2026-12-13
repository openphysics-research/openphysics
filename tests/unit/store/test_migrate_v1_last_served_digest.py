"""The v1 -> v2 step adds the columns a v1 database can lack.

Twelve columns entered ``SCHEMA_SQL`` after the v1 baseline without a version
bump: in ``agent_sessions``, ``current_turn_started_at`` and
``full_snapshot_served_at``, ``composed_bundle_hash``, and the five
``last_served_*`` columns of the serve cursor; ``targets.suggested_stages``;
``papers.build_policy`` and ``papers.eq_index_status``;
``flag_history.judgment_id``. ``CREATE TABLE IF NOT EXISTS`` adds no column to
an existing table, so a database created before them lacks them; the serve
cursor's read then fails, the ``project`` readiness check blocks, and a
database without ``flag_history.judgment_id`` cannot finish the chain.
``migrate_v1_to_v2`` adds each one its table lacks, declared as a fresh
database declares it, and a database an earlier build took past v2 without
them takes them on its way to the current schema.

Three whole v1 databases are built from ``SCHEMA_SQL`` as it stood at release
0.1.1 (2026-07-23), on 2026-07-26 and on 2026-08-03 (just before
``last_served_digest``), frozen under ``fixtures/`` without their comments,
and taken through ``ensure_project``.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store.migration import (
    SCHEMA_SQL,
    SCHEMA_VERSION,
    _bootstrap_sql,
    upgrade_schema,
)
from openphysics.store import migrations
from openphysics.store.migrations import migrate_v1_to_v2, table_shape

#: ``agent_sessions`` as ``SCHEMA_SQL`` declared it before the serve cursor's
#: columns entered on 2026-08-03, its CHECK constraints left out: the shape
#: compares none.
_AGENT_SESSIONS_BEFORE_THE_SERVE_CURSOR = """
CREATE TABLE agent_sessions (
    session_id      TEXT PRIMARY KEY,
    display_name    TEXT,
    session_kind    TEXT NOT NULL,
    brief_id        TEXT REFERENCES communications(id) ON DELETE SET NULL,
    staffing_snapshot TEXT NOT NULL,
    role_attribution TEXT,
    role_attribution_confidence TEXT NOT NULL DEFAULT 'unattributed',
    role_attribution_note TEXT,
    provider        TEXT,
    model           TEXT,
    transcript_path TEXT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    session_id_from_transcript TEXT,
    role_attribution_from_transcript TEXT,
    attribution_drift_diagnostic TEXT,
    current_turn_started_at TEXT,
    full_snapshot_served_at TEXT,
    composed_bundle_hash TEXT
)
"""

#: ``agent_sessions`` as the v1 baseline of 2026-06-05 declared it, the
#: earliest table a database stamped 1 can carry, with its
#: CHECK constraints and its reference to the retired ``launch_attempts``
#: table left out.
_AGENT_SESSIONS_AT_THE_V1_BASELINE = """
CREATE TABLE agent_sessions (
    session_id      TEXT PRIMARY KEY,
    display_name    TEXT,
    session_kind    TEXT NOT NULL,
    brief_id        TEXT REFERENCES communications(id) ON DELETE SET NULL,
    launch_attempt_id TEXT,
    launch_match_confidence TEXT NOT NULL DEFAULT 'unattributed',
    launch_match_note TEXT,
    staffing_snapshot TEXT NOT NULL,
    role_attribution TEXT,
    role_attribution_confidence TEXT NOT NULL DEFAULT 'unattributed',
    role_attribution_note TEXT,
    provider        TEXT,
    model           TEXT,
    transcript_path TEXT,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    session_id_from_transcript TEXT,
    role_attribution_from_transcript TEXT,
    attribution_drift_diagnostic TEXT
)
"""

_ADDED = (
    ("agent_sessions", "current_turn_started_at"),
    ("agent_sessions", "full_snapshot_served_at"),
    ("agent_sessions", "composed_bundle_hash"),
    ("agent_sessions", "last_served_revisions"),
    ("agent_sessions", "last_served_settings"),
    ("agent_sessions", "last_served_at"),
    ("agent_sessions", "last_served_instructions"),
    ("agent_sessions", "last_served_digest"),
    ("targets", "suggested_stages"),
    ("papers", "build_policy"),
    ("papers", "eq_index_status"),
    ("flag_history", "judgment_id"),
)
_TABLES = ("agent_sessions", "targets", "papers", "flag_history")
_FIXTURES = Path(__file__).parent / "fixtures"


def _fresh_agent_sessions_shape() -> tuple:
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(SCHEMA_SQL)
        return table_shape(conn, "agent_sessions")


_CHECK = re.compile(r"\bCHECK\s*\(", re.IGNORECASE)


def _checks_naming(table_sql: str, column: str) -> list[str]:
    """The ``CHECK`` expressions of a table's statement that name ``column``,
    each run of whitespace in them made one space."""
    text = re.sub(r"--[^\n]*", "", table_sql)
    found = []
    for match in _CHECK.finditer(text):
        depth, end = 1, match.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        expression = " ".join(text[match.end() : end - 1].split())
        if re.search(rf"\b{column}\b", expression):
            found.append(expression)
    return sorted(found)


def _declaration(conn: sqlite3.Connection, table: str, column: str) -> tuple:
    """A column's declaration: its type, nullability and default, the
    reference it makes, and the ``CHECK`` expressions that name it."""
    (info,) = [
        row
        for row in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))
        if row[1] == column
    ]
    references = sorted(
        (str(row[2]), str(row[4]), str(row[5]).upper(), str(row[6]).upper())
        for row in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,))
        if row[3] == column
    )
    (table_sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return (
        (str(info[2]).upper(), int(info[3]), info[4]),
        references,
        _checks_naming(table_sql, column),
    )


def _fresh_declarations() -> dict[tuple[str, str], tuple]:
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(SCHEMA_SQL)
        return {(table, column): _declaration(conn, table, column) for table, column in _ADDED}


def _project(project_root: Path) -> Path:
    ensure_project(project_root)
    return OpenPhysicsStore(project_root).paths.db_path


def _replace_agent_sessions(db_path: Path, ddl: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE agent_sessions")
        conn.execute(ddl)
        conn.execute(
            "INSERT INTO agent_sessions (session_id, session_kind, staffing_snapshot, "
            "started_at) VALUES ('session-old', 'main', '{}', '2026-07-01T00:00:00Z')"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()


def _altering(altered: list[str]):
    """A trace callback keeping the ``ALTER`` statements on the step's tables."""
    prefixes = tuple(f"ALTER TABLE {table.upper()} " for table in _TABLES)

    def trace(statement: str) -> None:
        if statement.lstrip().upper().startswith(prefixes):
            altered.append(statement)

    return trace


def _upgrade(db_path: Path, stamped: int = 1) -> list[str]:
    """Run the chain from ``stamped``; return the ``ALTER`` statements it issued
    on the step's tables."""
    altered: list[str] = []
    with closing(sqlite3.connect(db_path)) as conn:
        conn.set_trace_callback(_altering(altered))
        upgrade_schema(conn, stamped)
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    return altered


def _columns(db_path: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _agent_sessions_shape(db_path: Path) -> tuple:
    with closing(sqlite3.connect(db_path)) as conn:
        return table_shape(conn, "agent_sessions")


def _the_cursor_reads_and_the_project_check_is_ready(project_root: Path) -> None:
    store = OpenPhysicsStore(project_root)
    assert store.load_serve_cursor("session-old") is None
    store.write_serve_cursor(
        "session-old",
        revisions={"graph": 1},
        settings={"workflow.max_rounds": 4},
        instructions=["status_instruction.first_serve"],
        digest={"readiness": {}},
    )
    cursor = store.load_serve_cursor("session-old")
    assert cursor is not None and cursor["revisions"] == {"graph": 1}
    (row,) = BackendService(project_root)._project_readiness_checks()
    assert row.status == "ready", row.message


def _migrated_expectation(*, obsolete: tuple[tuple, ...]) -> tuple:
    """A fresh table's shape as a migrated one keeps it.

    ``staffing_snapshot_hash`` keeps the column shape the v1 -> v2 step gives
    it (nullable, no foreign key), and the obsolete columns a migrated table
    retains are there.
    """
    columns, foreign_keys, uniques = _fresh_agent_sessions_shape()
    columns = tuple(
        sorted(
            [
                (name, type_, 0 if name == "staffing_snapshot_hash" else notnull, default, pk)
                for name, type_, notnull, default, pk in columns
            ]
            + list(obsolete)
        )
    )
    foreign_keys = tuple(fk for fk in foreign_keys if fk[0] != "staffing_snapshots")
    return columns, foreign_keys, uniques


def test_a_table_from_before_the_serve_cursor_gains_its_eight_columns(
    project_root: Path,
) -> None:
    db_path = _project(project_root)
    _replace_agent_sessions(db_path, _AGENT_SESSIONS_BEFORE_THE_SERVE_CURSOR)

    altered = _upgrade(db_path)

    assert _agent_sessions_shape(db_path) == _migrated_expectation(
        obsolete=(("role_attribution_note", "TEXT", 0, None, 0),)
    )
    assert any("last_served_digest" in statement for statement in altered)
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


def test_a_table_at_the_v1_baseline_gains_all_eight(project_root: Path) -> None:
    db_path = _project(project_root)
    _replace_agent_sessions(db_path, _AGENT_SESSIONS_AT_THE_V1_BASELINE)

    _upgrade(db_path)

    assert _agent_sessions_shape(db_path) == _migrated_expectation(
        obsolete=(
            ("launch_attempt_id", "TEXT", 0, None, 0),
            ("launch_match_confidence", "TEXT", 1, "'unattributed'", 0),
            ("launch_match_note", "TEXT", 0, None, 0),
            ("role_attribution_note", "TEXT", 0, None, 0),
        )
    )
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


def test_a_table_lacking_last_served_digest_alone_gains_it(project_root: Path) -> None:
    db_path = _project(project_root)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("ALTER TABLE agent_sessions DROP COLUMN last_served_digest")
        conn.execute(
            "INSERT INTO staffing_snapshots (snapshot_hash, snapshot_json, "
            "first_recorded_at) VALUES ('h', '{}', '2026-08-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO agent_sessions (session_id, session_kind, "
            "staffing_snapshot_hash, started_at) "
            "VALUES ('session-old', 'main', 'h', '2026-08-01T00:00:00Z')"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()

    altered = _upgrade(db_path)

    assert _agent_sessions_shape(db_path) == _fresh_agent_sessions_shape()
    assert altered == ["ALTER TABLE agent_sessions ADD COLUMN last_served_digest TEXT"]
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


def test_a_v1_table_that_has_the_columns_is_left_as_it_is(project_root: Path) -> None:
    db_path = _project(project_root)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()

    altered = _upgrade(db_path)

    assert altered == []
    assert _agent_sessions_shape(db_path) == _fresh_agent_sessions_shape()
    for table, column in _ADDED:
        assert column in _columns(db_path, table), (table, column)


@pytest.mark.parametrize("stamped", [2, 3, 4, 5])
def test_a_database_past_v1_gains_the_columns_it_lacks(
    project_root: Path, stamped: int
) -> None:
    """A database an earlier build took past v2 without the columns takes them
    on its way to the current schema."""
    db_path = _project(project_root)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("ALTER TABLE agent_sessions DROP COLUMN last_served_digest")
        conn.execute("ALTER TABLE papers DROP COLUMN eq_index_status")
        conn.execute(
            "INSERT INTO staffing_snapshots (snapshot_hash, snapshot_json, "
            "first_recorded_at) VALUES ('h', '{}', '2026-08-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO agent_sessions (session_id, session_kind, "
            "staffing_snapshot_hash, started_at) "
            "VALUES ('session-old', 'main', 'h', '2026-08-01T00:00:00Z')"
        )
        conn.execute(f"PRAGMA user_version = {stamped}")
        conn.commit()

    altered = _upgrade(db_path, stamped=stamped)

    assert altered == [
        "ALTER TABLE agent_sessions ADD COLUMN last_served_digest TEXT",
        "ALTER TABLE papers ADD COLUMN eq_index_status TEXT",
    ]
    assert _agent_sessions_shape(db_path) == _fresh_agent_sessions_shape()
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


def test_a_database_past_v1_that_has_the_columns_is_left_as_it_is(
    project_root: Path,
) -> None:
    db_path = _project(project_root)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA user_version = 5")
        conn.commit()

    assert _upgrade(db_path, stamped=5) == []


# ---------------------------------------------------------- whole v1 databases


_LACKING_ON_2026_07_26 = {
    ("agent_sessions", "last_served_revisions"),
    ("agent_sessions", "last_served_settings"),
    ("agent_sessions", "last_served_at"),
    ("agent_sessions", "last_served_instructions"),
    ("agent_sessions", "last_served_digest"),
    ("targets", "suggested_stages"),
    ("papers", "build_policy"),
    ("papers", "eq_index_status"),
}


@pytest.mark.parametrize(
    ("fixture", "lacking"),
    [
        (
            "schema_v1_2026-07-23.sql",
            _LACKING_ON_2026_07_26 | {("flag_history", "judgment_id")},
        ),
        ("schema_v1_2026-07-26.sql", _LACKING_ON_2026_07_26),
        (
            "schema_v1_2026-08-03.sql",
            {
                ("agent_sessions", "last_served_digest"),
                ("papers", "eq_index_status"),
            },
        ),
    ],
)
def test_a_whole_v1_database_reads_its_cursor_and_passes_the_project_check(
    project_root: Path, fixture: str, lacking: set[tuple[str, str]]
) -> None:
    store = OpenPhysicsStore(project_root)
    store.paths.openphysics_dir.mkdir(parents=True)
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.executescript((_FIXTURES / fixture).read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO agent_sessions (session_id, session_kind, staffing_snapshot, "
            "started_at) VALUES ('session-old', 'main', '{}', '2026-07-27T00:00:00Z')"
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    assert {
        (table, column)
        for table, column in _ADDED
        if column not in _columns(store.paths.db_path, table)
    } == lacking

    store.ensure_project()

    fresh = _fresh_declarations()
    assert fresh["papers", "build_policy"][2] == [
        "build_policy IN ('buildable', 'do_not_build')"
    ]
    assert fresh["flag_history", "judgment_id"][1] == [
        ("node_review_judgments", "judgment_id", "NO ACTION", "SET NULL")
    ]
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        for table, column in _ADDED:
            assert _declaration(conn, table, column) == fresh[table, column], (table, column)
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


def test_a_whole_database_an_earlier_build_took_past_v2_gains_every_column(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 0.1.1 database, taken to v2 as a build without the column repair
    took it: every column it lacks arrives on the way to the current schema,
    ``flag_history.judgment_id`` ahead of the index over it."""
    store = OpenPhysicsStore(project_root)
    store.paths.openphysics_dir.mkdir(parents=True)
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.executescript(
            (_FIXTURES / "schema_v1_2026-07-23.sql").read_text(encoding="utf-8")
        )
        conn.execute(
            "INSERT INTO agent_sessions (session_id, session_kind, staffing_snapshot, "
            "started_at) VALUES ('session-old', 'main', '{}', '2026-07-27T00:00:00Z')"
        )
        conn.executescript(_bootstrap_sql(conn))
        with monkeypatch.context() as earlier_build:
            earlier_build.setattr(migrations, "_add_v2_columns", lambda conn: None)
            earlier_build.setattr(migrations, "_carry_steps", lambda conn: None)
            migrate_v1_to_v2(conn)
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    lacking = {
        (table, column)
        for table, column in _ADDED
        if column not in _columns(store.paths.db_path, table)
    }
    assert lacking == _LACKING_ON_2026_07_26 | {("flag_history", "judgment_id")}

    store.ensure_project()

    fresh = _fresh_declarations()
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        for table, column in _ADDED:
            assert _declaration(conn, table, column) == fresh[table, column], (table, column)
    _the_cursor_reads_and_the_project_check_is_ready(project_root)


# ------------------------------------------------- the renamed ``targets.steps``

_STAGES = ["Derive the propagator", "Check the Ward identity"]
_MARKED = ["- [ ] Derive the propagator", "- [x] Check the Ward identity"]
_TIMESTAMP = "2026-07-26T00:00:00Z"


def _targets_rows(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute("SELECT * FROM targets ORDER BY id").fetchall()


def _stored_stages(db_path: Path, target_id: str) -> str:
    with closing(sqlite3.connect(db_path)) as conn:
        (raw,) = conn.execute(
            "SELECT suggested_stages FROM targets WHERE id = ?", (target_id,)
        ).fetchone()
    return raw


def _database_before_the_rename(store: OpenPhysicsStore, steps: dict[str, str]) -> None:
    """A whole v1 database of 2026-07-26, its targets holding ``steps``."""
    store.paths.openphysics_dir.mkdir(parents=True)
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.executescript(
            (_FIXTURES / "schema_v1_2026-07-26.sql").read_text(encoding="utf-8")
        )
        for target_id, raw in steps.items():
            conn.execute(
                "INSERT INTO targets (id, label, label_key, steps, created_at, "
                "last_modified_at) VALUES (?, ?, ?, ?, ?, ?)",
                (target_id, target_id, target_id, raw, _TIMESTAMP, _TIMESTAMP),
            )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()


def test_a_v1_target_takes_its_steps_as_suggested_stages_without_their_markers(
    project_root: Path,
) -> None:
    """``targets.steps`` was renamed ``suggested_stages`` on 2026-07-28; until
    then the store wrote each step as a Markdown task-list item. A stage keeps
    its text: the marker goes, whether it was ticked or not, and the list is
    trimmed, its empty and repeated items dropped."""
    store = OpenPhysicsStore(project_root)
    _database_before_the_rename(
        store,
        {
            "target-marked": json.dumps(_MARKED),
            "target-mixed": json.dumps(
                [
                    "  - [X]   Fix the gauge  ",
                    "Plain step",
                    "- [ ]   ",
                    "",
                    "- [x] Plain step",
                    "-[ ]Fix the gauge",
                    "  Last step ",
                ]
            ),
            "target-plain": json.dumps(_STAGES),
            "target-empty-items": json.dumps(["- [ ] ", "  "]),
            "target-bare": "",
        },
    )

    store.ensure_project()

    assert store.target_get("target-marked")["suggested_stages"] == _STAGES
    assert store.target_get("target-mixed")["suggested_stages"] == [
        "Fix the gauge",
        "Plain step",
        "Last step",
    ]
    assert store.target_get("target-plain")["suggested_stages"] == _STAGES
    assert _stored_stages(store.paths.db_path, "target-empty-items") == "[]"
    assert _stored_stages(store.paths.db_path, "target-bare") == "[]"
    assert "steps" in _columns(store.paths.db_path, "targets")

    before = _targets_rows(store.paths.db_path)
    altered: list[str] = []
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        conn.set_trace_callback(
            lambda statement: altered.append(statement)
            if statement.lstrip().upper().startswith(("ALTER", "UPDATE"))
            else None
        )
        migrate_v1_to_v2(conn)
        conn.commit()
    assert [statement for statement in altered if "targets" in statement] == []
    assert _targets_rows(store.paths.db_path) == before


def test_a_step_that_failed_after_adding_the_column_carries_the_steps_on_its_retry(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = OpenPhysicsStore(project_root)
    _database_before_the_rename(store, {"target-marked": json.dumps(_MARKED)})
    real = migrations._migrate_attention_acks
    failures = [sqlite3.OperationalError("database is locked")]

    def fail_once(conn: sqlite3.Connection) -> None:
        if failures:
            raise failures.pop()
        real(conn)

    monkeypatch.setattr(migrations, "_migrate_attention_acks", fail_once)

    with pytest.raises(sqlite3.OperationalError):
        store.ensure_project()
    with closing(sqlite3.connect(store.paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert _stored_stages(store.paths.db_path, "target-marked") == "[]"

    store.ensure_project()

    assert store.target_get("target-marked")["suggested_stages"] == _STAGES


def test_where_both_columns_are_there_only_a_row_at_the_default_takes_its_steps(
    project_root: Path,
) -> None:
    db_path = _project(project_root)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("ALTER TABLE targets ADD COLUMN steps TEXT NOT NULL DEFAULT '[]'")
        conn.execute(
            "INSERT INTO targets (id, label, label_key, steps, suggested_stages, "
            "created_at, last_modified_at) VALUES ('target-kept', 'K', 'k', ?, ?, "
            "'2026-08-10T00:00:00Z', '2026-08-10T00:00:00Z')",
            (json.dumps(["old"]), json.dumps(_STAGES)),
        )
        conn.execute(
            "INSERT INTO targets (id, label, label_key, steps, "
            "created_at, last_modified_at) VALUES ('target-default', 'D', 'd', ?, "
            "'2026-08-10T00:00:00Z', '2026-08-10T00:00:00Z')",
            (json.dumps(_MARKED),),
        )
        conn.execute("PRAGMA user_version = 1")
        conn.commit()

    _upgrade(db_path)

    store = OpenPhysicsStore(project_root)
    assert store.target_get("target-kept")["suggested_stages"] == _STAGES
    assert store.target_get("target-default")["suggested_stages"] == _STAGES
