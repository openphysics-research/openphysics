"""Transcript observation over OpenCode's session database — the OpenCode 2 reader.

OpenCode 2 stores a session in ``session_v2`` and its messages in
``session_message``: one row per message, carrying the ``seq`` of the event
that created it (rows of a running turn are rewritten in place and keep it)
and the whole message, parts included, as one JSON ``data`` column. 2.x
migrates OpenCode 1's sessions into those tables when it first opens a
database, leaving the OpenCode 1 rows beside them, so this reader routes by
**table membership**: an id present in ``session_v2`` is read from the 2.x
tables, and an id found only in ``session`` (a database 2.x has never opened)
is read through the OpenCode 1 reader's per-session helper. Each id is
classified once.

**Membership** keeps the OpenCode 1 rule — ``directory`` against the canonical
root — with lineage from ``parent_id``. A session's ``directory`` is mutable on
2.x (a move writes a ``location-switched`` row): the current directory is the
evidence as of observation, so a session moved into the project is admitted,
and one moved out of it is no longer read. What decides is the directory alone,
never the move rows, which an undo can delete. A row with ``fork_session_id``
is a user fork: a main session of its own, never a child, whatever its
``parent_id``.

**Turns.** Rows are read in ``seq`` order. A turn opens at a ``user`` row, or at
a ``synthetic`` row when no turn is open (a run an injection started, such as a
background child's completion notice); an ``idle`` row closes the open turn
with its ``outcome``, and an ``idle`` row with no turn open (one follows every
move) closes nothing. A ``user`` row arriving while a turn is open (a queued
prompt) closes that turn at its last assistant row. Sessions 2.x migrated
(``version`` below 2) carry no ``idle`` rows at all, so in such a session without
one the last turn closes at its last assistant row, as the OpenCode 1 reader
closes every turn; anywhere else a turn no ``idle`` row has closed yet is still
running, a native session's first turn included. A ``version`` whose leading
component is not an integer counts as native. A migrated session that
OpenCode 2 then continues keeps its ``version``, and so keeps the migrated
rule: until its first native ``idle`` row lands, its open turn reads as closed
at its last assistant row. ``compaction``,
``system``, ``model-switched``, ``agent-switched`` and ``location-switched``
rows are skipped. ``user.skills[]`` (an ``@`` mention's skill body) and
``synthetic`` text are kept out of the user's own words, as the OpenCode 1
reader keeps its synthetic parts.

**Code Mode.** An ``execute`` tool part carries its inner calls in
``state.metadata.toolCalls``; each becomes one tool-call observation under the
inner tool's own name, ``openphysics.<tool>`` normalised to the wire form
``openphysics_<tool>``, so a Code Mode session attributes like one run with
native tools.

**Delegation** comes from the child rows (``parent_id``), corroborated by the
parent's dispatch part — the adapter's ``dispatch_tool_name`` — naming the
child in ``metadata.sessionID``; ``metadata.status == "running"`` marks a
background child. A migrated session's OpenCode 1 ``task`` parts are read as
the OpenCode 1 reader reads them, so both readers store the same event; a
child row no part of either kind names still yields one. Read against a
project root, a child row is listed only when its own verdict is ``member``:
the verdict the discovery pass gives it, computed from the child rows and their
ancestor chains alone, since a session's verdict reads only its own row and its
parent's verdict. A child left in another directory — when its parent moved
into the project, or when it moved out — is that directory's: neither its row
nor its prompt is read, and the parent's dispatch part naming it yields no
event.

**Incremental reads** re-read the rows after the last ``idle`` row the previous
read saw (the cut), up to the bound the watcher's stat gave, and splice the
cached session's earlier turns: rows are rewritten in place only inside the
open turn, so a session grown change by change equals the session parsed whole.
An undo (a committed revert) deletes every row from its boundary on and never
rewrites one, so before resuming, the read checks that the rows it kept are
still there — as many rows at or before the cut, the same row at the cut — and
reads the session whole when they are not. A revert whose boundary lies after
the cut removes only rows the read re-reads anyway. The check cannot see a
retained row rewritten in place, which OpenCode 2 does only to the running
turn's rows, after the cut. The check, the re-read and the location and child
reads see one snapshot of the database.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from openphysics.common import stable_hash

from ...base import (
    ChangeAttribution,
    ObservedDelegationEvent,
    ObservedSession,
    ObservedTurn,
    ToolCallObservation,
    TranscriptDiscovery,
    TranscriptMembershipStatus,
    TranscriptMessage,
    TranscriptSource,
    TranscriptStat,
    TurnStatus,
)
from .. import transcripts as v1
from ..render import MCP_SERVER_NAME
from ..transcripts import (
    EXPORT_SCHEMA_VERSION,
    ReadContinuation,
    reset_change_gate,
    transcript_export_dir,
)

#: The grade and the note ``capabilities()`` reports; the reader shares the
#: OpenCode 1 reader's.
OBSERVATION_STATUS = v1.OBSERVATION_STATUS
OBSERVATION_NOTE = v1.OBSERVATION_NOTE

_SESSION_COLUMNS = (
    "id, project_id, parent_id, fork_session_id, directory, path, title, version, "
    "agent, model, time_created, time_updated"
)

#: Row types that carry no turn content.
SKIPPED_ROW_TYPES = frozenset(
    {"compaction", "system", "model-switched", "agent-switched", "location-switched"}
)

#: The table set a :class:`ReadContinuation` of this reader names.
V2_TABLES = "session_v2"

#: OpenCode 1's dispatch tool, which a migrated session's rows keep.
_LEGACY_DISPATCH_TOOL = "task"

#: The Code Mode tool whose inner calls are expanded.
_CODE_MODE_TOOL = "execute"
_INNER_SERVER_PREFIX = f"{MCP_SERVER_NAME}."
_WIRE_SERVER_PREFIX = f"{MCP_SERVER_NAME}_"

#: The 2.x built-in file tools (``write`` and ``edit`` take ``path``; ``patch``
#: reports its targets in ``metadata.files[]``).
_FILE_TOOLS = frozenset({"write", "edit", "patch"})

#: The result-metadata keys the document keeps, per tool: what the reader
#: reads, and nothing of the provider bookkeeping beside it. Migrated rows keep
#: their OpenCode 1 tool names and metadata, so those entries stand too.
_KEPT_METADATA_KEYS: dict[str, tuple[str, ...]] = {
    "subagent": ("sessionID", "status"),
    _CODE_MODE_TOOL: ("toolCalls",),
    "write": ("filepath", "filediff"),
    "edit": ("files", "filepath", "filediff"),
    "patch": ("files",),
    "apply_patch": ("files",),
    "task": v1._KEPT_METADATA_KEYS["task"],
}
#: Per row type, the ``data`` keys the reader reads (and ``time``); every
#: other type — the skipped ones, and any OpenCode adds — keeps ``time``
#: alone. An allow-list, so a key or a row type OpenCode adds later does not
#: widen what the document carries.
_KEPT_ROW_KEYS: dict[str, tuple[str, ...]] = {
    "user": ("time", "text", "skills"),
    "assistant": ("time", "content", "error"),
    "synthetic": ("time", "text"),
    "idle": ("time", "outcome"),
    "location-switched": ("time", "location", "previous"),
}
_KEPT_SKILL_KEYS = ("id", "name", "text")
#: The part types the reader reads, and their keys; a tool part's state keys.
_KEPT_PART_KEYS: dict[str, tuple[str, ...]] = {
    "text": ("type", "text"),
    "tool": ("type", "id", "name", "state", "time"),
}
_KEPT_STATE_KEYS = ("status", "input", "content", "metadata", "error")
_KEPT_PART_TIME_KEYS = ("created", "ran", "completed")
_KEPT_FILE_KEYS = ("file", "filePath", "relativePath")
_KEPT_INNER_CALL_KEYS = ("tool", "status", "input")

_IDLE_STATUS: dict[str, TurnStatus] = {
    "succeeded": "completed",
    "failed": "aborted",
    "interrupted": "aborted",
}

__all__ = [
    "OBSERVATION_NOTE",
    "OBSERVATION_STATUS",
    "discover_transcripts",
    "match_change_attribution",
    "observed_session_from_export",
    "parse_transcript",
    "parse_transcript_incrementally",
    "reset_change_gate",
    "tool_call_paths",
    "transcript_export_dir",
    "transcript_source_stat",
    "transcript_source_stats",
]


# --- rows ------------------------------------------------------------------


def _v2_session_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return v1._rows(
        connection,
        f"SELECT {_SESSION_COLUMNS} FROM session_v2 ORDER BY time_created, id",
    )


def _v2_session_row(connection: sqlite3.Connection, session_id: str) -> sqlite3.Row | None:
    if "session_v2" not in v1.table_names(connection):
        return None
    rows = v1._rows(
        connection,
        f"SELECT {_SESSION_COLUMNS} FROM session_v2 WHERE id = ?",
        (session_id,),
    )
    return rows[0] if rows else None


def _kept_metadata(tool: str, metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    keys = _KEPT_METADATA_KEYS.get(tool)
    if keys is None:
        return {}
    kept: dict[str, Any] = {}
    for key in keys:
        if key not in metadata:
            continue
        value = metadata[key]
        if key == "files" and isinstance(value, list):
            entries = [
                {
                    name: entry[name]
                    for name in _KEPT_FILE_KEYS
                    if isinstance(entry.get(name), str)
                }
                for entry in value
                if isinstance(entry, dict)
            ]
            value = [entry for entry in entries if entry]
        elif key == "toolCalls" and isinstance(value, list):
            value = [
                {name: entry[name] for name in _KEPT_INNER_CALL_KEYS if name in entry}
                for entry in value
                if isinstance(entry, dict)
            ]
        elif key == "filediff" and isinstance(value, dict):
            if not isinstance(value.get("file"), str):
                continue
            value = {"file": value["file"]}
        kept[key] = value
    return kept


def _picked(value: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: value[key] for key in keys if key in value} if isinstance(value, dict) else {}


def _trimmed_part(part: Any) -> dict[str, Any] | None:
    """A ``text`` or ``tool`` part with the keys the reader reads; ``None``
    for any other part type (reasoning, and whatever OpenCode adds)."""
    if not isinstance(part, dict) or part.get("type") not in _KEPT_PART_KEYS:
        return None
    trimmed = _picked(part, _KEPT_PART_KEYS[part["type"]])
    if part["type"] == "tool":
        state = _picked(part.get("state"), _KEPT_STATE_KEYS)
        if isinstance(state.get("content"), list):
            state["content"] = [
                _picked(entry, ("type", "text"))
                for entry in state["content"]
                if isinstance(entry, dict) and entry.get("type") == "text"
            ]
        if "metadata" in state:
            state["metadata"] = _kept_metadata(str(part.get("name") or ""), state["metadata"])
        trimmed["state"] = state
        if "time" in trimmed:
            trimmed["time"] = _picked(trimmed["time"], _KEPT_PART_TIME_KEYS)
    return trimmed


def _directory_only(location: Any) -> dict[str, Any]:
    return _picked(location, ("directory",))


def _message_entry(row: Any) -> dict[str, Any]:
    """One ``session_message`` row as the reader and the document see it.

    The OpenCode 1 reader's scope, by an allow-list per row type
    (:data:`_KEPT_ROW_KEYS`): a user row's text and skill bodies, an assistant
    row's ``text`` and ``tool`` parts (tool metadata trimmed as
    :func:`_kept_metadata` says) and its error, a synthetic row's text, an
    idle row's outcome, a move's directories, and every row's time. Every
    read passes through here.
    """
    data = v1._json_column(row["data"])
    if not isinstance(data, dict):
        data = {}
    kind = str(row["type"])
    data = _picked(data, _KEPT_ROW_KEYS.get(kind, ("time",)))
    if isinstance(data.get("content"), list):
        data["content"] = [
            part for part in (_trimmed_part(part) for part in data["content"]) if part is not None
        ]
    if isinstance(data.get("skills"), list):
        data["skills"] = [_picked(skill, _KEPT_SKILL_KEYS) for skill in data["skills"]]
    if kind == "location-switched":
        if "location" in data:
            data["location"] = _directory_only(data["location"])
        if "previous" in data:
            data["previous"] = {"location": _directory_only(_picked(data["previous"], ("location",)).get("location"))}
    return {
        "id": str(row["id"]),
        "type": kind,
        "seq": int(row["seq"]),
        "time_created": row["time_created"],
        "time_updated": row["time_updated"],
        "data": data,
    }


def _message_entries(
    connection: sqlite3.Connection,
    session_id: str,
    *,
    after: int | None = None,
    upto: int | None = None,
    row_type: str | None = None,
) -> list[dict[str, Any]]:
    clauses = ["session_id = ?"]
    params: list[Any] = [session_id]
    if after is not None:
        clauses.append("seq > ?")
        params.append(after)
    if upto is not None:
        clauses.append("seq <= ?")
        params.append(upto)
    if row_type is not None:
        clauses.append("type = ?")
        params.append(row_type)
    rows = v1._rows(
        connection,
        "SELECT id, type, seq, time_created, time_updated, data FROM session_message "
        f"WHERE {' AND '.join(clauses)} ORDER BY seq",
        tuple(params),
    )
    return [_message_entry(row) for row in rows]


def _session_entry(row: Any) -> dict[str, Any]:
    model = v1._json_column(row["model"]) or {}
    return {
        "id": str(row["id"]),
        "parent_id": row["parent_id"] or None,
        "fork_session_id": row["fork_session_id"] or None,
        "project_id": row["project_id"],
        "directory": row["directory"] or "",
        "path": row["path"],
        "title": row["title"],
        "agent": row["agent"],
        "model": model.get("id") if isinstance(model, dict) else None,
        "version": row["version"],
        "created_at_ms": row["time_created"],
        "updated_at_ms": row["time_updated"],
    }


#: The verdicts under which a child row is the project's to list.
_LISTED_CHILD_STATUSES = frozenset({"member"})


def _children(
    connection: sqlite3.Connection, session_id: str, project_root: Path | None = None
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """The sessions this one dispatched: child rows, forks excluded, each with
    the hash of the prompt its first user row carries; and the ids of the
    child rows left out.

    With ``project_root``, a child is listed only when the discovery pass's
    verdict for its own row is ``member``: a child left in another directory
    is that directory's: its row is read and not listed, and its prompt is not
    read; its id is returned so that the parent's dispatch part naming it
    yields no event (:func:`_delegations`). The verdict is computed from the
    child rows and their ancestor chains (:func:`_chain_verdicts`), not from a
    pass over every session. Without ``project_root`` every child row is
    listed.
    """
    rows = v1._rows(
        connection,
        "SELECT id, agent, time_created FROM session_v2 "
        "WHERE parent_id = ? AND fork_session_id IS NULL ORDER BY time_created, id",
        (session_id,),
    )
    left_out: frozenset[str] = frozenset()
    if rows and project_root is not None:
        verdicts = _chain_verdicts(
            connection, [str(row["id"]) for row in rows], v1._canonical(Path(project_root))
        )
        left_out = frozenset(
            str(row["id"]) for row in rows if verdicts[str(row["id"])][0] not in _LISTED_CHILD_STATUSES
        )
        rows = [row for row in rows if str(row["id"]) not in left_out]
    children: list[dict[str, Any]] = []
    for row in rows:
        first = v1._rows(
            connection,
            "SELECT data FROM session_message WHERE session_id = ? AND type = 'user' "
            "ORDER BY seq LIMIT 1",
            (str(row["id"]),),
        )
        data = v1._json_column(first[0]["data"]) if first else None
        prompt = data.get("text") if isinstance(data, dict) else None
        children.append(
            {
                "id": str(row["id"]),
                "agent": row["agent"],
                "created_at_ms": row["time_created"],
                "prompt_hash": stable_hash(prompt) if isinstance(prompt, str) and prompt else None,
            }
        )
    return children, left_out


# --- parsing ---------------------------------------------------------------


def _inner_tool_name(tool: str) -> str:
    """``openphysics.<tool>`` as the wire name ``openphysics_<tool>``; any other
    inner tool by its own name."""
    if tool.startswith(_INNER_SERVER_PREFIX):
        return _WIRE_SERVER_PREFIX + tool[len(_INNER_SERVER_PREFIX) :]
    return tool


def _tool_observations(
    part: dict[str, Any], *, turn_id: str, fallback_ms: Any
) -> list[ToolCallObservation]:
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    times = part.get("time") if isinstance(part.get("time"), dict) else {}
    timestamp = v1._ms_to_datetime(times.get("ran") or times.get("created") or fallback_ms)
    name = str(part.get("name") or "")
    call_id = str(part.get("id") or "")
    metadata = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}

    inner_calls = metadata.get("toolCalls")
    if name == _CODE_MODE_TOOL and isinstance(inner_calls, list):
        observations: list[ToolCallObservation] = []
        for index, inner in enumerate(inner_calls):
            if not isinstance(inner, dict) or not isinstance(inner.get("tool"), str):
                continue
            arguments = inner.get("input") if isinstance(inner.get("input"), dict) else None
            observations.append(
                ToolCallObservation(
                    call_id=f"{call_id}:{index}",
                    name=_inner_tool_name(inner["tool"]),
                    arguments=json.dumps(arguments, sort_keys=True) if arguments is not None else None,
                    timestamp=timestamp,
                    turn_id=turn_id,
                    output=None,
                    parsed_arguments=arguments,
                    is_error=inner.get("status") == "error",
                    result_metadata=None,
                )
            )
        return observations

    texts = [
        entry["text"]
        for entry in state.get("content") or []
        if isinstance(entry, dict) and entry.get("type") == "text" and isinstance(entry.get("text"), str)
    ]
    output = "\n".join(texts) if texts else None
    error = state.get("error")
    # A refused or failed call may carry only its error.
    if output is None and isinstance(error, str):
        output = error
    arguments = state.get("input") if isinstance(state.get("input"), dict) else None
    return [
        ToolCallObservation(
            call_id=call_id,
            name=name,
            arguments=json.dumps(arguments, sort_keys=True) if arguments is not None else None,
            timestamp=timestamp,
            turn_id=turn_id,
            output=output,
            parsed_arguments=arguments,
            is_error=state.get("status") == "error",
            result_metadata=metadata or None,
        )
    ]


def _migrated(session: dict[str, Any]) -> bool:
    """A session 2.x migrated from OpenCode 1: its ``version`` is below 2."""
    version = session.get("version")
    try:
        return int(str(version).split(".", 1)[0]) < 2
    except (TypeError, ValueError):
        return False


class _TurnReader:
    """The turn model over rows in ``seq`` order; see the module docstring."""

    def __init__(self, *, last_turn_closes: bool) -> None:
        #: True only for a session OpenCode 2 migrated and has not run since:
        #: it carries no idle rows, so its last turn closes at its last
        #: assistant row. Otherwise a turn no idle row has closed is running.
        self.last_turn_closes = last_turn_closes
        self.turns: list[tuple[ObservedTurn, int]] = []
        self.last_idle: int | None = None
        self._current: ObservedTurn | None = None
        self._last_assistant: dict[str, Any] | None = None
        self._completions: list[int] = []

    def _open(self, entry: dict[str, Any]) -> ObservedTurn:
        turn = ObservedTurn(
            turn_id=entry["id"],
            started_at=v1._ms_to_datetime(entry.get("time_created")),
            status="in_progress",
        )
        self.turns.append((turn, int(entry["seq"])))
        self._current = turn
        self._last_assistant = None
        self._completions = []
        return turn

    def _close_at_last_assistant(self) -> None:
        """The OpenCode 1 rule: the turn's state is its last assistant row's."""
        turn = self._current
        assert turn is not None
        last = self._last_assistant
        if last is None:
            status: TurnStatus = "unknown"
        elif last.get("error"):
            status = "aborted"
        elif isinstance(last.get("time"), dict) and last["time"].get("completed"):
            status = "completed"
        else:
            status = "in_progress"
        turn.status = status
        turn.completed_at = (
            v1._ms_to_datetime(max(self._completions))
            if self._completions and status != "in_progress"
            else None
        )
        self._current = None

    def read(self, entries: list[dict[str, Any]]) -> None:
        for entry in entries:
            kind = entry["type"]
            data = entry["data"] if isinstance(entry.get("data"), dict) else {}
            timestamp = v1._ms_to_datetime(entry.get("time_created"))
            if kind == "user":
                if self._current is not None:
                    self._close_at_last_assistant()
                turn = self._open(entry)
                text = data.get("text")
                if isinstance(text, str) and text:
                    turn.messages.append(
                        TranscriptMessage(role="user", text=text, timestamp=timestamp)
                    )
                for skill in data.get("skills") or []:
                    body = skill.get("text") if isinstance(skill, dict) else None
                    if isinstance(body, str) and body:
                        turn.messages.append(
                            TranscriptMessage(
                                role="user", text=body, timestamp=timestamp, phase="synthetic"
                            )
                        )
            elif kind == "synthetic":
                turn = self._current or self._open(entry)
                text = data.get("text")
                if isinstance(text, str) and text:
                    turn.messages.append(
                        TranscriptMessage(
                            role="user", text=text, timestamp=timestamp, phase="synthetic"
                        )
                    )
            elif kind == "assistant":
                turn = self._current or self._open(entry)
                content = data.get("content") if isinstance(data.get("content"), list) else []
                texts = [
                    part["text"]
                    for part in content
                    if isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                    and part["text"]
                ]
                if texts:
                    turn.messages.append(
                        TranscriptMessage(role="assistant", text="\n".join(texts), timestamp=timestamp)
                    )
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "tool":
                        turn.tool_calls.extend(
                            _tool_observations(
                                part, turn_id=turn.turn_id, fallback_ms=entry.get("time_created")
                            )
                        )
                self._last_assistant = data
                times = data.get("time") if isinstance(data.get("time"), dict) else {}
                if times.get("completed"):
                    self._completions.append(int(times["completed"]))
            elif kind == "idle":
                self.last_idle = int(entry["seq"])
                if self._current is not None:
                    outcome = data.get("outcome")
                    self._current.status = _IDLE_STATUS.get(str(outcome), "unknown") if outcome else "unknown"
                    self._current.completed_at = timestamp
                    self._current = None
            # Every other row type is skipped (SKIPPED_ROW_TYPES, and any type
            # a later OpenCode adds).

    def finish(self) -> None:
        if self._current is None:
            return
        if self.last_turn_closes:
            self._close_at_last_assistant()
            return
        # A turn no idle row has closed yet is the running one.
        self._current.status = "in_progress"
        self._current.completed_at = None
        self._current = None


def _observed_cwds(location_entries: list[dict[str, Any]]) -> list[str]:
    cwds: list[str] = []
    for entry in location_entries:
        data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
        previous = data.get("previous") if isinstance(data.get("previous"), dict) else {}
        for location in (previous.get("location"), data.get("location")):
            directory = location.get("directory") if isinstance(location, dict) else None
            if isinstance(directory, str) and directory and directory not in cwds:
                cwds.append(directory)
    return cwds


def _delegations(
    session_id: str,
    turns: list[ObservedTurn],
    children: list[dict[str, Any]],
    dispatch_tool_name: str,
    left_out: frozenset[str] = frozenset(),
) -> list[ObservedDelegationEvent]:
    # A session 2.x migrated keeps OpenCode 1's `task` parts: each is read
    # exactly as the OpenCode 1 reader reads it, so the event (id, confidence,
    # action, note) is the one that reader stores for the same session. A part
    # naming a child row `_children` left out yields none, as a dispatch part
    # naming one finds no listed child to corroborate.
    events: list[ObservedDelegationEvent] = []
    named: set[str] = set()
    dispatches: dict[str, ToolCallObservation] = {}
    for turn in turns:
        for call in turn.tool_calls:
            if call.name == _LEGACY_DISPATCH_TOOL:
                event = v1._delegation_event(session_id, call, len(events))
                if event is not None and event.child_session_id not in left_out:
                    events.append(event)
                    if event.child_session_id:
                        named.add(event.child_session_id)
                continue
            if call.name != dispatch_tool_name or not isinstance(call.result_metadata, dict):
                continue
            child_id = call.result_metadata.get("sessionID")
            if isinstance(child_id, str) and child_id:
                dispatches.setdefault(child_id, call)

    for child in children:
        child_id = str(child["id"])
        if child_id in named:
            continue
        call = dispatches.get(child_id)
        spawn_at = v1._ms_to_datetime(child.get("created_at_ms"))
        metadata = call.result_metadata if call is not None else {}
        background = isinstance(metadata, dict) and metadata.get("status") == "running"
        agent = child.get("agent")
        roles: list[str] = []
        if isinstance(agent, str) and agent.startswith("openphysics-") and agent[len("openphysics-") :]:
            roles.append(agent[len("openphysics-") :])
        stamp = spawn_at.isoformat() if spawn_at is not None else "unknown"
        if call is None:
            note = "Observed an OpenCode child session; no dispatch part in the parent names it."
        elif background:
            note = (
                "Observed an OpenCode background subagent dispatch; the parent's "
                "result precedes the child's completion."
            )
        else:
            note = "Observed an OpenCode child session and the dispatch part naming it."
        events.append(
            ObservedDelegationEvent(
                delegation_event_id=f"{session_id}:{child_id}:{stamp}",
                provider="opencode",
                parent_session_id=session_id,
                child_session_id=child_id,
                spawn_at=spawn_at,
                observed_at=call.timestamp if call is not None else spawn_at,
                provider_action=dispatch_tool_name,
                prompt_hash=child.get("prompt_hash"),
                inferred_roles=roles,
                confidence="certain" if call is not None else "probable",
                evidence_note=note,
            )
        )
    return events


def _observed(
    session: dict[str, Any],
    *,
    provider: str,
    transcript_path: Path,
    turns: list[ObservedTurn],
    location_entries: list[dict[str, Any]],
    children: list[dict[str, Any]],
    dispatch_tool_name: str,
    membership: dict[str, Any] | None = None,
    left_out: frozenset[str] = frozenset(),
) -> ObservedSession:
    membership = membership or {}
    session_id = str(session.get("id") or "")
    # A fork is a session of its own: the fork origin wins over a parent id.
    parent_session_id = None if session.get("fork_session_id") else (session.get("parent_id") or None)
    directory = session.get("directory") or None
    agent = session.get("agent")
    role_attribution = None
    if parent_session_id and isinstance(agent, str) and agent.startswith("openphysics-"):
        role_attribution = agent[len("openphysics-") :] or None
    observed_cwds = _observed_cwds(location_entries)
    return ObservedSession(
        session_id=session_id,
        provider=provider,
        transcript_path=transcript_path,
        transcript_source_id=session_id,
        started_at=v1._ms_to_datetime(session.get("created_at_ms")),
        updated_at=v1._ms_to_datetime(session.get("updated_at_ms")),
        model=session.get("model"),
        cwd=directory,
        initial_cwd=directory,
        parent_session_id=parent_session_id,
        observed_cwds=observed_cwds,
        initial_metadata_seen=True,
        project_root=Path(membership["project_root"]) if membership.get("project_root") else None,
        membership_status=membership.get("status") or "deferred",
        membership_reason=membership.get("reason") or "unclassified",
        session_kind="subagent" if parent_session_id else "main",
        role_attribution=role_attribution,
        role_attribution_confidence="certain" if role_attribution else None,
        display_name=session.get("title") or None,
        turns=turns,
        delegation_events=_delegations(session_id, turns, children, dispatch_tool_name, left_out),
    )


def _document(
    connection: sqlite3.Connection,
    row: Any,
    *,
    membership_status: TranscriptMembershipStatus,
    membership_reason: str,
    project_root: Path | None,
    children: list[dict[str, Any]],
) -> dict[str, Any]:
    """One OpenCode 2 session as a self-contained document: one entry per
    ``session_message`` row with its parts, trimmed to the metadata the reader
    reads, and the listed child rows its delegations come from
    (:func:`_children`)."""
    session_id = str(row["id"])
    return {
        "schema": EXPORT_SCHEMA_VERSION,
        "provider": "opencode",
        "tables": "session_v2",
        "cursor": {
            "event_seq": v1._cursor_map(connection).get(session_id),
            "session_updated_at_ms": row["time_updated"],
        },
        "membership": {
            "status": membership_status,
            "reason": membership_reason,
            "project_root": str(project_root) if project_root is not None else None,
        },
        "session": _session_entry(row),
        "children": children,
        "messages": _message_entries(connection, session_id),
    }


def observed_session_from_export(
    payload: dict[str, Any],
    transcript_path: Path,
    *,
    dispatch_tool_name: str = "subagent",
    left_out: frozenset[str] = frozenset(),
) -> ObservedSession:
    """A session document (:func:`_document`) parsed whole.

    ``left_out`` names the child rows the read that built the document did
    not list (:func:`_children`); the document carries only the listed ones."""
    messages = [entry for entry in payload.get("messages") or [] if isinstance(entry, dict)]
    session = payload.get("session") or {}
    reader = _TurnReader(
        last_turn_closes=_migrated(session)
        and not any(entry.get("type") == "idle" for entry in messages)
    )
    reader.read(messages)
    reader.finish()
    return _observed(
        session,
        provider=str(payload.get("provider") or "opencode"),
        transcript_path=transcript_path,
        turns=[turn for turn, _ in reader.turns],
        location_entries=[entry for entry in messages if entry.get("type") == "location-switched"],
        children=list(payload.get("children") or []),
        dispatch_tool_name=dispatch_tool_name,
        membership=payload.get("membership") or {},
        left_out=left_out,
    )


def _retained_rows(
    connection: sqlite3.Connection, session_id: str, cut: int
) -> tuple[int, str | None]:
    """The fingerprint of the rows a resumed read keeps rather than re-reads:
    how many of the session's rows lie at or before ``cut``, and the id of
    the row at ``cut`` — a range count and a point read over the
    ``(session_id, seq)`` index.

    A committed revert deletes every row from its boundary on: a boundary at
    or before ``cut`` takes the row at ``cut`` with it, so either value moves.
    """
    count = connection.execute(
        "SELECT count(*) FROM session_message WHERE session_id = ? AND seq <= ?",
        (session_id, cut),
    ).fetchone()[0]
    at_cut = connection.execute(
        "SELECT id FROM session_message WHERE session_id = ? AND seq = ?",
        (session_id, cut),
    ).fetchone()
    return int(count), (str(at_cut[0]) if at_cut is not None else None)


def parse_transcript_incrementally(
    path_or_source_id: str | Path,
    *,
    provider_name: str,
    database: Path | None,
    previous_session: ObservedSession | None,
    offset: int,
    upto: int | None,
    continuations: dict[str, ReadContinuation],
    dispatch_tool_name: str = "subagent",
    project_root: Path | None = None,
) -> tuple[ObservedSession, int, str]:
    """One database source read up to ``upto``, grown onto the cached parse.

    With ``previous_session`` and the continuation its parse left (same
    offset, a bound that has not gone backwards), and the rows that parse
    kept still in place (:func:`_retained_rows`), the rows after the last
    ``idle`` row that parse saw are re-read and the cached turns before it are
    kept; otherwise the session is read whole. Everything the read selects
    comes from one read transaction. The returned offset is ``upto``.
    ``project_root`` is the root the child rows are classified against
    (:func:`_children`). A session only in the OpenCode 1 tables is the
    OpenCode 1 reader's.
    """

    session_id = v1.session_id_of(path_or_source_id)
    transcript_path = Path(path_or_source_id)
    if database is None or not database.exists():
        raise FileNotFoundError(f"No OpenCode session database to read {session_id!r} from.")
    connection = v1._connect(database)
    try:
        # One snapshot for the whole read: the check of the kept rows, the
        # re-read after the cut, the move rows and the child rows. Each
        # statement would otherwise see its own, and an undo landing between
        # the check and the re-read would splice rows the check never saw.
        connection.execute("BEGIN")
        row = _v2_session_row(connection, session_id)
        if row is not None:
            if upto is None:
                upto = v1._size_of(_v2_stat_rows(connection, [session_id]).get(session_id, (0, 0)))
            key = str(transcript_path)
            continuation = continuations.get(key)
            resume = (
                previous_session is not None
                and continuation is not None
                and continuation.offset == offset
                and continuation.tables == V2_TABLES
                and upto >= offset
                and continuation.cut is not None
                and continuation.retained is not None
                and continuation.kept <= len(previous_session.turns)
                and _retained_rows(connection, session_id, continuation.cut)
                == (continuation.retained, continuation.cut_id)
            )
            if resume:
                assert previous_session is not None and continuation is not None
                assert continuation.retained is not None
                cut = continuation.cut
                cut_id = continuation.cut_id
                retained = continuation.retained
                kept = list(previous_session.turns[: continuation.kept])
                entries = _message_entries(connection, session_id, after=cut, upto=upto)
            else:
                cut, cut_id, retained = None, None, 0
                kept = []
                entries = _message_entries(connection, session_id, upto=upto)
            reader = _TurnReader(
                last_turn_closes=_migrated(_session_entry(row))
                and cut is None
                and not any(entry["type"] == "idle" for entry in entries)
            )
            reader.read(entries)
            reader.finish()
            if reader.last_idle is not None:
                next_cut: int | None = reader.last_idle
                next_kept = len(kept) + sum(
                    1 for _, opened in reader.turns if opened < reader.last_idle
                )
                # Extended from the rows this read returned, never counted
                # afresh: the rows at or before the old cut are the ones the
                # check just verified, and the rest up to the new cut are here.
                next_retained: int | None = retained + sum(
                    1 for entry in entries if entry["seq"] <= reader.last_idle
                )
                next_cut_id = next(
                    entry["id"] for entry in entries if entry["seq"] == reader.last_idle
                )
            else:
                next_cut, next_kept = cut, len(kept)
                next_retained = retained if cut is not None else None
                next_cut_id = cut_id
            location_entries = _message_entries(
                connection, session_id, upto=upto, row_type="location-switched"
            )
            children, left_out = _children(connection, session_id, project_root)
            session = _observed(
                _session_entry(row),
                provider=provider_name,
                transcript_path=transcript_path,
                turns=kept + [turn for turn, _ in reader.turns],
                location_entries=location_entries,
                children=children,
                dispatch_tool_name=dispatch_tool_name,
                left_out=left_out,
            )
            continuations[key] = ReadContinuation(
                offset=upto,
                cut=next_cut,
                kept=next_kept,
                tables=V2_TABLES,
                retained=next_retained,
                cut_id=next_cut_id,
            )
            return session, upto, ""
    finally:
        connection.close()
    return v1.parse_transcript_incrementally(
        path_or_source_id,
        provider_name=provider_name,
        database=database,
        previous_session=previous_session,
        offset=offset,
        upto=upto,
        continuations=continuations,
    )


def parse_transcript(
    path_or_source_id: str | Path,
    *,
    provider_name: str,
    database: Path | None,
    dispatch_tool_name: str = "subagent",
    project_root: Path | None = None,
) -> ObservedSession:
    """One session parsed whole from whichever table set holds it, unclassified;
    ``project_root`` is the root the child rows are classified against
    (:func:`_children`)."""
    session_id = v1.session_id_of(path_or_source_id)
    if database is None or not database.exists():
        raise FileNotFoundError(f"No OpenCode session database to read {session_id!r} from.")
    connection = v1._connect(database)
    try:
        # One snapshot for the whole read, as the incremental read has.
        connection.execute("BEGIN")
        row = _v2_session_row(connection, session_id)
        if row is not None:
            children, left_out = _children(connection, session_id, project_root)
            payload = _document(
                connection,
                row,
                membership_status="deferred",
                membership_reason="unclassified",
                project_root=None,
                children=children,
            )
            return observed_session_from_export(
                payload,
                Path(path_or_source_id),
                dispatch_tool_name=dispatch_tool_name,
                left_out=left_out,
            )
    finally:
        connection.close()
    return v1.parse_transcript(path_or_source_id, provider_name=provider_name, database=database)


# --- discovery -------------------------------------------------------------


def _own_verdicts(
    rows: list[Any], canonical_root: Path
) -> dict[str, tuple[TranscriptMembershipStatus, str]]:
    """Each session row's own directory verdict, the root resolved once."""
    return {
        str(row["id"]): v1._classify_directory(
            str(row["directory"] or ""), row["path"], canonical_root, canonical_root=canonical_root
        )
        for row in rows
    }


def _creation_order(row: dict[str, Any]) -> tuple[int, Any, str]:
    """A candidate's place in the pass, oldest first, ordered as SQLite orders
    ``time_created``: a value that is not a number sorts after every number
    (text, then a blob), so a row whose time does not parse moves that
    session's place alone."""
    value = row["time_created"] or 0
    if isinstance(value, (int, float)):
        return (0, value, row["id"])
    return (1 if isinstance(value, str) else 2, value, row["id"])


def _candidates(
    v2_rows: list[sqlite3.Row], legacy_rows: list[sqlite3.Row]
) -> list[dict[str, Any]]:
    """The rows the classification reads, oldest first: a ``session_v2`` row's
    fork origin is not a parent, so a fork decides on its own directory."""
    candidates: list[dict[str, Any]] = [
        {
            "id": str(row["id"]),
            "directory": row["directory"],
            "path": row["path"],
            "parent_id": None if row["fork_session_id"] else row["parent_id"],
            "time_created": row["time_created"],
        }
        for row in v2_rows
    ] + [
        {
            "id": str(row["id"]),
            "directory": row["directory"],
            "path": row["path"],
            "parent_id": row["parent_id"],
            "time_created": row["time_created"],
        }
        for row in legacy_rows
    ]
    candidates.sort(key=_creation_order)
    return candidates


def _classified(
    v2_rows: list[sqlite3.Row],
    legacy_rows: list[sqlite3.Row],
    canonical_root: Path,
) -> tuple[list[dict[str, Any]], dict[str, tuple[TranscriptMembershipStatus, str]]]:
    """``v2_rows`` and ``legacy_rows`` (no id in both) classified against
    ``canonical_root``: each row's own directory verdict, then lineage."""
    candidates = _candidates(v2_rows, legacy_rows)
    # Each directory is classified once per pass, the root resolved once.
    verdicts = v1._classify_sessions(
        candidates,
        canonical_root,
        directory_verdicts=_own_verdicts(candidates, canonical_root),
    )
    return candidates, verdicts


def _verdicts(
    connection: sqlite3.Connection, canonical_root: Path
) -> tuple[list[dict[str, Any]], dict[str, tuple[TranscriptMembershipStatus, str]]] | None:
    """The discovery pass's classification: every session of both table sets,
    each id once, oldest first, and each one's verdict against
    ``canonical_root``; ``None`` when the database holds neither table set."""
    tables = v1.table_names(connection)
    if "session_v2" not in tables and "session" not in tables:
        return None
    v2_rows = _v2_session_rows(connection) if "session_v2" in tables else []
    v2_ids = {str(row["id"]) for row in v2_rows}
    legacy_rows = (
        [row for row in v1.legacy_session_rows(connection) if str(row["id"]) not in v2_ids]
        if "session" in tables
        else []
    )
    return _classified(v2_rows, legacy_rows, canonical_root)


def _chain_verdicts(
    connection: sqlite3.Connection, session_ids: list[str], canonical_root: Path
) -> dict[str, tuple[TranscriptMembershipStatus, str]]:
    """The verdicts :func:`_verdicts` gives ``session_ids``, from those rows
    and their ancestor chains alone.

    A session's verdict reads its own row and, where its row carries no
    directory evidence, its parent's verdict, so classifying the sessions with
    every ancestor each table set holds — an id read from ``session_v2``
    whenever it is there — gives each the verdict the whole pass gives it: an
    ancestor neither set holds is a missing parent there as here, and a parent
    cycle closes on rows already read.
    """
    tables = v1.table_names(connection)
    v2_rows: list[sqlite3.Row] = []
    legacy_rows: list[sqlite3.Row] = []
    read: set[str] = set()
    pending = list(dict.fromkeys(session_ids))
    while pending:
        read.update(pending)
        found = (
            v1.rows_for_ids(
                connection,
                f"SELECT {_SESSION_COLUMNS} FROM session_v2 WHERE id IN ({{marks}})",
                pending,
            )
            if "session_v2" in tables
            else []
        )
        found_ids = {str(row["id"]) for row in found}
        missing = [session_id for session_id in pending if session_id not in found_ids]
        legacy = (
            v1.rows_for_ids(
                connection,
                f"SELECT {v1._SESSION_COLUMNS} FROM session WHERE id IN ({{marks}})",
                missing,
            )
            if missing and "session" in tables
            else []
        )
        v2_rows.extend(found)
        legacy_rows.extend(legacy)
        parents = [
            str(row["parent_id"]) for row in found if row["parent_id"] and not row["fork_session_id"]
        ] + [str(row["parent_id"]) for row in legacy if row["parent_id"]]
        pending = [parent for parent in dict.fromkeys(parents) if parent not in read]
    return _classified(v2_rows, legacy_rows, canonical_root)[1]


def _classify(
    connection: sqlite3.Connection,
    canonical_root: Path,
    *,
    provider_name: str,
    database: Path,
) -> TranscriptDiscovery | None:
    classified = _verdicts(connection, canonical_root)
    if classified is None:
        return None
    candidates, verdicts = classified
    sources: list[TranscriptSource] = []
    classifications: list[TranscriptSource] = []
    for row in candidates:
        status, reason = verdicts[row["id"]]
        source = v1.database_source(
            provider_name,
            database=database,
            canonical_root=canonical_root,
            session_id=row["id"],
            parent_session_id=str(row["parent_id"]) if row["parent_id"] else None,
            directory=str(row["directory"] or ""),
            status=status,
            reason=reason,
        )
        (sources if status == "member" else classifications).append(source)
    return TranscriptDiscovery(sources=sources, classifications=classifications, complete=True)


def discover_transcripts(
    *,
    provider_name: str,
    database: Path | None,
    project_root: Path | None = None,
) -> TranscriptDiscovery:
    """Classify every session in ``database`` — both table sets, each id once —
    against ``project_root``; admitted sessions come back as database sources
    and nothing is written."""

    return v1.gated_discovery(
        provider_name=provider_name,
        database=database,
        project_root=project_root,
        reader="opencode2",
        classify=lambda connection, root: _classify(
            connection, root, provider_name=provider_name, database=database  # type: ignore[arg-type]
        ),
    )


# --- source stats ----------------------------------------------------------


def _v2_stat_rows(
    connection: sqlite3.Connection, session_ids: list[str]
) -> dict[str, v1.StatRow]:
    """``(size, mtime ms)`` per session found in ``session_v2``: the greater of
    its ``event_sequence`` cursor and its greatest ``session_message.seq`` (the
    latter alone where it has no cursor row), and ``time_updated``."""
    if not session_ids:
        return {}
    tables = v1.table_names(connection)
    if "session_v2" not in tables:
        return {}
    cursor_column = (
        "(SELECT seq FROM event_sequence e WHERE e.aggregate_id = s.id)"
        if "event_sequence" in tables
        else "NULL"
    )
    message_column = (
        "(SELECT max(seq) FROM session_message m WHERE m.session_id = s.id)"
        if "session_message" in tables
        else "NULL"
    )
    rows = v1.rows_for_ids(
        connection,
        f"SELECT s.id AS id, s.time_updated AS time_updated, {cursor_column} AS event_seq, "
        f"{message_column} AS max_seq FROM session_v2 s WHERE s.id IN ({{marks}})",
        session_ids,
    )
    found: dict[str, v1.StatRow] = {}
    for row in rows:

        def read(row: Any = row) -> tuple[int, int]:
            sequences = [int(value) for value in (row["event_seq"], row["max_seq"]) if value is not None]
            return (max(sequences) if sequences else 0, int(row["time_updated"] or 0))

        found[str(row["id"])] = v1.stat_row(row, read)
    return found


def _stat_rows(
    connection: sqlite3.Connection, session_ids: list[str]
) -> dict[str, v1.StatRow]:
    """Both table sets, each id from the set the reader routes it to."""
    found = _v2_stat_rows(connection, session_ids)
    remaining = [session_id for session_id in session_ids if session_id not in found]
    found.update(v1.legacy_stat_rows(connection, remaining))
    return found


def transcript_source_stats(
    sources: list[TranscriptSource],
) -> dict[str, TranscriptStat | OSError]:
    return v1.database_source_stats(sources, read=_stat_rows)


def transcript_source_stat(source: TranscriptSource) -> TranscriptStat:
    return v1.single_source_stat(source, read=_stat_rows)


# --- change attribution ----------------------------------------------------


def tool_call_paths(call: ToolCallObservation, directory: str | None = None) -> list[str]:
    """Every file path one built-in file-tool call touched.

    ``write`` and ``edit`` carry ``arguments.path``; ``edit`` and ``patch``
    report ``metadata.files[].file``. A relative path is resolved against
    ``directory`` (the session's). Migrated rows keep their OpenCode 1 shapes,
    which the OpenCode 1 reader's paths cover.
    """
    metadata = call.result_metadata if isinstance(call.result_metadata, dict) else {}
    arguments = call.parsed_arguments if isinstance(call.parsed_arguments, dict) else {}
    found: list[str] = []
    if call.name in _FILE_TOOLS:
        found.append(arguments.get("path"))  # type: ignore[arg-type]
        for entry in metadata.get("files") or []:
            if isinstance(entry, dict):
                found.append(entry.get("file"))  # type: ignore[arg-type]
    found.extend(v1.tool_call_paths(call))
    paths: list[str] = []
    for value in found:
        if not isinstance(value, str) or not value:
            continue
        if directory and not Path(value).is_absolute() and not value.startswith("~"):
            value = (Path(directory) / value).as_posix()
        if value not in paths:
            paths.append(value)
    return paths


def match_change_attribution(
    change_rows: list[dict[str, Any]],
    observed_sessions: list[ObservedSession],
    *,
    should_stop: Callable[[], bool] | None = None,
) -> list[ChangeAttribution]:
    """The OpenCode 1 scoring over the 2.x file-tool shapes."""
    return v1.match_change_attribution(
        change_rows,
        observed_sessions,
        should_stop=should_stop,
        call_paths=lambda session, call: tool_call_paths(call, session.cwd),
    )
