"""A checkpoint's database end to end, per sharing.md § The database, § Reading a
checkpoint and § Materialization cache and staging.

The full graph and file fixtures travel through a real Push and a real Pull
and read back with no difference; no SQLite connection is ever opened on a
path under an origin (ruling R62); a materialization holds its database, its
`config.json` and its state and nothing else; and a checkpoint's paths reach
the install as published, so the install places a name over the receiver's
limit, and two names a case-folding receiver folds together, under its own
rules (F12).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest

from openphysics.errors import CheckpointIncompleteError, CheckpointInvalidError
from openphysics.service import BackendService
from openphysics.sharing import bookkeeping, database, operations
from openphysics.sharing import install as install_module
from openphysics.sharing.diff import (
    comparable_checkpoint,
    comparable_workspace,
    diff_states,
    state_payloads,
)
from openphysics.sharing.discovery import classify_checkpoint, scan_origin
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.store import SCHEMA_VERSION, OpenPhysicsStore, ensure_project

import checkpoint_lab
from install_lab import Share
from sharing_lab import goal, node, paper, write


#: Every scope key but `bookkeeping`, which a Pull does not compare.
_SCOPE = (
    "preferences",
    "user_notes",
    "main_agent",
    "restricted_literature",
    "presentation",
)


def _no_difference(state_a: Any, state_b: Any) -> dict[str, Any]:
    """The families in which two sides differ, with what differs."""
    result = diff_states(state_a, state_b)
    return {
        name: (family.added, family.removed, family.changed)
        for name, family in result.families.items()
        if family.added or family.removed or family.changed
    }


def _checkpoint_side(share: Share, store: OpenPhysicsStore, checkpoint_id: str) -> Any:
    materialization = materialize(share.origin, checkpoint_id, store.paths)
    return comparable_checkpoint(materialization, _SCOPE)


def _graph(root: Path) -> OpenPhysicsStore:
    from test_graph_family_round_trip import build_fixture

    return build_fixture(root)


def _files(root: Path) -> OpenPhysicsStore:
    from families.conftest import build_fixture_project

    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    return build_fixture_project(root).store


# --- the round trip -------------------------------------------------------------


@pytest.mark.parametrize("fixture", ["graph", "files"])
def test_the_fixtures_round_trip_through_a_push_and_a_pull(
    tmp_path: Path, fixture: str
) -> None:
    """The sender's workspace, the checkpoint it published, and a fresh
    workspace that pulled it hold the same state, family by family."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs", _graph if fixture == "graph" else _files)
    checkpoint_id = share.push(theirs, _SCOPE)

    assert _no_difference(
        comparable_workspace(theirs, theirs.paths, _SCOPE),
        _checkpoint_side(share, theirs, checkpoint_id),
    ) == {}

    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, _SCOPE)
    # A fresh workspace holds its own settings and presentation, which the Pull
    # offers as alternatives: each is answered with the checkpoint's.
    preview = share.preview_pull(ours, checkpoint_id)
    theirs_side = {
        key: next(option for option in preview.plan.choices[key].options if option != "workspace")
        for key in preview.plan.unresolved
    }
    service = BackendService(ours.paths.root)
    assert operations.apply_preview(
        ours,
        ours.paths,
        preview,
        theirs_side,
        set_roster=lambda staff: ours.update_staff_setting(list(staff)),
        validate_roster=service.validate_staff_roster,
    ) is None

    assert _no_difference(
        comparable_workspace(ours, ours.paths, _SCOPE),
        _checkpoint_side(share, ours, checkpoint_id),
    ) == {}
    assert share.preview_pull(ours, checkpoint_id).noop


# --- a checkpoint of an earlier schema version ---------------------------------


_V3_SCHEMA = Path(__file__).parents[1] / "store" / "fixtures" / "schema_v3.sql"


def test_a_checkpoint_at_an_earlier_schema_version_is_converted_and_read(
    share: Share, tmp_path: Path
) -> None:
    """A database stamped version 3 converts by the ordinary chain and then has
    this build's shape, compared as structures (sharing.md § Reading a
    checkpoint, step 3), though its rebuilt tables' statements read otherwise."""
    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    conn.executescript(_V3_SCHEMA.read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO targets (id, label, label_key, state, revision, created_at, "
        "last_modified_at) VALUES ('target-a', 'A', 'a', 'ready', 1, "
        "'2026-09-01T10:00:00Z', '2026-09-01T10:00:00Z')"
    )
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    compressed = checkpoint_lab.compress(path.read_bytes())
    checkpoint_id = checkpoint_lab.put(
        share.origin,
        checkpoint_lab.a_manifest(
            checkpoint_lab.record(compressed, schema_version=3), origin=share.origin_id
        ),
        database=compressed,
    )
    ours = share.workspace("ours")

    assert classify_checkpoint(OriginStore(share.origin.root), checkpoint_id).state == "complete"
    materialization = materialize(share.origin, checkpoint_id, ours.paths)

    converted = sqlite3.connect(materialization.db_path)
    try:
        assert converted.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert converted.execute("SELECT id FROM targets").fetchall() == [("target-a",)]
        assert converted.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'nodes'"
        ).fetchone()[0].startswith('CREATE TABLE "nodes"')
    finally:
        converted.close()


def test_a_checkpoint_whose_conversion_a_migrator_refuses_is_not_well_formed(
    share: Share, tmp_path: Path
) -> None:
    """A database stamped version 3 holding a row the v3 to v4 step cannot carry
    (a tag naming no node: `integrity_check` passes, the migrator's foreign-key
    check refuses) fails step 3 as a database fault, answered as any other
    (sharing.md § Reading a checkpoint), rather than escaping classification."""
    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    conn.executescript(_V3_SCHEMA.read_text(encoding="utf-8"))
    conn.execute("INSERT INTO tags (node_id, tag) VALUES (987654, 'orphan')")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    compressed = checkpoint_lab.compress(path.read_bytes())
    checkpoint_id = checkpoint_lab.put(
        share.origin,
        checkpoint_lab.a_manifest(
            checkpoint_lab.record(compressed, schema_version=3), origin=share.origin_id
        ),
        database=compressed,
    )

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert "does not convert to this build's schema" in arrival.detail
    with pytest.raises(CheckpointInvalidError, match="does not convert"):
        materialize(share.origin, checkpoint_id, share.workspace("ours").paths)


# --- a local failure is not the copy's (sharing.md § database.py) ----------------


#: The primary result codes by which SQLite reports a failure of the machine's.
_LOCAL_CODES = (
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_BUSY,
    sqlite3.SQLITE_LOCKED,
    sqlite3.SQLITE_PERM,
)


def _coded(
    code: int, message: str = "injected", name: str | None = None
) -> sqlite3.OperationalError:
    """An error as SQLite raises it, carrying its result code and, where
    given, the code's name."""
    error = sqlite3.OperationalError(message)
    error.sqlite_errorcode = code  # type: ignore[attr-defined]
    error.sqlite_errorname = name  # type: ignore[attr-defined]
    return error


def test_a_local_failure_is_told_by_its_primary_result_code() -> None:
    """The six primary codes and an extended code of each are the machine's;
    a code a crafted file gives, and an error the module raises with no code,
    are the copy's."""
    for code in _LOCAL_CODES:
        assert database.local_failure(_coded(code)), code
        assert database.local_failure(_coded(code | (2 << 8))), code
    for code in (
        sqlite3.SQLITE_NOTADB,
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_ERROR,
        sqlite3.SQLITE_READONLY,
    ):
        assert not database.local_failure(_coded(code)), code
    assert not database.local_failure(sqlite3.OperationalError("Could not decode to UTF-8"))
    assert not database.local_failure(sqlite3.ProgrammingError("Cannot operate on a closed database."))


def test_each_reader_raises_a_local_failure_on_a_copy_sqlite_cannot_open(tmp_path: Path) -> None:
    """A copy whose directory is not there is one SQLite cannot open, a
    failure of the machine's: each of the three checks raises
    `LocalFailureError` with SQLite's own message. A file that is no database
    is each check's fault."""
    unopenable = tmp_path / "not-there" / "copy.db"
    readers = (
        lambda path: database.not_well_formed(path, SCHEMA_VERSION),
        database.not_converted,
        database.not_left_empty,
    )
    for reader in readers:
        with pytest.raises(database.LocalFailureError, match="unable to open database file"):
            reader(unopenable)

    garbage = tmp_path / "copy.db"
    garbage.write_bytes(b"not a database, " * 512)

    assert database.not_well_formed(garbage, SCHEMA_VERSION).startswith(
        "the database cannot be read:"
    )
    assert database.not_converted(garbage).startswith(
        "the database does not convert to this build's schema:"
    )
    assert database.not_left_empty(garbage).startswith("the database cannot be read:")


def _a_name_that_is_no_utf8(path: Path) -> Path:
    """The copy at ``path`` with one byte of `idx_turns_session`'s name in
    `sqlite_master` that is no UTF-8, its `CREATE` text as it was, and nothing
    rebuilt after, so the byte stays as it was written."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute(
            "UPDATE sqlite_master SET name = CAST(? AS TEXT) WHERE name = 'idx_turns_session'",
            (b"idx_turns_s\xffssion",),
        )
        conn.execute("PRAGMA writable_schema = OFF")
        conn.commit()
    finally:
        conn.close()
    return path


def test_each_reader_answers_a_name_that_is_no_utf8_as_the_copys_fault(tmp_path: Path) -> None:
    """The decode error the `sqlite3` module raises over a name in the schema
    that is no UTF-8 is the copy's, whichever reader meets it first: each of
    the three checks, called alone, answers its fault, and `needed_objects`
    refuses the rows' read with `CheckpointInvalidError`."""
    path = _a_name_that_is_no_utf8(_a_copy(tmp_path))

    assert database.not_well_formed(path, SCHEMA_VERSION).startswith(
        "the database cannot be read:"
    )
    assert database.not_converted(path).startswith(
        "the database does not convert to this build's schema:"
    )
    assert database.not_left_empty(path).startswith("the database cannot be read:")
    with pytest.raises(CheckpointInvalidError, match="cannot be read"):
        _rows_reader(path)


# --- the header's write version -------------------------------------------------


#: Where a SQLite file's header names its write version and its read version.
_WRITE_VERSION, _READ_VERSION = 18, 19


def _header_versions(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:100]
    return header[_WRITE_VERSION], header[_READ_VERSION]


def _with_write_version(path: Path, write: int) -> Path:
    """The file at ``path`` with its header's write version set to ``write``."""
    data = bytearray(path.read_bytes())
    data[_WRITE_VERSION] = write
    path.write_bytes(bytes(data))
    return path


@pytest.mark.parametrize("version", [3, 255])
def test_a_copy_whose_header_names_a_write_version_sqlite_does_not_write_is_not_well_formed(
    tmp_path: Path, version: int
) -> None:
    """SQLite writes 1, for a rollback journal, or 2, for a write-ahead log:
    any other write version is a header no SQLite wrote, and a checkpoint whose
    database carries one is `invalid`."""
    copy = _with_write_version(_a_copy(tmp_path), version)
    assert database.not_well_formed(copy, SCHEMA_VERSION) == (
        f"the database's header names a write version SQLite does not write: {version}"
    )

    share = Share(tmp_path / "share")
    theirs = share.workspace("theirs")
    write(theirs, "write-up/a.tex", "A\n")
    published = share.push(theirs)

    def rewritten(compressed: bytes) -> bytes:
        import lzma

        scratch = tmp_path / f"header-{version}.db"
        scratch.write_bytes(lzma.decompress(compressed))
        return checkpoint_lab.compress(_with_write_version(scratch, version).read_bytes())

    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, raw_database=rewritten)
    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert f"names a write version SQLite does not write: {version}" in arrival.detail


def test_the_databases_sqlite_writes_and_the_files_it_refuses_answer_as_they_did(
    tmp_path: Path,
) -> None:
    """A build's database holds 1 and 1, one left in write-ahead-log format 2
    and 2, and each is well-formed; a file that is no database is SQLite's own
    fault, and a copy that cannot be opened a local failure."""
    build = database.BuildPaths(tmp_path / "build")
    database.create(build)
    database.seal(build.db_path)
    assert _header_versions(build.db_path) == (1, 1)
    assert database.not_well_formed(build.db_path, SCHEMA_VERSION) is None

    (tmp_path / "wal").mkdir()
    logged = _a_copy(tmp_path / "wal")
    conn = sqlite3.connect(logged)
    try:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
    finally:
        conn.close()
    assert _header_versions(logged) == (2, 2)
    assert database.not_well_formed(logged, SCHEMA_VERSION) is None

    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"not a database, " * 512)
    assert database.not_well_formed(garbage, SCHEMA_VERSION) == (
        "the database cannot be read: file is not a database"
    )

    with pytest.raises(OSError, match="unable to open database file"):
        database.not_well_formed(tmp_path / "not-there" / "copy.db", SCHEMA_VERSION)


class _FailingAt:
    """A connection whose ``at``-th statement raises ``error``, as SQLite
    raises one met in the middle of a read; every other statement is the
    connection's own."""

    def __init__(self, connection: sqlite3.Connection, at: int, error: Exception) -> None:
        self._connection = connection
        self._left = at
        self._error = error

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self._left -= 1
        if self._left == 0:
            raise self._error
        return self._connection.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def _a_copy(tmp_path: Path) -> Path:
    """A database as this build creates a checkpoint's, empty."""
    from openphysics.store.migration import create_schema

    path = tmp_path / "copy.db"
    conn = sqlite3.connect(path)
    try:
        create_schema(conn)
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.mark.parametrize(
    ("reader", "at"),
    [
        (lambda path: database.not_well_formed(path, SCHEMA_VERSION), 2),
        (database.not_left_empty, 2),
    ],
    ids=["not_well_formed's integrity check", "not_left_empty's first read"],
)
def test_a_read_after_the_connection_that_fails_locally_raises_a_local_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: Any, at: int
) -> None:
    """A read after the reader's connection opened — the integrity check, the
    first of the reads of what stays empty — failing for a reason of the
    machine's raises `LocalFailureError` with SQLite's message and its code's
    name; another code is the copy's fault, as it is at the connection."""
    path = _a_copy(tmp_path)
    assert reader(path) is None
    real = sqlite3.connect
    failures = [
        _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error", "SQLITE_IOERR_READ"),
        _coded(sqlite3.SQLITE_CORRUPT, "database disk image is malformed", "SQLITE_CORRUPT"),
    ]
    for failure in failures:
        with monkeypatch.context() as patch:
            patch.setattr(
                sqlite3,
                "connect",
                lambda *args, failure=failure, **kwargs: _FailingAt(
                    real(*args, **kwargs), at, failure
                ),
            )
            if failure.sqlite_errorcode == sqlite3.SQLITE_CORRUPT:
                assert reader(path) == (
                    "the database cannot be read: database disk image is malformed"
                )
                continue
            with pytest.raises(database.LocalFailureError) as raised:
                reader(path)
        assert str(raised.value) == "disk I/O error (SQLITE_IOERR_READ)"


def test_a_rows_read_that_fails_locally_is_raised_and_a_row_that_does_not_decode_is_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`needed_objects` and `published_payloads` raise `LocalFailureError`,
    naming no directory, for a rows' read SQLite fails for a reason of the
    machine's; a column SQLite cannot give back as text stays the copy's
    fault."""
    path = tmp_path / "copy.db"
    conn = sqlite3.connect(path)
    try:
        from openphysics.store.migration import create_schema

        create_schema(conn)
        conn.execute(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) VALUES "
            "('research_file', '{\"kind\":\"project\"}', CAST(x'ff782e747874' AS TEXT), ?)",
            ("a" * 64,),
        )
        conn.commit()
        with pytest.raises(CheckpointInvalidError, match="cannot be read"):
            database.needed_objects(conn)

        def failing(_conn: Any) -> Any:
            raise _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error", "SQLITE_IOERR_READ")

        monkeypatch.setattr(database, "checkpoint_file_rows", failing)
        with pytest.raises(database.LocalFailureError) as raised:
            database.needed_objects(conn)
        assert str(raised.value) == "disk I/O error (SQLITE_IOERR_READ)"
        from openphysics.sharing.types import CaptureContext

        paths = database.DatabaseDirectoryPaths(tmp_path)
        context = CaptureContext(store=None, paths=paths, connection=conn)  # type: ignore[arg-type]
        with pytest.raises(database.LocalFailureError) as raised:
            database.published_payloads(context, lambda name: b"", [])
        assert raised.value.directory is None
        assert str(raised.value) == "disk I/O error (SQLITE_IOERR_READ)"
    finally:
        conn.close()


def test_local_read_refuses_a_local_failure_and_lets_every_other_error_leave(
    tmp_path: Path,
) -> None:
    """Inside `local_read` a plain `OSError` and a SQLite error `local_failure`
    takes leave as `CheckpointIncompleteError`, a checkpoint not read on this
    machine, naming the block's directory, the `LocalFailureError` their cause;
    a `LocalFailureError` naming another directory keeps it. An origin's file
    that cannot be read, a checkpoint that is invalid, a SQLite error that is
    the copy's and a `ValueError` leave as they came."""
    import errno

    from openphysics.sharing.origin import OriginFileUnreadableError

    full = OSError(errno.ENOSPC, "No space left on device")
    coded = _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error", "SQLITE_IOERR_READ")
    for failure, reason in (
        (full, "[Errno 28] No space left on device"),
        (coded, "disk I/O error (SQLITE_IOERR_READ)"),
    ):
        with pytest.raises(CheckpointIncompleteError) as refused:
            with database.local_read(tmp_path):
                raise failure
        assert str(refused.value) == (
            f"the checkpoint could not be read on this machine: {reason} (local copy in {tmp_path})"
        )
        cause = refused.value.__cause__
        assert isinstance(cause, database.LocalFailureError)
        assert (cause.directory, cause.__cause__) == (tmp_path, failure)

    other = tmp_path / "other"
    with pytest.raises(CheckpointIncompleteError) as refused:
        with database.local_read(tmp_path):
            raise database.LocalFailureError("disk I/O error (SQLITE_IOERR_READ)", other)
    assert str(refused.value) == (
        "the checkpoint could not be read on this machine: disk I/O error "
        f"(SQLITE_IOERR_READ) (local copy in {other})"
    )

    for failure in (
        OriginFileUnreadableError(f"{tmp_path}/database.db.xz: Input/output error"),
        CheckpointInvalidError("the checkpoint is invalid"),
        _coded(sqlite3.SQLITE_CORRUPT, "database disk image is malformed", "SQLITE_CORRUPT"),
        ValueError("not a failure of the machine's"),
    ):
        with pytest.raises(type(failure)) as raised:
            with database.local_read(tmp_path):
                raise failure
        assert raised.value is failure


def _rows_reader(path: Path) -> Any:
    """`needed_objects` over the copy at ``path``, on a connection of its own."""
    conn = sqlite3.connect(path)
    try:
        return database.needed_objects(conn)
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("reader", "at"),
    [
        (lambda path: database.not_well_formed(path, SCHEMA_VERSION), 2),
        (database.not_converted, 1),
        (database.not_left_empty, 2),
        (_rows_reader, None),
    ],
    ids=["not_well_formed", "not_converted", "not_left_empty", "needed_objects"],
)
def test_each_reader_raises_a_local_failure_naming_no_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: Any, at: int | None
) -> None:
    """Each of the three checks, and `needed_objects` through the rows' read,
    over a read SQLite fails for a reason of the machine's: `LocalFailureError`
    whose reason is SQLite's message with its code's name, naming no
    directory, SQLite's error its cause."""
    path = _a_copy(tmp_path)
    failure = _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error", "SQLITE_IOERR_READ")
    real = sqlite3.connect
    with monkeypatch.context() as patch:
        if at is None:

            def failing(_conn: Any) -> Any:
                raise failure

            patch.setattr(database, "checkpoint_file_rows", failing)
        else:
            patch.setattr(
                sqlite3,
                "connect",
                lambda *args, **kwargs: _FailingAt(real(*args, **kwargs), at, failure),
            )
        with pytest.raises(database.LocalFailureError) as raised:
            reader(path)
    assert raised.value.reason == "disk I/O error (SQLITE_IOERR_READ)"
    assert raised.value.directory is None
    assert str(raised.value) == "disk I/O error (SQLITE_IOERR_READ)"
    assert raised.value.__cause__ is failure


def test_local_work_raises_a_local_failure_for_what_is_local_and_nothing_else(
    tmp_path: Path,
) -> None:
    """A plain `OSError` and a SQLite error `local_failure` takes leave the
    block as `LocalFailureError` naming its directory, the original their
    cause; a SQLite error with a code and no name gives its message alone. An
    origin's file that cannot be read, a SQLite error that is the copy's and
    a `ValueError` leave as they came."""
    import errno

    from openphysics.sharing.origin import OriginFileUnreadableError

    full = OSError(errno.ENOSPC, "No space left on device")
    with pytest.raises(database.LocalFailureError) as raised:
        with database.local_work(tmp_path):
            raise full
    assert (raised.value.reason, raised.value.directory) == (
        "[Errno 28] No space left on device", tmp_path
    )
    assert raised.value.__cause__ is full

    for failure, reason in (
        (
            _coded(sqlite3.SQLITE_FULL, "database or disk is full", "SQLITE_FULL"),
            "database or disk is full (SQLITE_FULL)",
        ),
        (_coded(sqlite3.SQLITE_BUSY, "database is locked"), "database is locked"),
    ):
        with pytest.raises(database.LocalFailureError) as raised:
            with database.local_work(tmp_path):
                raise failure
        assert (raised.value.reason, raised.value.directory) == (reason, tmp_path)
        assert raised.value.__cause__ is failure

    for failure in (
        OriginFileUnreadableError(f"{tmp_path}/database.db.xz: Input/output error"),
        _coded(sqlite3.SQLITE_CORRUPT, "database disk image is malformed", "SQLITE_CORRUPT"),
        ValueError("not a failure of the machine's"),
    ):
        with pytest.raises(type(failure)) as raised:
            with database.local_work(tmp_path):
                raise failure
        assert raised.value is failure
        assert not isinstance(raised.value, database.LocalFailureError)


def test_a_local_failure_naming_no_directory_takes_the_blocks_and_one_naming_one_keeps_it(
    tmp_path: Path,
) -> None:
    """A `LocalFailureError` that names no directory takes the block's, the
    system's error still its cause at one remove; one that names a directory
    keeps it through an outer block that names another."""
    import errno

    inner, outer = tmp_path / "inner", tmp_path / "outer"
    full = OSError(errno.ENOSPC, "No space left on device")
    with pytest.raises(database.LocalFailureError) as raised:
        with database.local_work(outer):
            with database.local_work():
                raise full
    assert raised.value.directory == outer
    assert raised.value.__cause__ is full

    with pytest.raises(database.LocalFailureError) as raised:
        with database.local_work(outer):
            with database.local_work(inner):
                raise full
    assert raised.value.directory == inner
    assert raised.value.__cause__ is full


def test_a_local_failures_text_is_its_reason_and_the_directory_it_names(
    tmp_path: Path,
) -> None:
    error = database.LocalFailureError("disk I/O error (SQLITE_IOERR_WRITE)", tmp_path)
    assert str(error) == f"disk I/O error (SQLITE_IOERR_WRITE) (local copy in {tmp_path})"
    assert str(database.LocalFailureError("disk I/O error (SQLITE_IOERR_WRITE)")) == (
        "disk I/O error (SQLITE_IOERR_WRITE)"
    )
    assert isinstance(error, OSError)
    assert error.errno is None


# --- no connection in the origin (R62) -------------------------------------------


#: The database of every SQLite connection opened while a test records them.
_CONNECTED: list[str] | None = None


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if event == "sqlite3.connect" and _CONNECTED is not None and args:
        database = args[0]
        _CONNECTED.append(os.fsdecode(database) if isinstance(database, (str, bytes, os.PathLike)) else repr(database))


sys.addaudithook(_audit)


@pytest.fixture()
def connected() -> Iterator[list[str]]:
    """The database each SQLite connection opened during the test names, as
    `sqlite3.connect` was given it: a path, or a `file:` URI."""
    global _CONNECTED
    _CONNECTED = []
    try:
        yield _CONNECTED
    finally:
        _CONNECTED = None


def _connected_path(database: str) -> Path | None:
    if database == ":memory:" or database.startswith("file::memory:"):
        return None
    if database.startswith("file:"):
        return Path(unquote(urlparse(database).path))
    return Path(database)


def test_no_sqlite_connection_is_opened_on_a_path_under_the_origin(
    tmp_path: Path, connected: list[str]
) -> None:
    """A database is read from a local copy: a Push, a discovery pass, a Pull, a
    Move Base preview and a restore each open none where the origin holds it."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    target = goal(theirs, "G")
    node(theirs, "X", "x0", target)
    write(theirs, "write-up/a.tex", "A\n")
    first = share.push(theirs, share.draft(theirs).scope)
    node(theirs, "Y", "y0", target, dependencies=["X"])
    second = share.push(theirs, share.draft(theirs).scope)
    ours = share.workspace("ours")
    scan_origin(bookkeeping.open_origin(ours, share.origin_id))
    share.pull(ours, first)
    share.preview_move_base(ours, second)
    fresh = ensure_project(tmp_path / "fresh")
    operations.restore_workspace(fresh, fresh.paths, share.origin.root, second)

    origin = share.origin.root.resolve()
    opened = [path for path in map(_connected_path, connected) if path is not None]
    assert opened, "the recording saw no connection"
    assert [
        str(path) for path in opened if path.resolve().is_relative_to(origin)
    ] == []
    assert any(path.name == "materialized.db" for path in opened)


# --- the materialization ---------------------------------------------------------


def test_a_materialization_holds_its_database_its_config_and_its_state(
    tmp_path: Path,
) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs", _files)
    checkpoint_id = share.push(theirs, _SCOPE)
    ours = share.workspace("ours")

    side = _checkpoint_side(share, ours, checkpoint_id)
    diff_states(comparable_workspace(ours, ours.paths, _SCOPE), side)

    root = Path(materialize(share.origin, checkpoint_id, ours.paths).root)
    assert sorted(entry.name for entry in root.iterdir()) == [
        "config.json",
        "materialized.db",
        "state.json",
    ]


# --- F12: a checkpoint's paths reach the install -----------------------------------


def test_a_published_name_over_the_receivers_limit_is_placed_by_the_install(
    share: Share,
) -> None:
    """No checkpoint path is written before the install places it, so a name
    over the limit reaches the install, which takes its fitted form
    (§ Destination filesystem constraints)."""
    theirs = share.workspace("theirs")
    write(theirs, "write-up/a.tex", "A\n")
    published = share.push(theirs)
    long_name = "n" * 300 + ".tex"
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        published,
        mutate=lambda conn: conn.execute(
            "UPDATE checkpoint_files SET path = ? WHERE path = 'write-up/a.tex'",
            (f"write-up/{long_name}",),
        ),
    )
    ours = share.workspace("ours")

    share.pull(ours, checkpoint_id)

    limit = os.pathconf(ours.paths.root, "PC_NAME_MAX")
    (placed,) = [path for path in (ours.paths.root / "write-up").iterdir() if path.suffix == ".tex"]
    assert placed.read_text(encoding="utf-8") == "A\n"
    assert len(placed.name.encode("utf-8")) <= limit
    assert placed.name.endswith(f"_{checkpoint_id[:8]}.tex")
    assert placed.name.startswith("n" * 200)


# --- a paper's tier in a checkpoint an earlier build wrote ------------------------


def _tier_2_in_the_database(share: Share) -> str:
    """A checkpoint whose database holds its paper at tier 2, as an earlier
    build's sender wrote the sender's own tier there."""
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2501.00004"})
    return checkpoint_lab.rewrite(
        share.origin,
        share.push(theirs),
        mutate=lambda conn: conn.execute("UPDATE papers SET tier = 2"),
    )


def test_a_paper_tier_in_the_database_leaves_the_checkpoint_complete(
    share: Share, tmp_path: Path
) -> None:
    """`papers.tier` is in the coverage table's projection row, of which the
    database promises nothing: a value there leaves the checkpoint `complete`
    (sharing.md § The database, data-model.md's coverage table)."""
    checkpoint_id = _tier_2_in_the_database(share)
    assert checkpoint_lab.rows(share.origin, checkpoint_id, "SELECT tier FROM papers") == [(2,)]

    copy = checkpoint_lab.database_copy(share.origin, checkpoint_id, tmp_path / "copy.db")
    assert database.not_left_empty(copy) is None
    assert classify_checkpoint(OriginStore(share.origin.root), checkpoint_id).state == "complete"


def test_a_paper_read_from_such_a_database_carries_no_tier(share: Share) -> None:
    """The family reads no `tier` from a checkpoint's database: the paper's
    payload a materialization gives holds none, whatever the column holds."""
    checkpoint_id = _tier_2_in_the_database(share)
    ours = share.workspace("ours")

    payloads = state_payloads(_checkpoint_side(share, ours, checkpoint_id))

    assert "tier" not in payloads["literature_entry"]["arxiv:2501.00004"]


def test_a_pull_of_such_a_checkpoint_registers_its_paper_at_tier_1(share: Share) -> None:
    """A paper the Pull registers lands at tier 1, whatever tier the
    checkpoint's database holds for it."""
    checkpoint_id = _tier_2_in_the_database(share)
    ours = share.workspace("ours")

    share.pull(ours, checkpoint_id)

    assert ours.find_paper({"arxiv_id": "2501.00004"})["tier"] == 1


@pytest.fixture()
def share(tmp_path: Path) -> Share:
    return Share(tmp_path)


_CASEFOLD = os.environ.get("OPENPHYSICS_CASEFOLD_DIR")


@pytest.mark.skipif(
    not _CASEFOLD,
    reason="needs a case-folding directory in OPENPHYSICS_CASEFOLD_DIR "
    "(`unshare -rm`, `mount -t tmpfs -o casefold`, `chattr +F`)",
)
class TestOnACaseFoldingFileSystem:
    """Our workspace on a real case-folding file system, theirs and the origin on
    an ordinary one, as a collaborator's would be."""

    @staticmethod
    def _ours(name: str) -> Any:
        root = Path(_CASEFOLD) / f"{name}-{uuid.uuid4().hex[:8]}"  # type: ignore[arg-type]
        return lambda _: ensure_project(root)

    @staticmethod
    def _files(root: Path, below: str) -> list[str]:
        return sorted(
            path.relative_to(root).as_posix()
            for path in (root / below).rglob("*")
            if path.is_file()
        )

    def test_the_file_system_folds(self) -> None:
        probe = Path(_CASEFOLD) / f"fold-{uuid.uuid4().hex[:8]}"  # type: ignore[arg-type]
        probe.write_text("")
        try:
            assert (probe.parent / probe.name.upper()).exists()
            assert install_module._case_insensitive(probe.parent)
        finally:
            probe.unlink()

    def test_two_published_directories_that_fold_reach_the_install_apart(
        self, share: Share
    ) -> None:
        """Their `Docs/b.tex` and `docs/c.tex` reach the plan as published; the
        first keeps its spelling and the other takes its rename, recorded, so
        neither changes identity and a second Pull has nothing to do."""
        theirs = share.workspace("theirs")
        write(theirs, "write-up/Docs/b.tex", "b")
        write(theirs, "write-up/docs/c.tex", "c")
        checkpoint_id = share.push(theirs)
        ours = share.workspace("ours", self._ours("fold"))

        share.pull(ours, checkpoint_id)

        assert self._files(ours.paths.root, "write-up") == [
            "write-up/Docs/b.tex",
            f"write-up/docs_{checkpoint_id[:8]}/c.tex",
        ]
        assert share.preview_pull(ours, checkpoint_id).noop

    def test_a_directory_folding_onto_a_present_one_takes_the_kept_both_form(
        self, share: Share
    ) -> None:
        theirs = share.workspace("theirs")
        write(theirs, "write-up/Chapters/a.tex", "theirs")
        checkpoint_id = share.push(theirs)
        ours = share.workspace("ours", self._ours("present"))
        write(ours, "write-up/chapters/a.tex", "ours")

        share.pull(ours, checkpoint_id)

        root = ours.paths.root
        assert (root / "write-up/chapters/a.tex").read_text(encoding="utf-8") == "ours"
        assert (root / f"write-up/Chapters_{checkpoint_id[:8]}/a.tex").read_text(
            encoding="utf-8"
        ) == "theirs"


def test_a_v5_checkpoint_converts_its_flags_without_promoting_a_workspace(
    share: Share, tmp_path: Path,
) -> None:
    schema = _V3_SCHEMA.with_name("schema_v5.sql")
    path = tmp_path / "v5.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(schema.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO targets (id, label, label_key, state, revision, created_at, last_modified_at) "
            "VALUES ('target-a', 'A', 'a', 'ready', 1, '2026-09-01', '2026-09-01')"
        )
        conn.executemany(
            """
            INSERT INTO nodes (node_id, uid, label, description, content, status,
                review_state, flagged, flag_reason, flag_source_node_id, target_id,
                revision, created_at, created_by, updated_at, status_changed_at,
                status_changed_by)
            VALUES (?, ?, ?, 'd', 'c', 'provisional', 'local_verified', 1, ?, ?,
                'target-a', 1, '2026-09-01', 'human', '2026-09-01', '2026-09-01', 'human')
            """,
            [
                (1, "node-0000000000000001", "TIP", "concern", None),
                (2, "node-0000000000000002", "STALE", "upstream flagged: TIP", 1),
            ],
        )
    compressed = checkpoint_lab.compress(path.read_bytes())
    checkpoint = checkpoint_lab.put(
        share.origin,
        checkpoint_lab.a_manifest(
            checkpoint_lab.record(compressed, schema_version=5), origin=share.origin_id,
        ),
        database=compressed,
    )
    store = share.workspace("receiver")
    snapshot = materialize(share.origin, checkpoint, store.paths)
    with sqlite3.connect(snapshot.db_path) as converted:
        assert converted.execute("PRAGMA user_version").fetchone()[0] == 6
        assert converted.execute("SELECT label, flagged, status FROM nodes ORDER BY node_id").fetchall() == [
            ("TIP", 1, "provisional"), ("STALE", 0, "provisional"),
        ]
        assert converted.execute("SELECT operation FROM change_log").fetchall() == []
