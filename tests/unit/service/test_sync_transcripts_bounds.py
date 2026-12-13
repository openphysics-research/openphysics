"""What one transcript-sync tick is willing to do.

Two costs measured on a real project, both of them the same mistake — treating
every unresolved row as this tick's business:

- a fresh daemon over a 16k-row backlog wrote one attribution log line per
  queued row through the file lock before its first pass ended, and ten
  daemons at once raced on that lock;
- a pass could not be interrupted, so a daemon told to stop logged
  `daemon_stopped` and then held a core until the pass finished.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.providers.base import ChangeAttribution
from openphysics.service import BackendService

_ATTRIBUTION_EVENTS = {"change_unattributed", "change_attribution_ambiguous"}


def _stamp(moment: datetime) -> str:
    return (
        moment.astimezone(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _seed_backlog(service: BackendService, count: int, age: timedelta) -> None:
    """Unresolved agent rows old enough that no live call can reach them."""
    created = _stamp(datetime.now(tz=UTC) - age)
    with sqlite3.connect(service.paths.db_path) as conn:
        for index in range(count):
            conn.execute(
                """
                INSERT INTO change_log (
                    uid, attribution_status, node_label_snapshot, target_kind,
                    operation, actor, created_at
                ) VALUES (?, 'unattributed', ?, 'node', 'create', 'agent', ?)
                """,
                (uuid.uuid4().hex, f"OLD_{index}", created),
            )


def test_a_first_tick_over_a_pre_reported_backlog_logs_no_attribution_lines(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _seed_backlog(service, 200, timedelta(days=10))

    service.sync_transcripts()

    lines = [
        record
        for record in read_log_records(service.paths)
        if record["event"] in _ATTRIBUTION_EVENTS
    ]
    assert lines == [], (
        "rows outside every window are not re-scored, so a fresh daemon "
        "reports nothing for a backlog it cannot move"
    )


def test_a_young_row_still_reaches_the_matcher(project_root: Path) -> None:
    """The control: the bound is on age and evidence, not on the pass."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_YOUNG",
        description="d",
        content=r"$x$",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    seen: list[int] = []
    original = service.provider.match_change_attribution

    def _spy(change_rows, sessions, *, should_stop=None):
        seen.append(len(change_rows))
        return original(change_rows, sessions, should_stop=should_stop)

    service.provider.match_change_attribution = _spy  # type: ignore[method-assign]
    service.sync_transcripts()
    assert seen and seen[0] >= 1


def test_the_stop_flag_ends_a_pass_and_nothing_is_applied(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_STOPPED",
        description="d",
        content=r"$x$",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    applied: list[int] = []
    monkeypatch.setattr(
        service.store,
        "apply_change_attributions",
        lambda rows: applied.append(len(rows)) or len(rows),
    )

    def _stopped_mid_pass(change_rows, sessions, *, should_stop=None):
        # What a real scorer does once the flag turns: return the prefix it
        # scored and leave the rest of the queue alone.
        service._stop_requested.set()
        return [
            ChangeAttribution(
                change_id=str(change_rows[0]["change_id"]),
                status="certain",
                explanation="partial",
                session_id="session-x",
            )
        ]

    monkeypatch.setattr(
        service.provider, "match_change_attribution", _stopped_mid_pass
    )

    summary = service.sync_transcripts()

    assert applied == [], "a partial pass is not applied"
    assert summary["attributions_updated"] == 0
    row = next(
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.node_label_snapshot == "NODE_STOPPED"
    )
    assert row.attribution_status == "unattributed"
    assert row.session_id is None


def test_the_stop_flag_short_circuits_the_pass_entirely(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service._stop_requested.set()

    assert service.sync_transcripts() == {
        "changed_sources": 0,
        "sessions": 0,
        "attributions_updated": 0,
        "provenance_inserted": 0,
    }


def test_a_persistently_unresolvable_young_row_lets_the_loop_rest(
    project_root: Path,
) -> None:
    """The queue's own answer must not read as fresh evidence.

    `apply_change_attributions` writes session, turn and status
    unconditionally, so re-applying a row's own persisted verdict still counts
    as a write and still bumps the `changes` revision — which is one of the
    sync's own quiet-gate inputs. A young row no transcript can resolve would
    then wake the loop on every tick forever, which is the cost this stage
    exists to remove.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="NODE_UNRESOLVABLE",
        description="d",
        content=r"$x$",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )

    first = service.sync_transcripts()
    assert "skipped" not in first, "the first tick sweeps the young row"

    before = service.store.get_revision("changes")
    second = service.sync_transcripts()
    assert second.get("skipped") is True, (
        "nothing moved, so the tick after the sweep rests"
    )
    assert service.store.get_revision("changes") == before, (
        "a verdict equal to the persisted one is not written"
    )
