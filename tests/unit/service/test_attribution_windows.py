"""Which `change_log` rows one sync tick puts in front of the matcher.

A candidate call at time `t` can attribute only rows whose `created_at` lies
within `CHANGE_ATTRIBUTION_WINDOW_SECONDS` of `t`. Re-scoring every unresolved
row against every parsed call regardless is what made a two-week project's sync
pass take minutes and hold a core flat
(`transcript-sync-rematches-the-whole-backlog-every-tick`). So a tick selects
the young rows and the rows inside the widened span of the calls it parsed for
the first time — and nothing else.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from openphysics.providers._attribution import CHANGE_ATTRIBUTION_WINDOW_SECONDS
from openphysics.service import BackendService

_WINDOW = timedelta(seconds=CHANGE_ATTRIBUTION_WINDOW_SECONDS)


def _stamp(moment: datetime) -> str:
    return (
        moment.astimezone(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _seed_rows(service: BackendService, moments: list[datetime]) -> list[str]:
    """Write one unresolved agent row per moment, straight into the table.

    Written with SQL rather than through the store's write path: the point is
    the selection query over a backlog, and ten thousand real node writes would
    cost minutes to prove a `WHERE` clause.
    """
    labels: list[str] = []
    with sqlite3.connect(service.paths.db_path) as conn:
        for index, moment in enumerate(moments):
            label = f"ROW_{index}"
            labels.append(label)
            conn.execute(
                """
                INSERT INTO change_log (
                    uid, attribution_status, node_label_snapshot, target_kind,
                    operation, actor, created_at
                ) VALUES (?, 'unattributed', ?, 'node', 'create', 'agent', ?)
                """,
                (uuid.uuid4().hex, label, _stamp(moment)),
            )
    return labels


def _selected(service: BackendService, windows) -> set[str]:
    """The seeded rows the query returns. Initialization writes agent rows of
    its own, which carry no node label; they are not what these tests measure.
    """
    rows = service.store.list_change_rows_for_attribution(windows=windows)
    return {
        str(row["node_label_snapshot"])
        for row in rows
        if str(row["node_label_snapshot"] or "").startswith("ROW_")
    }


def test_a_two_week_backlog_selects_only_the_young_rows(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    now = datetime.now(tz=UTC)
    # Ten thousand rows spread over a fortnight, and one written a minute ago.
    moments = [
        now - timedelta(days=14) + timedelta(seconds=index * 120)
        for index in range(10_000)
    ]
    moments.append(now - timedelta(minutes=1))
    _seed_rows(service, moments)

    selected = _selected(service, service._attribution_windows([]))

    assert "ROW_10000" in selected, "a row written a minute ago is still open"
    assert "ROW_0" not in selected, "a fortnight-old row is not re-scored"
    # Only the tail whose own attribution window is still open, plus the clock
    # slack, may be selected — not the backlog.
    assert len(selected) < 50, len(selected)


def test_a_parsed_span_selects_rows_of_any_age_inside_it(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    now = datetime.now(tz=UTC)
    old = now - timedelta(days=9)
    moments = [
        old - _WINDOW - timedelta(minutes=5),  # ROW_0: just outside the span
        old,                                   # ROW_1: inside
        old + timedelta(minutes=30),           # ROW_2: inside
        # Just past the span's own widened end (its last call plus a window).
        old + timedelta(minutes=30) + _WINDOW + timedelta(minutes=5),  # ROW_3
        now - timedelta(days=4),               # ROW_4: old, no span over it
    ]
    _seed_rows(service, moments)

    windows = service._attribution_windows([(old, old + timedelta(minutes=30))])
    selected = _selected(service, windows)

    assert selected == {"ROW_1", "ROW_2"}


def test_a_call_without_a_timestamp_selects_everything(project_root: Path) -> None:
    """Nothing bounds which rows an undated call could have written, so the
    honest window is the whole table."""
    service = BackendService(project_root)
    service.initialize_project()
    now = datetime.now(tz=UTC)
    _seed_rows(service, [now - timedelta(days=30), now - timedelta(minutes=1)])

    windows = service._attribution_windows([(None, None)])
    assert _selected(service, windows) == {"ROW_0", "ROW_1"}


def test_no_windows_selects_nothing(project_root: Path) -> None:
    """There is no unbounded form of the query: a caller with nothing to score
    passes no windows and reads no rows."""
    service = BackendService(project_root)
    service.initialize_project()
    _seed_rows(service, [datetime.now(tz=UTC)])

    assert service.store.list_change_rows_for_attribution(windows=[]) == []
