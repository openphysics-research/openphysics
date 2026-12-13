"""Reconstructing OpenCode 1 sessions, their stat, and attributing changes.

The OpenCode 1 reader turns `session` / `message` / `part` rows into
`ObservedSession`s read from the database in place: each admitted session is a
database source whose stat is its `event_sequence` cursor and `time_updated`,
and a session whose stat moved is read whole. These tests
hold the shapes the parse must recover, the stat that decides when it runs,
and the grown-equals-whole property.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openphysics.providers.base import trim_held_session
from openphysics.providers.opencode import transcripts
from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode.transcripts import (
    discover_transcripts,
    match_change_attribution,
    parse_transcript,
    reset_change_gate,
    tool_call_paths,
    transcript_export_dir,
    transcript_source_stat,
    transcript_source_stats,
)

from opencode_fixture import (
    APPLY_PATCH_SESSION,
    BACKGROUND_CHILD,
    BACKGROUND_PARENT,
    CHILD_ALPHA,
    CHILD_BETA,
    EDIT_SESSION,
    MAIN_CHILD,
    MAIN_PARENT,
    REMINDER_SESSION,
    TWO_CHILD_PARENT,
    WRITE_SESSION,
    bump_event_sequence,
    insert_tool_call,
    open_wal_writer,
    stage_project,
)
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.transcripts import TranscriptWatcher


def _observe(tmp_path: Path) -> tuple[Path, Path, dict[str, object]]:
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    sessions = {source.session_id: _admitted(source, database) for source in discovery.sources}
    return project_root, database, sessions


def _admitted(source, database: Path):
    """A discovered source parsed from the database and admitted the way the
    watcher admits it: the parse itself is unclassified."""
    session = parse_transcript(source.path, provider_name="opencode", database=database)
    session.project_root = source.project_root
    session.membership_status = source.membership_status
    session.membership_reason = source.membership_reason
    return session


def _calls(session, name: str):
    return [call for call in session.all_tool_calls() if call.name == name]


# --- session shape ---------------------------------------------------------


def test_a_parent_session_reads_back_with_its_identity_and_turn(tmp_path: Path) -> None:
    project_root, _, sessions = _observe(tmp_path)
    session = sessions[MAIN_PARENT]

    assert session.provider == "opencode"
    assert session.session_id == MAIN_PARENT
    assert session.transcript_source_id == MAIN_PARENT
    assert session.session_kind == "main"
    assert session.parent_session_id is None
    assert session.model == "example/fixture-model-a"
    assert session.membership_status == "member"
    assert session.project_root == project_root
    assert session.initial_cwd == str(project_root)
    assert session.initial_metadata_seen is True
    assert session.display_name == "OpenPhysics probe task execution"
    assert session.started_at is not None and session.updated_at is not None
    assert session.started_at <= session.updated_at
    assert len(session.turns) == 1
    turn = session.turns[0]
    assert turn.status == "completed"
    assert turn.started_at is not None
    assert [message.role for message in turn.messages][0] == "user"


def test_a_child_session_is_a_subagent_and_carries_its_own_identity(
    tmp_path: Path,
) -> None:
    """OpenCode gives a subagent its own session, so the Layer-1 stamp the tool
    call carries is the session's own id — which is what
    `attribution_identity()` must return for the assumption check to line up."""
    _, _, sessions = _observe(tmp_path)
    child = sessions[MAIN_CHILD]

    assert child.session_kind == "subagent"
    assert child.parent_session_id == MAIN_PARENT
    assert child.subagent_id is None
    assert child.attribution_identity() == MAIN_CHILD
    assert child.role_attribution == "x"
    assert child.role_attribution_confidence == "certain"

    brief = _calls(child, "openphysics_get_brief")[0]
    assert brief.parsed_arguments["subagent_session_id"] == MAIN_CHILD
    assert brief.timestamp is not None
    assert brief.turn_id == child.turns[0].turn_id
    assert brief.output and "get_brief received" in brief.output
    assert brief.is_error is False


def test_a_main_session_claims_no_role(tmp_path: Path) -> None:
    """`session.agent` on a parentless session is the composed persona
    (`openphysics-main`), not a staffed role set."""
    _, _, sessions = _observe(tmp_path)

    assert sessions[MAIN_PARENT].role_attribution is None


def test_an_aborted_child_reads_as_an_aborted_turn(tmp_path: Path) -> None:
    """`opencode run` exits at parent idle and aborts a still-running background
    child, which lands as `MessageAbortedError` on the child's last message."""
    _, _, sessions = _observe(tmp_path)

    assert [turn.status for turn in sessions[BACKGROUND_CHILD].turns] == ["aborted"]


def test_a_failed_call_keeps_its_error_text_as_the_result(tmp_path: Path) -> None:
    """A denied, refused, or timed-out call has no `output` at all — its `error`
    string is the whole result."""
    project_root, database = stage_project(tmp_path)
    insert_tool_call(
        database,
        MAIN_PARENT,
        message_id="msg_error_probe",
        part_id="prt_error_probe",
        tool="openphysics_comm_get_brief",
        call_id="call_error_probe",
        arguments={"role": "probe"},
        started_at_ms=1788323886000,
    )
    connection = sqlite3.connect(database)
    try:
        row = connection.execute(
            "SELECT data FROM part WHERE id = ?", ("prt_error_probe",)
        ).fetchone()[0]
        payload = json.loads(row)
        payload["state"] = {
            "status": "error",
            "input": {"role": "probe"},
            "error": "MCP error -32001: Request timed out",
            "time": {"start": 1788323886000, "end": 1788323889000},
        }
        connection.execute(
            "UPDATE part SET data = ? WHERE id = ?",
            (json.dumps(payload), "prt_error_probe"),
        )
        connection.commit()
    finally:
        connection.close()

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    session = _admitted(
        next(s for s in discovery.sources if s.session_id == MAIN_PARENT), database
    )
    call = _calls(session, "openphysics_comm_get_brief")[0]

    assert call.is_error is True
    assert call.output == "MCP error -32001: Request timed out"


def test_an_injected_part_is_kept_out_of_the_user_text(tmp_path: Path) -> None:
    """OpenPhysics's own read reminder is pushed onto the user message's parts
    and persisted with `synthetic: true`. Folding it into the message text would
    make OpenPhysics's words read as the user's."""
    _, _, sessions = _observe(tmp_path)
    messages = sessions[REMINDER_SESSION].turns[0].messages

    injected = [message for message in messages if message.phase == "synthetic"]
    assert [message.text for message in injected] == ["PROBE_REMINDER_PUSHED_7Q2X"]
    assert injected[0].role == "user"
    typed = [
        message
        for message in messages
        if message.role == "user" and message.phase is None
    ]
    assert typed and "PROBE_REMINDER_PUSHED_7Q2X" not in typed[0].text


def test_turns_group_by_the_user_message_that_opened_them(tmp_path: Path) -> None:
    """Every assistant message names its user message as `parentID`, so a second
    user turn opens a second `ObservedTurn` rather than extending the first."""
    project_root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "msg_second_user",
                MAIN_PARENT,
                1788323890000,
                1788323890000,
                json.dumps({"role": "user", "time": {"created": 1788323890000}}),
            ),
        )
        connection.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "msg_second_assistant",
                MAIN_PARENT,
                1788323891000,
                1788323891000,
                json.dumps(
                    {
                        "role": "assistant",
                        "parentID": "msg_second_user",
                        "time": {"created": 1788323891000, "completed": 1788323892000},
                    }
                ),
            ),
        )
        connection.execute(
            "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "prt_second_user",
                "msg_second_user",
                MAIN_PARENT,
                1788323890000,
                1788323890000,
                json.dumps({"type": "text", "text": "and again"}),
            ),
        )
        connection.commit()
    finally:
        connection.close()

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    session = _admitted(
        next(s for s in discovery.sources if s.session_id == MAIN_PARENT), database
    )

    assert len(session.turns) == 2
    assert session.turns[1].turn_id == "msg_second_user"
    assert [message.text for message in session.turns[1].messages] == ["and again"]
    assert session.turns[1].status == "completed"


# --- delegation ------------------------------------------------------------


def test_a_task_call_reports_the_child_session_it_spawned(tmp_path: Path) -> None:
    _, _, sessions = _observe(tmp_path)
    events = sessions[MAIN_PARENT].delegation_events

    assert len(events) == 1
    event = events[0]
    assert event.provider == "opencode"
    assert event.parent_session_id == MAIN_PARENT
    assert event.child_session_id == MAIN_CHILD
    assert event.provider_action == "task"
    assert event.inferred_roles == ["x"]
    assert event.confidence == "certain"
    assert event.requested_model == "example/fixture-model-a"
    assert event.prompt_hash
    assert event.spawn_at is not None
    assert event.delegation_event_id.startswith(f"{MAIN_PARENT}:{MAIN_CHILD}:")


def test_two_children_dispatched_in_one_step_are_two_events(tmp_path: Path) -> None:
    """OpenCode runs `task` calls issued in one assistant step concurrently, with
    no experimental flag — the reason the adapter declares parallel dispatch."""
    _, _, sessions = _observe(tmp_path)
    events = sessions[TWO_CHILD_PARENT].delegation_events

    assert {event.child_session_id for event in events} == {CHILD_ALPHA, CHILD_BETA}
    assert {event.delegation_event_id for event in events} == {
        event.delegation_event_id for event in events
    }
    assert len({event.delegation_event_id for event in events}) == 2


def test_a_background_dispatch_is_reported_as_one(tmp_path: Path) -> None:
    """`metadata.background` on the RESULT is the discriminator: a nominally
    foreground call is promoted to background when the child outlives the race,
    and only the result says so."""
    _, _, sessions = _observe(tmp_path)
    event = sessions[BACKGROUND_PARENT].delegation_events[0]

    assert event.child_session_id == BACKGROUND_CHILD
    assert "background" in (event.evidence_note or "")

    call = _calls(sessions[BACKGROUND_PARENT], "task")[0]
    assert call.result_metadata["background"] is True
    assert call.result_metadata["jobId"] == BACKGROUND_CHILD


# --- both log_write arms ---------------------------------------------------


def test_apply_patch_reports_its_paths_from_the_result(tmp_path: Path) -> None:
    """`apply_patch` takes only the patch text, so the paths exist nowhere but
    the result metadata — in both absolute and repo-relative form."""
    project_root, _, sessions = _observe(tmp_path)
    call = _calls(sessions[APPLY_PATCH_SESSION], "apply_patch")[0]

    assert "patchText" in call.parsed_arguments
    assert "filePath" not in call.parsed_arguments
    assert tool_call_paths(call) == [
        str(project_root / "src" / "seed.txt"),
        "src/seed.txt",
    ]


@pytest.mark.parametrize(
    ("session_key", "tool", "relative"),
    [(EDIT_SESSION, "edit", "src/seed.txt"), (WRITE_SESSION, "write", "src/created.txt")],
)
def test_write_and_edit_report_their_path_from_the_arguments(
    tmp_path: Path, session_key: str, tool: str, relative: str
) -> None:
    project_root, _, sessions = _observe(tmp_path)
    call = _calls(sessions[session_key], tool)[0]

    assert call.parsed_arguments["filePath"] == str(project_root / relative)
    assert tool_call_paths(call) == [str(project_root / relative)]


def test_a_tool_that_touches_no_file_reports_no_paths(tmp_path: Path) -> None:
    _, _, sessions = _observe(tmp_path)

    assert tool_call_paths(_calls(sessions[MAIN_PARENT], "task")[0]) == []


# --- the cursor ------------------------------------------------------------


def _stats(sources) -> dict[str, tuple[int, int, int, int]]:
    """Each source's stat as the adapter answers it, by session id."""
    found = transcript_source_stats(list(sources))
    return {
        source.session_id: (
            found[str(source.path)].st_size,
            found[str(source.path)].st_mtime_ns,
            found[str(source.path)].st_dev,
            found[str(source.path)].st_ino,
        )
        for source in sources
    }


def test_discovery_hands_back_database_sources_and_writes_nothing(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert discovery.sources
    for source in discovery.sources:
        assert source.kind == "database"
        assert source.database == database
        assert source.path == transcript_export_dir(project_root) / f"{source.session_id}.json"
        assert source.source_id == source.session_id
    assert not transcript_export_dir(project_root).exists()


def test_an_unchanged_session_keeps_its_stat(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)
    first = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    before = _stats(first.sources)

    reset_change_gate()
    second = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert {source.session_id for source in second.sources} == set(before)
    assert _stats(second.sources) == before


def test_the_cursor_survives_a_restart(tmp_path: Path) -> None:
    """A restarted discovery — nothing held in memory — reports the same
    stat for every session and writes nothing, so the watcher's persisted
    cursor still matches."""
    project_root, database = stage_project(tmp_path)
    first = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    before = _stats(first.sources)
    assert before[MAIN_PARENT][0] == 27

    reset_change_gate()
    second = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert _stats(second.sources) == before
    assert not transcript_export_dir(project_root).exists()


def test_a_moved_cursor_moves_exactly_that_sessions_stat(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)
    first = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    before = _stats(first.sources)

    bump_event_sequence(database, MAIN_PARENT, 4242)
    after = _stats(first.sources)

    assert [session_id for session_id in before if before[session_id] != after[session_id]] == [
        MAIN_PARENT
    ]
    assert after[MAIN_PARENT][0] == 4242


def test_a_sources_identity_is_the_database_file(tmp_path: Path) -> None:
    """Device and inode are the database's, so a replaced database is an
    identity change and a session gaining rows is not."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    identity = (database.stat().st_dev, database.stat().st_ino)

    bump_event_sequence(database, MAIN_PARENT, 99)

    assert {stat[2:] for stat in _stats(discovery.sources).values()} == {identity}


def test_a_write_that_stays_in_the_wal_is_still_noticed(tmp_path: Path, monkeypatch) -> None:
    """Phase 0's correction to the stat gate: the main `.db` file's mtime moves
    only on checkpoint, so a gate that watched it would call a whole live turn
    quiet. The `-wal` sidecar moves on every write."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    database_stat = database.stat()
    opened: list[Path] = []
    original = transcripts._connect

    def counting(path):
        opened.append(path)
        return original(path)

    writer = open_wal_writer(database)
    try:
        writer.execute(
            "UPDATE event_sequence SET seq = 5150 WHERE aggregate_id = ?", (MAIN_PARENT,)
        )
        writer.commit()
        assert database.stat().st_mtime_ns == database_stat.st_mtime_ns
        assert database.stat().st_size == database_stat.st_size
        assert (database.parent / f"{database.name}-wal").exists()

        monkeypatch.setattr(transcripts, "_connect", counting)
        discover_transcripts(
            provider_name="opencode", database=database, project_root=project_root
        )
        stats = _stats(discovery.sources)
    finally:
        writer.close()

    assert opened, "the gate stayed shut over a write that only reached the -wal"
    assert stats[MAIN_PARENT][0] == 5150


def test_a_commit_landing_during_the_pass_is_read_by_the_next(
    tmp_path: Path, monkeypatch
) -> None:
    """The gate compares the signature taken before the read. A commit that
    lands while the pass is still running — after the rows were read, before
    the pass ends — is absent from this pass, and has to open the gate once
    more rather than be folded into a signature taken afterwards."""
    project_root, database = stage_project(tmp_path)
    discover = lambda: discover_transcripts(  # noqa: E731
        provider_name="opencode", database=database, project_root=project_root
    )
    assert MAIN_CHILD in {source.session_id for source in discover().sources}

    writer = open_wal_writer(database)
    try:
        original = transcripts._classify_legacy

        def classify_then_commit(*args, **kwargs):
            result = original(*args, **kwargs)
            # The running OpenCode process commits between the read and the
            # end of the pass: the child moves to the sibling clone.
            writer.execute(
                "UPDATE session SET directory = ?, parent_id = NULL WHERE id = ?",
                (str(project_root.parent / "cloneA"), MAIN_CHILD),
            )
            writer.commit()
            return result

        writer.execute("UPDATE event_sequence SET seq = 6000 WHERE aggregate_id = ?", (MAIN_PARENT,))
        writer.commit()
        monkeypatch.setattr(transcripts, "_classify_legacy", classify_then_commit)
        during = discover()
        monkeypatch.setattr(transcripts, "_classify_legacy", original)
        assert MAIN_CHILD in {source.session_id for source in during.sources}

        after = discover()
    finally:
        writer.close()
    assert MAIN_CHILD not in {source.session_id for source in after.sources}


def test_the_change_gate_skips_the_database_entirely(tmp_path: Path, monkeypatch) -> None:
    """A quiet database is not opened at all on the next pass."""
    project_root, database = stage_project(tmp_path)
    first = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    def _refuse(*args, **kwargs):
        raise AssertionError("the reader opened the database behind a quiet stat gate")

    monkeypatch.setattr(transcripts, "_connect", _refuse)
    second = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert [source.session_id for source in second.sources] == [
        source.session_id for source in first.sources
    ]
    assert [(source.kind, source.database) for source in second.sources] == [
        (source.kind, source.database) for source in first.sources
    ]
    assert second.complete == first.complete
    # A cached pass hands back fresh objects: the watcher mutates the list it is
    # given, and the cache must not remember that.
    second.sources.clear()
    third = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    assert len(third.sources) == len(first.sources)


def test_a_database_that_also_holds_session_v2_is_never_authoritative(tmp_path: Path) -> None:
    """A 2.x install that once opened this data directory left sessions in
    tables this reader does not read: the pass says so and is incomplete, so
    nothing stored is erased on its word."""
    project_root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE session_v2 (id text PRIMARY KEY, directory text)")
        connection.commit()
    finally:
        connection.close()

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert MAIN_PARENT in {source.session_id for source in discovery.sources}
    assert discovery.complete is False
    assert "session_v2_present" in {row.membership_reason for row in discovery.classifications}


# --- the session parsed from the database ----------------------------------


def _grown_and_whole(database: Path, session_id: str, *, upto: int, previous, offset, continuations):
    grown, offset, _ = transcripts.parse_transcript_incrementally(
        Path(f"{session_id}.json"),
        provider_name="opencode",
        database=database,
        previous_session=previous,
        offset=offset,
        upto=upto,
        continuations=continuations,
    )
    whole = parse_transcript(Path(f"{session_id}.json"), provider_name="opencode", database=database)
    return grown, offset, whole


def _shape(session) -> list:
    return [
        (
            turn.turn_id,
            turn.status,
            turn.started_at,
            turn.completed_at,
            [(m.role, m.text, m.phase) for m in turn.messages],
            [(c.call_id, c.name, c.arguments, c.output, c.result_metadata) for c in turn.tool_calls],
        )
        for turn in session.turns
    ] + [(e.delegation_event_id, e.child_session_id) for e in session.delegation_events]


def test_a_session_grown_message_by_message_equals_the_session_parsed_whole(
    tmp_path: Path,
) -> None:
    """Every read of a changed session reads it whole, so the session grown
    change by change is the session parsed whole — including when a running
    turn's message is rewritten in place."""
    project_root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    messages = [dict(row) for row in connection.execute(
        "SELECT * FROM message WHERE session_id = ? ORDER BY time_created, id", (TWO_CHILD_PARENT,)
    )]
    parts = [dict(row) for row in connection.execute(
        "SELECT * FROM part WHERE session_id = ? ORDER BY message_id, id", (TWO_CHILD_PARENT,)
    )]
    connection.execute("DELETE FROM part WHERE session_id = ?", (TWO_CHILD_PARENT,))
    connection.execute("DELETE FROM message WHERE session_id = ?", (TWO_CHILD_PARENT,))
    connection.commit()
    assert len(messages) > 2

    previous, offset, continuations = None, 0, {}
    try:
        for index, message in enumerate(messages, start=1):
            data = json.loads(message["data"])
            # The message first lands still running, then is rewritten in
            # place with its completion — the shape a live turn has.
            running = dict(data, time={"created": data.get("time", {}).get("created")})
            connection.execute(
                "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?)",
                (message["id"], TWO_CHILD_PARENT, message["time_created"], message["time_updated"], json.dumps(running)),
            )
            connection.commit()
            previous, offset, whole = _grown_and_whole(
                database, TWO_CHILD_PARENT, upto=2 * index - 1, previous=previous,
                offset=offset, continuations=continuations,
            )
            assert _shape(previous) == _shape(whole)

            connection.execute("UPDATE message SET data = ? WHERE id = ?", (message["data"], message["id"]))
            for part in parts:
                if part["message_id"] == message["id"]:
                    connection.execute(
                        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (part["id"], part["message_id"], part["session_id"], part["time_created"],
                         part["time_updated"], part["data"]),
                    )
            connection.commit()
            previous, offset, whole = _grown_and_whole(
                database, TWO_CHILD_PARENT, upto=2 * index, previous=previous,
                offset=offset, continuations=continuations,
            )
            assert _shape(previous) == _shape(whole)
    finally:
        connection.close()
    assert [turn.status for turn in previous.turns] == ["completed"]
    assert len(previous.delegation_events) == 2


_QUEUED = "ses_queued_prompt_session"


def _queued_session(database: Path, project_root: Path) -> sqlite3.Connection:
    """A two-turn OpenCode 1 session, staged empty: its session row only."""
    connection = sqlite3.connect(database)
    row = connection.execute(
        "SELECT project_id, slug, version, time_created, time_updated FROM session WHERE id = ?",
        (MAIN_PARENT,),
    ).fetchone()
    connection.execute(
        "INSERT INTO session (id, project_id, slug, directory, title, version, time_created, time_updated) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (_QUEUED, row[0], "queued", str(project_root), "Queued prompt", row[2], 1000, 1000),
    )
    connection.commit()
    return connection


def _message(connection, message_id: str, created: int, data: dict, *, update: bool = False) -> None:
    if update:
        connection.execute(
            "UPDATE message SET data = ?, time_updated = ? WHERE id = ?",
            (json.dumps(data), created, message_id),
        )
    else:
        connection.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?)",
            (message_id, _QUEUED, created, created, json.dumps(data)),
        )
    connection.commit()


def _part(connection, part_id: str, message_id: str, created: int, data: dict, *, update: bool = False) -> None:
    if update:
        connection.execute("UPDATE part SET data = ? WHERE id = ?", (json.dumps(data), part_id))
    else:
        connection.execute(
            "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?, ?)",
            (part_id, message_id, _QUEUED, created, created, json.dumps(data)),
        )
    connection.commit()


def _queued_steps(connection) -> list:
    """User A; A1 running with a pending tool call; user B queued while A1
    still runs; A1 rewritten in place (its call completes, a text part lands);
    then B's assistant — the shape of a prompt sent while a step streams."""
    running_call = {"type": "tool", "tool": "openphysics_workflow_get_status", "callID": "call_a1",
                    "state": {"status": "running", "input": {}, "time": {"start": 1002}}}
    done_call = {"type": "tool", "tool": "openphysics_workflow_get_status", "callID": "call_a1",
                 "state": {"status": "completed", "input": {}, "output": "done",
                           "time": {"start": 1002, "end": 1600}}}
    return [
        lambda: _message(connection, "m1", 1000, {"role": "user", "time": {"created": 1000}})
        or _part(connection, "p1", "m1", 1000, {"type": "text", "text": "first"}),
        lambda: _message(connection, "m2", 1001, {"role": "assistant", "parentID": "m1", "time": {"created": 1001}})
        or _part(connection, "p2", "m2", 1002, running_call),
        lambda: _message(connection, "m3", 1500, {"role": "user", "time": {"created": 1500}})
        or _part(connection, "p3", "m3", 1500, {"type": "text", "text": "queued"}),
        lambda: _message(connection, "m2", 1650, {"role": "assistant", "parentID": "m1",
                                                  "time": {"created": 1001, "completed": 1650}}, update=True)
        or _part(connection, "p2", "m2", 1002, done_call, update=True)
        or _part(connection, "p2b", "m2", 1640, {"type": "text", "text": "final answer 1"}),
        lambda: _message(connection, "m4", 1501, {"role": "assistant", "parentID": "m3",
                                                  "time": {"created": 1501, "completed": 1790}})
        or _part(connection, "p4", "m4", 1789, {"type": "text", "text": "final answer 2"}),
        lambda: _message(connection, "m5", 1800, {"role": "user", "time": {"created": 1800}})
        or _part(connection, "p5", "m5", 1800, {"type": "text", "text": "third"}),
    ]


def test_a_queued_prompt_does_not_freeze_the_turn_still_running(tmp_path: Path) -> None:
    """A running step's in-place rewrite after the next turn's first message
    exists still reaches the grown session."""
    project_root, database = stage_project(tmp_path)
    connection = _queued_session(database, project_root)
    previous, offset, continuations = None, 0, {}
    try:
        for upto, step in enumerate(_queued_steps(connection), start=1):
            step()
            previous, offset, whole = _grown_and_whole(
                database, _QUEUED, upto=upto, previous=previous, offset=offset,
                continuations=continuations,
            )
            assert _shape(previous) == _shape(whole), upto
    finally:
        connection.close()
    first, second, third = previous.turns
    assert (first.status, [m.text for m in first.messages]) == ("completed", ["first", "final answer 1"])
    assert first.tool_calls[0].output == "done"
    assert second.status == "completed"


def _turn(connection, number: int, created: int, *, calls: tuple[str, ...] = ()) -> None:
    """One settled turn: user message `u<n>`, assistant message `a<n>`
    answering it, the assistant's tool parts (one per call id) and its text."""
    _message(connection, f"u{number}", created, {"role": "user", "time": {"created": created}})
    _part(connection, f"pu{number}", f"u{number}", created, {"type": "text", "text": f"prompt {number}"})
    answered = created + 100
    _message(
        connection,
        f"a{number}",
        answered,
        {"role": "assistant", "parentID": f"u{number}", "time": {"created": answered, "completed": answered + 1}},
    )
    for index, call_id in enumerate(calls):
        _part(
            connection,
            f"pa{number}_{index}",
            f"a{number}",
            answered,
            {"type": "tool", "tool": "openphysics_graph_store_node", "callID": call_id,
             "state": {"status": "completed", "input": {"label": call_id}, "output": "ok",
                       "time": {"start": answered + index, "end": answered + index + 1}}},
        )
    _part(connection, f"pa{number}_text", f"a{number}", answered, {"type": "text", "text": f"answer {number}"})


def _cursor(connection, seq: int, updated: int) -> None:
    """The session's event cursor and `time_updated`: its stat."""
    connection.execute(
        "INSERT INTO event_sequence (aggregate_id, seq) VALUES (?, ?) "
        "ON CONFLICT(aggregate_id) DO UPDATE SET seq = excluded.seq",
        (_QUEUED, seq),
    )
    connection.execute("UPDATE session SET time_updated = ? WHERE id = ?", (updated, _QUEUED))
    connection.commit()


def _cleanup(connection, *, from_ms: int) -> None:
    """OpenCode 1's `revert.ts` cleanup when the next prompt arrives: the
    messages from the boundary on are removed, with their parts."""
    connection.execute("DELETE FROM part WHERE session_id = ? AND time_created >= ?", (_QUEUED, from_ms))
    connection.execute("DELETE FROM message WHERE session_id = ? AND time_created >= ?", (_QUEUED, from_ms))
    connection.commit()


def test_an_undo_and_a_replacement_prompt_read_through_the_watcher(tmp_path: Path) -> None:
    """The review's replay: three turns observed; an undo of the last two,
    applied when the replacement prompt arrives; the watcher's session is the
    one the database now holds."""
    project_root, database = stage_project(tmp_path)
    connection = _queued_session(database, project_root)
    try:
        for number, created in ((1, 1000), (2, 2000), (3, 3000)):
            _turn(connection, number, created)
        _cursor(connection, 100, 4000)
        adapter = OpenCodeAdapter(
            opencode_paths=OpenCodePaths(
                home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database
            ),
            probe_database=False,
        )
        watcher = TranscriptWatcher(adapter, project_root)
        [first] = [session for session in watcher.observe_sessions() if session.session_id == _QUEUED]
        assert [turn.turn_id for turn in first.turns] == ["u1", "u2", "u3"]

        _cleanup(connection, from_ms=2000)
        _turn(connection, 4, 4000)
        _cursor(connection, 200, 5000)
        reset_change_gate()
        [grown] = [session for session in watcher.observe_sessions() if session.session_id == _QUEUED]
    finally:
        connection.close()

    whole = parse_transcript(Path(f"{_QUEUED}.json"), provider_name="opencode", database=database)
    assert [turn.turn_id for turn in grown.turns] == ["u1", "u4"]
    # The watcher holds its sessions trimmed to what their readers read.
    assert _shape(grown) == _shape(trim_held_session(whole))


def test_a_part_level_undo_takes_the_calls_of_a_message_it_keeps(tmp_path: Path) -> None:
    """A `partID` undo keeps its boundary message and deletes that message's
    parts from the boundary part on, and every later message: a turn an
    earlier read saw settled loses a tool call."""
    project_root, database = stage_project(tmp_path)
    connection = _queued_session(database, project_root)
    previous, offset, continuations = None, 0, {}
    try:
        _turn(connection, 1, 1000, calls=("call_a", "call_b"))
        _turn(connection, 2, 2000, calls=("call_c",))
        _cursor(connection, 10, 3000)
        previous, offset, whole = _grown_and_whole(
            database, _QUEUED, upto=10, previous=previous, offset=offset, continuations=continuations
        )
        assert [call.call_id for call in previous.all_tool_calls()] == ["call_a", "call_b", "call_c"]

        connection.execute(
            "DELETE FROM part WHERE message_id = 'a1' AND id >= 'pa1_1'"
        )
        _cleanup(connection, from_ms=2000)
        _message(connection, "u3", 3000, {"role": "user", "time": {"created": 3000}})
        _cursor(connection, 14, 3001)
        grown, offset, whole = _grown_and_whole(
            database, _QUEUED, upto=14, previous=previous, offset=offset, continuations=continuations
        )
    finally:
        connection.close()

    assert _shape(grown) == _shape(whole)
    assert [call.call_id for call in grown.all_tool_calls()] == ["call_a"]
    assert [turn.turn_id for turn in grown.turns] == ["u1", "u3"]


@pytest.mark.parametrize("whole", [False, True], ids=["incremental", "whole"])
def test_the_messages_and_their_parts_are_read_from_one_snapshot(
    tmp_path: Path, monkeypatch, whole: bool
) -> None:
    """An undo's cleanup committed between the read of the messages and the
    read of their parts is not half-seen: the read is the session as it stood
    before the cleanup, and the next read finds the cleanup."""
    project_root, database = stage_project(tmp_path)
    journal = sqlite3.connect(database)
    try:
        assert journal.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    finally:
        journal.close()
    connection = _queued_session(database, project_root)
    try:
        for number, created in ((1, 1000), (2, 2000), (3, 3000)):
            _turn(connection, number, created, calls=(f"call_{number}",))
        _cursor(connection, 100, 4000)
        before = parse_transcript(Path(f"{_QUEUED}.json"), provider_name="opencode", database=database)
        original = transcripts._rows
        cleaned: list[str] = []

        def cleanup_before_the_parts(conn, sql, params=()):
            if "FROM part" in sql and not cleaned:
                cleaned.append(sql)
                _cleanup(connection, from_ms=2000)
            return original(conn, sql, params)

        def read():
            if whole:
                return parse_transcript(Path(f"{_QUEUED}.json"), provider_name="opencode", database=database)
            session, _, _ = transcripts.parse_transcript_incrementally(
                Path(f"{_QUEUED}.json"), provider_name="opencode", database=database,
                previous_session=None, offset=0, upto=100, continuations={},
            )
            return session

        monkeypatch.setattr(transcripts, "_rows", cleanup_before_the_parts)
        during = read()
        monkeypatch.setattr(transcripts, "_rows", original)
        after = read()
    finally:
        connection.close()

    assert len(cleaned) == 1
    assert _shape(during) == _shape(before)
    assert [call.call_id for call in during.all_tool_calls()] == ["call_1", "call_2", "call_3"]
    assert [turn.turn_id for turn in after.turns] == ["u1"]


def test_a_parse_without_its_continuation_reads_the_session_whole(tmp_path: Path) -> None:
    """A previous session the reader holds no continuation for — another
    process's, or one from before a restart — is never spliced onto."""
    _, database = stage_project(tmp_path)
    stale = parse_transcript(MAIN_PARENT, provider_name="opencode", database=database)
    stale.turns.clear()

    grown, offset, _ = transcripts.parse_transcript_incrementally(
        Path(f"{MAIN_PARENT}.json"),
        provider_name="opencode",
        database=database,
        previous_session=stale,
        offset=27,
        upto=27,
        continuations={},
    )

    assert offset == 27
    assert len(grown.turns) == 1


def test_parsing_an_unknown_session_raises(tmp_path: Path) -> None:
    _, database = stage_project(tmp_path)

    with pytest.raises(FileNotFoundError):
        parse_transcript("ses_not_in_this_database", provider_name="opencode", database=database)


def test_parsing_without_a_database_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_transcript(
            tmp_path / "gone.json", provider_name="opencode", database=None
        )


# --- change attribution ----------------------------------------------------


def test_a_label_shared_with_an_mcp_call_attributes_the_row(tmp_path: Path) -> None:
    """The wire name carries a single separator, so the candidate filter and
    `matches_tool_id` both have to know OpenCode's form."""
    project_root, database = stage_project(tmp_path)
    insert_tool_call(
        database,
        MAIN_CHILD,
        message_id="msg_report",
        part_id="prt_report",
        tool="openphysics_comm_write_report",
        call_id="call_report",
        arguments={
            "brief_id": "b1",
            "label": "NODE_ALPHA",
            "subagent_session_id": MAIN_CHILD,
        },
        output="ok",
        started_at_ms=1788323883000,
    )
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    sessions = [
        _admitted(source, database) for source in discovery.sources
    ]

    [attribution] = match_change_attribution(
        [
            {
                "id": "c1",
                "node_label_snapshot": "NODE_ALPHA",
                "created_at": "2026-09-02T04:38:03Z",
            }
        ],
        sessions,
    )

    assert attribution.status == "certain"
    assert attribution.session_id == MAIN_CHILD
    assert attribution.tool_call_id == "call_report"
    assert attribution.matched_labels == ["NODE_ALPHA"]
    call = next(
        call
        for session in sessions
        for call in session.all_tool_calls()
        if call.call_id == "call_report"
    )
    assert call.matches_tool_id("comm.write_report")


def _session_with_call(
    tmp_path: Path, *, tool: str, call_id: str, started_at_ms: int
) -> list:
    """The captured sessions plus one synthesized OpenPhysics call naming
    NODE_ALPHA."""
    project_root, database = stage_project(tmp_path)
    insert_tool_call(
        database,
        MAIN_CHILD,
        message_id=f"msg_{call_id}",
        part_id=f"prt_{call_id}",
        tool=tool,
        call_id=call_id,
        arguments={"label": "NODE_ALPHA", "subagent_session_id": MAIN_CHILD},
        output="ok",
        started_at_ms=started_at_ms,
    )
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    return [
        _admitted(source, database) for source in discovery.sources
    ]


def test_a_read_naming_the_label_is_not_a_candidate(tmp_path: Path) -> None:
    """A read cannot have produced a `change_log` row, so it must not be scored
    against one — on OpenCode's wire form as on the other two."""
    sessions = _session_with_call(
        tmp_path,
        tool="openphysics_graph_get_prenode",
        call_id="call_read",
        started_at_ms=1788323883000,
    )

    [attribution] = match_change_attribution(
        [
            {
                "id": "c1",
                "node_label_snapshot": "NODE_ALPHA",
                "created_at": "2026-09-02T04:38:03Z",
            }
        ],
        sessions,
    )

    assert attribution.status == "unattributed"
    assert attribution.session_id is None


@pytest.mark.parametrize(
    ("created_at", "expected"),
    [
        # Fifty minutes out: still this write's row.
        ("2026-09-02T05:28:03Z", {"certain", "probable"}),
        # Two hours out: no write in range, so the row stays unattributed.
        ("2026-09-02T06:38:03Z", {"unattributed"}),
    ],
)
def test_a_write_candidate_is_bounded_in_time(
    tmp_path: Path, created_at: str, expected: set[str]
) -> None:
    sessions = _session_with_call(
        tmp_path,
        tool="openphysics_comm_write_report",
        call_id="call_report",
        started_at_ms=1788323883000,
    )

    [attribution] = match_change_attribution(
        [{"id": "c1", "node_label_snapshot": "NODE_ALPHA", "created_at": created_at}],
        sessions,
    )

    assert attribution.status in expected


@pytest.mark.parametrize(
    ("session_key", "tool", "when"),
    [
        (APPLY_PATCH_SESSION, "apply_patch", "2026-09-02T04:44:16Z"),
        (EDIT_SESSION, "edit", "2026-09-02T04:44:34Z"),
    ],
)
def test_a_change_row_naming_a_file_attributes_to_the_write_that_made_it(
    tmp_path: Path, session_key: str, tool: str, when: str
) -> None:
    """Both `log_write` arms: `apply_patch` reports its paths only in the result,
    `edit` only in the arguments, and either must be able to carry a row that
    names the file."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    session = _admitted(
        next(s for s in discovery.sources if s.session_id == session_key), database
    )

    [attribution] = match_change_attribution(
        [{"id": "c1", "new_value": "src/seed.txt", "created_at": when}], [session]
    )

    assert attribution.status in {"certain", "probable"}
    assert attribution.session_id == session_key
    assert attribution.tool_call_id == _calls(session, tool)[0].call_id
    assert "src/seed.txt" in attribution.matched_labels


def test_a_row_matching_nothing_stays_unattributed(tmp_path: Path) -> None:
    _, _, sessions = _observe(tmp_path)

    [attribution] = match_change_attribution(
        [
            {
                "id": "c9",
                "node_label_snapshot": "NEVER_SEEN",
                "created_at": "2020-01-01T00:00:00Z",
            }
        ],
        list(sessions.values()),
    )

    assert attribution.status == "unattributed"
    assert attribution.session_id is None
    assert attribution.change_id == "c9"


def test_a_row_with_no_time_and_no_shared_label_is_unattributed(
    tmp_path: Path,
) -> None:
    """Without a timestamp the labels are the whole of the evidence, and the
    field is write calls only: a read naming nothing no longer holds the row at
    `ambiguous`. A row no write call can account for is `unattributed` — the
    same answer Codex gives, since it is the same function."""
    _, _, sessions = _observe(tmp_path)

    [attribution] = match_change_attribution(
        [{"id": "c9", "node_label_snapshot": "NEVER_SEEN"}], list(sessions.values())
    )

    assert attribution.status == "unattributed"
    assert attribution.session_id is None
    assert attribution.turn_id is None and attribution.tool_call_id is None


def test_a_non_member_session_is_never_a_candidate(tmp_path: Path) -> None:
    """The watcher is fail-closed; attribution must not reopen the door."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    session = _admitted(
        next(s for s in discovery.sources if s.session_id == APPLY_PATCH_SESSION), database
    )
    session.membership_status = "foreign"

    [attribution] = match_change_attribution(
        [{"id": "c1", "new_value": "src/seed.txt", "created_at": "2026-09-02T04:44:16Z"}],
        [session],
    )

    assert attribution.status == "unattributed"


def test_change_rows_without_an_id_still_come_back_one_for_one(tmp_path: Path) -> None:
    _, _, sessions = _observe(tmp_path)

    results = match_change_attribution(
        [{"change_id": "c1"}, {"id": "c2"}, {}], list(sessions.values())
    )

    assert [result.change_id for result in results] == ["c1", "c2", ""]


# --- cursor hardening ------------------------------------------------------


def test_a_session_with_no_cursor_row_is_stat_ed_from_its_messages(tmp_path: Path) -> None:
    """A missing `event_sequence` row is no cursor, not an unmoved one: the
    session's message count stands in as its size, so a new message still
    moves the stat and the parse reads it."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    source = next(s for s in discovery.sources if s.session_id == MAIN_PARENT)

    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "DELETE FROM event_sequence WHERE aggregate_id = ?", (MAIN_PARENT,)
        )
        connection.commit()
        count = connection.execute(
            "SELECT count(*) FROM message WHERE session_id = ?", (MAIN_PARENT,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert transcript_source_stat(source).st_size == count

    insert_tool_call(
        database,
        MAIN_PARENT,
        message_id="msg_after_cursor_loss",
        part_id="prt_after_cursor_loss",
        tool="openphysics_workflow_get_status",
        call_id="call_after_cursor_loss",
        arguments={},
        output="arrived without a cursor",
        started_at_ms=1788323899000,
    )

    assert transcript_source_stat(source).st_size == count + 1
    session = _admitted(source, database)
    assert "call_after_cursor_loss" in {call.call_id for call in session.all_tool_calls()}


def test_a_session_row_touched_without_a_new_event_moves_its_stat(
    tmp_path: Path,
) -> None:
    """`session.time_updated` is the stat's mtime, so a session the harness
    touched is re-read even if its `event_sequence` row did not move."""
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    source = next(s for s in discovery.sources if s.session_id == MAIN_PARENT)
    before = transcript_source_stat(source)

    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session SET time_updated = ?, title = ? WHERE id = ?",
            (1788323999999, "Retitled by the harness", MAIN_PARENT),
        )
        connection.commit()
    finally:
        connection.close()

    after = transcript_source_stat(source)
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == 1788323999999 * 1_000_000 != before.st_mtime_ns
    assert _admitted(source, database).display_name == "Retitled by the harness"


def test_a_source_gone_from_the_database_is_file_not_found(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    source = next(s for s in discovery.sources if s.session_id == MAIN_PARENT)
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM session WHERE id = ?", (MAIN_PARENT,))
        connection.commit()
    finally:
        connection.close()

    stats = transcript_source_stats(discovery.sources)

    assert isinstance(stats[str(source.path)], FileNotFoundError)
    assert all(
        not isinstance(stat, OSError)
        for path, stat in stats.items()
        if path != str(source.path)
    )


def test_a_turn_still_running_reports_no_completion(tmp_path: Path) -> None:
    """A step in flight must not borrow the previous step's completion — the
    session may well be the one the daemon is watching right now."""
    project_root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        opening = connection.execute(
            "SELECT id FROM message WHERE session_id = ? ORDER BY time_created, id LIMIT 1",
            (MAIN_PARENT,),
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "msg_still_running",
                MAIN_PARENT,
                1788323895000,
                1788323895000,
                json.dumps(
                    {
                        "role": "assistant",
                        "parentID": opening,
                        "time": {"created": 1788323895000},
                    }
                ),
            ),
        )
        connection.commit()
    finally:
        connection.close()

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    session = _admitted(
        next(s for s in discovery.sources if s.session_id == MAIN_PARENT), database
    )

    [turn] = session.turns
    assert turn.status == "in_progress"
    assert turn.completed_at is None
    assert turn.started_at is not None


def test_an_aborted_turn_still_reports_when_it_stopped(tmp_path: Path) -> None:
    """An aborted step does carry the moment it stopped, so the turn is closed
    at that stamp rather than reading as open-ended."""
    _, _, sessions = _observe(tmp_path)

    [turn] = sessions[BACKGROUND_CHILD].turns
    assert turn.status == "aborted"
    assert turn.completed_at == datetime.fromtimestamp(1788328965.902, tz=UTC)
    assert turn.started_at == datetime.fromtimestamp(1788328964.532, tz=UTC)
