"""A checkpoint's database: created from the schema, compressed, copied back,
checked, converted, and its file and member rows read; and the class and the
blocks of a local failure.

A checkpoint's data is a SQLite database of its own, created from the project's
`SCHEMA_SQL` at the sender's `SCHEMA_VERSION` and filled through the families'
install helpers, so a receiver reads it with the same family readers it reads a
workspace with, and converts an older one with the ordinary migration chain. It
travels compressed with `lzma`, and the manifest names the hash of the
compressed bytes.

Three parties use what is here: the sender's build (`capture.py`), which creates
the database and compresses it; classification (`discovery.py`), which reads a
scratch copy to learn which file objects a checkpoint needs, holding its file
and member rows and its record directories' roots to their rules, and checks
that the copy holds nothing where a checkpoint leaves it empty; and a
materialization (`materialize.py`), whose copy is the materialization. A database
is never opened in the origin: `OriginStore.copy_database` copies it out first.

A failure of this machine's while a checkpoint is read — a local directory or
copy that cannot be made, written or opened, or SQLite failing on the copy for
a reason of the machine's — is no fault of the checkpoint. It is raised as
`LocalFailureError`, and `local_work` is the block in which work on a local
copy raises it: the one place that says which errors are local. `local_read` is
that block around a read of a finished materialization, and refuses the read.

The sharing contract's §"The database" and §"Reading a checkpoint" own these
rules; the schema's own definitions and its conversion chain are
`store/migration.py`'s.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    OriginUnavailableError,
    ValidationError,
)
from ..project import ProjectPaths
from ..store.migration import (
    SCHEMA_VERSION,
    create_schema,
    expected_schema_shape,
    schema_shape,
    upgrade_schema,
)
from ..store.sharing import checkpoint_file_rows, checkpoint_member_rows
from .canonical import (
    ANCHOR_KEYS,
    anchor_from_json,
    anchor_to_json,
    canonical_json,
    file_unit_id,
    is_contained_path,
    is_object_hash,
    is_text,
)
from .types import CaptureContext, CheckpointDatabase


#: The settings file beside a database a store is opened on.
CONFIG_FILE_NAME = "config.json"

#: The lzma preset a checkpoint's database is compressed with.
_PRESET = 6

#: How much one compression step reads.
_CHUNK = 1024 * 1024

#: The primary result codes by which SQLite reports a failure of the machine
#: it runs on rather than of the file it reads: a file it cannot open, an I/O
#: error, a full disk, a busy or locked file, a refused permission.
_LOCAL_CODES = frozenset(
    {
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_PERM,
    }
)


class DatabaseDirectoryPaths(ProjectPaths):
    """The `ProjectPaths` of a directory holding one database a store is opened on.

    The directory holds the database under ``DATABASE_NAME`` and a
    `config.json` beside it, and nothing else a family reads: it stands for
    both the project root and its `.openphysics/`, so a store opened on it
    creates nothing else in it. The settings write's lock lives beside the
    directory, so the directory holds only what it names.
    """

    DATABASE_NAME = "materialized.db"

    @property
    def openphysics_dir(self) -> Path:
        return self.root

    @property
    def db_path(self) -> Path:
        return self.root / self.DATABASE_NAME

    @property
    def config_path(self) -> Path:
        return self.root / CONFIG_FILE_NAME

    @property
    def config_lock_path(self) -> Path:
        return self.root.parent / ".config.lock"


class BuildPaths(DatabaseDirectoryPaths):
    """The directory the sender's build creates a checkpoint's database in."""

    DATABASE_NAME = "database.db"


# --- the sender's build -----------------------------------------------------


def create(paths: DatabaseDirectoryPaths) -> None:
    """An empty database from `SCHEMA_SQL` at `SCHEMA_VERSION`, and an empty
    `config.json` beside it, so a store can be opened on the directory.

    Nothing a project's initialization seeds is written: no revision row, no
    guidance row, no guidance file (sharing.md §"The database").
    """
    paths.root.mkdir(parents=True, exist_ok=True)
    paths.config_path.write_text("{}\n", encoding="utf-8")
    conn = sqlite3.connect(paths.db_path)
    try:
        create_schema(conn)
        conn.commit()
    finally:
        conn.close()


def seal(path: Path) -> None:
    """Make the finished database one self-contained file: a rollback journal
    rather than a write-ahead log, and `VACUUM`ed."""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("VACUUM")
    finally:
        conn.close()


def compress(source: Path, destination: Path) -> CheckpointDatabase:
    """Compress ``source`` into ``destination`` with `lzma` (xz, preset 6) and
    return the manifest's record of it: the compressed bytes' hash and size, the
    size of ``source``, and this build's `SCHEMA_VERSION`."""
    compressor = lzma.LZMACompressor(format=lzma.FORMAT_XZ, preset=_PRESET)
    digest = hashlib.sha256()
    size = raw_size = 0
    with open(source, "rb") as reader, open(destination, "wb") as writer:
        while chunk := reader.read(_CHUNK):
            raw_size += len(chunk)
            packed = compressor.compress(chunk)
            digest.update(packed)
            size += len(packed)
            writer.write(packed)
        packed = compressor.flush()
        digest.update(packed)
        size += len(packed)
        writer.write(packed)
    return CheckpointDatabase(
        hash=digest.hexdigest(), size=size, raw_size=raw_size, schema_version=SCHEMA_VERSION
    )


#: Why a copy did not decompress into a database.
NOT_XZ = "the database does not decompress"
PAST_RAW_SIZE = "the database decompresses past its raw size"


class Decompression:
    """One xz stream decompressed into ``writer``, a bounded step at a time and
    no further than ``raw_size`` bytes (sharing.md § Reading a checkpoint).

    ``fault`` says why the bytes fed are not one well-formed xz stream with
    nothing after it, or why they would yield more than ``raw_size``; once it
    is set nothing more is written.
    """

    def __init__(self, writer: Any, raw_size: int) -> None:
        self._decompressor = lzma.LZMADecompressor()
        self._writer = writer
        self._room = raw_size
        self.fault: str | None = None

    def feed(self, chunk: bytes) -> None:
        if self.fault is not None:
            return
        decompressor = self._decompressor
        try:
            if decompressor.eof:
                if chunk:
                    self.fault = NOT_XZ
                return
            self._write(decompressor.decompress(chunk, max_length=self._step()))
            while self.fault is None and not decompressor.eof and not decompressor.needs_input:
                self._write(decompressor.decompress(b"", max_length=self._step()))
        except (lzma.LZMAError, EOFError):
            self.fault = NOT_XZ

    def finish(self) -> str | None:
        """The fault, once every byte has been fed."""
        decompressor = self._decompressor
        if self.fault is None and not (decompressor.eof and not decompressor.unused_data):
            self.fault = NOT_XZ
        return self.fault

    def _step(self) -> int:
        # One byte past the room tells a stream that would go further.
        return min(_CHUNK, self._room + 1)

    def _write(self, data: bytes) -> None:
        if len(data) > self._room:
            self.fault = PAST_RAW_SIZE
            return
        self._writer.write(data)
        self._room -= len(data)


def unpack(source: Path, destination: Path, raw_size: int) -> tuple[str, str | None]:
    """Decompress a local compressed database into ``destination``, no further
    than ``raw_size`` bytes, hashing the compressed bytes as they are read:
    their hash, and why they did not decompress whole, or ``None``."""
    digest = hashlib.sha256()
    with open(source, "rb") as reader, open(destination, "wb") as writer:
        decompression = Decompression(writer, raw_size)
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            decompression.feed(chunk)
    return digest.hexdigest(), decompression.finish()


# --- reading a copy -----------------------------------------------------------


def local_failure(error: sqlite3.Error) -> bool:
    """Whether SQLite failed on a local copy for a reason of the machine's:
    the error carries a result code whose primary code is `SQLITE_CANTOPEN`,
    `SQLITE_IOERR`, `SQLITE_FULL`, `SQLITE_BUSY`, `SQLITE_LOCKED` or
    `SQLITE_PERM`.

    An error the `sqlite3` module raises itself, such as a text column that
    does not decode, carries no result code, and it and every other code are
    the copy's (sharing.md § Arrival states).
    """
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in _LOCAL_CODES


class LocalFailureError(OSError):
    """A failure of this machine's while a checkpoint is read (sharing.md
    § Arrival states): no fault of the checkpoint.

    ``reason`` is the failing call's own text, for SQLite its message with its
    result code's name; ``directory`` is the local directory the read used,
    where one is named. The error's text is the reason, followed by that
    directory where it names one. It is no `OriginUnavailableError`, so an
    origin's file that cannot be read is never one, and it keeps no `errno`:
    the system's error, or SQLite's, is its cause.
    """

    def __init__(self, reason: str, directory: Path | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.directory = directory

    def __str__(self) -> str:
        if self.directory is None:
            return self.reason
        # The tail naming the local directory a read used.
        return self.reason + f" (local copy in {self.directory})"


@contextmanager
def local_work(directory: Path | None = None) -> Iterator[None]:
    """The block in which work on a local copy raises `LocalFailureError`.

    Of what the block raises: a `LocalFailureError` leaves as it came, taking
    the block's ``directory`` where it names none; an `OriginUnavailableError`
    leaves as it came, an origin's file that cannot be read among them; any
    other `OSError`, and a `sqlite3.Error` that `local_failure` takes, leave as
    a `LocalFailureError` naming ``directory``, the error as its cause; every
    other error leaves as it came.
    """
    try:
        yield
    except LocalFailureError as error:
        if error.directory is None:
            error.directory = directory
        raise
    except OriginUnavailableError:
        raise
    except OSError as error:
        raise LocalFailureError(str(error), directory) from error
    except sqlite3.Error as error:
        if not local_failure(error):
            raise
        raise LocalFailureError(_reason(error), directory) from error


@contextmanager
def local_read(directory: Path) -> Iterator[None]:
    """`local_work` in a finished materialization's ``directory``, around a
    read of it: a `LocalFailureError` leaves as `CheckpointIncompleteError`
    carrying the reason (sharing.md § Arrival states), the error as its cause;
    every other error leaves as `local_work` lets it.
    """
    try:
        with local_work(directory):
            yield
    except LocalFailureError as exc:
        raise CheckpointIncompleteError(
            # The refusal of a read of a checkpoint's copy that failed locally.
            f"the checkpoint could not be read on this machine: {exc}"
        ) from exc


def _reason(error: sqlite3.Error) -> str:
    """A local failure's reason, for SQLite: its own message with its result
    code's name, as ``disk I/O error (SQLITE_IOERR_WRITE)``, or the message
    alone where the error carries no name."""
    name = getattr(error, "sqlite_errorname", None)
    return f"{error} ({name})" if name else str(error)


def _local(error: sqlite3.Error) -> LocalFailureError:
    """A local failure of SQLite's as the `LocalFailureError` a reader raises
    for it, naming no directory."""
    return LocalFailureError(_reason(error))


#: What a SQLite database file begins with, the length of its header, and the
#: offset of the header's write version, which SQLite writes as 1 for a
#: rollback journal and 2 for a write-ahead log.
_SQLITE_HEADER = b"SQLite format 3\x00"
_HEADER_LENGTH = 100
_WRITE_VERSION_OFFSET = 18
_WRITE_VERSIONS = (1, 2)


def _write_version(path: Path) -> int | None:
    """The write version the header of the file at ``path`` names, or ``None``
    where the header cannot be read, is cut short, or is not SQLite's: the
    open that follows decides those, as it decides any other file."""
    try:
        with open(path, "rb") as reader:
            header = reader.read(_HEADER_LENGTH)
    except OSError:
        return None
    if len(header) < _HEADER_LENGTH or not header.startswith(_SQLITE_HEADER):
        return None
    return header[_WRITE_VERSION_OFFSET]


def not_well_formed(path: Path, schema_version: int) -> str | None:
    """Step 2 of reading a checkpoint: why the copy at ``path`` is not
    well-formed, or ``None`` where it is.

    Its header, where it is SQLite's, names a write version SQLite writes; it
    opens as a SQLite database with writes refused, `PRAGMA integrity_check`
    answers `ok`, its `user_version` is ``schema_version``, and its
    `sqlite_master` holds tables and indexes only (sharing.md §"Reading a
    checkpoint"). A local failure (`local_failure`) raises
    `LocalFailureError`; a name or a value the `sqlite3` module cannot decode
    as UTF-8 is the copy's.
    """
    write = _write_version(path)
    if write is not None and write not in _WRITE_VERSIONS:
        # The fault of a database whose header names a write version SQLite does not write.
        return f"the database's header names a write version SQLite does not write: {write}"
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)
    except sqlite3.Error as exc:
        if local_failure(exc):
            raise _local(exc) from exc
        return f"the database does not open: {exc}"
    try:
        # `query_only` rather than a `mode=ro` open: SQLite's integrity check
        # skips the CHECK constraints on a connection opened read-only.
        conn.execute("PRAGMA query_only = 1")
        checked = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
        if checked != ["ok"]:
            return f"the database fails its integrity check: {'; '.join(checked[:3])}"
        stamped = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if stamped != schema_version:
            return (
                f"the database is stamped schema version {stamped}, not the "
                f"{schema_version} its manifest names"
            )
        other = conn.execute(
            "SELECT type, name FROM sqlite_master WHERE type NOT IN ('table', 'index') "
            "ORDER BY type, name"
        ).fetchone()
        if other is not None:
            return f"the database holds a {other[0]}, {other[1]!r}"
    except (sqlite3.Error, UnicodeDecodeError) as exc:
        if isinstance(exc, sqlite3.Error) and local_failure(exc):
            raise _local(exc) from exc
        return f"the database cannot be read: {exc}"
    finally:
        conn.close()
    return None


def not_converted(path: Path) -> str | None:
    """Step 3 of reading a checkpoint: convert a copy stamped below this build's
    `SCHEMA_VERSION` in place with the ordinary chain, then compare its shape
    with this build's, as structures read through the pragmas; why they differ,
    or ``None`` where the shape is exactly this build's. A local failure
    (`local_failure`), in the connection or in the conversion, raises
    `LocalFailureError`."""
    try:
        conn = sqlite3.connect(path)
    except sqlite3.Error as exc:
        if local_failure(exc):
            raise _local(exc) from exc
        return f"the database does not convert to this build's schema: {exc}"
    try:
        stamped = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if stamped < SCHEMA_VERSION:
            upgrade_schema(conn, stamped)
            conn.commit()
        held = schema_shape(conn)
    except (sqlite3.Error, RuntimeError, UnicodeDecodeError) as exc:
        if isinstance(exc, sqlite3.Error) and local_failure(exc):
            raise _local(exc) from exc
        # A migrator refuses a database its step cannot carry as `RuntimeError`,
        # and a name the `sqlite3` module cannot decode is the copy's.
        return f"the database does not convert to this build's schema: {exc}"
    finally:
        conn.close()
    expected = expected_schema_shape()
    for kind, what in (("tables", "table"), ("indexes", "index")):
        extra = sorted(set(held[kind]) - set(expected[kind]))
        if extra:
            return f"the database defines {what} {extra[0]!r}, which this build does not"
        missing = sorted(set(expected[kind]) - set(held[kind]))
        if missing:
            return f"the database lacks {what} {missing[0]!r}"
        differing = sorted(
            name for name in expected[kind] if held[kind][name] != expected[kind][name]
        )
        if differing:
            return f"the database's {what} {differing[0]!r} is not this build's shape"
    return None


# --- what stays empty ---------------------------------------------------------

#: The tables of a checkpoint's database that stay empty: workspace-local
#: bookkeeping tables and projections held outside the portable data.
_EMPTY_TABLES = (
    "project_guidance",
    "project_state_revisions",
    "provider_artifact_manifests",
    "version_transitions",
    "turns",
    "session_artifact_records",
    "paper_old_folders",
    "sharing_publish_attempts",
    "sharing_install_state",
)

#: The columns it leaves empty, which hold null: a session's transcript-drift,
#: liveness, serve-cursor and bundle columns, a delegation's transcript-drift
#: pair, a change's turn, and an origin's folder binding.
_EMPTY_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "agent_sessions": (
        "transcript_path",
        "session_id_from_transcript",
        "role_attribution_from_transcript",
        "attribution_drift_diagnostic",
        "current_turn_started_at",
        "full_snapshot_served_at",
        "composed_bundle_hash",
        "last_served_revisions",
        "last_served_settings",
        "last_served_at",
        "last_served_instructions",
        "last_served_digest",
    ),
    "delegation_events": ("child_session_id_from_transcript", "attribution_drift_diagnostic"),
    "change_log": ("turn_id",),
    "sharing_origins": ("folder_path", "last_seen_at"),
}

#: The `project_state_values` keys the coverage table does not class local:
#: those a family writes, and the role-set keying spine, a projection held in a
#: key rather than a table of its own.
_SHARED_STATE_KEYS = (
    "extension.graph_fold_state",
    "wizard.onboarded_files",
    "wizard.onboarded_transcripts",
    "composition.role_set_key_spine",
)

#: The keys of an import manifest row that name its machine-local source and
#: outcome, which no unit carries; a transcript's `status` is the `imported`
#: the imported-material helper writes.
_LOCAL_IMPORT_KEYS = {
    "wizard.onboarded_files": ("origin",),
    "wizard.onboarded_transcripts": ("input_url", "error"),
}

#: The manifest key of the transcript imports, and the one `status` its rows
#: hold in a checkpoint's database.
_TRANSCRIPTS_KEY = "wizard.onboarded_transcripts"
_IMPORTED = "imported"


def not_left_empty(path: Path) -> str | None:
    """Return a diagnostic if checkpoint-local data appears where it is not
    expected, or ``None`` when only explicitly allowed helper-written values
    remain.

    It reads the copy on a connection of its own, before any store is opened on
    it, since a store's connection reads the install marker a table here may
    hold. An import manifest row carries none of its machine-local keys, and a
    transcript import's row the `status` `imported` and no other. A local
    failure (`local_failure`) raises `LocalFailureError`.
    """
    from ..store.sessions import SHARED_STAFFING_PLACEHOLDER_JSON

    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)
    except sqlite3.Error as exc:
        if local_failure(exc):
            raise _local(exc) from exc
        return f"the database cannot be read: {exc}"
    try:
        conn.execute("PRAGMA query_only = 1")
        for table in _EMPTY_TABLES:
            if conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None:
                return f"the database holds a row in {table}, which a checkpoint leaves empty"
        for table, columns in _EMPTY_COLUMNS.items():
            for column in columns:
                held = conn.execute(
                    f'SELECT 1 FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT 1'
                ).fetchone()
                if held is not None:
                    return (
                        f"the database holds a value in {table}.{column}, which a "
                        "checkpoint leaves empty"
                    )
        if conn.execute("SELECT 1 FROM targets WHERE active != 0 LIMIT 1").fetchone():
            return "the database holds an active Goal, which a checkpoint leaves inactive"
        roster = conn.execute(
            "SELECT 1 FROM staffing_snapshots WHERE snapshot_json IS NOT ? LIMIT 1",
            (SHARED_STAFFING_PLACEHOLDER_JSON,),
        ).fetchone()
        if roster is not None:
            return "the database holds a roster, which a checkpoint does not carry"
        marks = ", ".join("?" for _ in _SHARED_STATE_KEYS)
        local = conn.execute(
            f"SELECT key FROM project_state_values WHERE key NOT IN ({marks}) LIMIT 1",
            _SHARED_STATE_KEYS,
        ).fetchone()
        if local is not None:
            return f"the database holds the local state value {local[0]!r}"
        for key, local_keys in _LOCAL_IMPORT_KEYS.items():
            row = conn.execute(
                "SELECT value_json FROM project_state_values WHERE key = ?", (key,)
            ).fetchone()
            try:
                rows = json.loads(row[0]) if row is not None else []
            except (TypeError, ValueError, RecursionError):
                # Its family's reader refuses what does not parse, and what
                # nests too deep for the decoder.
                continue
            for entry in rows if isinstance(rows, list) else ():
                if not isinstance(entry, Mapping):
                    continue
                if any(name in entry for name in local_keys):
                    return f"the database's {key} holds an import's machine-local source"
                if key == _TRANSCRIPTS_KEY and entry.get("status") != _IMPORTED:
                    # The fault of a transcript row whose status is not imported.
                    return "the database's wizard.onboarded_transcripts holds a row whose status is not imported"
    except (sqlite3.Error, UnicodeDecodeError) as exc:
        if isinstance(exc, sqlite3.Error) and local_failure(exc):
            raise _local(exc) from exc
        return f"the database cannot be read: {exc}"
    finally:
        conn.close()
    return None


def needed_objects(conn: sqlite3.Connection) -> tuple[str, ...]:
    """The file objects a checkpoint's database names, its file and member rows
    checked against § The database's rules.

    A row naming a family or an anchor kind this build does not know raises
    `CheckpointUnsupportedError`; a row of the other shape, a path outside the
    stored-path rule, an anchor that does not decode, a file row its family does
    not carry, an object hash that is not one, or a directory unit without its
    one root row raises `CheckpointInvalidError`; and so, once the rows have
    answered, does a record directory whose root its family refuses
    (`record_directory.check_root`), in the words its family's published
    objects are refused in. A local failure of the rows' read raises
    `LocalFailureError`.
    """
    from .families.record_directory import check_root

    names: set[str] = set()
    files, members = _rows(conn)
    for row in files:
        checked = file_row(row)
        names.add(checked["object"])
    roots_by_family = directory_roots(members)
    for unit_id in sorted(roots_by_family.get("record_directory", {})):
        try:
            check_root(unit_id)
        except ValidationError as exc:
            raise _malformed("record_directory", exc) from exc
    for roots in roots_by_family.values():
        for root_object, entries in roots.values():
            if root_object is not None:
                names.add(root_object)
            names.update(member for _, member in entries)
    return tuple(sorted(names))


def _rows(
    conn: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The database's file and member rows; a row SQLite cannot give back as
    text, one that does not decode as UTF-8, and a name the `sqlite3` module
    cannot decode, are a database this build would not have written. A local
    failure (`local_failure`) of the read raises `LocalFailureError`."""
    try:
        return checkpoint_file_rows(conn), checkpoint_member_rows(conn)
    except (sqlite3.Error, UnicodeDecodeError) as exc:
        if isinstance(exc, sqlite3.Error) and local_failure(exc):
            raise _local(exc) from exc
        raise CheckpointInvalidError(
            f"a file or member row of the database cannot be read: {exc}"
        ) from exc


def file_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """One `checkpoint_files` row as the payload a file family's unit is:
    ``{anchor, path, object}``, checked: its stored path one its family
    carries under its anchor (`FileFamily.carries`)."""
    from .families import family_for

    family = _family(row.get("family"), "file")
    anchor_text = row.get("anchor")
    try:
        anchor_json = json.loads(anchor_text) if isinstance(anchor_text, str) else None
    except (ValueError, RecursionError):
        anchor_json = None
    if not isinstance(anchor_json, Mapping):
        raise CheckpointInvalidError(
            f"a {family} file row's anchor is not an anchor: {anchor_text!r}"
        )
    kind = anchor_json.get("kind")
    if is_text(kind) and kind not in ANCHOR_KEYS:
        raise CheckpointUnsupportedError(f"unknown file anchor kind: {kind!r}")
    try:
        anchor = anchor_from_json(anchor_json)
    except ValidationError as exc:
        raise CheckpointInvalidError(f"a {family} file row's anchor is malformed: {exc}") from exc
    written = anchor_to_json(anchor)
    if canonical_json(written).decode("utf-8") != anchor_text:
        raise CheckpointInvalidError(
            f"a {family} file row's anchor is not its canonical JSON: {anchor_text!r}"
        )
    path = row.get("path")
    if not is_contained_path(path):
        raise CheckpointInvalidError(
            f"a {family} file row's path is not writable text inside its anchor: {path!r}"
        )
    if not family_for(family).carries(anchor, path):
        raise CheckpointInvalidError(
            # The refusal of a file row its family does not carry.
            f"a {family} file row is not one its family carries: {path!r} under a {kind} anchor"
        )
    object_hash = row.get("object_hash")
    if not is_object_hash(object_hash):
        raise CheckpointInvalidError(
            f"a {family} file row names no object hash: {object_hash!r}"
        )
    return {"family": family, "anchor": written, "path": path, "object": object_hash}


#: One directory unit as a checkpoint's database holds it: its root row's object
#: (the file's for a root that is one file, ``None`` for a directory root) and a
#: directory root's members as ``[path, object hash]`` pairs, sorted by path.
Root = tuple[str | None, list[list[str]]]


def directory_roots(
    rows: Iterable[Mapping[str, Any]],
) -> dict[str, dict[str, Root]]:
    """The `checkpoint_directory_members` rows as each family's units by unit id,
    checked against § The database's rules."""
    roots: dict[str, dict[str, tuple[bool, str | None, list[list[str]]]]] = {}
    for row in rows:
        family = _family(row.get("family"), "directory")
        unit_id = row.get("unit_id")
        if not is_text(unit_id) or not unit_id:
            raise CheckpointInvalidError(f"a {family} row names no unit: {unit_id!r}")
        path = row.get("path")
        object_hash = row.get("object_hash")
        held, root_object, entries = roots.setdefault(family, {}).get(
            unit_id, (False, None, [])
        )
        if path == "":
            if held:
                raise CheckpointInvalidError(
                    f"the {family} unit {unit_id!r} has two root rows"
                )
            if object_hash is not None and not is_object_hash(object_hash):
                raise CheckpointInvalidError(
                    f"the {family} unit {unit_id!r}'s root names no object hash: "
                    f"{object_hash!r}"
                )
            roots[family][unit_id] = (True, object_hash, entries)
            continue
        if not is_contained_path(path):
            raise CheckpointInvalidError(
                f"a member of the {family} unit {unit_id!r} is not writable text "
                f"inside its root: {path!r}"
            )
        if not is_object_hash(object_hash):
            raise CheckpointInvalidError(
                f"the member {path!r} of the {family} unit {unit_id!r} names no "
                f"object hash: {object_hash!r}"
            )
        entries.append([path, object_hash])
        roots[family][unit_id] = (held, root_object, entries)
    checked: dict[str, dict[str, Root]] = {}
    for family, units in roots.items():
        for unit_id, (held, root_object, entries) in units.items():
            if not held:
                raise CheckpointInvalidError(
                    f"the {family} unit {unit_id!r} has members and no root row"
                )
            if root_object is not None and entries:
                raise CheckpointInvalidError(
                    f"the {family} unit {unit_id!r} is one file and has members"
                )
            checked.setdefault(family, {})[unit_id] = (
                root_object,
                sorted(entries, key=lambda entry: entry[0]),
            )
    return checked


def _family(value: Any, shape: str) -> str:
    """A row's family: one this build knows, of the table's shape."""
    from .families import FAMILY_NAMES, SHAPE_BY_FAMILY

    if not is_text(value):
        raise CheckpointInvalidError(f"a {shape} row names no family: {value!r}")
    if value not in FAMILY_NAMES:
        raise CheckpointUnsupportedError(f"unknown family: {value!r}")
    if SHAPE_BY_FAMILY[value] != shape:
        raise CheckpointInvalidError(
            f"the {value} family is not a {shape} family, so it has no {shape} rows"
        )
    return value


# --- a checkpoint side's published objects ------------------------------------


def published_payloads(
    context: CaptureContext,
    read: Callable[[str], bytes],
    families: Sequence[str],
) -> dict[str, dict[str, dict[str, Any]]]:
    """The published objects of the file and directory families named, as a
    checkpoint's database holds them: a file's ``{anchor, path, object}`` by file
    unit id from its row, and a directory's by unit id from its family's
    `published` over its root and member rows. ``read`` gives a member object's
    bytes by its hash, for a field a family reads from a member file. A local
    failure of the rows' read raises `LocalFailureError`, naming no
    directory, which the caller's block words: a read of a finished
    materialization's (`local_read`), or a build's (`materialize`).
    """
    from .families import FAMILY_REGISTRY

    wanted = set(families)
    payloads: dict[str, dict[str, dict[str, Any]]] = {}
    with _reading(context) as connection:
        with local_work():
            files, members = _rows(connection)
    roots = directory_roots(members)
    for row in files:
        payload = file_row(row)
        family = payload.pop("family")
        if family not in wanted:
            continue
        unit_id = file_unit_id(anchor_from_json(payload["anchor"]), payload["path"])
        payloads.setdefault(family, {})[unit_id] = payload
    for name in families:
        family = FAMILY_REGISTRY[name]
        if family.shape == "directory":
            try:
                payloads[name] = dict(
                    family.published(context, roots.get(name, {}), read)
                )
            except ValidationError as exc:
                raise _malformed(name, exc) from exc
        else:
            payloads.setdefault(name, {})
    return payloads


def _malformed(family: str, refusal: ValidationError) -> CheckpointInvalidError:
    """A directory family's units its family refuses, as the checkpoint's fault."""
    return CheckpointInvalidError(f"the checkpoint's {family} units are malformed: {refusal}")


def _reading(context: CaptureContext) -> Any:
    """The context's read connection, or a read transaction of its own."""
    from contextlib import nullcontext

    if context.connection is not None:
        return nullcontext(context.connection)
    return context.store.read_transaction()


__all__ = [
    "BuildPaths",
    "CONFIG_FILE_NAME",
    "DatabaseDirectoryPaths",
    "Root",
    "compress",
    "create",
    "Decompression",
    "NOT_XZ",
    "PAST_RAW_SIZE",
    "directory_roots",
    "file_row",
    "LocalFailureError",
    "local_failure",
    "local_read",
    "local_work",
    "needed_objects",
    "not_left_empty",
    "not_converted",
    "not_well_formed",
    "published_payloads",
    "seal",
    "unpack",
]
