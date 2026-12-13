"""Staging helpers for the OpenCode session-database fixtures.

Two fixtures live in `tests/fixtures/transcripts/opencode/`: the OpenCode 1
subset below, and `v2-capture.json`, the OpenCode 2 capture (see the second
half of this module).

`tests/fixtures/transcripts/opencode/phase0-subset.json` is a subset of a real
OpenCode database captured by the Phase 0 probe (`tools/opencode-probe/`), kept
as JSON so the row shapes the reader depends on are reviewable and so the public
tree carries kilobytes rather than the seed's 1.2 MB. It holds the schema's own
DDL beside the rows, so the database a test builds has OpenCode's tables, not a
hand-written approximation.

Every absolute path in the fixture is the placeholder `{{ROOT}}`; the builder
substitutes the test's own temporary root, which is what lets one capture stand
in for `main/`, `cloneA/`, `cloneB/`, `globalA/`, and `globalB/` under `tmp_path`.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "transcripts"
    / "opencode"
    / "phase0-subset.json"
)

#: The sessions the fixture carries, named for what each one proves. The
#: fixture's own `sessions` map records the same, keyed by id.
MAIN_PARENT = "ses_f9f973063ffepHTSxMgi2vFjZw"
MAIN_CHILD = "ses_f9f9721e5ffehNHt9iuWCjNyig"
TWO_CHILD_PARENT = "ses_f9f8fce5affezb03WIodkCLzGh"
CHILD_ALPHA = "ses_f9f8fc117ffepVqc1IJg6Ft3YU"
CHILD_BETA = "ses_f9f8fc0fdffe5MDL4SPzQwA25B"
BACKGROUND_PARENT = "ses_f9f499a3dffeUuKRR7DEDFkT3C"
BACKGROUND_CHILD = "ses_f9f498e52ffenTQg4MbJ7vYlgt"
APPLY_PATCH_SESSION = "ses_f9f91784fffeVTz17gwp6A9wum"
EDIT_SESSION = "ses_f9f91351cffeJ6lHsh2Itc0O3Q"
WRITE_SESSION = "ses_f9f911588ffeoq4jPINQxQB1j9"
REMINDER_SESSION = "ses_f9f4a2c0cffeBwg4CE3SP0pvvs"
SUBDIRECTORY_SESSION = "ses_f9f939f8cffeLx9HRnWko5yl0f"
CLONE_A_SESSION = "ses_f9f935a5fffeTA7SaUY48LGCBi"
CLONE_B_SESSION = "ses_f9f9355feffedmQsYPqbXXpgyA"
GLOBAL_A_SESSION = "ses_f9f487aa9ffebW4560kyWs939g"
GLOBAL_B_SESSION = "ses_f9f487600ffeChHyDFj5MFWtFR"
UNRELATED_SESSION = "ses_f9f7d729cffeB2SK2cZTWDhYTo"

#: The directories the placeholder expands into, one per checkout the probe
#: opened. `cloneA` and `cloneB` share a project row; `globalA` and `globalB`
#: are both filed under `project_id = 'global'`.
CHECKOUTS = ("main", "main/src", "cloneA", "cloneB", "globalA", "globalB", "claudeonly")

TABLE_ORDER = (
    "project",
    "project_directory",
    "session",
    "event_sequence",
    "message",
    "part",
    "event",
)


def load_opencode_fixture() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _substituted(value: Any, root: str, placeholder: str) -> Any:
    if isinstance(value, str):
        return value.replace(placeholder, root)
    if isinstance(value, dict):
        return {key: _substituted(item, root, placeholder) for key, item in value.items()}
    if isinstance(value, list):
        return [_substituted(item, root, placeholder) for item in value]
    return value


def build_opencode_database(
    path: Path,
    root: Path,
    *,
    session_ids: set[str] | None = None,
    fixture: dict[str, Any] | None = None,
) -> Path:
    """Write the fixture (or a subset of its sessions) to a SQLite file."""

    payload = fixture if fixture is not None else load_opencode_fixture()
    placeholder = payload["path_placeholder"]
    root_text = root.as_posix()

    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        # OpenCode runs its database in WAL, and the reader's read-only open and
        # its `-wal` stat gate both turn on that.
        connection.execute("PRAGMA journal_mode=WAL")
        for table in TABLE_ORDER:
            connection.execute(payload["ddl"][table])
        for table in TABLE_ORDER:
            for row in payload["tables"][table]:
                row = _substituted(row, root_text, placeholder)
                if session_ids is not None and not _row_is_wanted(table, row, session_ids):
                    continue
                columns = list(row)
                values = [
                    json.dumps(row[column], sort_keys=False)
                    if column == "data"
                    else row[column]
                    for column in columns
                ]
                connection.execute(
                    f"INSERT INTO `{table}` ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' * len(columns))})",
                    values,
                )
        connection.commit()
    finally:
        connection.close()
    return path


def _row_is_wanted(table: str, row: dict[str, Any], session_ids: set[str]) -> bool:
    if table == "session":
        return row["id"] in session_ids
    if table in {"message", "part"}:
        return row["session_id"] in session_ids
    if table in {"event", "event_sequence"}:
        return row["aggregate_id"] in session_ids
    return True


def bump_event_sequence(database: Path, session_id: str, seq: int) -> None:
    """Move one session's cursor, the way a new turn would."""

    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE event_sequence SET seq = ? WHERE aggregate_id = ?", (seq, session_id)
        )
        connection.commit()
    finally:
        connection.close()


def open_wal_writer(database: Path) -> sqlite3.Connection:
    """A write connection that keeps its commits in the `-wal` sidecar.

    Autocheckpointing off and the connection left open is what a live OpenCode
    turn looks like from outside: the commit is durable and visible to a
    read-only reader, the `-wal` file moves, and the main `.db` file does not.
    The caller closes it.
    """

    connection = sqlite3.connect(database)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    return connection


def insert_tool_call(
    database: Path,
    session_id: str,
    *,
    message_id: str,
    part_id: str,
    tool: str,
    call_id: str,
    arguments: dict[str, Any],
    output: str | None = None,
    metadata: dict[str, Any] | None = None,
    started_at_ms: int,
    role: str = "assistant",
) -> None:
    """Append one assistant message carrying one tool call.

    The seed's own MCP parts come from the probe's stub server (`get_brief`,
    `write_report`), so a test that needs this project's real wire names
    (`openphysics_comm_write_report`) synthesizes them here rather than pretending
    the capture contains them.
    """

    connection = sqlite3.connect(database)
    try:
        exists = connection.execute(
            "SELECT 1 FROM message WHERE id = ?", (message_id,)
        ).fetchone()
        if not exists:
            connection.execute(
                "INSERT INTO message (id, session_id, time_created, time_updated, data) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    message_id,
                    session_id,
                    started_at_ms,
                    started_at_ms,
                    json.dumps(
                        {
                            "role": role,
                            "time": {"created": started_at_ms, "completed": started_at_ms + 1},
                        }
                    ),
                ),
            )
        state: dict[str, Any] = {
            "status": "completed",
            "input": arguments,
            "time": {"start": started_at_ms, "end": started_at_ms + 1},
        }
        if output is not None:
            state["output"] = output
        if metadata is not None:
            state["metadata"] = metadata
        connection.execute(
            "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                part_id,
                message_id,
                session_id,
                started_at_ms,
                started_at_ms,
                json.dumps({"type": "tool", "tool": tool, "callID": call_id, "state": state}),
            ),
        )
        connection.commit()
    finally:
        connection.close()


def stage_checkouts(root: Path) -> Path:
    """Create every directory the fixture's sessions were opened in."""

    for name in CHECKOUTS:
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def stage_project(tmp_path: Path, *, checkout: str = "main") -> tuple[Path, Path]:
    """A staged checkout tree and a database beside it.

    Returns the project root to classify against and the database path.
    """

    root = stage_checkouts(tmp_path / "checkouts")
    database = build_opencode_database(tmp_path / "opencode.db", root)
    return root / checkout, database


# --- the OpenCode 2 capture --------------------------------------------------
#
# `v2-capture.json` holds seven databases cut from the captured OpenCode 2.1.2
# databases (the probe's capture tool reproduces it byte for byte): each carries
# its tables' and indexes' DDL as OpenCode wrote them and the rows of the
# sessions it names. Ids are repeated-digit, prose is placeholder text, and
# every path is `{{ROOT}}`, substituted with the test's own root. The checkouts
# the sessions were opened in are `V2_CHECKOUTS` under that root.

V2_FIXTURE_PATH = FIXTURE_PATH.with_name("v2-capture.json")

V2_CHECKOUTS = ("p1-fresh", "p2-v1form", "p6-collide", "p7-codemode", "proj", "proj-v2form")

#: `native`: empty OpenCode 1 tables beside `session_v2`.
V2_PARENT = "ses_11111111111110000000000001"  # subagent dispatch, execute, direct MCP parts
V2_CHILD = "ses_22222222222220000000000002"  # get_brief / write_report
V2_WRITE_SESSION = "ses_33333333333330000000000003"  # two direct `write` parts
V2_SKILL_PARENT = "ses_44444444444440000000000004"  # a `skill` part, a second dispatch
V2_SKILL_CHILD = "ses_55555555555550000000000005"
#: `serve`: no OpenCode 1 tables.
V2_MOVED_ONCE = "ses_66666666666660000000000006"  # agent-switched, system, queued prompt, one move
V2_FORK = "ses_77777777777770000000000007"  # fork_session_id = V2_MOVED_ONCE
#: `codemode-stub` and `codemode-server`.
V2_CODEMODE_STUB = "ses_88888888888880000000000008"
V2_CODEMODE_SERVER = "ses_99999999999990000000000009"
#: `capture`: the fixture capture's database.
V2_BACKGROUND_PARENT = "ses_00000000000000000000000010"  # background dispatch, synthetic, skills[], two moves
V2_BACKGROUND_CHILD = "ses_11111111111110000000000011"
#: `migrated` (both table sets) and `legacy-only` (no `session_v2`).
MIGRATED_PARENT = "ses_22222222222220000000000012"
MIGRATED_CHILD = "ses_33333333333330000000000013"
MIGRATED_ACK = "ses_44444444444440000000000014"
MIGRATED_STATUS = "ses_55555555555550000000000015"
MIGRATION_TURN = "ses_66666666666660000000000016"

#: Insertion order: parents before the rows that name them.
V2_TABLE_ORDER = (
    "project",
    "session_v2",
    "session",
    "event_sequence",
    "session_message",
    "message",
    "part",
)


def load_opencode_v2_fixture() -> dict[str, Any]:
    return json.loads(V2_FIXTURE_PATH.read_text(encoding="utf-8"))


def _v2_row_wanted(table: str, row: dict[str, Any], session_ids: set[str] | None) -> bool:
    if session_ids is None:
        return True
    if table in {"session_v2", "session"}:
        return row["id"] in session_ids
    if table in {"session_message", "message", "part"}:
        return row["session_id"] in session_ids
    if table == "event_sequence":
        return row["aggregate_id"] in session_ids or not row["aggregate_id"].startswith("ses_")
    return True


def v2_insert(connection: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    """One fixture row into its table, `data` serialized the way OpenCode
    writes it (compact JSON)."""
    columns = list(row)
    values = [
        json.dumps(row[column], separators=(",", ":"))
        if column == "data" and not isinstance(row[column], str)
        else row[column]
        for column in columns
    ]
    connection.execute(
        f"INSERT INTO `{table}` ({', '.join(f'`{column}`' for column in columns)}) "
        f"VALUES ({', '.join('?' * len(columns))})",
        values,
    )


def v2_rows(
    root: Path, database: str, table: str, *, fixture: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """One fixture database's rows of ``table``, placeholder substituted."""
    payload = fixture if fixture is not None else load_opencode_v2_fixture()
    spec = payload["databases"][database]
    return [
        _substituted(row, root.as_posix(), payload["path_placeholder"])
        for row in spec["tables"].get(table, [])
    ]


def build_opencode_v2_database(
    path: Path,
    root: Path,
    database: str,
    *,
    session_ids: set[str] | None = None,
    message_filter: Any = None,
    fixture: dict[str, Any] | None = None,
) -> Path:
    """Write one of the capture's databases (or some of its sessions) to SQLite.

    ``message_filter(row)`` keeps a `session_message` row when true, which is
    how a test stages a session as it stood part-way through its capture.
    """
    payload = fixture if fixture is not None else load_opencode_v2_fixture()
    spec = payload["databases"][database]
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        tables = [table for table in V2_TABLE_ORDER if table in spec["ddl"]]
        for table in tables:
            connection.execute(spec["ddl"][table])
            for index in spec.get("indexes", {}).get(table, []):
                connection.execute(index)
        for table in tables:
            for row in v2_rows(root, database, table, fixture=payload):
                if not _v2_row_wanted(table, row, session_ids):
                    continue
                if table == "session_message" and message_filter is not None and not message_filter(row):
                    continue
                v2_insert(connection, table, row)
        connection.commit()
    finally:
        connection.close()
    return path


def stage_v2_project(
    tmp_path: Path,
    database: str,
    *,
    checkout: str = "p1-fresh",
    session_ids: set[str] | None = None,
    message_filter: Any = None,
) -> tuple[Path, Path]:
    """The capture's checkouts under one root, one of its databases beside them.

    Returns the project root to classify against and the database path.
    """
    root = tmp_path / "v2"
    for name in V2_CHECKOUTS:
        (root / name).mkdir(parents=True, exist_ok=True)
    built = build_opencode_v2_database(
        tmp_path / f"{database}.db",
        root,
        database,
        session_ids=session_ids,
        message_filter=message_filter,
    )
    return root / checkout, built
