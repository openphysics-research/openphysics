"""What the service keeps of OpenCode 2 sessions, end to end.

The service persists what the watcher observes; discovery decides what is
read, never what is kept. On OpenCode 2 a session's directory is mutable and
an undo deletes rows, so a session the project observed can later read as
outside it, its move erased: everything the project stored from it stays.
Each case runs the real service and watcher over a database from the
OpenCode 2 capture.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher

_LOADER = Path(__file__).resolve().parents[3] / "unit" / "transcripts" / "opencode_fixture.py"
_spec = importlib.util.spec_from_file_location("_opencode_fixture_for_reconciliation", _LOADER)
assert _spec is not None and _spec.loader is not None
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)

pytestmark = pytest.mark.opencode_major(2)


def _service(project_root: Path, database: Path, tmp_path: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    adapter = OpenCode2Adapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path, data=tmp_path / "data", config=tmp_path / "config", database=database
        )
    )
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)
    return service


def _stored(service: BackendService) -> dict[str, dict]:
    return {row["session_id"]: row for row in service.store.list_sessions(limit=None)}


def _foreign(service: BackendService) -> set[str]:
    return {
        str(source.session_id)
        for source in service.transcripts.poll().discovery.classifications
        if source.membership_status == "foreign"
    }


def test_a_foreign_session_discovered_beside_a_stored_member_removes_nothing(
    tmp_path: Path,
) -> None:
    """The shared database holds other directories' sessions beside the
    project's: they are not read, and the member's stored rows stay."""
    project_root, database = fx.stage_v2_project(tmp_path, "migrated", checkout="p1-fresh")
    service = _service(project_root, database, tmp_path)

    service.sync_transcripts()
    assert set(_stored(service)) == {fx.MIGRATION_TURN}
    turns = service.store.list_session_turns(fx.MIGRATION_TURN)
    assert turns

    service.sync_transcripts()

    assert len(_foreign(service)) == 4
    assert set(_stored(service)) == {fx.MIGRATION_TURN}
    assert service.store.list_session_turns(fx.MIGRATION_TURN) == turns


_MOVES = {47, 48, 52, 53}


def _observed_before_its_moves(tmp_path: Path) -> tuple[Path, Path, BackendService]:
    """The capture's parent as it stood before its two moves, observed and
    stored with its background child: three turns, one delegation."""
    moves = _MOVES
    project_root, database = fx.stage_v2_project(
        tmp_path,
        "capture",
        message_filter=lambda row: not (
            row["session_id"] == fx.V2_BACKGROUND_PARENT and row["seq"] in moves
        ),
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_v2 SET directory = ? WHERE id = ?",
            (str(project_root), fx.V2_BACKGROUND_PARENT),
        )
        connection.execute(
            "UPDATE event_sequence SET seq = 43 WHERE aggregate_id = ?", (fx.V2_BACKGROUND_PARENT,)
        )
        connection.commit()
    finally:
        connection.close()
    service = _service(project_root, database, tmp_path)

    service.sync_transcripts()
    assert set(_stored(service)) == {fx.V2_BACKGROUND_PARENT, fx.V2_BACKGROUND_CHILD}
    assert len(service.store.list_session_turns(fx.V2_BACKGROUND_PARENT)) == 3
    assert len(service.store.list_session_delegations(fx.V2_BACKGROUND_PARENT)) == 1
    return project_root, database, service


def _move_out(tmp_path: Path, database: Path) -> None:
    """The two moves land (each a location-switched row and an idle row with
    no turn open), and the session's directory leaves the project."""
    final_directory = next(
        row["directory"]
        for row in fx.v2_rows(tmp_path / "v2", "capture", "session_v2")
        if row["id"] == fx.V2_BACKGROUND_PARENT
    )
    connection = sqlite3.connect(database)
    try:
        for row in fx.v2_rows(tmp_path / "v2", "capture", "session_message"):
            if row["session_id"] == fx.V2_BACKGROUND_PARENT and row["seq"] in _MOVES:
                fx.v2_insert(connection, "session_message", row)
        connection.execute(
            "UPDATE session_v2 SET directory = ? WHERE id = ?",
            (final_directory, fx.V2_BACKGROUND_PARENT),
        )
        connection.execute(
            "UPDATE event_sequence SET seq = 53 WHERE aggregate_id = ?", (fx.V2_BACKGROUND_PARENT,)
        )
        connection.commit()
    finally:
        connection.close()


def _undo(database: Path, session_id: str, boundary: int) -> None:
    """OpenCode 2.1.2's committed revert: every row from the boundary's `seq`
    on deleted (move rows included), the cursor moved past the stage and
    commit events, `time_updated` moved, the location not restored."""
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


def _parent_verdict(service: BackendService) -> tuple[str, str]:
    discovery = service.transcripts.poll().discovery
    assert fx.V2_BACKGROUND_PARENT not in {source.session_id for source in discovery.sources}
    [row] = [row for row in discovery.classifications if row.session_id == fx.V2_BACKGROUND_PARENT]
    return row.membership_status, row.membership_reason


def _kept(service: BackendService) -> tuple:
    return (
        _stored(service),
        service.store.list_session_turns(fx.V2_BACKGROUND_PARENT),
        service.store.list_session_delegations(fx.V2_BACKGROUND_PARENT),
    )


def test_a_stored_session_moved_out_twice_keeps_everything_stored(tmp_path: Path) -> None:
    _, database, service = _observed_before_its_moves(tmp_path)
    kept = _kept(service)

    _move_out(tmp_path, database)
    service.sync_transcripts()

    assert _parent_verdict(service) == ("foreign", "session_directory_outside_root")
    assert _kept(service) == kept


def test_a_stored_session_whose_move_an_undo_erased_keeps_everything_stored(
    tmp_path: Path,
) -> None:
    """The review's R1: observed in the project, moved out, then undone to a
    prompt before the move. The undo deletes the move rows and restores no
    location, so the session reads as one that was never the project's —
    and what the project stored from it stays, undone turns included. Moved
    back, it is read again."""
    project_root, database, service = _observed_before_its_moves(tmp_path)
    kept = _kept(service)
    _move_out(tmp_path, database)
    service.sync_transcripts()
    assert _kept(service) == kept

    _undo(database, fx.V2_BACKGROUND_PARENT, 35)
    service.sync_transcripts()

    assert _parent_verdict(service) == ("foreign", "session_directory_outside_root")
    assert _kept(service) == kept

    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_v2 SET directory = ?, time_updated = time_updated + 1 WHERE id = ?",
            (str(project_root), fx.V2_BACKGROUND_PARENT),
        )
        connection.commit()
    finally:
        connection.close()
    service.sync_transcripts()

    assert fx.V2_BACKGROUND_PARENT in {
        source.session_id for source in service.transcripts.poll().discovery.sources
    }
    [observed] = [
        session for session in service.transcripts.observe_sessions()
        if session.session_id == fx.V2_BACKGROUND_PARENT
    ]
    assert len(observed.turns) == 2
    assert _kept(service) == kept


def test_a_fork_yields_no_delegation_event(tmp_path: Path) -> None:
    project_root, database = fx.stage_v2_project(tmp_path, "serve", checkout="p1-fresh")
    service = _service(project_root, database, tmp_path)

    service.sync_transcripts()

    stored = _stored(service)
    assert set(stored) == {fx.V2_FORK}
    assert stored[fx.V2_FORK]["session_kind"] == "main"
    assert service.store.list_session_delegations(fx.V2_FORK) == []
    assert service.store.find_delegation_events_by_child(fx.V2_FORK) == []


def test_a_turn_an_undo_removed_stays_and_the_turns_read_in_the_order_they_happened(
    tmp_path: Path,
) -> None:
    """OpenCode's undo does not undo what the turn did to the graph, so a
    stored turn an undo removed stays. The replacement turn takes the undone
    one's place in the parse; the stored turns read by start time."""
    project_root, database = fx.stage_v2_project(tmp_path, "capture", checkout="p7-codemode")
    service = _service(project_root, database, tmp_path)
    service.sync_transcripts()
    before = [turn["turn_id"] for turn in service.list_session_turns(fx.V2_BACKGROUND_PARENT)]
    assert len(before) == 3

    rows = [
        row for row in fx.v2_rows(tmp_path / "v2", "capture", "session_message")
        if row["session_id"] == fx.V2_BACKGROUND_PARENT
    ]
    # Undo to the background child's completion notice, which opened turn 2.
    _undo(database, fx.V2_BACKGROUND_PARENT, 24)
    connection = sqlite3.connect(database)
    try:
        [cursor] = connection.execute(
            "SELECT seq FROM event_sequence WHERE aggregate_id = ?", (fx.V2_BACKGROUND_PARENT,)
        ).fetchone()
        later = max(row["time_created"] for row in rows) + 60_000
        for offset, row in enumerate(row for row in rows if row["seq"] in (35, 36, 43)):
            fx.v2_insert(
                connection,
                "session_message",
                dict(
                    row,
                    id=f"msg_zz_replacement_{offset}",
                    seq=cursor + 1 + offset,
                    time_created=later + offset,
                    time_updated=later + offset,
                ),
            )
        connection.execute(
            "UPDATE event_sequence SET seq = ? WHERE aggregate_id = ?",
            (cursor + 3, fx.V2_BACKGROUND_PARENT),
        )
        connection.execute(
            "UPDATE session_v2 SET time_updated = time_updated + 1 WHERE id = ?",
            (fx.V2_BACKGROUND_PARENT,),
        )
        connection.commit()
    finally:
        connection.close()

    service.sync_transcripts()

    [observed] = [
        session for session in service.transcripts.observe_sessions()
        if session.session_id == fx.V2_BACKGROUND_PARENT
    ]
    assert [turn.turn_id for turn in observed.turns] == [before[0], "msg_zz_replacement_0"]
    stored = service.list_session_turns(fx.V2_BACKGROUND_PARENT)
    assert [turn["turn_id"] for turn in stored] == [*before, "msg_zz_replacement_0"]
    assert [turn["turn_index"] for turn in stored] == [0, 1, 2, 1]


def test_a_child_moved_out_is_no_longer_listed_and_its_stored_delegation_stays(
    tmp_path: Path,
) -> None:
    """A child moved to another directory is that directory's session: the
    parent's next read lists no child and yields no event for it, while the
    child's rows and the delegation the project stored stay."""
    project_root, database = fx.stage_v2_project(tmp_path, "native")
    service = _service(project_root, database, tmp_path)
    service.sync_transcripts()
    stored = _stored(service)
    assert {fx.V2_PARENT, fx.V2_CHILD} <= set(stored)
    delegations = service.store.list_session_delegations(fx.V2_PARENT)
    assert [event["child_session_id"] for event in delegations] == [fx.V2_CHILD]

    elsewhere = (project_root.parent / "p6-collide").as_posix()
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session_v2 SET directory = ?, time_updated = time_updated + 1 WHERE id = ?",
            (elsewhere, fx.V2_CHILD),
        )
        # The parent changes too, so the service reads it again.
        connection.execute(
            "UPDATE session_v2 SET time_updated = time_updated + 1 WHERE id = ?", (fx.V2_PARENT,)
        )
        connection.execute(
            "UPDATE event_sequence SET seq = seq + 1 WHERE aggregate_id IN (?, ?)",
            (fx.V2_PARENT, fx.V2_CHILD),
        )
        connection.commit()
    finally:
        connection.close()
    service.sync_transcripts()

    assert fx.V2_CHILD in _foreign(service)
    [parent] = [
        session for session in service.transcripts.observe_sessions()
        if session.session_id == fx.V2_PARENT
    ]
    assert parent.delegation_events == []
    assert _stored(service) == stored
    assert service.store.list_session_delegations(fx.V2_PARENT) == delegations
