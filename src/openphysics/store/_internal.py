"""Foundation helpers shared by every store domain mixin.

Holds the SQLite connection / transaction machinery, the
normalize / validate utilities every other mixin reaches for, and the
staged edits' token with the sentences that refuse a resolve.  These
are the only `self._foo(...)` private helpers that cross every domain
boundary; everything domain-specific lives in its own mixin module.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Sequence
from uuid import uuid4

from ..common import normalize_draft_handle
from ..errors import (
    InstallInProgressError,
    ProjectNotInitializedError,
    SchemaVersionMismatchError,
    ValidationError,
)
from ..vocab import ACTOR, ATTRIBUTION_CONFIDENCE


BUSY_TIMEOUT_MS = 5000

#: The install marker's single row id. `store/sharing.py` owns the table.
INSTALL_MARKER_ID = "default"

#: The phases during which a connection that is not the installer's waits. In
#: `staging` nothing the workspace exposes has changed yet, so connections
#: proceed (`sharing.md` §"The marker").
_BLOCKING_INSTALL_PHASES: frozenset[str] = frozenset({"committing", "finishing"})

#: How long a connection waits for a held install marker, and how often it
#: re-reads it.
_INSTALL_WAIT_SECONDS = 30.0
_INSTALL_POLL_SECONDS = 0.25


#: Per thread, how many moves of the ``settings`` revision the store's write
#: transactions on that thread have committed, whatever store object opened
#: them: a write can pass through a store of its own (``ProjectPaths.
#: update_config`` makes one).
_SETTINGS_MOVES = threading.local()


def settings_moves_on_this_thread() -> int:
    """The committed moves of the ``settings`` revision made on this thread.

    A caller takes it before and after a call: the difference is what the call
    itself moved, which is how the engine tells its own move of the revision
    from another process's (``daemon.py``, the write boundary).
    """
    return getattr(_SETTINGS_MOVES, "count", 0)


def _count_settings_move(conn: sqlite3.Connection) -> None:
    """Note one move of the ``settings`` revision in ``conn``'s transaction, for
    its commit to add to the thread's tally; a connection that is no store
    connection counts it at once."""
    if isinstance(conn, _StoreConnection):
        conn.settings_moves += 1
    else:
        _SETTINGS_MOVES.count = settings_moves_on_this_thread() + 1


def staged_value_text(value: Any) -> str:
    """A staged value's canonical text: sorted keys, no insignificant white
    space, every character outside ASCII escaped, so that any value a staged
    edit stores has one, and two values are the same where their texts are.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def staged_edit_token(fields: Any) -> str:
    """The ``edit_token`` of a staged edit: the SHA-256 of its ``fields`` as
    stored, in :func:`staged_value_text`'s text. The settings edit's and a
    target's are both this; neither is stored, each is derived where the edit
    is read, and an accept or a reject that names an edit carries it."""
    return hashlib.sha256(staged_value_text(fields).encode("ascii")).hexdigest()


# The refusals of an accept or a reject of a staged edit, the settings edit's
# and a target's, beside the token they judge.

# The answer to an accept or a reject of a staged edit
# whose edit_token is no string.
EDIT_TOKEN_NOT_TEXT = "edit_token must be a string."
# The answer to an accept or a reject of the staged
# settings edit whose edit_token is not the staged edit's.
STAGED_SETTINGS_CHANGED = (
    "The staged settings changed since they were shown. Review them, then accept "
    "or reject again."
)
# The answer to an accept of the staged settings edit
# that carries no edit_token.
STAGED_SETTINGS_ACCEPT_UNNAMED = (
    "This accept does not say which staged settings it accepts. Update the "
    "extension, then try again; a direct call sends the edit_token that GET "
    "/settings/pending-edit serves."
)
# The answer to an accept or a reject of the staged
# settings edit whose paths is no non-empty list of setting paths.
STAGED_PATHS_NOT_A_LIST = "paths must be a non-empty list of setting paths."
# The answer to an accept or a reject of the staged
# settings edit whose paths name a setting that is not staged; formatted with
# those paths joined by ", ".
STAGED_PATHS_NOT_STAGED = "These settings have no pending edit: {paths}."
# The answer to an accept or a reject of a target's
# staged edit whose edit_token is not the staged edit's.
STAGED_TARGET_EDIT_CHANGED = (
    "The staged edit changed since it was shown. Review it, then accept or "
    "reject again."
)
# The answer to an accept of a target's staged edit
# that carries no edit_token.
STAGED_TARGET_ACCEPT_UNNAMED = (
    "This accept does not say which staged edit it accepts. Update the "
    "extension, then try again; a direct call sends the edit_token that the "
    "target's pending_edit carries."
)


def new_uid(prefix: str) -> str:
    """Mint a travel-identity uid: ``<prefix>-<uuid4 hex:16>``.

    Replica-portable row identity for tables whose integer PKs are
    replica-local plumbing. Born-with at INSERT so no persisted DB ever
    lacks it.
    """
    return f"{prefix}-{uuid4().hex[:16]}"


def normalize_ordered_text_list(values: Sequence[str] | None) -> list[str]:
    """Trim, drop the empty and the duplicate, keep the caller's order.

    Module-level because a caller outside the store decides whether a payload
    field is empty before the store ever sees it — `POST /target/create`
    weighing a `ready` payload's `deliverables` against the `draft → ready`
    rule. It has to read emptiness the way the insert will, so both read it
    here. A bare string is one item.
    """
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        stripped = str(value).strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        cleaned.append(stripped)
    return cleaned


@dataclass(slots=True)
class WriteResult:
    """Base class for store write-operation result dataclasses."""
    warnings: list[str] = field(default_factory=list)
GUIDANCE_ID = "default"
GUIDANCE_RENDERED_PATH = ".openphysics/generated/project_guidance.md"
REVISION_KEYS = (
    "settings",
    "staffing",
    "guidance",
    "targets",
    "graph",
    "briefs",
    "cluster_graph",
    "literature",
    "adapter_bundle",
    "changes",
    "attention_ack",
    "liveness",
    "sessions",
    "presentation",
    "sharing_origins",
    "sharing_checkpoints",
    "sharing_draft",
)
IDENTIFIER_FIELDS = ("inspire_texkey", "arxiv_id", "doi")
ATTRIBUTION_SEVERITY = {
    member: ATTRIBUTION_CONFIDENCE.rank(member)
    for member in ATTRIBUTION_CONFIDENCE.members
}


class _StoreConnection(sqlite3.Connection):
    """A store connection its ``with`` block closes, after the commit or rollback.

    ``sqlite3.Connection``'s own context manager ends the transaction and leaves
    the connection open, and CPython frees an unclosed connection only when the
    cyclic collector runs, since its statement cache refers back to it; until
    then the database and its WAL files stay open.

    ``settings_moves`` counts the moves of the ``settings`` revision its open
    write transaction has made; the commit adds them to the thread's tally
    (:func:`settings_moves_on_this_thread`).
    """

    settings_moves = 0
    # Configuration can be written before the first graph schema is created.
    allow_empty_setup = False

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> Any:
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class _InternalMixin:
    """Connection, transaction, and value-normalization helpers."""

    def _require_initialized(self) -> None:
        if not self.paths.exists():
            raise ProjectNotInitializedError(f"OpenPhysics project is not initialized at {self.paths.root}")

    def _connect(
        self, *, allow_missing: bool = False, check_install_marker: bool = True
    ) -> sqlite3.Connection:
        if not allow_missing and not self.paths.db_path.exists():
            raise ProjectNotInitializedError(f"OpenPhysics database does not exist at {self.paths.db_path}")
        self.paths.openphysics_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            self.paths.db_path,
            timeout=BUSY_TIMEOUT_MS / 1000,
            factory=_StoreConnection,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode = WAL")
        if check_install_marker:
            try:
                # Pin the marker and ordinary reads to the same SQLite snapshot.
                # Bootstrap owns schema transactions before recovery can run.
                if not getattr(self._install_holder_local, "bootstrapping", False):
                    self._begin_transaction(conn)
            except BaseException:
                conn.close()
                raise
        return conn

    @contextmanager
    def _config_write_transaction(self) -> Iterator[sqlite3.Connection | None]:
        """Reserve the DB writer before config's file lock; callbacks join it.

        A ``ValidationError`` raised inside it is the write declining before
        the file is written — a caller's closure refusing the value it would
        write, as the roster's validator does, or a revision key the write
        does not know — so the transaction it opens rolls back on it as an
        expected outcome. Joined to an outer batch, the batch's own rule
        applies.
        """
        if getattr(self._install_holder_local, "bootstrapping", False):
            yield None
            return
        if getattr(self._write_batch_local, "conn", None) is not None:
            yield self._write_batch_local.conn
            return
        with self._write_transaction(expected=(ValidationError,), allow_empty_setup=True) as conn:
            self._write_batch_local.conn = conn
            try:
                yield conn
            finally:
                del self._write_batch_local.conn

    @contextmanager
    def _schema_bootstrap(self) -> Iterator[None]:
        """Exempt this thread's connections from the install marker.

        `ensure_project` runs before recovery — at `openphysics init`, at daemon
        start, and whenever a stamped database is below the running code's
        version — and it reaches several owners' connections on the way. A
        marker left behind by a process that died in `committing` or
        `finishing` must not keep any of them from opening, or the recovery
        that would clear it could never run.
        """
        local = self._install_holder_local
        previous = getattr(local, "bootstrapping", False)
        local.bootstrapping = True
        try:
            yield
        finally:
            local.bootstrapping = previous

    def _bind_install_holder(self, holder_token: str | None) -> None:
        """Bind, or release, this thread's claim on the install marker.

        Thread-local for the reason `atomic_write_batch`'s connection is: the
        daemon shares one store object across its threads, and only the thread
        carrying the install through its phases may pass the marker.
        """
        self._install_holder_local.token = holder_token

    @property
    def _install_holder_token(self) -> str | None:
        """The install-marker token this thread holds, if any."""
        return getattr(self._install_holder_local, "token", None)

    def _raise_install_in_progress(self, row: sqlite3.Row) -> None:
        raise InstallInProgressError(
            f"A sharing {row['operation']} of "
            f"{row['checkpoint_id'][:12]} is in its {row['phase']} "
            f"phase; this connection waited "
            f"{_INSTALL_WAIT_SECONDS:g}s for it to finish."
        )

    def _begin_transaction(
        self, conn: sqlite3.Connection, *, write: bool = False,
        check_install_marker: bool = True,
    ) -> None:
        """Check admission inside the transaction, releasing it before polling.

        A writer's BEGIN IMMEDIATE serializes the check with publication of the
        install marker. A reader's marker lookup establishes its WAL snapshot.
        Neither transaction is held while a blocking marker is awaited.
        """
        deadline = time.monotonic() + _INSTALL_WAIT_SECONDS
        while True:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if not getattr(self._install_holder_local, "bootstrapping", False):
                    from .migration import SCHEMA_VERSION, empty_setup_database

                    stamped = conn.execute("PRAGMA user_version").fetchone()[0]
                    if stamped != SCHEMA_VERSION and not (
                        stamped == 0 and getattr(conn, "allow_empty_setup", False)
                        and empty_setup_database(conn)
                    ):
                        raise SchemaVersionMismatchError(stamped, SCHEMA_VERSION)
                row = self._blocking_install_marker(conn) if check_install_marker else None
            except BaseException:
                conn.rollback()
                raise
            if row is None:
                return
            conn.rollback()
            if time.monotonic() >= deadline:
                self._raise_install_in_progress(row)
            time.sleep(_INSTALL_POLL_SECONDS)

    def _blocking_install_marker(
        self, conn: sqlite3.Connection
    ) -> sqlite3.Row | None:
        """The marker row this connection must wait for, or None.

        Read in the caller's snapshot. Polling callers release that snapshot
        before retrying so the next check sees the latest committed phase.
        """
        if getattr(self._install_holder_local, "bootstrapping", False):
            return None
        try:
            row = conn.execute(
                "SELECT operation, origin_id, checkpoint_id, phase, holder_token "
                "FROM sharing_install_state WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return None
            raise
        if row is None or row["phase"] not in _BLOCKING_INSTALL_PHASES:
            return None
        if row["holder_token"] == self._install_holder_token:
            return None
        return row

    @contextmanager
    def _write_transaction(
        self,
        *,
        expected: tuple[type[BaseException], ...] = (),
        check_install_marker: bool = True,
        allow_empty_setup: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        """Yield one ``BEGIN IMMEDIATE`` write transaction.

        ``expected`` names the exception types this write refuses as an
        ordinary outcome — a precondition the writer re-checks inside the
        transaction, where it cannot straddle a concurrent write. Such an
        escape rolls back the same way, but it is not a storage failure, so it
        is recorded below the level a triage pass reads. Every other escape
        keeps the ``error`` / ``store_write_failed`` row.

        ``check_install_marker`` is cleared only by the install marker's own
        owner methods, which read and write the row a held marker would
        otherwise refuse and enforce ``holder_token`` themselves.
        """
        batch_local = getattr(self, "_write_batch_local", None)
        batch_conn = getattr(batch_local, "conn", None) if batch_local is not None else None
        if batch_conn is not None:
            # A domain owner participating in a service-coordinated atomic batch
            # reuses the outer transaction. Exceptions propagate to the outer
            # context, which performs the single rollback and diagnostic.
            yield batch_conn
            return
        conn = self._connect(check_install_marker=False)
        conn.isolation_level = None
        if allow_empty_setup:
            conn.allow_empty_setup = True
        try:
            self._begin_transaction(conn, write=True, check_install_marker=check_install_marker)
            yield conn
            conn.execute("COMMIT")
            if conn.settings_moves:
                _SETTINGS_MOVES.count = settings_moves_on_this_thread() + conn.settings_moves
        except Exception as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            context = {
                "db_path": self.paths.db_path,
                "exception_type": type(exc).__name__,
                "exception": str(exc),
            }
            if isinstance(exc, (InstallInProgressError, SchemaVersionMismatchError, *expected)):
                self.logger.info(
                    "store",
                    "store_write_rolled_back",
                    "SQLite write transaction rolled back on an expected condition.",
                    context=context,
                )
            else:
                self.logger.error(
                    "store",
                    "store_write_failed",
                    "SQLite write transaction failed.",
                    context=context,
                )
            raise
        finally:
            conn.close()

    @contextmanager
    def _read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield one immutable SQLite read snapshot.

        SQLite's WAL readers see a stable database version for the lifetime of
        a read transaction.  Starting the transaction explicitly is important:
        a graph view composes several independently-owned tables, and opening a
        new connection for each table would otherwise permit a writer to land
        between those reads.
        """

        self._require_initialized()
        conn = self._connect(check_install_marker=False)
        conn.isolation_level = None
        try:
            self._begin_transaction(conn)
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def _reading(
        self, conn: sqlite3.Connection | None
    ) -> Iterator[sqlite3.Connection]:
        """The connection one read runs on: the caller's, or one of its own.

        A caller holding :meth:`read_transaction` hands its connection to an
        owner's read so that read answers from the same snapshot as the rest;
        without one the read opens its own, as every read did before.
        """
        if conn is not None:
            yield conn
            return
        with self._connect() as own:
            yield own

    @contextmanager
    def read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield one immutable read snapshot to a caller outside the store.

        The read-side counterpart of :meth:`atomic_write_batch`. A caller that
        must see one coherent version of several independently-owned tables —
        a sharing capture reading every published family, the closure walking
        the graph, a Diff reading two states — opens this and reads through the
        connection it yields, rather than letting a writer land between reads
        that compose one answer.
        """

        with self._read_transaction() as conn:
            yield conn

    @contextmanager
    def atomic_write_batch(
        self, *, expected: tuple[type[BaseException], ...] = ()
    ) -> Iterator[sqlite3.Connection]:
        """Let table-owner methods share one outer SQLite transaction.

        The sharing operations use it where independently owned tables must
        converge atomically: a capture building its checkpoint database, an
        installation's commit, and a Push recording what it published. A
        thread-local connection prevents another daemon thread using the same
        store object from accidentally joining the batch.
        """

        batch_local = self._write_batch_local
        if getattr(batch_local, "conn", None) is not None:
            raise RuntimeError("atomic_write_batch cannot be nested")
        with self._write_transaction(expected=expected) as conn:
            batch_local.conn = conn
            try:
                yield conn
            finally:
                del batch_local.conn

    def _normalize_text_list(self, values: Sequence[str] | None) -> list[str]:
        if not values:
            return []
        if isinstance(values, str):
            values = [values]
        cleaned: list[str] = []
        seen: set[str] = set()
        for value in values:
            stripped = str(value).strip()
            if not stripped or stripped in seen:
                continue
            seen.add(stripped)
            cleaned.append(stripped)
        return sorted(cleaned)

    def _normalize_ordered_text_list(self, values: Sequence[str] | None) -> list[str]:
        return normalize_ordered_text_list(values)

    def _normalize_optional_identifier(self, value: str | None, *, prefix: str) -> str:
        cleaned = (value or "").strip()
        if cleaned:
            return cleaned
        return f"{prefix}-{uuid4().hex[:16]}"

    def _optional_text(self, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    def _load_json_string_list(self, value: str | None) -> list[str]:
        if not value:
            return []
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return [value]
        if isinstance(parsed, list):
            return [str(item) for item in parsed if str(item).strip()]
        return [str(parsed)]

    def _audit_value(self, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, (dict, list, tuple, set)):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))
        return str(value)

    def _validate_actor(self, actor: str) -> None:
        if actor not in frozenset(ACTOR.members):
            raise ValidationError(f"actor must be one of {sorted(ACTOR.members)}.")

    def _dump_list(self, values: Sequence[str]) -> str:
        return ",".join(sorted(values))

    def _require_text(self, field_name: str, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValidationError(f"{field_name} must be non-empty.")
        return cleaned

    def _is_draft_label(self, label: str) -> bool:
        return label.strip().lower().startswith("draft:")

    def _normalize_draft_handle(self, label: str) -> str:
        if self._is_draft_label(label):
            return normalize_draft_handle(label.split(":", 1)[1])
        return normalize_draft_handle(label)
