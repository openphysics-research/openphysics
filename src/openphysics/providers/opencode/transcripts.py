"""Transcript observation over OpenCode's session database — the OpenCode 1 reader.

OpenCode stores every session — every project's, every clone's — in one SQLite
database rather than in per-session files, so observation reads it directly:
content from the materialized ``session`` / ``message`` / ``part`` tables (the
stabler surface), the incremental cursor from ``event_sequence`` (one row per
session carrying its maximum event ``seq``). The connection is read-only
(``mode=ro``); nothing here writes to the database or creates it.

**Membership keys on ``session.directory``** — the directory the session was
opened in — against the canonical project root, with ``session.path`` (that
directory relative to the git worktree resolved at open) as corroboration. The
project table is never the decisive test: ``project.id`` derives from the git
remote URL so two clones of one remote share a row, ``project.worktree`` is
written once by whichever directory created the row and never updated,
``project_id = 'global'`` collects unrelated directories, and
``session.project_id`` moves between projects as project ids are re-resolved.
Lineage comes from ``session.parent_id``; a session with no directory evidence
of its own inherits its parent's verdict.

**Each admitted session is a database source.** Discovery writes nothing: it
hands the watcher one source per session whose ``path`` is the session's own
logical export path under the project's generated tree and whose ``database``
is the file it is read from. The adapter answers the source's stat from the
database (the session's event sequence, its ``time_updated``, the database
file's device and inode), and a session whose stat moved is read whole:
OpenCode 1's undo deletes the messages from its boundary on, or a retained
message's parts, so nothing an earlier read saw is kept.

The OpenCode 2 reader (:mod:`.v2.transcripts`) shares this module's seam
helpers — the stat query shape, the source dict, the change gate, the
membership rule — and reads a session found
only in the OpenCode 1 tables through :func:`parse_legacy_session`. A database
that also holds OpenCode 2's ``session_v2`` table is read here all the same,
but the pass is reported incomplete (``session_v2_present``), since its newer
sessions are in tables this reader does not read.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from openphysics.common import stable_hash

from ..base import (
    AttributionAmbiguity,
    ChangeAttribution,
    CompatibilityStatus,
    ObservedDelegationEvent,
    ObservedSession,
    ObservedTurn,
    ToolCallObservation,
    TranscriptDiscovery,
    TranscriptMessage,
    TranscriptMembershipStatus,
    TranscriptSource,
    TranscriptStat,
    TurnStatus,
    parse_timestamp,
)
from .._attribution import (
    CHANGE_ATTRIBUTION_WINDOW_SECONDS,
    CHANGE_WRITE_TOOL_IDS,
    CandidateIndex,
)
from .render import MCP_SERVER_NAME


#: What :meth:`OpenCodeAdapter.capabilities` reports for
#: ``transcript_observation``. It lives here, beside the reader it describes, so
#: the declared capability and the implementation cannot disagree.
#:
#: ``approximate``: the database is the harness's own working state, written
#: concurrently by a running session and reshaped between OpenCode versions, and
#: the reader observes it rather than being handed a stable export.
OBSERVATION_STATUS: CompatibilityStatus = "approximate"

#: The line ``capabilities()`` shows a user beside that grade. It lives here for
#: the same reason the grade does: a note written where the reader is not can
#: still be describing the reader that was.
OBSERVATION_NOTE = (
    "Transcript observation reads OpenCode's session database directly, and is "
    "approximate because that database is the harness's own working state — "
    "written while a session runs and reshaped between OpenCode versions."
)

#: The session document's schema version. Version 2 records which table set
#: the document was read from.
EXPORT_SCHEMA_VERSION = 2

#: ``<generated>/opencode/transcripts/<session id>.json``.
EXPORT_DIR_PARTS = ("opencode", "transcripts")
EXPORT_SUFFIX = ".json"

#: OpenCode's built-in file-writing tools, in the two mutually exclusive arms
#: the tool registry selects by model id: GPT-family ids get ``apply_patch``
#: (whose only argument is the patch text, so the paths come from the result),
#: every other model gets ``write`` / ``edit`` (which carry ``args.filePath``).
_PATCH_TOOLS = frozenset({"apply_patch"})
_FILE_PATH_TOOLS = frozenset({"write", "edit"})

#: The wire prefix OpenCode gives this project's MCP tools — ``<server>_<tool>``
#: with a single separator, not the ``mcp__<server>__<tool>`` form the other two
#: harnesses use (``render.opencode_tool_name``).
_MCP_WIRE_PREFIX = f"{MCP_SERVER_NAME}_"

# Keys whose VALUE names a target, on either side of the match the attribution
# scorer compares: a transcript call's arguments and a ``change_log`` row's own
# columns. Mirrors the Codex/Claude Code list so one harness cannot attribute on
# evidence another ignores.
_LABEL_KEYS = {
    "label",
    "labels",
    "node_label",
    "node_labels",
    "node_label_snapshot",
    "target_label",
    "target_labels",
    "target_label_snapshot",
    "draft_handle",
    "draft_handles",
    "depends_on",
    "targets",
    "identifier",
    "identifiers",
    "paper_key",
}

_UPPER_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_:.-]*$")

#: A path-shaped string: no whitespace, and short enough to be a path rather
#: than prose that happens to contain a slash. Matched with ``fullmatch``, since
#: ``$`` also matches before a trailing newline and a label carrying one would
#: never equal the same path written without.
_PATH_LIKE_RE = re.compile(r"[^\s]{1,200}")

#: The result-metadata keys the export keeps, per tool. The rest of a tool
#: result's metadata is provider bookkeeping and per-model reasoning blobs that
#: no reader looks at, and carrying it would make the export several times the
#: size of the transcript it describes.
#: The verdict for a row that says nothing about where it ran, and the one
#: verdict the parent chain is allowed to override.
_NO_DIRECTORY_EVIDENCE: tuple[TranscriptMembershipStatus, str] = (
    "deferred",
    "session_directory_missing",
)

_KEPT_METADATA_KEYS: dict[str, tuple[str, ...]] = {
    "task": ("parentSessionId", "sessionId", "background", "jobId", "model"),
    "apply_patch": ("files",),
    "write": ("filepath", "filediff"),
    "edit": ("filepath", "filediff"),
}


@dataclass(slots=True)
class _ScoredCandidate:
    score: float
    call: ToolCallObservation
    session: ObservedSession
    labels: list[str]
    time_delta_seconds: float | None


@dataclass(slots=True)
class _GateState:
    """One project's last discovery, and the file stats it was read under."""

    stats: tuple[Any, ...]
    sources: list[dict[str, Any]]
    classifications: list[dict[str, Any]]
    complete: bool


#: Keyed by ``(database, project root, reader)``. Purely an optimization: a
#: cold process rebuilds the same answer from the database. Cleared by
#: :func:`reset_change_gate`.
_CHANGE_GATE: dict[tuple[str, str, str], _GateState] = {}


@dataclass(slots=True)
class ReadContinuation:
    """Where one parse of a database session stopped, for the parse of the next.

    ``offset`` is the bound the parse read to. ``cut`` is where the next parse
    starts re-reading — the ``seq`` of the last ``idle`` row the OpenCode 2
    reader saw; ``None`` from this reader, which reads every changed session
    whole — and ``kept`` the number of cached turns that lie wholly before it.
    ``retained`` and ``cut_id`` fingerprint the rows the next parse keeps
    rather than re-reads: how many rows lie at or before ``cut``, and the id
    of the row at ``cut``. ``tables`` names the table set the parse read, and
    a reader ignores a continuation of the other set. Process-local: a parse
    without one reads the session whole.
    """

    offset: int
    cut: int | None
    kept: int
    tables: str
    retained: int | None = None
    cut_id: str | None = None


#: The table set a :class:`ReadContinuation` of this reader names.
LEGACY_TABLES = "session"


def reset_change_gate() -> None:
    """Forget every cached discovery, forcing the next one to read the database."""

    _CHANGE_GATE.clear()


# --- paths -----------------------------------------------------------------


def transcript_export_dir(project_root: Path) -> Path:
    """Where this project's exported OpenCode sessions live."""

    from openphysics.project import ProjectPaths

    return ProjectPaths(Path(project_root)).generated_dir.joinpath(*EXPORT_DIR_PARTS)


def _export_path(project_root: Path, session_id: str) -> Path:
    return transcript_export_dir(project_root) / f"{session_id}{EXPORT_SUFFIX}"


# --- database --------------------------------------------------------------


def _connect(database: Path) -> sqlite3.Connection:
    """A read-only connection to OpenCode's database.

    ``mode=ro`` refuses every write at the SQLite level, so a bug here cannot
    corrupt the harness's own state, and the reader never checkpoints. The WAL
    index beside the database is a separate matter: SQLite builds ``-shm`` (and
    an empty ``-wal``) to read a WAL database at all, whoever opens it, so a
    directory OpenPhysics cannot write to raises here and discovery degrades to
    ``database_unreadable``.
    """

    connection = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _rows(connection: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    return list(connection.execute(sql, params))


def _cursor_map(connection: sqlite3.Connection) -> dict[str, int]:
    """Each session's maximum event ``seq``, the incremental cursor.

    Read from ``event_sequence``, one row per session, rather than from the
    ``event`` table: ``event.id`` is text, so rowid ordering carries no meaning,
    and the payloads there duplicate what the materialized tables already hold.
    A session with no row here has no cursor; the document builders record
    that as ``None``, and the stat falls back to the session's message count.
    """

    try:
        rows = _rows(connection, "SELECT aggregate_id, seq FROM event_sequence")
    except sqlite3.DatabaseError:
        return {}
    return {str(row["aggregate_id"]): int(row["seq"]) for row in rows}


def _ms_to_datetime(value: Any) -> datetime | None:
    """OpenCode stores every timestamp as epoch milliseconds."""

    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _json_column(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None


# --- membership ------------------------------------------------------------


def _canonical(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except OSError:
        return os.path.normcase(str(_canonical(left))) == os.path.normcase(str(_canonical(right)))


def _is_within(child: Path, root: Path, *, canonical_root: Path | None = None) -> bool:
    try:
        _canonical(child).relative_to(canonical_root or _canonical(root))
    except ValueError:
        return False
    return True


def _session_worktree(directory: str, path_value: str | None) -> str | None:
    """The git worktree the session resolved at open, from its two path columns.

    OpenCode writes ``path`` as ``directory`` relative to the project directory
    it resolved for that open — the live answer, not the stale ``project.worktree``
    column. Stripping it back off names the worktree without consulting the
    project table at all.
    """

    if not path_value:
        return directory
    suffix = "/" + path_value.strip("/")
    if directory.endswith(suffix):
        return directory[: -len(suffix)] or "/"
    return None


def _classify_directory(
    directory: str | None,
    path_value: str | None,
    project_root: Path,
    *,
    canonical_root: Path | None = None,
) -> tuple[TranscriptMembershipStatus, str]:
    """One directory's own verdict. ``canonical_root`` is ``project_root``
    already resolved, which a caller classifying many directories passes so
    the root is resolved once."""
    if not directory:
        # A legacy row may persist an empty directory
        # (``database/path.ts:directoryColumn``). It carries no membership
        # evidence at all.
        return _NO_DIRECTORY_EVIDENCE
    if _session_worktree(directory, path_value) is None:
        return "malformed", "session_path_not_a_suffix_of_directory"
    session_dir = Path(directory)
    if _same_path(session_dir, project_root):
        return "member", "session_directory_exact"
    if _is_within(session_dir, project_root, canonical_root=canonical_root):
        return "member", "session_directory_within_root"
    return "foreign", "session_directory_outside_root"


def _classify_sessions(
    session_rows: list[Any],
    project_root: Path,
    *,
    directory_verdicts: dict[str, tuple[TranscriptMembershipStatus, str]] | None = None,
) -> dict[str, tuple[TranscriptMembershipStatus, str]]:
    """Classify every session, resolving parents before their children.

    A session decides on its own ``session.directory``. Only a session with no
    directory of its own falls back to its parent's verdict, which is why the
    resolution is recursive at all — and why a parent cycle (which the harness
    cannot produce, but a corrupted database can) is a ``conflicting`` verdict
    rather than a hang. ``directory_verdicts`` hands in each session's own
    directory verdict where the caller has already computed it.
    """

    by_id = {str(row["id"]): row for row in session_rows}
    verdicts: dict[str, tuple[TranscriptMembershipStatus, str]] = {}
    resolving: list[str] = []

    def resolve(session_id: str) -> tuple[TranscriptMembershipStatus, str]:
        if session_id in verdicts:
            return verdicts[session_id]
        if session_id in resolving:
            for cycle_id in resolving[resolving.index(session_id) :]:
                verdicts[cycle_id] = ("conflicting", "parent_cycle")
            return verdicts[session_id]

        row = by_id[session_id]
        directory = str(row["directory"] or "")
        path_value = row["path"]
        if directory_verdicts is not None and session_id in directory_verdicts:
            verdict = directory_verdicts[session_id]
        else:
            verdict = _classify_directory(directory, path_value, project_root)
        if verdict != _NO_DIRECTORY_EVIDENCE:
            verdicts[session_id] = verdict
            return verdict

        parent_id = row["parent_id"]
        if not parent_id:
            verdicts[session_id] = verdict
            return verdict
        if str(parent_id) not in by_id:
            verdicts[session_id] = ("deferred", "parent_missing")
            return verdicts[session_id]

        resolving.append(session_id)
        parent_status, _ = resolve(str(parent_id))
        if session_id in resolving:
            resolving.remove(session_id)
        if session_id in verdicts:  # a cycle closed over this session
            return verdicts[session_id]

        inherited = {
            "member": ("member", "accepted_parent"),
            "foreign": ("foreign", "foreign_parent"),
            "conflicting": ("conflicting", "parent_conflicting"),
            "malformed": ("deferred", "parent_unresolved"),
            "deferred": ("deferred", "parent_unresolved"),
        }[parent_status]
        verdicts[session_id] = inherited  # type: ignore[assignment]
        return verdicts[session_id]

    for session_id in by_id:
        resolve(session_id)
    return verdicts


# --- payloads --------------------------------------------------------------


def _kept_metadata(tool: str, metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    keys = _KEPT_METADATA_KEYS.get(tool)
    if keys is None:
        return {}
    if tool == "apply_patch":
        files = [
            {
                key: entry[key]
                for key in ("filePath", "relativePath")
                if isinstance(entry, dict) and isinstance(entry.get(key), str)
            }
            for entry in metadata.get("files") or []
            if isinstance(entry, dict)
        ]
        return {"files": [entry for entry in files if entry]}
    kept: dict[str, Any] = {}
    for key in keys:
        if key not in metadata:
            continue
        value = metadata[key]
        if key == "filediff" and isinstance(value, dict):
            value = {"file": value.get("file")} if isinstance(value.get("file"), str) else None
            if value is None:
                continue
        kept[key] = value
    return kept


def _tool_call_payload(part: dict[str, Any], fallback_time: Any) -> dict[str, Any]:
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    times = state.get("time") if isinstance(state.get("time"), dict) else {}
    status = state.get("status")
    output = state.get("output")
    if not isinstance(output, str):
        output = None
    error = state.get("error")
    # A refused, denied, or timed-out call has no ``output`` at all — its
    # ``error`` string is the whole result, and losing it would make a failure
    # indistinguishable from a call that returned nothing.
    if isinstance(error, str) and output is None:
        output = error
    tool = str(part.get("tool") or "")
    return {
        "call_id": str(part.get("callID") or ""),
        "name": tool,
        "arguments": state.get("input") if isinstance(state.get("input"), dict) else None,
        "output": output,
        "is_error": status == "error",
        "started_at_ms": times.get("start") or fallback_time,
        "metadata": _kept_metadata(tool, state.get("metadata")),
    }


def _message_payload(
    message_row: sqlite3.Row,
    part_rows: list[sqlite3.Row],
) -> dict[str, Any]:
    data = _json_column(message_row["data"]) or {}
    texts: list[str] = []
    synthetic_texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for part_row in part_rows:
        part = _json_column(part_row["data"])
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str) or not text:
                continue
            # A part flagged ``synthetic`` was injected into the message rather
            # than typed: OpenPhysics's own read reminder, or OpenCode's
            # background-task completion notice. Keeping it out of the message
            # text is what stops either from reading as the user's own words.
            (synthetic_texts if part.get("synthetic") else texts).append(text)
        elif kind == "tool":
            tool_calls.append(_tool_call_payload(part, part_row["time_created"]))

    return {
        "id": str(message_row["id"]),
        "role": str(data.get("role") or "unknown"),
        "parent_id": data.get("parentID"),
        "agent": data.get("agent"),
        "cwd": (data.get("path") or {}).get("cwd") if isinstance(data.get("path"), dict) else None,
        "error": (data.get("error") or {}).get("name") if isinstance(data.get("error"), dict) else None,
        "created_at_ms": message_row["time_created"],
        "completed_at_ms": (data.get("time") or {}).get("completed")
        if isinstance(data.get("time"), dict)
        else None,
        "text": "\n".join(texts),
        "synthetic_text": "\n".join(synthetic_texts),
        "tool_calls": tool_calls,
    }


_SESSION_COLUMNS = (
    "id, project_id, parent_id, directory, path, title, version, "
    "agent, model, time_created, time_updated"
)


def _message_payloads(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """The session's messages in order, each with its parts."""

    # ``(session_id, time_created, id)`` is the index OpenCode itself keeps on
    # ``message``; parts are indexed by ``(message_id, id)``.
    message_rows = _rows(
        connection,
        "SELECT id, time_created, time_updated, data FROM message "
        "WHERE session_id = ? ORDER BY time_created, id",
        (session_id,),
    )
    wanted = {str(row["id"]) for row in message_rows}
    parts_by_message: dict[str, list[sqlite3.Row]] = {}
    for part_row in _rows(
        connection,
        "SELECT id, message_id, time_created, data FROM part "
        "WHERE session_id = ? ORDER BY message_id, id",
        (session_id,),
    ):
        message_id = str(part_row["message_id"])
        if message_id in wanted:
            parts_by_message.setdefault(message_id, []).append(part_row)
    return [
        _message_payload(message_row, parts_by_message.get(str(message_row["id"]), []))
        for message_row in message_rows
    ]


def _session_payload(session_row: Any) -> dict[str, Any]:
    model = _json_column(session_row["model"]) or {}
    return {
        "id": str(session_row["id"]),
        "parent_id": session_row["parent_id"] or None,
        "project_id": session_row["project_id"],
        "directory": session_row["directory"] or "",
        "path": session_row["path"],
        "title": session_row["title"],
        "agent": session_row["agent"],
        "model": model.get("id") if isinstance(model, dict) else None,
        "version": session_row["version"],
        "created_at_ms": session_row["time_created"],
        "updated_at_ms": session_row["time_updated"],
    }


# --- discovery -------------------------------------------------------------


def _stat_entry(path: Path | None) -> tuple[Any, ...]:
    """One path's contribution: mtime and size, or a pair of ``None`` for a
    path that is absent, unreadable, or not named at all."""
    if path is None:
        return (None, None)
    try:
        stat = path.stat()
    except OSError:
        return (None, None)
    return (stat.st_mtime_ns, stat.st_size)


def _database_signature(database: Path | None) -> tuple[Any, ...]:
    """What the change gate compares.

    The main ``.db`` file's mtime moves only on checkpoint, so it alone would
    call a whole turn quiet; the ``-wal`` sidecar moves on every write.
    """
    wal = database.with_name(database.name + "-wal") if database is not None else None
    return _stat_entry(database) + _stat_entry(wal)


def _source_dict(source: TranscriptSource) -> dict[str, Any]:
    return {
        "source_id": source.source_id,
        "path": str(source.path),
        "kind": source.kind,
        "database": str(source.database) if source.database is not None else None,
        "session_id": source.session_id,
        "parent_session_id": source.parent_session_id,
        "initial_cwd": source.initial_cwd,
        "project_root": str(source.project_root) if source.project_root is not None else None,
        "membership_status": source.membership_status,
        "membership_reason": source.membership_reason,
    }


def _source_from_dict(provider_name: str, data: dict[str, Any]) -> TranscriptSource:
    return TranscriptSource(
        provider=provider_name,
        source_id=str(data["source_id"]),
        path=Path(data["path"]),
        kind=data["kind"],
        database=Path(data["database"]) if data["database"] else None,
        session_id=data["session_id"],
        parent_session_id=data["parent_session_id"],
        initial_cwd=data["initial_cwd"],
        project_root=Path(data["project_root"]) if data["project_root"] else None,
        membership_status=data["membership_status"],
        membership_reason=data["membership_reason"],
    )


def _database_notice(
    provider_name: str,
    database: Path | None,
    reason: str,
) -> TranscriptDiscovery:
    """An empty, non-authoritative discovery that names the path it checked.

    The database is not itself a transcript, but ``classifications`` is the one
    structured channel a discovery has for saying why it admitted nothing, and
    the watcher carries it into the poll fingerprint. Without it a database
    resolved on the wrong installation channel is indistinguishable from a
    project nobody has used OpenCode in.
    """

    return TranscriptDiscovery(
        sources=[],
        classifications=[_database_entry(provider_name, database, reason)],
        complete=False,
    )


def _database_entry(provider_name: str, database: Path | None, reason: str) -> TranscriptSource:
    return TranscriptSource(
        provider=provider_name,
        source_id="opencode:database",
        path=database if database is not None else Path(":memory:"),
        membership_status="deferred",
        membership_reason=reason,
    )


def table_names(connection: sqlite3.Connection) -> set[str]:
    """The tables present, so either reader can tell which sets a database holds."""
    try:
        return {
            str(row["name"])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    except sqlite3.DatabaseError:
        return set()


def database_source(
    provider_name: str,
    *,
    database: Path,
    canonical_root: Path,
    session_id: str,
    parent_session_id: str | None,
    directory: str,
    status: TranscriptMembershipStatus,
    reason: str,
) -> TranscriptSource:
    """One session as a database source: its logical export path, the database
    it is read from, and its verdict."""
    return TranscriptSource(
        provider=provider_name,
        source_id=session_id,
        path=_export_path(canonical_root, session_id),
        kind="database",
        database=database,
        session_id=session_id,
        parent_session_id=parent_session_id,
        initial_cwd=directory or None,
        project_root=canonical_root if status == "member" else None,
        membership_status=status,
        membership_reason=reason,
    )


def gated_discovery(
    *,
    provider_name: str,
    database: Path | None,
    project_root: Path | None,
    reader: str,
    classify: Callable[[sqlite3.Connection, Path], TranscriptDiscovery | None],
) -> TranscriptDiscovery:
    """The pass both readers share: the conditions that end it early, the
    stat gate, one read-only connection, and ``classify`` over it.

    ``classify`` returns ``None`` when the database cannot be read as a session
    database at all, which becomes ``database_unreadable``. A quiet database —
    its file and ``-wal`` stats unchanged since this reader's last pass for
    this project — is not opened.
    """

    if database is None:
        return _database_notice(provider_name, None, "database_in_memory")
    if project_root is None:
        return _database_notice(provider_name, database, "project_root_unavailable")
    if not database.exists():
        return _database_notice(provider_name, database, "database_missing")

    canonical_root = _canonical(Path(project_root))
    gate_key = (str(database), str(canonical_root), reader)
    cached = _CHANGE_GATE.get(gate_key)
    if cached is not None and cached.stats == _database_signature(database):
        return TranscriptDiscovery(
            sources=[_source_from_dict(provider_name, entry) for entry in cached.sources],
            classifications=[
                _source_from_dict(provider_name, entry) for entry in cached.classifications
            ],
            complete=cached.complete,
        )

    try:
        connection = _connect(database)
    except sqlite3.Error:
        return _database_notice(provider_name, database, "database_unreadable")
    # The signature this pass is read under. A WAL database's sidecars appear
    # at the first read transaction, not at open, so a probe read puts them on
    # disk before the stat: without it the pre-connect stat would differ from
    # every later one and the gate would never close. Stored below, this is
    # what the next pass compares against, so a commit landing during the pass
    # differs from it and the next pass reads again.
    try:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchall()
    except sqlite3.DatabaseError:
        pass
    read_stats = _database_signature(database)
    try:
        try:
            discovery = classify(connection, canonical_root)
        except sqlite3.DatabaseError:
            discovery = None
    finally:
        connection.close()
    if discovery is None:
        return _database_notice(provider_name, database, "database_unreadable")

    _CHANGE_GATE[gate_key] = _GateState(
        stats=read_stats,
        sources=[_source_dict(source) for source in discovery.sources],
        classifications=[_source_dict(source) for source in discovery.classifications],
        complete=discovery.complete,
    )
    return discovery


def legacy_session_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every row of the OpenCode 1 ``session`` table, oldest first."""
    return _rows(
        connection,
        f"SELECT {_SESSION_COLUMNS} FROM session ORDER BY time_created, id",
    )


def _classify_legacy(
    connection: sqlite3.Connection,
    canonical_root: Path,
    *,
    provider_name: str,
    database: Path,
) -> TranscriptDiscovery | None:
    tables = table_names(connection)
    if "session" not in tables:
        if "session_v2" in tables:
            # A database only OpenCode 2 has written: nothing here is in the
            # tables this reader reads.
            return TranscriptDiscovery(
                classifications=[_database_entry(provider_name, database, "session_v2_present")],
                complete=False,
            )
        return None
    session_rows = legacy_session_rows(connection)
    verdicts = _classify_sessions(session_rows, canonical_root)
    sources: list[TranscriptSource] = []
    classifications: list[TranscriptSource] = []
    for row in session_rows:
        session_id = str(row["id"])
        status, reason = verdicts[session_id]
        source = database_source(
            provider_name,
            database=database,
            canonical_root=canonical_root,
            session_id=session_id,
            parent_session_id=str(row["parent_id"]) if row["parent_id"] else None,
            directory=str(row["directory"] or ""),
            status=status,
            reason=reason,
        )
        (sources if status == "member" else classifications).append(source)
    complete = True
    if "session_v2" in tables:
        # A 2.x install once opened this data directory: its sessions live in
        # tables this reader does not read, so the pass is never authoritative.
        classifications.append(_database_entry(provider_name, database, "session_v2_present"))
        complete = False
    return TranscriptDiscovery(sources=sources, classifications=classifications, complete=complete)


def discover_transcripts(
    *,
    provider_name: str,
    database: Path | None,
    project_root: Path | None = None,
) -> TranscriptDiscovery:
    """Classify the sessions in ``database`` that belong to ``project_root``.

    Each admitted session comes back as a database source (its logical export
    path, the database it is read from); nothing is written.

    ``database`` is ``None`` when OpenCode was pointed at an in-memory database
    (``OPENCODE_DB=:memory:``), which leaves nothing on disk to observe. That,
    a missing file, and an unreadable one are all empty discoveries marked
    incomplete — never authoritative for cleanup, and never an error.
    """

    return gated_discovery(
        provider_name=provider_name,
        database=database,
        project_root=project_root,
        reader="opencode1",
        classify=lambda connection, root: _classify_legacy(
            connection, root, provider_name=provider_name, database=database  # type: ignore[arg-type]
        ),
    )


# --- source stats ----------------------------------------------------------


#: The ids one ``IN (…)`` list binds: well below SQLite's variable limit,
#: whichever build is installed (999 before 3.32).
ID_CHUNK = 500


def rows_for_ids(
    connection: sqlite3.Connection,
    sql: str,
    ids: list[str],
    params: tuple[Any, ...] = (),
) -> list[sqlite3.Row]:
    """``sql`` run over ``ids`` in chunks of :data:`ID_CHUNK`: its ``{marks}``
    becomes each chunk's placeholders, bound after ``params``."""
    rows: list[sqlite3.Row] = []
    for start in range(0, len(ids), ID_CHUNK):
        chunk = list(ids[start : start + ID_CHUNK])
        rows.extend(
            _rows(connection, sql.format(marks=",".join("?" * len(chunk))), params + tuple(chunk))
        )
    return rows


#: One session's ``(size, mtime ms)``, or the error reading that row raised.
StatRow = tuple[int, int] | OSError


def stat_row(row: Any, read: Callable[[], tuple[int, int]]) -> StatRow:
    """One session row's stat fields, or that session's own ``OSError`` when
    they do not parse (a text column where a number belongs): one bad row
    costs its own session, not every source of the database."""
    try:
        return read()
    except Exception as exc:
        return OSError(f"session {row['id']!r}: {type(exc).__name__}: {exc}")


def legacy_stat_rows(
    connection: sqlite3.Connection, session_ids: list[str]
) -> dict[str, StatRow]:
    """``(size, mtime ms)`` per OpenCode 1 session found: the ``event_sequence``
    cursor as the size (the session's message count where it has no cursor
    row) and ``time_updated`` as the mtime."""

    if not session_ids:
        return {}
    tables = table_names(connection)
    if "session" not in tables:
        return {}
    cursor_column = (
        "(SELECT seq FROM event_sequence e WHERE e.aggregate_id = s.id)"
        if "event_sequence" in tables
        else "NULL"
    )
    rows = rows_for_ids(
        connection,
        f"SELECT s.id AS id, s.time_updated AS time_updated, {cursor_column} AS event_seq, "
        "(SELECT count(*) FROM message m WHERE m.session_id = s.id) AS message_count "
        "FROM session s WHERE s.id IN ({marks})",
        session_ids,
    )
    found: dict[str, StatRow] = {}
    for row in rows:
        found[str(row["id"])] = stat_row(
            row,
            lambda: (
                int(row["event_seq"]) if row["event_seq"] is not None else int(row["message_count"]),
                int(row["time_updated"] or 0),
            ),
        )
    return found


def _size_of(entry: StatRow) -> int:
    if isinstance(entry, OSError):
        raise entry
    return entry[0]


def database_source_stats(
    sources: list[TranscriptSource],
    *,
    read: Callable[[sqlite3.Connection, list[str]], dict[str, StatRow]],
) -> dict[str, TranscriptStat | OSError]:
    """Every database source's stat from one connection per database.

    A session absent from the tables ``read`` consults is ``FileNotFoundError``;
    a database that cannot be stat-ed or read is that error on each of its
    sources. A file source is stat-ed as a file.
    """

    results: dict[str, TranscriptStat | OSError] = {}
    by_database: dict[Path, list[TranscriptSource]] = {}
    for source in sources:
        if source.kind != "database" or source.database is None:
            try:
                results[str(source.path)] = TranscriptStat.of(source.path.stat())
            except OSError as exc:
                results[str(source.path)] = exc
            continue
        by_database.setdefault(source.database, []).append(source)

    for database, members in by_database.items():
        try:
            identity = database.stat()
            connection = _connect(database)
            try:
                found = read(connection, [str(source.source_id) for source in members])
            finally:
                connection.close()
        except OSError as exc:
            for source in members:
                results[str(source.path)] = exc
            continue
        except Exception as exc:
            # sqlite3.Error, or a row a value cannot be read from: an error on
            # this database's sources, never the pass's.
            for source in members:
                results[str(source.path)] = OSError(f"{database}: {type(exc).__name__}: {exc}")
            continue
        for source in members:
            entry = found.get(str(source.source_id))
            if entry is None:
                results[str(source.path)] = FileNotFoundError(
                    f"No OpenCode session {source.source_id!r} in {database}."
                )
                continue
            if isinstance(entry, OSError):
                results[str(source.path)] = entry
                continue
            size, mtime_ms = entry
            results[str(source.path)] = TranscriptStat(
                st_size=size,
                st_mtime_ns=mtime_ms * 1_000_000,
                st_dev=identity.st_dev,
                st_ino=identity.st_ino,
            )
    return results


def single_source_stat(
    source: TranscriptSource,
    *,
    read: Callable[[sqlite3.Connection, list[str]], dict[str, StatRow]],
) -> TranscriptStat:
    """One source's live stat, raising its error."""
    result = database_source_stats([source], read=read)[str(source.path)]
    if isinstance(result, OSError):
        raise result
    return result


def transcript_source_stats(
    sources: list[TranscriptSource],
) -> dict[str, TranscriptStat | OSError]:
    """The OpenCode 1 reader's batch stat: the OpenCode 1 tables only."""
    return database_source_stats(sources, read=legacy_stat_rows)


def transcript_source_stat(source: TranscriptSource) -> TranscriptStat:
    return single_source_stat(source, read=legacy_stat_rows)


# --- parsing ---------------------------------------------------------------


def _turn_status(messages: list[dict[str, Any]]) -> TurnStatus:
    assistants = [message for message in messages if message["role"] == "assistant"]
    if not assistants:
        return "unknown"
    last = assistants[-1]
    if last.get("error"):
        return "aborted"
    if last.get("completed_at_ms"):
        return "completed"
    return "in_progress"


def _legacy_turns(
    messages: list[dict[str, Any]],
) -> tuple[list[ObservedTurn], list[str]]:
    """The turns ``messages`` hold, and the working directories the messages
    report."""

    grouped: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
    turn_of_message: dict[str, str] = {}
    observed_cwds: list[str] = []
    for message in messages:
        # A turn is one user message and every assistant message that names it
        # as ``parentID``. An assistant message whose parent is not in the
        # read (a truncated read) opens its own turn rather than being dropped.
        parent = message.get("parent_id")
        turn_id = turn_of_message.get(str(parent)) if parent else None
        if turn_id is None:
            turn_id = str(message["id"])
        turn_of_message[str(message["id"])] = turn_id
        grouped.setdefault(turn_id, []).append(message)

        cwd = message.get("cwd")
        if isinstance(cwd, str) and cwd and cwd not in observed_cwds:
            observed_cwds.append(cwd)

    turns: list[ObservedTurn] = []
    for turn_id, grouped_messages in grouped.items():
        # A turn closes at its last completed message, and a turn still running
        # closes at none: an aborted step carries no completion of its own, and
        # a step in flight must not borrow the previous step's.
        status = _turn_status(grouped_messages)
        completions = [
            message["completed_at_ms"]
            for message in grouped_messages
            if message.get("completed_at_ms")
        ]
        turn = ObservedTurn(
            turn_id=turn_id,
            started_at=_ms_to_datetime(grouped_messages[0].get("created_at_ms")),
            completed_at=(
                _ms_to_datetime(max(completions))
                if completions and status != "in_progress"
                else None
            ),
            status=status,
        )
        for message in grouped_messages:
            timestamp = _ms_to_datetime(message.get("created_at_ms"))
            if message.get("text"):
                turn.messages.append(
                    TranscriptMessage(
                        role=message["role"], text=message["text"], timestamp=timestamp
                    )
                )
            if message.get("synthetic_text"):
                turn.messages.append(
                    TranscriptMessage(
                        role=message["role"],
                        text=message["synthetic_text"],
                        timestamp=timestamp,
                        phase="synthetic",
                    )
                )
            for call in message.get("tool_calls") or []:
                arguments = call.get("arguments")
                turn.tool_calls.append(
                    ToolCallObservation(
                        call_id=str(call.get("call_id") or ""),
                        name=str(call.get("name") or ""),
                        arguments=json.dumps(arguments, sort_keys=True)
                        if arguments is not None
                        else None,
                        timestamp=_ms_to_datetime(call.get("started_at_ms")),
                        turn_id=turn_id,
                        output=call.get("output"),
                        parsed_arguments=arguments,
                        is_error=bool(call.get("is_error")),
                        result_metadata=call.get("metadata") or None,
                    )
                )
        turns.append(turn)
    return turns, observed_cwds


def _legacy_delegations(
    session_id: str, turns: list[ObservedTurn], dispatch_tool_name: str
) -> list[ObservedDelegationEvent]:
    events: list[ObservedDelegationEvent] = []
    for turn in turns:
        for call in turn.tool_calls:
            event = _delegation_event(
                session_id, call, len(events), dispatch_tool_name=dispatch_tool_name
            )
            if event is not None:
                events.append(event)
    return events


def _legacy_session(
    session: dict[str, Any],
    *,
    provider: str,
    membership: dict[str, Any],
    transcript_path: Path,
    turns: list[ObservedTurn],
    observed_cwds: list[str],
    dispatch_tool_name: str = "task",
) -> ObservedSession:
    session_id = str(session.get("id") or "")
    parent_session_id = session.get("parent_id") or None
    directory = session.get("directory") or None
    agent = session.get("agent")
    role_attribution = None
    if parent_session_id and isinstance(agent, str) and agent.startswith("openphysics-"):
        # The subagent ran under the agent definition OpenPhysics rendered for
        # one staffed member, and OpenCode records which. A main session's agent
        # is the composed persona, not a role set, so it claims no role.
        role_attribution = agent[len("openphysics-") :] or None

    return ObservedSession(
        session_id=session_id,
        provider=provider,
        transcript_path=transcript_path,
        transcript_source_id=session_id,
        started_at=_ms_to_datetime(session.get("created_at_ms")),
        updated_at=_ms_to_datetime(session.get("updated_at_ms")),
        model=session.get("model"),
        cwd=observed_cwds[-1] if observed_cwds else directory,
        initial_cwd=directory,
        parent_session_id=parent_session_id,
        observed_cwds=list(observed_cwds),
        initial_metadata_seen=True,
        project_root=Path(membership["project_root"]) if membership.get("project_root") else None,
        membership_status=membership.get("status") or "deferred",
        membership_reason=membership.get("reason") or "unclassified",
        session_kind="subagent" if parent_session_id else "main",
        role_attribution=role_attribution,
        role_attribution_confidence="certain" if role_attribution else None,
        display_name=session.get("title") or None,
        turns=turns,
        delegation_events=_legacy_delegations(session_id, turns, dispatch_tool_name),
    )


def parse_legacy_session(
    connection: sqlite3.Connection,
    session_row: Any,
    *,
    transcript_path: Path,
    provider_name: str = "opencode",
    upto: int,
    dispatch_tool_name: str = "task",
) -> tuple[ObservedSession, ReadContinuation]:
    """One OpenCode 1 session from the tables, read whole.

    The per-session seam both readers call. OpenCode 1's undo deletes the
    messages from its boundary on, or a retained message's parts, when the
    next prompt arrives, so nothing an earlier read saw is known to be still
    there: every read is a whole one. The caller opens a read transaction
    before reading ``session_row``, so the messages and their parts are read
    from one snapshot. The continuation returned records only the bound and
    the table set. The session comes back unclassified.
    """

    session = _session_payload(session_row)
    membership = {"status": "deferred", "reason": "unclassified", "project_root": None}
    turns, cwds = _legacy_turns(_message_payloads(connection, str(session_row["id"])))
    observed = _legacy_session(
        session,
        provider=provider_name,
        membership=membership,
        transcript_path=transcript_path,
        turns=turns,
        observed_cwds=cwds,
        dispatch_tool_name=dispatch_tool_name,
    )
    return observed, ReadContinuation(offset=upto, cut=None, kept=0, tables=LEGACY_TABLES)


def legacy_session_row(connection: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    tables = table_names(connection)
    if "session" not in tables:
        return None
    rows = _rows(
        connection,
        f"SELECT {_SESSION_COLUMNS} FROM session WHERE id = ?",
        (session_id,),
    )
    return rows[0] if rows else None


def session_id_of(path_or_source_id: str | Path) -> str:
    """The session id a logical export path or a bare id names."""
    name = Path(path_or_source_id).name
    return name[: -len(EXPORT_SUFFIX)] if name.endswith(EXPORT_SUFFIX) else name


def _logical_path(path_or_source_id: str | Path) -> Path:
    return Path(path_or_source_id)


def parse_transcript_incrementally(
    path_or_source_id: str | Path,
    *,
    provider_name: str,
    database: Path | None,
    previous_session: ObservedSession | None,
    offset: int,
    upto: int | None,
    continuations: dict[str, ReadContinuation],
    dispatch_tool_name: str = "task",
) -> tuple[ObservedSession, int, str]:
    """The OpenCode 1 reader's parse of one database source whose stat moved.

    The session is read whole (:func:`parse_legacy_session`): ``previous_session``
    and ``offset``, the size the previous parse was bounded by, keep the seam
    every database reader shares. ``upto`` is the size this parse is bounded
    by (the watcher's pre-parse stat), and the returned offset, so a source
    whose stat has not moved is up to date.
    """

    session_id = session_id_of(path_or_source_id)
    transcript_path = _logical_path(path_or_source_id)
    if database is None or not database.exists():
        raise FileNotFoundError(f"No OpenCode session database to read {session_id!r} from.")
    connection = _connect(database)
    try:
        # One snapshot for the whole read: an undo's cleanup committed between
        # the message and part reads would otherwise leave messages without
        # their parts. Closing the connection ends the transaction.
        connection.execute("BEGIN")
        row = legacy_session_row(connection, session_id)
        if row is None:
            raise FileNotFoundError(f"No OpenCode session {session_id!r} in {database}.")
        if upto is None:
            upto = _size_of(legacy_stat_rows(connection, [session_id]).get(session_id, (0, 0)))
        session, continuation = parse_legacy_session(
            connection,
            row,
            transcript_path=transcript_path,
            provider_name=provider_name,
            upto=upto,
            dispatch_tool_name=dispatch_tool_name,
        )
    finally:
        connection.close()
    continuations[str(transcript_path)] = continuation
    return session, upto, ""


def parse_transcript(
    path_or_source_id: str | Path,
    *,
    provider_name: str,
    database: Path | None,
    dispatch_tool_name: str = "task",
) -> ObservedSession:
    """Parse one OpenCode session whole, from the database.

    Takes a source's logical export path or a bare session id; the session
    comes back unclassified, since there is no project root in that call to
    classify it against.
    """

    session_id = session_id_of(path_or_source_id)
    if database is None or not database.exists():
        raise FileNotFoundError(
            f"No OpenCode session database to read {session_id!r} from."
        )
    connection = _connect(database)
    try:
        connection.execute("BEGIN")
        row = legacy_session_row(connection, session_id)
        if row is None:
            raise FileNotFoundError(f"No OpenCode session {session_id!r} in {database}.")
        session, _ = parse_legacy_session(
            connection,
            row,
            transcript_path=_logical_path(path_or_source_id),
            provider_name=provider_name,
            upto=0,
            dispatch_tool_name=dispatch_tool_name,
        )
    finally:
        connection.close()
    return session


def _delegation_event(
    session_id: str,
    observation: ToolCallObservation,
    index: int,
    *,
    dispatch_tool_name: str = "task",
) -> ObservedDelegationEvent | None:
    """The child session a ``task`` call spawned, when the result names one."""

    if observation.name != dispatch_tool_name:
        return None
    metadata = observation.result_metadata if isinstance(observation.result_metadata, dict) else {}
    child_id = metadata.get("sessionId")
    child_id = str(child_id) if isinstance(child_id, str) and child_id else None
    arguments = observation.parsed_arguments if isinstance(observation.parsed_arguments, dict) else {}
    subagent_type = arguments.get("subagent_type")
    roles: list[str] = []
    if isinstance(subagent_type, str) and subagent_type.startswith("openphysics-"):
        role = subagent_type[len("openphysics-") :]
        if role:
            roles.append(role)
    prompt = arguments.get("prompt")
    model = metadata.get("model") if isinstance(metadata.get("model"), dict) else {}
    # ``metadata.background`` on the RESULT is the discriminator, not the
    # request parameter: a foreground call is promoted to background when the
    # child outlives the race in ``tool/task.ts``, and only the result says so.
    background = metadata.get("background") is True
    timestamp = observation.timestamp
    stamp = timestamp.isoformat() if timestamp is not None else f"synthetic-{index + 1}"
    return ObservedDelegationEvent(
        delegation_event_id=f"{session_id}:{child_id or 'unknown'}:{stamp}",
        provider="opencode",
        parent_session_id=str(metadata.get("parentSessionId") or session_id),
        child_session_id=child_id,
        spawn_at=timestamp,
        observed_at=timestamp,
        provider_action="task",
        prompt_hash=stable_hash(prompt) if isinstance(prompt, str) and prompt else None,
        requested_model=model.get("modelID") if isinstance(model, dict) else None,
        inferred_roles=roles,
        confidence="certain" if child_id else "probable",
        evidence_note=(
            "Observed an OpenCode background task dispatch; the parent's result "
            "precedes the child's completion."
            if background
            else "Observed an OpenCode task tool result naming the child session."
        ),
    )


# --- change attribution ----------------------------------------------------


def tool_call_paths(call: ToolCallObservation) -> list[str]:
    """Every file path one built-in file-tool call touched, both arms.

    OpenCode's tool registry makes the two arms mutually exclusive by model id:
    GPT-family ids get ``apply_patch``, whose only argument is the patch text,
    so the paths come from the result (``metadata.files[].filePath`` and its
    repo-relative twin); every other model gets ``write`` / ``edit``, which
    carry ``args.filePath`` (and repeat it in the result as ``metadata.filepath``
    or ``metadata.filediff.file``). Returns the empty list for every other tool.
    """

    metadata = call.result_metadata if isinstance(call.result_metadata, dict) else {}
    arguments = call.parsed_arguments if isinstance(call.parsed_arguments, dict) else {}
    paths: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value and value not in paths:
            paths.append(value)

    if call.name in _FILE_PATH_TOOLS:
        add(arguments.get("filePath"))
        add(metadata.get("filepath"))
        diff = metadata.get("filediff")
        if isinstance(diff, dict):
            add(diff.get("file"))
    elif call.name in _PATCH_TOOLS:
        for entry in metadata.get("files") or []:
            if isinstance(entry, dict):
                add(entry.get("filePath"))
                add(entry.get("relativePath"))
    return paths


def _extract_labels(payload: Any) -> list[str]:
    labels: set[str] = set()

    def visit(value: Any, *, key: str | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                visit(child_value, key=child_key)
            return
        if isinstance(value, list):
            for child in value:
                visit(child, key=key)
            return
        if not isinstance(value, str):
            return
        if key in _LABEL_KEYS and value:
            labels.add(value)
            return
        if value.startswith("draft:") or _UPPER_LABEL_RE.match(value):
            labels.add(value)

    visit(payload)
    return sorted(labels)


def _path_labels(value: str) -> list[str]:
    """A path string and its basename, as labels a change row can overlap on."""

    if not value or not _PATH_LIKE_RE.fullmatch(value):
        return []
    posix = value.replace("\\", "/")
    labels = {posix}
    parts = [part for part in posix.split("/") if part]
    if parts:
        labels.add(parts[-1])
    return sorted(labels)


def _row_path_labels(change_row: dict[str, Any]) -> list[str]:
    labels: set[str] = set()
    for key in ("field", "old_value", "new_value", "reason", "target_label_snapshot"):
        value = change_row.get(key)
        if isinstance(value, str) and "/" in value:
            labels.update(_path_labels(value))
    return sorted(labels)


def _extract_change_time(change_row: dict[str, Any]) -> datetime | None:
    for key in ("changed_at", "created_at", "timestamp", "ts", "updated_at"):
        value = change_row.get(key)
        if isinstance(value, str):
            parsed = parse_timestamp(value)
            if parsed is not None:
                return parsed
    return None


def _collect_candidates(
    observed_sessions: list[ObservedSession],
    *,
    call_paths: Callable[[ObservedSession, ToolCallObservation], list[str]] | None = None,
) -> list[tuple[ObservedSession, ToolCallObservation, list[str]]]:
    """Every tool call that could have written the row, with the labels it offers.

    Two producers, one label space: an OpenPhysics MCP write call offers the
    labels in its arguments, and a built-in file-tool call offers the paths it
    touched (both ``log_write`` arms), so a change row that names a file can
    attribute to the write that made it.
    """

    candidates: list[tuple[ObservedSession, ToolCallObservation, list[str]]] = []
    for session in observed_sessions:
        if session.membership_status != "member" or session.project_root is None:
            continue
        for call in session.all_tool_calls():
            # `is_error` is populated for every OpenCode call, and a failed
            # native `write` / `edit` / `apply_patch` produced no row either, so
            # the skip sits ahead of both branches rather than inside the MCP one.
            if call.is_error:
                continue
            if call.name.startswith(_MCP_WIRE_PREFIX):
                if any(
                    call.matches_tool_id(tool_id) for tool_id in CHANGE_WRITE_TOOL_IDS
                ):
                    candidates.append(
                        (session, call, _extract_labels(call.parsed_arguments))
                    )
                # A read cannot have produced a `change_log` row, so a read
                # naming the row's label is a coincidence, not evidence.
                continue
            labels: set[str] = set()
            paths = (
                call_paths(session, call) if call_paths is not None else tool_call_paths(call)
            )
            for path in paths:
                labels.update(_path_labels(path))
                # ``write`` / ``edit`` report only the absolute path, while
                # ``apply_patch`` reports both forms. Deriving the missing one
                # here — the only place a project root is in hand — is what lets
                # the two arms match the same change row.
                relative = _relative_to(path, session.project_root)
                if relative is not None:
                    labels.update(_path_labels(relative))
            if labels:
                candidates.append((session, call, sorted(labels)))
    return candidates


def _relative_to(path: str, project_root: Path) -> str | None:
    try:
        return Path(path).relative_to(project_root).as_posix()
    except ValueError:
        return None


def match_change_attribution(
    change_rows: list[dict[str, Any]],
    observed_sessions: list[ObservedSession],
    *,
    should_stop: Callable[[], bool] | None = None,
    call_paths: Callable[[ObservedSession, ToolCallObservation], list[str]] | None = None,
) -> list[ChangeAttribution]:
    """Best-effort post hoc attribution of ``change_log`` rows to sessions.

    The scoring is the one the two existing adapters use — a shared label is
    worth 4.0, time proximity up to 2.0, spent at two minutes — so a row is
    graded the same way whichever harness produced it. ``call_paths`` reads
    the paths a built-in file-tool call touched (this reader's
    :func:`tool_call_paths` by default).
    """

    results: list[ChangeAttribution] = []
    candidate_index = CandidateIndex(
        _collect_candidates(observed_sessions, call_paths=call_paths),
        timestamp=lambda candidate: candidate[1].timestamp,
    )

    for change_row in change_rows:
        if should_stop is not None and should_stop():
            # A daemon told to stop returns what it has scored so far; the
            # caller does not apply a partial pass.
            return results
        change_id = str(change_row.get("change_id") or change_row.get("id") or "")
        change_labels = sorted(set(_extract_labels(change_row)) | set(_row_path_labels(change_row)))
        change_time = _extract_change_time(change_row)

        scored: list[_ScoredCandidate] = []
        for session, call, call_labels in candidate_index.in_window(change_time):
            score = 0.0
            overlap = sorted(set(change_labels) & set(call_labels))
            if overlap:
                score += 4.0
            elif change_labels and call_labels:
                score -= 1.0

            time_delta_seconds = None
            if change_time and call.timestamp:
                time_delta_seconds = abs((change_time - call.timestamp).total_seconds())
                if time_delta_seconds > CHANGE_ATTRIBUTION_WINDOW_SECONDS:
                    # Out of the window is out of the field: a write an hour from
                    # the row did not produce it, and a row left with no candidate
                    # stays `unattributed`.
                    continue
                score += max(0.0, 2.0 - min(time_delta_seconds, 120.0) / 60.0)
            elif change_time is None:
                score += 0.25

            if score > 0.0:
                scored.append(
                    _ScoredCandidate(
                        score=score,
                        call=call,
                        session=session,
                        labels=overlap or call_labels,
                        time_delta_seconds=time_delta_seconds,
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        if not scored:
            results.append(
                ChangeAttribution(
                    change_id=change_id,
                    status="unattributed",
                    explanation="No visible OpenCode transcript tool call matched this change row.",
                )
            )
            continue

        best = scored[0]
        runner_up = scored[1] if len(scored) > 1 else None
        margin = best.score - runner_up.score if runner_up else best.score

        if best.score >= 5.5 and margin >= 2.5:
            status = "certain"
        elif best.score >= 4.0 and margin >= 1.0:
            status = "probable"
        else:
            status = "ambiguous"
            # Retries of one call share a session and turn and score
            # identically; a unanimous close field is still a usable answer.
            if best.score >= 4.0:
                close = [candidate for candidate in scored if candidate.score >= best.score - 1.0]
                if (
                    len({candidate.session.session_id for candidate in close}) == 1
                    and len({candidate.call.turn_id for candidate in close if candidate.call.turn_id}) == 1
                ):
                    status = "probable"

        ambiguity: AttributionAmbiguity | None = None
        if status == "ambiguous":
            ambiguity = "runner_up" if runner_up is not None else "low_score"

        labels_note = f" labels={best.labels}" if best.labels else ""
        delta_note = (
            f" delta={best.time_delta_seconds:.1f}s"
            if best.time_delta_seconds is not None
            else ""
        )
        explanation = f"Matched OpenCode call {best.call.name}{labels_note}{delta_note}."
        if ambiguity == "runner_up":
            explanation += " Another transcript call scored similarly."

        results.append(
            ChangeAttribution(
                change_id=change_id,
                status=status,
                explanation=explanation,
                session_id=best.session.session_id,
                turn_id=best.call.turn_id if status in {"certain", "probable"} else None,
                tool_call_id=best.call.call_id if status in {"certain", "probable"} else None,
                matched_labels=best.labels,
                time_delta_seconds=best.time_delta_seconds,
                ambiguity=ambiguity,
            )
        )

    return results
