"""The OpenCode 2 session reader, over sessions captured from OpenCode 2.1.2.

OpenCode 2 keeps a session in `session_v2` and its messages in
`session_message`, and migrates OpenCode 1's sessions into those tables the
first time it opens a database. The reader routes each id by table
membership, reads turns out of `seq`-ordered rows, expands Code Mode calls,
derives delegation from child rows, and grows a session by re-reading its open
turn. Every database here is one of `v2-capture.json`'s, cut from a real one.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openphysics.common import stable_hash
from openphysics.providers.base import ToolCallObservation, trim_held_session
from openphysics.providers.opencode import transcripts as v1
from openphysics.providers.opencode.v2 import transcripts
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter
from openphysics.providers.opencode.v2.transcripts import (
    discover_transcripts,
    match_change_attribution,
    observed_session_from_export,
    parse_transcript,
    tool_call_paths,
    transcript_export_dir,
    transcript_source_stat,
    transcript_source_stats,
)
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.transcripts import TranscriptWatcher

from opencode_fixture import (
    MIGRATED_ACK,
    MIGRATED_CHILD,
    MIGRATED_PARENT,
    MIGRATED_STATUS,
    MIGRATION_TURN,
    V2_BACKGROUND_CHILD,
    V2_BACKGROUND_PARENT,
    V2_CHECKOUTS,
    V2_CHILD,
    V2_CODEMODE_SERVER,
    V2_CODEMODE_STUB,
    V2_FORK,
    V2_MOVED_ONCE,
    V2_PARENT,
    V2_SKILL_CHILD,
    V2_SKILL_PARENT,
    V2_WRITE_SESSION,
    load_opencode_v2_fixture,
    stage_v2_project,
    v2_insert,
    v2_rows,
)

pytestmark = pytest.mark.opencode_major(2)


def _discover(project_root: Path, database: Path):
    return discover_transcripts(provider_name="opencode", database=database, project_root=project_root)


def _verdicts(project_root: Path, database: Path) -> dict[str, tuple[str, str]]:
    discovery = _discover(project_root, database)
    return {
        str(source.session_id): (source.membership_status, source.membership_reason)
        for source in [*discovery.sources, *discovery.classifications]
        if source.session_id
    }


def _parse(database: Path, session_id: str, project_root: Path | None = None):
    return parse_transcript(
        session_id, provider_name="opencode", database=database, project_root=project_root
    )


def _shape(session) -> list:
    """Everything a parse reports that persistence and attribution read."""
    return [
        (
            session.session_id,
            session.parent_session_id,
            session.session_kind,
            session.cwd,
            session.initial_cwd,
            list(session.observed_cwds),
            session.role_attribution,
            session.model,
            session.display_name,
        )
    ] + [
        (
            turn.turn_id,
            turn.status,
            turn.started_at,
            turn.completed_at,
            [(m.role, m.text, m.phase, m.timestamp) for m in turn.messages],
            [
                (c.call_id, c.name, c.arguments, c.output, c.is_error, c.timestamp,
                 json.dumps(c.result_metadata, sort_keys=True), c.turn_id)
                for c in turn.tool_calls
            ],
        )
        for turn in session.turns
    ] + [
        (e.delegation_event_id, e.child_session_id, e.confidence, e.provider_action,
         e.prompt_hash, e.evidence_note)
        for e in session.delegation_events
    ]


def _adapter(database: Path, tmp_path: Path) -> OpenCode2Adapter:
    return OpenCode2Adapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database
        )
    )


# --- discovery and membership ----------------------------------------------


def test_native_sessions_are_database_sources_and_nothing_is_written(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")

    discovery = _discover(project_root, database)

    assert {source.session_id for source in discovery.sources} == {
        V2_PARENT, V2_CHILD, V2_WRITE_SESSION, V2_SKILL_PARENT, V2_SKILL_CHILD
    }
    assert discovery.complete is True
    for source in discovery.sources:
        assert source.kind == "database"
        assert source.database == database
        assert source.path == transcript_export_dir(project_root) / f"{source.session_id}.json"
        assert source.initial_cwd == str(project_root)
    child = next(source for source in discovery.sources if source.session_id == V2_CHILD)
    assert child.parent_session_id == V2_PARENT
    assert not transcript_export_dir(project_root).exists()


def test_a_session_moved_out_once_reads_as_outside_the_project(tmp_path: Path) -> None:
    """The current directory decides: a session moved out of the project is
    no longer read. What the project stored from it stays (the service's
    reconciliation tests), so the verdict need not remember the move."""
    project_root, database = stage_v2_project(tmp_path, "serve")

    assert _verdicts(project_root, database)[V2_MOVED_ONCE] == (
        "foreign",
        "session_directory_outside_root",
    )


def test_a_two_move_chain_out_of_the_project_reads_as_outside_it(tmp_path: Path) -> None:
    """p1-fresh → p6-collide → p7-codemode: the session is where the last
    move left it."""
    project_root, database = stage_v2_project(tmp_path, "capture")

    verdicts = _verdicts(project_root, database)

    assert verdicts[V2_BACKGROUND_PARENT] == ("foreign", "session_directory_outside_root")
    # The child decides on its own directory, which never moved.
    assert verdicts[V2_BACKGROUND_CHILD] == ("member", "session_directory_exact")


def test_a_session_moved_into_the_project_is_admitted(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")

    verdicts = _verdicts(project_root, database)

    assert verdicts[V2_BACKGROUND_PARENT] == ("member", "session_directory_exact")
    assert verdicts[V2_BACKGROUND_CHILD] == ("foreign", "session_directory_outside_root")


def test_a_session_never_in_the_project_stays_foreign(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "codemode-stub")

    assert _verdicts(project_root, database)[V2_CODEMODE_STUB] == (
        "foreign",
        "session_directory_outside_root",
    )


def test_a_fork_is_a_main_session_of_its_own(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "serve")
    discovery = _discover(project_root, database)
    fork = next(source for source in discovery.sources if source.session_id == V2_FORK)

    session = _parse(database, V2_FORK)

    assert fork.parent_session_id is None
    assert session.parent_session_id is None
    assert session.session_kind == "main"
    assert session.delegation_events == []


def test_a_fork_origin_yields_no_delegation_to_its_fork(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "serve", checkout="p6-collide")

    assert _parse(database, V2_MOVED_ONCE).delegation_events == []


def test_a_dual_table_session_is_classified_once_from_session_v2(tmp_path: Path) -> None:
    """2.1.2 copied every OpenCode 1 session into its own tables and left the
    old rows: each id is one source, read from `session_v2`."""
    project_root, database = stage_v2_project(tmp_path, "migrated", checkout="proj")

    discovery = _discover(project_root, database)
    ids = [source.session_id for source in [*discovery.sources, *discovery.classifications]]

    assert sorted(ids) == sorted(
        [MIGRATED_PARENT, MIGRATED_CHILD, MIGRATED_ACK, MIGRATED_STATUS, MIGRATION_TURN]
    )
    assert {source.session_id for source in discovery.sources} == {MIGRATED_PARENT, MIGRATED_CHILD}
    session = _parse(database, MIGRATED_PARENT)
    # Read from session_message: the migrated in-turn synthetic row is a
    # message of the user's turn, and the trailing system row is skipped.
    [turn] = session.turns
    assert [(message.role, message.phase) for message in turn.messages][:2] == [
        ("user", None),
        ("user", "synthetic"),
    ]
    assert "task" in {call.name for call in turn.tool_calls}


def test_a_database_without_session_v2_is_read_through_the_opencode_1_tables(
    tmp_path: Path,
) -> None:
    project_root, database = stage_v2_project(tmp_path, "legacy-only", checkout="proj")

    discovery = _discover(project_root, database)

    assert discovery.complete is True
    assert {source.session_id for source in discovery.sources} == {MIGRATED_PARENT, MIGRATED_CHILD}
    parent = _parse(database, MIGRATED_PARENT)
    assert [event.child_session_id for event in parent.delegation_events] == [MIGRATED_CHILD]
    assert parent.delegation_events[0].provider_action == "task"


def test_the_opencode_1_reader_on_a_migrated_database_is_never_authoritative(
    tmp_path: Path,
) -> None:
    project_root, database = stage_v2_project(tmp_path, "migrated", checkout="proj")

    discovery = v1.discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert discovery.complete is False
    assert "session_v2_present" in {row.membership_reason for row in discovery.classifications}
    assert {source.session_id for source in discovery.sources} == {MIGRATED_PARENT, MIGRATED_CHILD}


@pytest.mark.parametrize(
    ("reader", "table"),
    [(transcripts, "session_v2"), (transcripts, "session"), (v1, "session")],
    ids=["opencode2-session_v2", "opencode2-session", "opencode1-session"],
)
def test_a_session_whose_creation_time_does_not_parse_costs_its_place_alone(
    tmp_path: Path, reader, table: str
) -> None:
    """A text `time_created` (a damaged row) moves that session to the end of
    the pass and changes nothing else: every verdict and the pass's
    completeness stand."""
    database_name = "legacy-only" if reader is transcripts and table == "session" else "migrated"
    project_root, database = stage_v2_project(tmp_path, database_name, checkout="proj")

    def discover():
        reader.reset_change_gate()
        return reader.discover_transcripts(
            provider_name="opencode", database=database, project_root=project_root
        )

    def verdicts(discovery):
        return {
            source.session_id: (source.membership_status, source.membership_reason)
            for source in [*discovery.sources, *discovery.classifications]
        }

    before = discover()
    order = [source.session_id for source in before.sources]
    victim = order[0]
    assert len(order) > 1
    connection = sqlite3.connect(database)
    try:
        connection.execute(f"UPDATE {table} SET time_created = 'not a number' WHERE id = ?", (victim,))
        connection.commit()
    finally:
        connection.close()

    after = discover()

    assert [source.session_id for source in after.sources] == order[1:] + [victim]
    assert verdicts(after) == verdicts(before)
    assert after.complete is before.complete


def test_a_database_with_neither_table_set_is_unreadable(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    database = tmp_path / "empty.db"
    sqlite3.connect(database).close()

    discovery = _discover(root, database)

    assert discovery.complete is False
    assert discovery.classifications[0].membership_reason == "database_unreadable"


# --- the turn model ----------------------------------------------------------


def test_a_background_parent_reads_as_three_turns(tmp_path: Path) -> None:
    """The dispatch turn; the turn the child's completion notice opened after
    the parent went idle; the `@` mention's turn — and the two moves, each
    followed by an idle row with no turn open, open nothing."""
    _, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")

    session = _parse(database, V2_BACKGROUND_PARENT)

    assert [turn.status for turn in session.turns] == ["completed"] * 3
    dispatch, injected, mention = session.turns
    assert [call.name for call in dispatch.tool_calls] == ["subagent"]
    # Injected: no user text, the notice kept as synthetic.
    assert [(m.role, m.phase) for m in injected.messages] == [("user", "synthetic"), ("assistant", None)]
    # The mention: the user's words, then the skill body kept apart from them.
    assert [(m.role, m.phase) for m in mention.messages] == [
        ("user", None),
        ("user", "synthetic"),
        ("assistant", None),
    ]
    assert session.observed_cwds[-1] == session.cwd and session.cwd.endswith("p7-codemode")
    assert [Path(cwd).name for cwd in session.observed_cwds] == ["p1-fresh", "p6-collide", "p7-codemode"]


def test_an_idle_row_closes_the_turn_with_its_outcome(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    idle = next(
        row for row in v2_rows(tmp_path / "v2", "capture", "session_message")
        if row["session_id"] == V2_BACKGROUND_PARENT and row["type"] == "idle"
    )

    turn = _parse(database, V2_BACKGROUND_PARENT).turns[0]

    assert turn.completed_at == datetime.fromtimestamp(idle["time_created"] / 1000, tz=UTC)


@pytest.mark.parametrize(("outcome", "status"), [("failed", "aborted"), ("interrupted", "aborted")])
def test_an_idle_outcome_other_than_success_aborts_the_turn(
    tmp_path: Path, outcome: str, status: str
) -> None:
    _, database = stage_v2_project(tmp_path, "native")
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_message SET data = json_set(data, '$.outcome', ?) "
            "WHERE session_id = ? AND type = 'idle'",
            (outcome, V2_WRITE_SESSION),
        )
        connection.commit()
    finally:
        connection.close()

    assert [turn.status for turn in _parse(database, V2_WRITE_SESSION).turns] == [status]


def test_a_queued_prompt_opens_its_own_turn(tmp_path: Path) -> None:
    """A prompt queued while a turn runs lands as a user row with no idle row
    before it; the running turn closes at its last assistant row."""
    _, database = stage_v2_project(tmp_path, "serve", checkout="p6-collide")

    session = _parse(database, V2_MOVED_ONCE)

    assert len(session.turns) == 6
    four_calls, queued = session.turns[3], session.turns[4]
    assert [call.name for call in four_calls.tool_calls] == ["openphysics_workflow_get_status"] * 4
    assert four_calls.status == "completed" and four_calls.completed_at is not None
    assert queued.status == "completed" and queued.tool_calls == []


def test_a_native_sessions_first_turn_before_its_idle_row_is_running(tmp_path: Path) -> None:
    """A session OpenCode 2 created has no idle row until its first run ends;
    only a migrated session's missing idle rows close its last turn."""
    _, database = stage_v2_project(
        tmp_path,
        "native",
        message_filter=lambda row: not (row["session_id"] == V2_WRITE_SESSION and row["type"] == "idle"),
    )

    [turn] = _parse(database, V2_WRITE_SESSION).turns

    assert (turn.status, turn.completed_at) == ("in_progress", None)


def test_skipped_row_types_carry_no_turn_content(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "serve", checkout="p6-collide")
    skipped = {
        row["id"]
        for row in v2_rows(tmp_path / "v2", "serve", "session_message")
        if row["type"] in transcripts.SKIPPED_ROW_TYPES
    }

    session = _parse(database, V2_MOVED_ONCE)

    assert skipped
    assert not {turn.turn_id for turn in session.turns} & skipped


def test_a_migrated_session_without_idle_rows_still_closes(tmp_path: Path) -> None:
    """Migrated sessions carry no idle rows: the last turn closes at its last
    assistant row, as the OpenCode 1 reader closes it."""
    _, database = stage_v2_project(tmp_path, "migrated", checkout="proj")
    rows = [row for row in v2_rows(tmp_path / "v2", "migrated", "session_message")
            if row["session_id"] == MIGRATED_PARENT]
    assert "idle" not in {row["type"] for row in rows}
    last_completion = max(
        row["data"]["time"]["completed"] for row in rows if row["type"] == "assistant"
    )

    session = _parse(database, MIGRATED_PARENT)

    assert [turn.status for turn in session.turns] == ["completed"]
    assert session.turns[0].completed_at == datetime.fromtimestamp(last_completion / 1000, tz=UTC)
    assert session.turns[0].started_at == datetime.fromtimestamp(rows[0]["time_created"] / 1000, tz=UTC)


def test_a_turn_no_idle_row_has_closed_is_still_running(tmp_path: Path) -> None:
    """In a session that has idle rows, a turn without one is the open turn."""
    last_idle = max(
        row["seq"]
        for row in v2_rows(tmp_path / "v2", "serve", "session_message")
        if row["session_id"] == V2_MOVED_ONCE and row["type"] == "idle"
    )
    _, database = stage_v2_project(
        tmp_path,
        "serve",
        checkout="p6-collide",
        message_filter=lambda row: not (row["session_id"] == V2_MOVED_ONCE and row["seq"] == last_idle),
    )

    turns = _parse(database, V2_MOVED_ONCE).turns

    assert (turns[-1].status, turns[-1].completed_at) == ("in_progress", None)
    assert all(turn.status == "completed" for turn in turns[:-1])


# --- tool calls ----------------------------------------------------------------


def test_a_tool_part_maps_onto_a_tool_call_observation(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "native")
    part = next(
        part
        for row in v2_rows(tmp_path / "v2", "native", "session_message")
        if row["session_id"] == V2_CHILD and row["type"] == "assistant"
        for part in row["data"]["content"]
        if part.get("type") == "tool" and part["name"] == "openphysics_comm_get_brief"
    )

    call = next(
        call for call in _parse(database, V2_CHILD).all_tool_calls() if call.call_id == part["id"]
    )

    assert call.name == "openphysics_comm_get_brief"
    assert call.parsed_arguments == part["state"]["input"]
    assert call.output == part["state"]["content"][0]["text"]
    assert call.timestamp == datetime.fromtimestamp(part["time"]["ran"] / 1000, tz=UTC)
    assert call.matches_tool_id("comm.get_brief")


def test_code_mode_calls_are_expanded_under_their_own_names(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "codemode-stub", checkout="p7-codemode")

    session = _parse(database, V2_CODEMODE_STUB)
    calls = session.all_tool_calls()

    assert [call.name for call in calls] == ["openphysics_workflow_get_status", "openphysics_get_brief"]
    assert calls[0].call_id.endswith(":0") and calls[1].call_id.endswith(":1")
    assert calls[0].parsed_arguments is None
    assert calls[1].parsed_arguments == {"role": "scout"}
    assert calls[0].matches_tool_id("workflow.get_status")
    # The execute parts themselves, and the one with no inner calls, add nothing.
    assert "execute" not in {call.name for call in calls}


def test_code_mode_through_the_real_server_keeps_other_tools_by_name(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "codemode-server", checkout="p2-v1form")

    names = [call.name for call in _parse(database, V2_CODEMODE_SERVER).all_tool_calls()]

    assert names[0] == "opencode.list_mcp_resources"
    assert names[-1] == "openphysics_workflow_get_status"
    assert set(names[1:-1]) == {"search"}


def test_a_subagent_dispatch_is_a_certain_delegation(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "native")
    first_user = next(
        row for row in v2_rows(tmp_path / "v2", "native", "session_message")
        if row["session_id"] == V2_CHILD and row["type"] == "user"
    )

    [event] = _parse(database, V2_PARENT).delegation_events

    assert event.child_session_id == V2_CHILD
    assert event.parent_session_id == V2_PARENT
    assert event.confidence == "certain"
    assert event.provider_action == "subagent"
    assert event.inferred_roles == ["scout"]
    assert event.prompt_hash == stable_hash(first_user["data"]["text"])
    child = _parse(database, V2_CHILD)
    assert (child.session_kind, child.role_attribution) == ("subagent", "scout")


def test_a_background_dispatch_is_reported_as_one(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")

    [event] = _parse(database, V2_BACKGROUND_PARENT).delegation_events

    assert event.child_session_id == V2_BACKGROUND_CHILD
    assert event.confidence == "certain"
    assert "background" in (event.evidence_note or "")


def _event(event) -> tuple:
    """Everything an event stores but its prompt hash: the fixture's prose
    placeholders differ between the two table sets' copies of one prompt."""
    return (
        event.delegation_event_id,
        event.parent_session_id,
        event.child_session_id,
        event.confidence,
        event.provider_action,
        event.spawn_at,
        event.observed_at,
        event.inferred_roles,
        event.evidence_note,
    )


def test_a_migrated_task_part_yields_the_event_the_opencode_1_reader_stores(
    tmp_path: Path,
) -> None:
    """2.1.2 keeps a migrated parent's OpenCode 1 `task` part; read as the
    OpenCode 1 reader reads it, the event — id included — is the one that
    reader stores for the same session, so a switch of reader stores it once."""
    _, migrated = stage_v2_project(tmp_path / "migrated", "migrated", checkout="proj")
    _, legacy = stage_v2_project(tmp_path / "legacy", "legacy-only", checkout="proj")

    by_v2_migrated = [_event(e) for e in _parse(migrated, MIGRATED_PARENT).delegation_events]
    by_v2_legacy = [_event(e) for e in _parse(legacy, MIGRATED_PARENT).delegation_events]
    by_v1_legacy = [
        _event(e)
        for e in v1.parse_transcript(MIGRATED_PARENT, provider_name="opencode", database=legacy).delegation_events
    ]

    assert by_v2_migrated == by_v2_legacy == by_v1_legacy
    [event] = _parse(migrated, MIGRATED_PARENT).delegation_events
    [task] = [call for call in _parse(migrated, MIGRATED_PARENT).all_tool_calls() if call.name == "task"]
    assert event.prompt_hash == stable_hash(task.parsed_arguments["prompt"])
    assert (event.child_session_id, event.confidence, event.provider_action) == (
        MIGRATED_CHILD,
        "certain",
        "task",
    )


def test_a_child_no_dispatch_part_names_is_a_probable_child_row_event(tmp_path: Path) -> None:
    rows = v2_rows(tmp_path / "v2", "native", "session_message")
    dispatch = next(
        row for row in rows
        if row["session_id"] == V2_PARENT and row["type"] == "assistant"
        and any(part.get("name") == "subagent" for part in row["data"]["content"])
    )
    _, database = stage_v2_project(
        tmp_path, "native", message_filter=lambda row: row["id"] != dispatch["id"]
    )
    renamed = json.loads(json.dumps(dispatch))
    for part in renamed["data"]["content"]:
        if part.get("name") == "subagent":
            part["name"] = "shell"
    connection = sqlite3.connect(database)
    try:
        v2_insert(connection, "session_message", renamed)
        connection.commit()
    finally:
        connection.close()

    [event] = _parse(database, V2_PARENT).delegation_events

    assert (event.child_session_id, event.confidence, event.provider_action) == (
        V2_CHILD,
        "probable",
        "subagent",
    )
    assert "no dispatch part" in (event.evidence_note or "")


def _session_document(database: Path, session_id: str, project_root: Path) -> dict:
    """The document a whole read of one OpenCode 2 session builds, with its
    child rows classified against ``project_root``."""
    connection = v1._connect(database)
    try:
        connection.execute("BEGIN")
        row = transcripts._v2_session_row(connection, session_id)
        assert row is not None
        children, _ = transcripts._children(connection, session_id, project_root)
        return transcripts._document(
            connection,
            row,
            membership_status="deferred",
            membership_reason="unclassified",
            project_root=None,
            children=children,
        )
    finally:
        connection.close()


def _rooted_read(project_root: Path, database: Path, session_id: str, tmp_path: Path):
    """The watcher's read of one admitted session — the adapter's incremental
    parse of its discovered source — and its document."""
    [source] = [
        source for source in _discover(project_root, database).sources
        if source.session_id == session_id
    ]
    session, _, _ = _adapter(database, tmp_path).parse_transcript_incrementally(
        source.path, source=source
    )
    return session, _session_document(database, session_id, project_root)


def test_a_child_left_in_another_project_is_neither_listed_nor_evidence(tmp_path: Path) -> None:
    """A parent moved into the project from p1-fresh (by way of p6-collide)
    left its background child there: the child's own row is p1-fresh's, so its
    id, agent, creation time and prompt hash stay out of this project's
    document and delegation events. The parent's own dispatch part names it and
    is still read as the parent's call; a dispatch part no listed child row
    answers yields no event."""
    project_root, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    assert _verdicts(project_root, database)[V2_BACKGROUND_CHILD][0] == "foreign"

    session, document = _rooted_read(project_root, database, V2_BACKGROUND_PARENT, tmp_path)

    assert document["children"] == []
    assert session.delegation_events == []
    assert observed_session_from_export(document, Path("export.json")).delegation_events == []
    assert _parse(database, V2_BACKGROUND_PARENT, project_root).delegation_events == []
    assert [
        call.result_metadata.get("sessionID")
        for call in session.all_tool_calls()
        if call.name == "subagent"
    ] == [V2_BACKGROUND_CHILD]


def test_a_member_child_is_listed_and_corroborated_as_before(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")

    session, document = _rooted_read(project_root, database, V2_PARENT, tmp_path)

    assert [child["id"] for child in document["children"]] == [V2_CHILD]
    assert [_event(e) for e in session.delegation_events] == [
        _event(e) for e in _parse(database, V2_PARENT).delegation_events
    ]
    [event] = session.delegation_events
    assert (event.child_session_id, event.confidence) == (V2_CHILD, "certain")


def test_a_child_moved_out_of_the_project_is_no_longer_listed(tmp_path: Path) -> None:
    """A child the user moved elsewhere is that directory's session: the
    parent's re-read neither lists it nor reads its prompt. The delegation
    the project stored before the move stays stored (the service's
    reconciliation tests)."""
    project_root, database = stage_v2_project(tmp_path, "native")
    elsewhere = (tmp_path / "v2" / "p6-collide").as_posix()
    move = next(
        row for row in v2_rows(tmp_path / "v2", "capture", "session_message")
        if row["type"] == "location-switched"
        and row["data"]["previous"]["location"]["directory"] == project_root.as_posix()
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_v2 SET directory = ? WHERE id = ?", (elsewhere, V2_CHILD)
        )
        v2_insert(
            connection,
            "session_message",
            dict(move, id="msg_moved_child", session_id=V2_CHILD, seq=10_000),
        )
        connection.commit()
    finally:
        connection.close()
    assert _verdicts(project_root, database)[V2_CHILD] == (
        "foreign",
        "session_directory_outside_root",
    )

    session, document = _rooted_read(project_root, database, V2_PARENT, tmp_path)

    assert document["children"] == []
    assert session.delegation_events == []
    assert [
        call.result_metadata.get("sessionID")
        for call in session.all_tool_calls()
        if call.name == "subagent"
    ] == [V2_CHILD]


def test_a_migrated_task_part_naming_a_child_left_elsewhere_yields_no_event(
    tmp_path: Path,
) -> None:
    """A migrated parent's OpenCode 1 `task` part names its child as the
    native dispatch part does: once the child's own row is another
    directory's, the rooted read yields no event for it. The part is still
    read as the parent's call, and an unrooted read keeps the event."""
    project_root, database = stage_v2_project(tmp_path, "migrated", checkout="proj")
    [stored] = _parse(database, MIGRATED_PARENT, project_root).delegation_events
    assert (stored.child_session_id, stored.provider_action) == (MIGRATED_CHILD, "task")
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_v2 SET directory = ? WHERE id = ?",
            ((tmp_path / "v2" / "p1-fresh").as_posix(), MIGRATED_CHILD),
        )
        connection.commit()
    finally:
        connection.close()
    assert _verdicts(project_root, database)[MIGRATED_CHILD] == (
        "foreign",
        "session_directory_outside_root",
    )

    session, document = _rooted_read(project_root, database, MIGRATED_PARENT, tmp_path)

    assert document["children"] == []
    assert session.delegation_events == []
    assert _parse(database, MIGRATED_PARENT, project_root).delegation_events == []
    assert [_event(e) for e in _parse(database, MIGRATED_PARENT).delegation_events] == [
        _event(stored)
    ]
    assert [
        call.result_metadata.get("sessionId")
        for call in session.all_tool_calls()
        if call.name == "task"
    ] == [MIGRATED_CHILD]


def _all_verdicts_match_the_chain(database: Path, project_root: Path) -> int:
    """Every ``session_v2`` row's chain verdict, alone and with every child row
    at once, against the whole pass's; returns the rows compared."""
    connection = v1._connect(database)
    try:
        if "session_v2" not in v1.table_names(connection):
            return 0
        root = v1._canonical(project_root)
        classified = transcripts._verdicts(connection, root)
        assert classified is not None
        whole = classified[1]
        ids = [str(row["id"]) for row in transcripts._v2_session_rows(connection)]
        children = [
            str(row["id"])
            for row in v1._rows(
                connection,
                "SELECT id FROM session_v2 WHERE parent_id IS NOT NULL AND fork_session_id IS NULL",
            )
        ]
        for session_id in ids:
            assert transcripts._chain_verdicts(connection, [session_id], root)[session_id] == (
                whole[session_id]
            ), session_id
        together = transcripts._chain_verdicts(connection, children, root)
        assert {child: together[child] for child in children} == {
            child: whole[child] for child in children
        }
        return len(ids)
    finally:
        connection.close()


@pytest.mark.parametrize(
    "database_name",
    ["native", "serve", "codemode-stub", "codemode-server", "capture", "migrated", "legacy-only"],
)
def test_a_childs_chain_verdict_is_the_whole_pass_verdict_on_the_fixtures(
    tmp_path: Path, database_name: str
) -> None:
    project_root, database = stage_v2_project(tmp_path, database_name)
    for checkout in V2_CHECKOUTS:
        _all_verdicts_match_the_chain(database, project_root.parent / checkout)


def _session_v2(connection: sqlite3.Connection, session_id: str, directory: str, **columns) -> None:
    row = {
        "id": session_id,
        "project_id": "8888888888888888888800000000000000000018",
        "slug": "shape",
        "directory": directory,
        "version": "2.0.0",
        "time_created": 1_793_970_300_000 + len(session_id),
        "time_updated": 1_793_970_300_000 + len(session_id),
        **columns,
    }
    v2_insert(connection, "session_v2", row)


def _moved(connection: sqlite3.Connection, session_id: str, previous: str, now: str) -> None:
    v2_insert(
        connection,
        "session_message",
        {
            "id": f"msg_move_{session_id}",
            "session_id": session_id,
            "type": "location-switched",
            "seq": 1,
            "time_created": 1_793_970_300_000,
            "time_updated": 1_793_970_300_000,
            "data": {
                "time": {"created": 1_793_970_300_000},
                "location": {"directory": now},
                "previous": {"location": {"directory": previous}},
            },
        },
    )


def test_a_childs_chain_verdict_is_the_whole_pass_verdict_on_every_lineage_shape(
    tmp_path: Path,
) -> None:
    """A parent cycle and a child under it, an orphan, empty-directory children
    under a member, a foreign and a moved-out parent, a moved-out child, a
    moved-in parent with a child left behind and one inheriting, a chain of
    empty directories, a parent only the OpenCode 1 table holds, and a fork:
    each row's chain verdict is the whole pass's, at every root."""
    project_root, database = stage_v2_project(tmp_path, "capture")
    p1 = (project_root.parent / "p1-fresh").as_posix()
    p6 = (project_root.parent / "p6-collide").as_posix()
    p7 = (project_root.parent / "p7-codemode").as_posix()
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS session (id text PRIMARY KEY, project_id text, "
            "parent_id text, directory text, path text, title text, version text, agent text, "
            "model text, time_created integer, time_updated integer)"
        )
        _session_v2(connection, "ses_cycle_a", "", parent_id="ses_cycle_b")
        _session_v2(connection, "ses_cycle_b", "", parent_id="ses_cycle_a")
        _session_v2(connection, "ses_cycle_tail", "", parent_id="ses_cycle_a")
        _session_v2(connection, "ses_cycle_own", p1, parent_id="ses_cycle_b")
        _session_v2(connection, "ses_orphan_empty", "", parent_id="ses_nowhere")
        _session_v2(connection, "ses_orphan_own", p1, parent_id="ses_nowhere")
        _session_v2(connection, "ses_member", p1)
        _session_v2(connection, "ses_member_empty", "", parent_id="ses_member")
        _session_v2(connection, "ses_member_empty_2", "", parent_id="ses_member_empty")
        _session_v2(connection, "ses_foreign", p6)
        _session_v2(connection, "ses_foreign_empty", "", parent_id="ses_foreign")
        _session_v2(connection, "ses_out", p6)
        _moved(connection, "ses_out", p1, p6)
        _session_v2(connection, "ses_out_empty", "", parent_id="ses_out")
        _session_v2(connection, "ses_out_child", p6, parent_id="ses_member")
        _moved(connection, "ses_out_child", p1, p6)
        _session_v2(connection, "ses_in", p1)
        _moved(connection, "ses_in", p7, p1)
        _session_v2(connection, "ses_in_left", p7, parent_id="ses_in")
        _session_v2(connection, "ses_in_empty", "", parent_id="ses_in")
        _session_v2(connection, "ses_bad_path", p1, parent_id="ses_member", path="elsewhere")
        _session_v2(connection, "ses_bad_empty", "", parent_id="ses_bad_path")
        _session_v2(connection, "ses_fork", "", parent_id="ses_member", fork_session_id="ses_member")
        _session_v2(connection, "ses_legacy_child", "", parent_id="ses_legacy_parent")
        connection.execute(
            "INSERT INTO session (id, project_id, directory, title, version, time_created, "
            "time_updated) VALUES ('ses_legacy_parent', 'p', ?, 't', '1.0.0', 1, 1)",
            (p1,),
        )
        connection.commit()
    finally:
        connection.close()

    for checkout in ("p1-fresh", "p6-collide", "p7-codemode", "proj"):
        assert _all_verdicts_match_the_chain(database, project_root.parent / checkout) == 23
    verdicts = _verdicts(project_root.parent / "p1-fresh", database)
    assert {
        session_id: verdicts[session_id]
        for session_id in (
            "ses_cycle_tail", "ses_orphan_empty", "ses_member_empty_2", "ses_foreign_empty",
            "ses_out_empty", "ses_out_child", "ses_in_left", "ses_in_empty", "ses_bad_empty",
            "ses_legacy_child",
        )
    } == {
        "ses_cycle_tail": ("conflicting", "parent_conflicting"),
        "ses_orphan_empty": ("deferred", "parent_missing"),
        "ses_member_empty_2": ("member", "accepted_parent"),
        "ses_foreign_empty": ("foreign", "foreign_parent"),
        "ses_out_empty": ("foreign", "foreign_parent"),
        "ses_out_child": ("foreign", "session_directory_outside_root"),
        "ses_in_left": ("foreign", "session_directory_outside_root"),
        "ses_in_empty": ("member", "accepted_parent"),
        "ses_bad_empty": ("deferred", "parent_unresolved"),
        "ses_legacy_child": ("member", "accepted_parent"),
    }


def test_a_parent_with_children_classifies_only_its_child_chain(
    tmp_path: Path, monkeypatch
) -> None:
    """The rooted parse of a parent reads its children's rows and their
    ancestors by id, never every session of either table set."""
    project_root, database = stage_v2_project(tmp_path, "native")
    queries: list[str] = []
    original = v1._connect

    def traced(path: Path) -> sqlite3.Connection:
        connection = original(path)
        connection.set_trace_callback(queries.append)
        return connection

    monkeypatch.setattr(v1, "_connect", traced)
    session = _parse(database, V2_PARENT, project_root)

    assert [event.child_session_id for event in session.delegation_events] == [V2_CHILD]
    session_reads = [
        query for query in queries if " FROM session_v2" in query or " FROM session " in query
    ]
    assert any(V2_CHILD in query for query in session_reads)
    assert all(" WHERE " in query for query in session_reads), session_reads


def test_write_reports_its_path_from_the_arguments(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")

    calls = _parse(database, V2_WRITE_SESSION).all_tool_calls()

    assert [tool_call_paths(call, str(project_root)) for call in calls] == [
        [str(project_root / "user-notes" / "abs.txt")],
        [str(project_root / "user-notes" / "tilde.txt")],
    ]


def test_a_relative_path_resolves_against_the_session_directory() -> None:
    call = ToolCallObservation(
        call_id="c", name="edit", arguments=None,
        parsed_arguments={"path": "notes/a.md"},
        result_metadata={"files": [{"file": "/abs/notes/b.md"}]},
    )
    patch = ToolCallObservation(
        call_id="p", name="patch", arguments=None, parsed_arguments={"patchText": "x"},
        result_metadata={"files": [{"file": "notes/c.md"}]},
    )

    assert tool_call_paths(call, "/work/proj") == ["/work/proj/notes/a.md", "/abs/notes/b.md"]
    assert tool_call_paths(patch, "/work/proj") == ["/work/proj/notes/c.md"]
    assert tool_call_paths(
        ToolCallObservation(call_id="s", name="shell", arguments=None), "/work"
    ) == []


def test_a_change_row_naming_a_written_file_attributes_to_the_write(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    discovery = _discover(project_root, database)
    source = next(source for source in discovery.sources if source.session_id == V2_WRITE_SESSION)
    session = _parse(database, V2_WRITE_SESSION)
    session.project_root = source.project_root
    session.membership_status = "member"
    call = session.all_tool_calls()[0]

    [attribution] = match_change_attribution(
        [
            {
                "id": "c1",
                "field": "user-notes/abs.txt",
                "created_at": call.timestamp.isoformat().replace("+00:00", "Z"),
            }
        ],
        [session],
    )

    assert attribution.session_id == V2_WRITE_SESSION
    assert attribution.tool_call_id == call.call_id


# --- stats -----------------------------------------------------------------------


def test_the_stat_is_the_event_sequence_and_the_database_identity(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    discovery = _discover(project_root, database)
    cursors = {row["aggregate_id"]: row["seq"] for row in v2_rows(tmp_path / "v2", "native", "event_sequence")}
    updated = {row["id"]: row["time_updated"] for row in v2_rows(tmp_path / "v2", "native", "session_v2")}

    stats = transcript_source_stats(discovery.sources)

    for source in discovery.sources:
        stat = stats[str(source.path)]
        assert stat.st_size == cursors[source.session_id]
        assert stat.st_mtime_ns == updated[source.session_id] * 1_000_000
        assert (stat.st_dev, stat.st_ino) == (database.stat().st_dev, database.stat().st_ino)


def test_a_session_without_a_cursor_row_is_stat_ed_from_its_messages(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    source = next(s for s in _discover(project_root, database).sources if s.session_id == V2_PARENT)
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM event_sequence WHERE aggregate_id = ?", (V2_PARENT,))
        connection.commit()
        greatest = connection.execute(
            "SELECT max(seq) FROM session_message WHERE session_id = ?", (V2_PARENT,)
        ).fetchone()[0]
    finally:
        connection.close()

    assert transcript_source_stat(source).st_size == greatest


def test_a_cursor_that_lags_its_rows_does_not_hide_them(tmp_path: Path) -> None:
    """The size is the greater of the cursor and the greatest row `seq`: a
    read bounded by a lagging cursor would never see the rows above it."""
    project_root, database = stage_v2_project(tmp_path, "native")
    source = next(s for s in _discover(project_root, database).sources if s.session_id == V2_PARENT)
    connection = sqlite3.connect(database)
    try:
        connection.execute("UPDATE event_sequence SET seq = 5 WHERE aggregate_id = ?", (V2_PARENT,))
        connection.commit()
        greatest = connection.execute(
            "SELECT max(seq) FROM session_message WHERE session_id = ?", (V2_PARENT,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert greatest > 5

    stat = transcript_source_stat(source)
    grown, _, _ = transcripts.parse_transcript_incrementally(
        source.path, provider_name="opencode", database=database, previous_session=None,
        offset=0, upto=stat.st_size, continuations={},
    )

    assert stat.st_size == greatest
    assert _shape(grown) == _shape(_parse(database, V2_PARENT))


def test_a_legacy_only_session_without_a_cursor_row_is_stat_ed_by_message_count(
    tmp_path: Path,
) -> None:
    project_root, database = stage_v2_project(tmp_path, "legacy-only", checkout="proj")
    source = next(
        s for s in _discover(project_root, database).sources if s.session_id == MIGRATED_PARENT
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM event_sequence WHERE aggregate_id = ?", (MIGRATED_PARENT,))
        connection.commit()
        count = connection.execute(
            "SELECT count(*) FROM message WHERE session_id = ?", (MIGRATED_PARENT,)
        ).fetchone()[0]
    finally:
        connection.close()

    assert transcript_source_stat(source).st_size == count


def test_a_session_gone_from_the_database_is_missing_alone(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    discovery = _discover(project_root, database)
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM session_v2 WHERE id = ?", (V2_WRITE_SESSION,))
        connection.commit()
    finally:
        connection.close()

    stats = transcript_source_stats(discovery.sources)

    gone = next(s for s in discovery.sources if s.session_id == V2_WRITE_SESSION)
    assert isinstance(stats[str(gone.path)], FileNotFoundError)
    assert sum(isinstance(stat, OSError) for stat in stats.values()) == 1


@pytest.mark.parametrize(
    ("database_name", "checkout", "table", "session_id"),
    [
        ("native", "p1-fresh", "session_v2", V2_WRITE_SESSION),
        ("legacy-only", "proj", "session", MIGRATED_CHILD),
    ],
)
def test_a_session_row_whose_stat_does_not_parse_costs_that_session_alone(
    tmp_path: Path, database_name: str, checkout: str, table: str, session_id: str
) -> None:
    project_root, database = stage_v2_project(tmp_path, database_name, checkout=checkout)
    discovery = _discover(project_root, database)
    connection = sqlite3.connect(database)
    try:
        connection.execute(f"UPDATE {table} SET time_updated = 'not a number' WHERE id = ?", (session_id,))
        connection.commit()
    finally:
        connection.close()

    stats = transcript_source_stats(discovery.sources)

    bad = next(source for source in discovery.sources if source.session_id == session_id)
    assert isinstance(stats[str(bad.path)], OSError)
    assert "ValueError" in str(stats[str(bad.path)])
    assert [isinstance(stat, OSError) for path, stat in stats.items() if path != str(bad.path)] == [
        False
    ] * (len(discovery.sources) - 1)


@pytest.mark.parametrize(
    ("database_name", "checkout", "table", "session_id"),
    [
        ("native", "p1-fresh", "session_v2", V2_WRITE_SESSION),
        ("legacy-only", "proj", "session", MIGRATED_CHILD),
    ],
)
def test_a_read_without_a_bound_raises_the_sessions_own_stat_error(
    tmp_path: Path, database_name: str, checkout: str, table: str, session_id: str
) -> None:
    """A parse given no bound stats the session itself, and a stat that does
    not parse is raised, not read as an empty session."""
    project_root, database = stage_v2_project(tmp_path, database_name, checkout=checkout)
    source = next(s for s in _discover(project_root, database).sources if s.session_id == session_id)
    connection = sqlite3.connect(database)
    try:
        connection.execute(f"UPDATE {table} SET time_updated = 'not a number' WHERE id = ?", (session_id,))
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(OSError, match="ValueError"):
        transcripts.parse_transcript_incrementally(
            source.path, provider_name="opencode", database=database, previous_session=None,
            offset=0, upto=None, continuations={},
        )


def test_a_read_that_raises_anything_is_an_error_on_each_source_of_its_database(
    tmp_path: Path,
) -> None:
    """The per-database handler catches whatever the read raises."""
    project_root, database = stage_v2_project(tmp_path, "native")
    sources = _discover(project_root, database).sources

    def broken(connection, session_ids):
        raise KeyError("a column the build does not have")

    stats = v1.database_source_stats(sources, read=broken)

    assert len(stats) == len(sources)
    assert all(isinstance(stat, OSError) and "KeyError" in str(stat) for stat in stats.values())


def test_a_database_that_cannot_be_read_is_an_error_on_each_of_its_sources(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    discovery = _discover(project_root, database)
    database.unlink()

    stats = transcript_source_stats(discovery.sources)

    assert all(isinstance(stat, FileNotFoundError) for stat in stats.values())


def _limited(database: Path) -> sqlite3.Connection:
    """A read-only connection whose variable limit is the 999 of older SQLite
    builds."""
    connection = v1._connect(database)
    connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
    return connection


def test_the_stat_queries_take_more_ids_than_one_statement_binds(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "migrated", checkout="proj")
    ids = [f"ses_absent_{index:05d}" for index in range(1200)] + [MIGRATED_PARENT, MIGRATION_TURN]
    connection = _limited(database)
    try:
        v2_found = transcripts._v2_stat_rows(connection, ids)
        legacy_found = v1.legacy_stat_rows(connection, ids)
    finally:
        connection.close()

    assert set(v2_found) == {MIGRATED_PARENT, MIGRATION_TURN}
    assert set(legacy_found) == {MIGRATED_PARENT}


def test_a_pass_classifies_each_sessions_directory_once(tmp_path: Path, monkeypatch) -> None:
    """The classification reads each session row's own directory once."""
    project_root, database = stage_v2_project(tmp_path, "native")
    own_calls: list[str] = []
    original = v1._classify_directory

    def counting(directory, path_value, project_root, **kwargs):
        if path_value is not None:  # a row's own directory, not a previous one
            own_calls.append(directory)
        return original(directory, path_value, project_root, **kwargs)

    monkeypatch.setattr(v1, "_classify_directory", counting)
    discovery = _discover(project_root, database)

    assert len(own_calls) == len(discovery.sources) + len(discovery.classifications) == 5


# --- growth --------------------------------------------------------------------


def _replay(tmp_path: Path, database_name: str, session_id: str, checkout: str):
    """The session's rows inserted one at a time — every assistant row first
    landing truncated and still running, then rewritten in place with its
    whole content — with the incremental parse checked against a whole parse
    after every change."""
    project_root, database = stage_v2_project(
        tmp_path,
        database_name,
        checkout=checkout,
        message_filter=lambda row: row["session_id"] != session_id,
    )
    rows = [row for row in v2_rows(tmp_path / "v2", database_name, "session_message")
            if row["session_id"] == session_id]
    path = transcript_export_dir(project_root) / f"{session_id}.json"
    previous, offset, continuations = None, 0, {}
    connection = sqlite3.connect(database)
    connection.execute("DELETE FROM event_sequence WHERE aggregate_id = ?", (session_id,))
    connection.commit()
    try:
        for row in rows:
            versions = [row]
            if row["type"] == "assistant":
                partial = json.loads(json.dumps(row))
                partial["data"]["content"] = partial["data"]["content"][:1]
                partial["data"]["time"] = {"created": partial["data"]["time"]["created"]}
                versions = [partial, row]
            for index, version in enumerate(versions):
                if index == 0:
                    v2_insert(connection, "session_message", version)
                else:
                    connection.execute(
                        "UPDATE session_message SET data = ?, time_updated = ? WHERE id = ?",
                        (json.dumps(version["data"], separators=(",", ":")),
                         version["time_updated"] + 1, version["id"]),
                    )
                connection.commit()
                grown, offset, _ = transcripts.parse_transcript_incrementally(
                    path,
                    provider_name="opencode",
                    database=database,
                    previous_session=previous,
                    offset=offset,
                    upto=row["seq"],
                    continuations=continuations,
                )
                assert _shape(grown) == _shape(_parse(database, session_id)), (row["seq"], index)
                _assert_retained_rows_fingerprinted(database, session_id, continuations[str(path)])
                previous = grown
    finally:
        connection.close()
    return previous, continuations[str(path)]


def _assert_retained_rows_fingerprinted(database: Path, session_id: str, continuation) -> None:
    """The fingerprint a read leaves, extended from the rows it returned, is
    the one a fresh count of the rows at or before its cut gives."""
    if continuation.cut is None:
        assert continuation.retained is None
        return
    connection = sqlite3.connect(database)
    try:
        count = connection.execute(
            "SELECT count(*) FROM session_message WHERE session_id = ? AND seq <= ?",
            (session_id, continuation.cut),
        ).fetchone()[0]
        [at_cut] = connection.execute(
            "SELECT id FROM session_message WHERE session_id = ? AND seq = ?",
            (session_id, continuation.cut),
        ).fetchone()
    finally:
        connection.close()
    assert (continuation.retained, continuation.cut_id) == (count, at_cut)


@pytest.mark.parametrize(
    ("database_name", "session_id", "checkout"),
    [
        ("capture", V2_BACKGROUND_PARENT, "p7-codemode"),
        ("serve", V2_MOVED_ONCE, "p6-collide"),
        ("native", V2_PARENT, "p1-fresh"),
        ("codemode-stub", V2_CODEMODE_STUB, "p7-codemode"),
        ("migrated", MIGRATED_PARENT, "proj"),
    ],
)
def test_a_session_grown_row_by_row_equals_the_session_parsed_whole(
    tmp_path: Path, database_name: str, session_id: str, checkout: str
) -> None:
    grown, continuation = _replay(tmp_path, database_name, session_id, checkout)

    assert grown.turns
    has_idle = any(
        row["type"] == "idle"
        for row in v2_rows(tmp_path / "v2", database_name, "session_message")
        if row["session_id"] == session_id
    )
    # The read resumed after an idle row wherever the session has one.
    assert (continuation.cut is not None) == has_idle


def test_the_increment_re_reads_only_the_rows_after_the_last_idle(
    tmp_path: Path, monkeypatch
) -> None:
    project_root, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    path = transcript_export_dir(project_root) / f"{V2_BACKGROUND_PARENT}.json"
    continuations: dict = {}
    first, offset, _ = transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=database, previous_session=None,
        offset=0, upto=53, continuations=continuations,
    )
    reads: list[tuple] = []
    original = transcripts._message_entries

    def recording(connection, session_id, *, after=None, upto=None, row_type=None):
        if row_type is None:
            reads.append((after, upto))
        return original(connection, session_id, after=after, upto=upto, row_type=row_type)

    monkeypatch.setattr(transcripts, "_message_entries", recording)
    transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=database, previous_session=first,
        offset=offset, upto=60, continuations=continuations,
    )

    assert reads == [(53, 60)]


def test_a_continuation_from_the_other_table_set_is_never_resumed(tmp_path: Path) -> None:
    """A session read from the OpenCode 1 tables and then, after 2.x migrated
    it, from `session_v2` under the same path: the first read's cut is a time,
    not a `seq`, so the second reads whole."""
    project_root, legacy = stage_v2_project(tmp_path / "legacy", "legacy-only", checkout="proj")
    _, migrated = stage_v2_project(tmp_path / "migrated", "migrated", checkout="proj")
    path = transcript_export_dir(project_root) / f"{MIGRATED_PARENT}.json"
    continuations: dict = {}
    first, offset, _ = transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=legacy, previous_session=None,
        offset=0, upto=None, continuations=continuations,
    )
    assert continuations[str(path)].tables == "session"

    after, _, _ = transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=migrated, previous_session=first,
        offset=offset, upto=offset + 1, continuations=continuations,
    )

    assert _shape(after) == _shape(_parse(migrated, MIGRATED_PARENT))
    assert continuations[str(path)].tables == "session_v2"


def test_a_sequence_that_goes_backwards_reads_the_session_whole(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    path = transcript_export_dir(project_root) / f"{V2_BACKGROUND_PARENT}.json"
    continuations: dict = {}
    first, offset, _ = transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=database, previous_session=None,
        offset=0, upto=53, continuations=continuations,
    )

    shorter, offset, _ = transcripts.parse_transcript_incrementally(
        path, provider_name="opencode", database=database, previous_session=first,
        offset=offset, upto=21, continuations=continuations,
    )

    assert offset == 21
    assert len(shorter.turns) == 1


# --- undo ------------------------------------------------------------------------


def _undo(database: Path, session_id: str, boundary: int) -> None:
    """OpenCode 2.1.2's committed revert as its projector applies it: every row
    of the session from the boundary's `seq` on is deleted, whatever its type;
    the event cursor moves past the stage and commit events; `time_updated`
    moves; the location is not restored."""
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "DELETE FROM session_message WHERE session_id = ? AND seq >= ?", (session_id, boundary)
        )
        connection.execute(
            "UPDATE event_sequence SET seq = seq + 2 WHERE aggregate_id = ?", (session_id,)
        )
        connection.execute(
            "UPDATE session_v2 SET time_updated = time_updated + 1 WHERE id = ?", (session_id,)
        )
        connection.commit()
    finally:
        connection.close()


def _append(database: Path, session_id: str, rows: list[dict], suffix: str) -> None:
    """Rows written after an undo: new ids, each `seq` the next event's, above
    a cursor the undo moved — `seq` is never reused within a session."""
    connection = sqlite3.connect(database)
    try:
        for row in rows:
            [cursor] = connection.execute(
                "SELECT seq FROM event_sequence WHERE aggregate_id = ?", (session_id,)
            ).fetchone()
            v2_insert(
                connection,
                "session_message",
                dict(row, id=f"{row['id']}_{suffix}", seq=cursor + 1),
            )
            connection.execute(
                "UPDATE event_sequence SET seq = ? WHERE aggregate_id = ?", (cursor + 1, session_id)
            )
        connection.execute(
            "UPDATE session_v2 SET time_updated = time_updated + 1 WHERE id = ?", (session_id,)
        )
        connection.commit()
    finally:
        connection.close()


def _grow(project_root: Path, database: Path, session_id: str, previous, offset, continuations):
    """The watcher's read of one admitted session: bounded by the stat it
    reads first, grown onto what it read last."""
    [source] = [
        source for source in _discover(project_root, database).sources
        if source.session_id == session_id
    ]
    upto = transcript_source_stat(source).st_size
    return transcripts.parse_transcript_incrementally(
        source.path,
        provider_name="opencode",
        database=database,
        previous_session=previous,
        offset=offset,
        upto=upto,
        continuations=continuations,
        project_root=project_root,
    )


def _session_rows(tmp_path: Path, database_name: str, session_id: str) -> list[dict]:
    return [
        row for row in v2_rows(tmp_path / "v2", database_name, "session_message")
        if row["session_id"] == session_id
    ]


def test_an_undo_to_before_the_cut_reads_the_session_whole(tmp_path: Path) -> None:
    """The review's replay: a session read through its `idle` row, then
    undone to its first prompt. The rows the read kept are gone, so the next
    read is a whole one and holds nothing of them."""
    project_root, database = stage_v2_project(tmp_path, "native", session_ids={V2_PARENT})
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_PARENT, None, 0, continuations)
    assert len(first.turns) == 1 and first.all_tool_calls()

    _undo(database, V2_PARENT, 4)
    grown, _, _ = _grow(project_root, database, V2_PARENT, first, offset, continuations)

    assert _shape(grown) == _shape(_parse(database, V2_PARENT, project_root))
    assert grown.turns == []


def test_an_undo_inside_a_kept_turn_drops_its_later_calls(tmp_path: Path) -> None:
    """An undo to a row inside the last read turn keeps the turn and takes
    its later steps, tool calls included; the replacement steps that follow
    read onto it as a whole read does."""
    project_root, database = stage_v2_project(tmp_path, "native", session_ids={V2_PARENT})
    rows = _session_rows(tmp_path, "native", V2_PARENT)
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_PARENT, None, 0, continuations)

    _undo(database, V2_PARENT, 43)
    grown, offset, _ = _grow(project_root, database, V2_PARENT, first, offset, continuations)

    whole = _parse(database, V2_PARENT, project_root)
    assert _shape(grown) == _shape(whole)
    assert [turn.turn_id for turn in grown.turns] == [turn.turn_id for turn in first.turns]
    assert len(grown.all_tool_calls()) < len(first.all_tool_calls())
    for row in [row for row in rows if row["seq"] >= 58]:
        _append(database, V2_PARENT, [row], "redo")
        grown, offset, _ = _grow(project_root, database, V2_PARENT, grown, offset, continuations)
        assert _shape(grown) == _shape(_parse(database, V2_PARENT, project_root)), row["seq"]


def test_an_undo_after_the_cut_re_reads_only_the_rows_after_it(
    tmp_path: Path, monkeypatch
) -> None:
    """A boundary after the cut takes only rows the read re-reads anyway: the
    rows it kept are still there, so it resumes. (Retained behaviour.)"""
    project_root, database = stage_v2_project(
        tmp_path,
        "capture",
        checkout="p7-codemode",
        message_filter=lambda row: row["session_id"] != V2_BACKGROUND_PARENT or row["seq"] <= 36,
    )
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, None, 0, continuations)
    assert continuations[str(_export(project_root, V2_BACKGROUND_PARENT))].cut == 32
    reads = _recording_reads(monkeypatch)

    _undo(database, V2_BACKGROUND_PARENT, 35)
    grown, _, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, first, offset, continuations)

    assert reads == [32]
    assert _shape(grown) == _shape(_parse(database, V2_BACKGROUND_PARENT, project_root))
    assert len(grown.turns) == len(first.turns) - 1


def test_a_row_replaced_at_the_cut_reads_the_session_whole(tmp_path: Path, monkeypatch) -> None:
    """The kept rows' count alone cannot see a row at the cut replaced by
    another (OpenCode's one-shot migration renumbers rows); its id can."""
    project_root, database = stage_v2_project(
        tmp_path,
        "capture",
        checkout="p7-codemode",
        message_filter=lambda row: row["session_id"] != V2_BACKGROUND_PARENT or row["seq"] <= 36,
    )
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, None, 0, continuations)
    [idle] = [row for row in _session_rows(tmp_path, "capture", V2_BACKGROUND_PARENT) if row["seq"] == 32]
    connection = sqlite3.connect(database)
    try:
        connection.execute("DELETE FROM session_message WHERE id = ?", (idle["id"],))
        v2_insert(connection, "session_message", dict(idle, id="msg_renumbered_idle"))
        connection.execute(
            "UPDATE event_sequence SET seq = seq + 1 WHERE aggregate_id = ?", (V2_BACKGROUND_PARENT,)
        )
        connection.commit()
    finally:
        connection.close()
    reads = _recording_reads(monkeypatch)

    grown, _, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, first, offset, continuations)

    assert reads == [None]
    assert _shape(grown) == _shape(_parse(database, V2_BACKGROUND_PARENT, project_root))
    assert continuations[str(_export(project_root, V2_BACKGROUND_PARENT))].cut_id == (
        "msg_renumbered_idle"
    )


def test_a_row_gone_before_the_cut_reads_the_session_whole(tmp_path: Path, monkeypatch) -> None:
    """The row at the cut alone cannot see a row before it deleted: the kept
    rows' count can."""
    project_root, database = stage_v2_project(
        tmp_path,
        "capture",
        checkout="p7-codemode",
        message_filter=lambda row: row["session_id"] != V2_BACKGROUND_PARENT or row["seq"] <= 36,
    )
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, None, 0, continuations)
    assert continuations[str(_export(project_root, V2_BACKGROUND_PARENT))].cut == 32
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "DELETE FROM session_message WHERE session_id = ? AND seq = 16", (V2_BACKGROUND_PARENT,)
        )
        connection.commit()
    finally:
        connection.close()
    reads = _recording_reads(monkeypatch)

    grown, _, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, first, offset, continuations)

    assert reads == [None]
    assert _shape(grown) == _shape(_parse(database, V2_BACKGROUND_PARENT, project_root))
    assert _shape(grown) != _shape(first)


def test_the_check_and_the_re_read_see_one_snapshot(tmp_path: Path, monkeypatch) -> None:
    """An undo committed between the check of the kept rows and the re-read
    after the cut is not half-seen: the read is the session as it stood when
    the check ran, and the next read finds the undo."""
    project_root, database = stage_v2_project(
        tmp_path,
        "capture",
        checkout="p7-codemode",
        message_filter=lambda row: row["session_id"] != V2_BACKGROUND_PARENT or row["seq"] <= 36,
    )
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, None, 0, continuations)
    # The rows after the cut grow, so the next read resumes and re-reads them.
    _append(
        database,
        V2_BACKGROUND_PARENT,
        [row for row in _session_rows(tmp_path, "capture", V2_BACKGROUND_PARENT) if row["seq"] == 43],
        "idle",
    )
    before_undo = _parse(database, V2_BACKGROUND_PARENT, project_root)
    original = transcripts._message_entries
    undone: list[int] = []

    def undo_first(connection, session_id, *, after=None, upto=None, row_type=None):
        if after is not None and not undone:
            undone.append(after)
            _undo(database, V2_BACKGROUND_PARENT, 4)
        return original(connection, session_id, after=after, upto=upto, row_type=row_type)

    monkeypatch.setattr(transcripts, "_message_entries", undo_first)
    grown, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, first, offset, continuations)
    monkeypatch.setattr(transcripts, "_message_entries", original)

    assert undone == [32]
    assert _shape(grown) == _shape(before_undo)
    after, _, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, grown, offset, continuations)
    assert after.turns == []


def _wal(database: Path) -> None:
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    finally:
        connection.close()


def _resumable(tmp_path: Path, database_name: str, session_id: str, checkout: str):
    """A WAL database whose session was read once, then given one more prompt
    after the cut, so the next read resumes; with the whole parse of that
    state."""
    project_root, database = stage_v2_project(tmp_path, database_name, checkout=checkout)
    _wal(database)
    continuations: dict = {}
    first, offset, _ = _grow(project_root, database, session_id, None, 0, continuations)
    assert continuations[str(_export(project_root, session_id))].cut is not None
    [prompt] = [row for row in _session_rows(tmp_path, database_name, session_id) if row["seq"] == 4]
    _append(database, session_id, [prompt], "next")
    return project_root, database, first, offset, continuations


def test_the_move_rows_are_read_from_the_snapshot_the_check_saw(
    tmp_path: Path, monkeypatch
) -> None:
    """An undo committed while the read takes the session's move rows, after
    the re-read past the cut: the moves the read reports are the ones of the
    session the check saw, and the next read finds them gone."""
    project_root, database, first, offset, continuations = _resumable(
        tmp_path, "capture", V2_BACKGROUND_PARENT, "p7-codemode"
    )
    moves = [
        row["seq"] for row in _session_rows(tmp_path, "capture", V2_BACKGROUND_PARENT)
        if row["type"] == "location-switched"
    ]
    assert moves and max(moves) <= continuations[str(_export(project_root, V2_BACKGROUND_PARENT))].cut
    before_undo = _parse(database, V2_BACKGROUND_PARENT, project_root)
    assert len(before_undo.observed_cwds) >= 2
    original = transcripts._message_entries
    undone: list[str] = []

    def undo_at_the_moves(connection, session_id, *, after=None, upto=None, row_type=None):
        if row_type == "location-switched" and not undone:
            undone.append(row_type)
            _undo(database, V2_BACKGROUND_PARENT, 4)
        return original(connection, session_id, after=after, upto=upto, row_type=row_type)

    monkeypatch.setattr(transcripts, "_message_entries", undo_at_the_moves)
    grown, offset, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, first, offset, continuations)
    monkeypatch.setattr(transcripts, "_message_entries", original)

    assert undone == ["location-switched"]
    assert _shape(grown) == _shape(before_undo)
    after, _, _ = _grow(project_root, database, V2_BACKGROUND_PARENT, grown, offset, continuations)
    assert _shape(after) == _shape(_parse(database, V2_BACKGROUND_PARENT, project_root))
    assert after.turns == [] and after.observed_cwds == []


def test_the_child_rows_are_read_from_the_snapshot_the_check_saw(
    tmp_path: Path, monkeypatch
) -> None:
    """An undo of the child committed while the read takes the parent's child
    rows: the delegation the read reports carries the child's prompt as the
    session the check saw held it, and the next read finds the prompt gone."""
    project_root, database, first, offset, continuations = _resumable(
        tmp_path, "native", V2_PARENT, "p1-fresh"
    )
    before_undo = _parse(database, V2_PARENT, project_root)
    [event] = before_undo.delegation_events
    assert (event.child_session_id, event.prompt_hash is not None) == (V2_CHILD, True)
    original = transcripts._children
    undone: list[str] = []

    def undo_the_child(connection, session_id, project_root=None):
        if not undone:
            undone.append(session_id)
            _undo(database, V2_CHILD, 4)
        return original(connection, session_id, project_root)

    monkeypatch.setattr(transcripts, "_children", undo_the_child)
    grown, offset, _ = _grow(project_root, database, V2_PARENT, first, offset, continuations)
    monkeypatch.setattr(transcripts, "_children", original)

    assert undone == [V2_PARENT]
    assert _shape(grown) == _shape(before_undo)
    after, _, _ = _grow(project_root, database, V2_PARENT, grown, offset, continuations)
    assert _shape(after) == _shape(_parse(database, V2_PARENT, project_root))
    assert [e.prompt_hash for e in after.delegation_events] == [None]


def test_the_whole_parse_reads_one_snapshot(tmp_path: Path, monkeypatch) -> None:
    """An undo committed after the whole parse took the child rows and before
    it takes the messages is not half-seen."""
    project_root, database = stage_v2_project(tmp_path, "native")
    _wal(database)
    before_undo = _parse(database, V2_PARENT, project_root)
    assert before_undo.turns
    original = transcripts._children
    undone: list[str] = []

    def undo_the_parent(connection, session_id, project_root=None):
        if not undone:
            undone.append(session_id)
            _undo(database, V2_PARENT, 4)
        return original(connection, session_id, project_root)

    monkeypatch.setattr(transcripts, "_children", undo_the_parent)
    during = _parse(database, V2_PARENT, project_root)
    monkeypatch.setattr(transcripts, "_children", original)

    assert undone == [V2_PARENT]
    assert _shape(during) == _shape(before_undo)
    assert _parse(database, V2_PARENT, project_root).turns == []


def _export(project_root: Path, session_id: str) -> Path:
    return transcript_export_dir(project_root) / f"{session_id}.json"


def _recording_reads(monkeypatch) -> list:
    """Where each turn read of the session starts: the cut, or `None` for a
    whole read."""
    reads: list = []
    original = transcripts._message_entries

    def recording(connection, session_id, *, after=None, upto=None, row_type=None):
        if row_type is None:
            reads.append(after)
        return original(connection, session_id, after=after, upto=upto, row_type=row_type)

    monkeypatch.setattr(transcripts, "_message_entries", recording)
    return reads


# --- the adapter and the watcher -------------------------------------------------


def test_the_watcher_reads_the_sessions_and_rests_on_a_quiet_database(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")
    watcher = TranscriptWatcher(_adapter(database, tmp_path), project_root)

    first = watcher.poll()
    second = watcher.poll()
    third = watcher.poll()

    assert {session.session_id for session in first.sessions} == {
        V2_PARENT, V2_CHILD, V2_WRITE_SESSION, V2_SKILL_PARENT, V2_SKILL_CHILD
    }
    assert all(session.membership_status == "member" for session in first.sessions)
    assert second.changed_sources == [] and third.changed_sources == []
    assert third.fingerprint == second.fingerprint
    assert not transcript_export_dir(project_root).exists()


def test_a_restarted_watcher_is_stat_stable_and_writes_nothing(tmp_path: Path) -> None:
    """A fresh adapter and watcher over the persisted cursors find every
    session's stat where the cursor left it."""
    project_root, database = stage_v2_project(tmp_path, "native")
    watcher = TranscriptWatcher(_adapter(database, tmp_path), project_root)
    watcher.poll()
    state = watcher.export_state()
    v1.reset_change_gate()

    adapter = _adapter(database, tmp_path)
    TranscriptWatcher(adapter, project_root, cursor_state=state)
    discovery = adapter.discover_transcripts(project_root)
    stats = adapter.transcript_source_stats(discovery.sources)

    for source in discovery.sources:
        cursor = state["sources"][str(source.path)]
        assert (stats[str(source.path)].st_size, stats[str(source.path)].st_mtime_ns) == (
            cursor["size"],
            cursor["mtime_ns"],
        )
    assert not transcript_export_dir(project_root).exists()


def test_a_grown_session_reaches_the_watcher(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(
        tmp_path, "native", message_filter=lambda row: not (row["session_id"] == V2_CHILD and row["seq"] > 10)
    )
    connection = sqlite3.connect(database)
    try:
        final = connection.execute(
            "SELECT seq FROM event_sequence WHERE aggregate_id = ?", (V2_CHILD,)
        ).fetchone()[0]
        connection.execute("UPDATE event_sequence SET seq = 10 WHERE aggregate_id = ?", (V2_CHILD,))
        connection.commit()
        watcher = TranscriptWatcher(_adapter(database, tmp_path), project_root)
        before = {s.session_id: s for s in watcher.observe_sessions()}[V2_CHILD]
        for row in v2_rows(tmp_path / "v2", "native", "session_message"):
            if row["session_id"] == V2_CHILD and row["seq"] > 10:
                v2_insert(connection, "session_message", row)
        connection.execute("UPDATE event_sequence SET seq = ? WHERE aggregate_id = ?", (final, V2_CHILD))
        connection.commit()
    finally:
        connection.close()

    result = watcher.poll()
    after = {s.session_id: s for s in watcher.observe_sessions()}[V2_CHILD]

    assert V2_CHILD in {session.session_id for session in result.sessions}
    assert len(after.all_tool_calls()) > len(before.all_tool_calls())
    # The watcher holds its sessions trimmed to what their readers read.
    assert _shape(after) == _shape(trim_held_session(_parse(database, V2_CHILD)))


def test_the_adapter_reads_through_the_opencode_2_module() -> None:
    assert OpenCode2Adapter._transcripts is transcripts
    assert OpenCode2Adapter.dispatch_tool_name == "subagent"


# --- the session document ---------------------------------------------------------


def test_the_document_keeps_only_the_metadata_the_reader_reads(tmp_path: Path) -> None:
    project_root, database = stage_v2_project(tmp_path, "native")

    payload = _session_document(database, V2_PARENT, project_root)
    metadata = [
        (part["name"], part["state"]["metadata"])
        for entry in payload["messages"]
        if entry["type"] == "assistant"
        for part in entry["data"]["content"]
        if part.get("type") == "tool"
    ]

    assert ("subagent", {"sessionID": V2_CHILD, "status": "completed"}) in metadata
    assert all(meta == {} for name, meta in metadata if name.startswith("openphysics_"))


def _document_keys(documents) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str]]:
    keys: dict[str, set[str]] = {}
    part_keys: dict[str, set[str]] = {}
    state_keys: set[str] = set()
    for document in documents:
        for entry in document["messages"]:
            keys.setdefault(entry["type"], set()).update(entry["data"])
            for part in entry["data"].get("content") or []:
                part_keys.setdefault(part["type"], set()).update(part)
                state_keys.update(part.get("state") or {})
    return keys, part_keys, state_keys


@pytest.mark.parametrize(
    ("database_name", "checkout", "session_ids"),
    [
        ("native", "p1-fresh", (V2_PARENT, V2_CHILD)),
        ("serve", "p6-collide", (V2_MOVED_ONCE,)),
        ("capture", "p7-codemode", (V2_BACKGROUND_PARENT,)),
    ],
)
def test_the_document_keeps_only_what_the_reader_reads(
    tmp_path: Path, database_name: str, checkout: str, session_ids: tuple[str, ...]
) -> None:
    """An allow-list per row type: a skipped or unknown row keeps its time
    alone, and only `text` and `tool` parts travel."""
    project_root, database = stage_v2_project(tmp_path, database_name, checkout=checkout)
    keys, part_keys, state_keys = _document_keys(
        _session_document(database, session_id, project_root) for session_id in session_ids
    )

    allowed = {
        "user": {"time", "text", "skills"},
        "assistant": {"time", "content", "error"},
        "synthetic": {"time", "text"},
        "idle": {"time", "outcome"},
        "location-switched": {"time", "location", "previous"},
    }
    for row_type, found in keys.items():
        assert found <= allowed.get(row_type, {"time"}), row_type
    assert set(part_keys) <= {"text", "tool"}
    assert part_keys.get("text", {"type", "text"}) <= {"type", "text"}
    assert part_keys.get("tool", set()) <= {"type", "id", "name", "state", "time"}
    assert state_keys <= {"status", "input", "content", "metadata", "error"}


def test_an_unknown_row_type_and_part_type_add_nothing() -> None:
    row = {
        "id": "msg_new_kind", "type": "compaction", "seq": 1, "time_created": 1, "time_updated": 1,
        "data": json.dumps({"time": {"created": 1}, "text": "a summary", "summary": {"a": 1}}),
    }
    assistant = {
        "id": "msg_new_part", "type": "assistant", "seq": 2, "time_created": 2, "time_updated": 2,
        "data": json.dumps({"time": {"created": 2}, "tokens": 9, "content": [
            {"type": "file", "url": "file:///x"},
            {"type": "text", "text": "kept", "metadata": {"x": 1}},
        ]}),
    }

    assert transcripts._message_entry(row)["data"] == {"time": {"created": 1}}
    assert transcripts._message_entry(assistant)["data"] == {
        "time": {"created": 2},
        "content": [{"type": "text", "text": "kept"}],
    }


def test_the_document_trims_inside_the_rows_it_keeps(tmp_path: Path) -> None:
    """The allow-list reaches into the kept keys: a move keeps its two
    directories (the captured rows' `previous.projectID` and `subpath` go),
    a skill its id, name and text, a tool part the times, state keys and text
    content the reader reads."""
    project_root, database = stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    captured = [
        row["data"]
        for row in v2_rows(tmp_path / "v2", "capture", "session_message")
        if row["session_id"] == V2_BACKGROUND_PARENT and row["type"] == "location-switched"
    ]
    document = _session_document(database, V2_BACKGROUND_PARENT, project_root)
    moves = [entry["data"] for entry in document["messages"] if entry["type"] == "location-switched"]

    assert len(captured) == 2 and all({"projectID", "subpath"} <= set(row["previous"]) for row in captured)
    assert moves == [
        {
            "time": row["time"],
            "location": {"directory": row["location"]["directory"]},
            "previous": {"location": {"directory": row["previous"]["location"]["directory"]}},
        }
        for row in captured
    ]

    def entry(kind: str, data: dict) -> dict:
        row = {"id": f"msg_{kind}", "type": kind, "seq": 1, "time_created": 1, "time_updated": 1,
               "data": json.dumps(data)}
        return transcripts._message_entry(row)["data"]

    assert entry("location-switched", {
        "time": {"created": 1},
        "location": {"directory": "/a", "projectID": "p", "subpath": "s"},
        "previous": {"location": {"directory": "/b", "projectID": "q"}, "projectID": "q", "subpath": ""},
    }) == {
        "time": {"created": 1},
        "location": {"directory": "/a"},
        "previous": {"location": {"directory": "/b"}},
    }
    assert entry("user", {
        "time": {"created": 1}, "text": "hi",
        "skills": [{"id": "s", "name": "n", "text": "body", "source": "project"}],
    }) == {"time": {"created": 1}, "text": "hi", "skills": [{"id": "s", "name": "n", "text": "body"}]}
    assert entry("assistant", {"time": {"created": 1}, "content": [{
        "type": "tool", "id": "prt", "name": "write", "executed": True,
        "time": {"created": 1, "ran": 2, "completed": 3, "queued": 0},
        "state": {
            "status": "completed", "input": {"path": "/a"}, "title": "Write a",
            "content": [{"type": "text", "text": "out", "synthetic": True}, {"type": "image", "url": "x"}],
            "metadata": {"filepath": "/a", "diagnostics": {}},
        },
    }]}) == {"time": {"created": 1}, "content": [{
        "type": "tool", "id": "prt", "name": "write",
        "time": {"created": 1, "ran": 2, "completed": 3},
        "state": {
            "status": "completed", "input": {"path": "/a"},
            "content": [{"type": "text", "text": "out"}],
            "metadata": {"filepath": "/a"},
        },
    }]}


# --- the fixture itself ------------------------------------------------------------


def test_the_fixture_carries_the_shapes_its_manifest_claims() -> None:
    fixture = load_opencode_v2_fixture()
    databases = fixture["databases"]

    for name, database in databases.items():
        ids = {row["id"] for table in ("session_v2", "session") for row in database["tables"].get(table, [])}
        assert ids == set(database["sessions"]), name

    def rows(name: str) -> list[dict]:
        return databases[name]["tables"].get("session_message", [])

    types = {row["type"] for name in databases for row in rows(name)}
    assert {"user", "assistant", "idle", "synthetic", "system", "agent-switched", "location-switched"} <= types
    assert any(row["data"].get("skills") for row in rows("capture"))
    assert any(row["fork_session_id"] for row in databases["serve"]["tables"]["session_v2"])
    tools = {
        part.get("name")
        for name in databases
        for row in rows(name)
        if row["type"] == "assistant"
        for part in row["data"]["content"]
        if part.get("type") == "tool"
    }
    assert {"subagent", "write", "skill", "execute", "task"} <= tools
    assert "session_v2" not in databases["legacy-only"]["ddl"]
    assert databases["migrated"]["tables"]["session"] and databases["migrated"]["tables"]["session_v2"]


def test_the_fixture_names_no_machine() -> None:
    text = json.dumps(load_opencode_v2_fixture())

    assert "/home/" not in text
    assert text.count("{{ROOT}}") > 20
    # Every part id, a plugin's included, takes the repeated-digit shape.
    assert "prt_openphysics" not in text


def test_a_built_database_has_the_captured_indexes(tmp_path: Path) -> None:
    _, database = stage_v2_project(tmp_path, "capture")
    connection = sqlite3.connect(database)
    try:
        indexes = {
            row[0]: row[1]
            for row in connection.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index'")
        }
        row = next(r for r in v2_rows(tmp_path / "v2", "capture", "session_message"))
        with pytest.raises(sqlite3.IntegrityError):
            v2_insert(connection, "session_message", dict(row, id="msg_duplicate_seq"))
    finally:
        connection.close()

    assert "UNIQUE" in indexes["session_message_session_seq_idx"]
    assert "session_message_session_type_seq_idx" in indexes
