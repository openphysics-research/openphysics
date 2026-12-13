"""User-context staleness on the serve (``serve.user_context`` +
``state.stale_user_context``).

One threshold, two anchors: ``in_turn_seconds`` (the current turn's own age)
and ``dormancy_seconds`` (the gap between this turn's start and the user
interaction before it). The previous interaction resolves through this
session's prior turns, then the lineage predecessor's ingested turns, then
that row's serve bookkeeping, then the latest lineage-matching relay. All
anchors are derived from rows that already exist — liveness markers, ingested
turn records, serve cursors, relays — with no new storage.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from openphysics.project import ProjectPaths
from openphysics.service import STALE_USER_CONTEXT_SECONDS, BackendService

_MAIN_KEY = "orchestrator--assistant"


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _iso(delta: timedelta) -> str:
    return (
        (datetime.now(tz=UTC) - delta)
        .strftime("%Y-%m-%dT%H:%M:%S")
        + "Z"
    )


def _serve_user_context(service: BackendService, session_id: str) -> dict:
    payload = service.get_workflow_status(
        role_set=_MAIN_KEY, session_id=session_id, full=True
    )
    return payload["serve"].get("user_context") or {}


def _state_flag(service: BackendService, session_id: str, user_context: dict):
    return service._derive_serve_state(
        config=service.get_settings(),
        role_set_key=_MAIN_KEY,
        session_id=session_id,
        user_context=user_context or None,
    )


def test_resumption_after_long_gap_is_stale(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    old = _iso(timedelta(days=5))
    service.store.bind_main_session_role(
        session_id="S1", role_set=_MAIN_KEY, started_at=old
    )
    service.store.upsert_turn_records(
        "S1",
        [
            {"turn_id": "S1-t1", "turn_index": 1, "started_at": old},
            {
                "turn_id": "S1-t2",
                "turn_index": 2,
                "started_at": _iso(timedelta(days=4, hours=19)),
            },
        ],
    )
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    context = _serve_user_context(service, "S2")
    assert context["stale"] is True
    assert context["previous_anchor"] == "previous_session"
    expected = timedelta(days=4, hours=19).total_seconds()
    assert abs(context["dormancy_seconds"] - expected) < 120
    assert context["threshold_seconds"] == STALE_USER_CONTEXT_SECONDS

    state, details = _state_flag(service, "S2", context)
    assert state["state.stale_user_context"] is True
    assert details["state.stale_user_context"] == "4d since the user's last turn"


def test_quick_relaunch_is_not_stale(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    service.store.bind_main_session_role(
        session_id="S1", role_set=_MAIN_KEY, started_at=_iso(timedelta(minutes=30))
    )
    service.store.upsert_turn_records(
        "S1",
        [
            {
                "turn_id": "S1-t1",
                "turn_index": 1,
                "started_at": _iso(timedelta(minutes=10)),
            }
        ],
    )
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    context = _serve_user_context(service, "S2")
    assert context["stale"] is False
    assert context["previous_anchor"] == "previous_session"

    state, details = _state_flag(service, "S2", context)
    assert state["state.stale_user_context"] is False
    assert "state.stale_user_context" not in details


def test_predecessor_without_turns_falls_back_to_serve_bookkeeping(
    tmp_path: Path,
) -> None:
    service = _backend(tmp_path)
    service.store.bind_main_session_role(
        session_id="S1", role_set=_MAIN_KEY, started_at=_iso(timedelta(days=4))
    )
    with sqlite3.connect(ProjectPaths(tmp_path).db_path) as conn:
        conn.execute(
            "UPDATE agent_sessions SET last_served_at = ? WHERE session_id = 'S1'",
            (_iso(timedelta(days=4)),),
        )
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    context = _serve_user_context(service, "S2")
    assert context["stale"] is True
    assert context["previous_anchor"] == "previous_session"


def test_relay_anchor_when_no_predecessor(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    relay = service.store.upsert_communication(
        kind="relay", role_set=_MAIN_KEY, payload={"summary": "carried intent"}
    )
    with sqlite3.connect(ProjectPaths(tmp_path).db_path) as conn:
        conn.execute(
            "UPDATE communications SET created_at = ? WHERE id = ?",
            (_iso(timedelta(days=4)), relay["id"]),
        )
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    context = _serve_user_context(service, "S2")
    assert context["stale"] is True
    assert context["previous_anchor"] == "relay"


def test_relay_anchor_reads_the_callers_lineage(tmp_path: Path) -> None:
    """Split-AO: both mains relay. The Assistant successor anchors on the
    Assistant relay even though the Orchestrator's is newer."""
    service = _backend(tmp_path)
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    old = _iso(timedelta(days=4))
    assistant_relay = service.store.insert_relay(
        role_set="assistant", payload={"summary": "carried intent"}
    )
    service.store.insert_relay(role_set="orchestrator", payload={"summary": "newer"})
    with sqlite3.connect(ProjectPaths(tmp_path).db_path) as conn:
        conn.execute(
            "UPDATE communications SET created_at = ? WHERE id = ?",
            (old, assistant_relay["id"]),
        )
    service.store.bind_main_session_role(session_id="S2", role_set="assistant")
    service.store.mark_turn_running(session_id="S2")

    payload = service.get_workflow_status(
        role_set="assistant", session_id="S2", full=True
    )
    context = payload["serve"].get("user_context") or {}
    assert context["previous_anchor"] == "relay"
    assert context["previous_user_turn_at"] == old
    assert context["stale"] is True


def test_long_turn_churn_is_stale(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(
        session_id="S2", started_at=_iso(timedelta(hours=4))
    )

    context = _serve_user_context(service, "S2")
    assert context["stale"] is True
    assert context["previous_anchor"] is None
    assert context["in_turn_seconds"] >= 4 * 3600 - 120

    state, details = _state_flag(service, "S2", context)
    assert state["state.stale_user_context"] is True
    assert details["state.stale_user_context"] == "4h since the user's last turn"


def test_fresh_first_session_is_not_stale(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    context = _serve_user_context(service, "S2")
    assert context["stale"] is False
    assert context["previous_user_turn_at"] is None
    assert context["dormancy_seconds"] is None


def test_dashboard_serve_carries_no_user_context(tmp_path: Path) -> None:
    service = _backend(tmp_path)
    payload = service.get_workflow_status(full=True)
    assert "user_context" not in payload["serve"]
