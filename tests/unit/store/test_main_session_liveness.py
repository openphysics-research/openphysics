"""Unit tests for band-3 main-thread identity + liveness on ``agent_sessions``.

Covers the store writers added for the main-thread liveness/identity subsystem:
born-certain identity binding (with latest-role_set-wins), the born-certain
clobber guard against transcript re-observation, turn liveness on/off + the
``liveness`` revision bump, the same-role main-bind supersede, and the
full-snapshot served marker.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from openphysics.store import ensure_project


def _iso(offset_seconds: int = 0) -> str:
    when = datetime.now(tz=UTC) + timedelta(seconds=offset_seconds)
    return when.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row(store, session_id: str):
    return next(
        (s for s in store.list_sessions(limit=50) if s["session_id"] == session_id),
        None,
    )


def test_bind_main_session_role_is_born_certain(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    row = _row(store, "main-O")
    assert row is not None
    assert row["session_kind"] == "main"
    assert row["role_attribution"] == "orchestrator"
    assert row["role_attribution_confidence"] == "certain"


def test_bind_main_session_role_latest_wins(project_root: Path) -> None:
    # An AO split->joint switch on a continuing thread updates the bound key.
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator--assistant")
    row = _row(store, "main-O")
    assert row["role_attribution"] == "orchestrator--assistant"
    assert row["role_attribution_confidence"] == "certain"


def test_certain_main_identity_survives_watcher_reobservation(project_root: Path) -> None:
    # The clobber guard: upsert_session_record (the transcript watcher's writer)
    # must not demote a born-certain main identity back to unattributed.
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    store.upsert_session_record(
        {
            "session_id": "main-O",
            "session_kind": "unknown",
            "role_attribution": None,
            "role_attribution_confidence": "unattributed",
            "provider": "claude_code",
            "started_at": _iso(),
        }
    )
    row = _row(store, "main-O")
    assert row["role_attribution_confidence"] == "certain"
    assert row["role_attribution"] == "orchestrator"
    assert row["session_kind"] == "main"


def test_non_certain_row_still_enriched_by_reobservation(project_root: Path) -> None:
    # The guard only floors at 'certain'; a non-certain row is still updated.
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="main-O")  # seeds 'main'/'unattributed'
    store.upsert_session_record(
        {
            "session_id": "main-O",
            "session_kind": "main",
            "role_attribution": "orchestrator",
            "role_attribution_confidence": "probable",
            "started_at": _iso(),
        }
    )
    row = _row(store, "main-O")
    assert row["role_attribution_confidence"] == "probable"
    assert row["role_attribution"] == "orchestrator"


def test_turn_liveness_on_off_bumps_revision(project_root: Path) -> None:
    store = ensure_project(project_root)
    before = store.get_revision("liveness")
    store.mark_turn_running(session_id="main-O")
    assert _row(store, "main-O")["current_turn_started_at"] is not None
    after_on = store.get_revision("liveness")
    assert after_on > before
    store.mark_turn_idle(session_id="main-O")
    assert _row(store, "main-O")["current_turn_started_at"] is None
    assert store.get_revision("liveness") > after_on


def test_mark_turn_idle_is_idempotent(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="main-O")
    store.mark_turn_idle(session_id="main-O")
    rev = store.get_revision("liveness")
    store.mark_turn_idle(session_id="main-O")  # already idle -> no bump
    assert store.get_revision("liveness") == rev


def test_bind_supersedes_stale_same_role_sibling(project_root: Path) -> None:
    # A fresh main session binding role R clears the stale turn-liveness marker
    # of another main session on the same role (a /clear respawn), and bumps liveness.
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="orch-old")  # set marker
    store.bind_main_session_role(session_id="orch-old", role_set="orchestrator")
    rev = store.get_revision("liveness")
    store.bind_main_session_role(session_id="orch-new", role_set="orchestrator")
    assert _row(store, "orch-old")["current_turn_started_at"] is None  # superseded
    assert store.get_revision("liveness") > rev  # a row cleared -> bump


def test_bind_does_not_clear_split_ao_peer(project_root: Path) -> None:
    # The supersede is role-scoped: binding orchestrator must not clear a live
    # assistant peer (distinct role_attribution).
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="asst")
    store.bind_main_session_role(session_id="asst", role_set="assistant")
    store.bind_main_session_role(session_id="orch", role_set="orchestrator")
    assert _row(store, "asst")["current_turn_started_at"] is not None


def test_bind_joint_key_does_not_clear_split_orchestrator(project_root: Path) -> None:
    # role_attribution is an exact-string match: a joint-AO bind
    # (orchestrator--assistant) must NOT clear a live split-AO orchestrator peer.
    # Guards against a future role-key normalization that might conflate the two.
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="split-orch")
    store.bind_main_session_role(session_id="split-orch", role_set="orchestrator")
    store.bind_main_session_role(session_id="joint", role_set="orchestrator--assistant")
    assert _row(store, "split-orch")["current_turn_started_at"] is not None


def test_bind_does_not_clear_own_marker(project_root: Path) -> None:
    # Self-excluded: binding a session that already has a running marker must not
    # clear its own marker (the identity/liveness orthogonality invariant).
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="orch")
    store.bind_main_session_role(session_id="orch", role_set="orchestrator")
    assert _row(store, "orch")["current_turn_started_at"] is not None


def test_bind_does_not_match_null_role_marker(project_root: Path) -> None:
    # Documents the residual: a mark_turn_running-only (NULL-role) session's marker
    # is not matched by a different session's role-R bind (role_attribution is NULL).
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="null-role")  # seeds role_attribution NULL
    assert _row(store, "null-role")["role_attribution"] is None
    store.bind_main_session_role(session_id="orch", role_set="orchestrator")
    assert _row(store, "null-role")["current_turn_started_at"] is not None


def test_bind_without_stale_peer_does_not_bump_liveness(project_root: Path) -> None:
    # Revision-bump guard: a bind that clears no stale peer must not bump liveness
    # (parity with mark_turn_idle's idempotence).
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="orch", role_set="orchestrator")
    rev = store.get_revision("liveness")
    store.bind_main_session_role(session_id="orch2", role_set="assistant")  # no same-role peer
    assert store.get_revision("liveness") == rev


def test_concurrent_same_role_mains_supersede(project_root: Path) -> None:
    # Documents the accepted transient: two same-role mains — S2's bind clears live
    # peer S1's marker (cosmetic false-idle until S1's next turn-start). Single-main
    # enforcement is retired, so this is a structurally-allowed configuration.
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="orch-1")
    store.bind_main_session_role(session_id="orch-1", role_set="orchestrator")
    store.mark_turn_running(session_id="orch-2")  # a second live orchestrator window
    store.bind_main_session_role(session_id="orch-2", role_set="orchestrator")
    # orch-1's marker is superseded by orch-2's bind (the documented cosmetic case).
    assert _row(store, "orch-1")["current_turn_started_at"] is None
    assert _row(store, "orch-2")["current_turn_started_at"] is not None


def test_full_snapshot_marker_first_true_then_false(project_root: Path) -> None:
    store = ensure_project(project_root)
    assert store.mark_session_served_full_snapshot("main-O") is True
    assert store.mark_session_served_full_snapshot("main-O") is False
    # A different (fresh, e.g. post-/clear) session id is independently fresh.
    assert store.mark_session_served_full_snapshot("main-A") is True


def test_identity_and_liveness_are_orthogonal(project_root: Path) -> None:
    # Binding identity must not clear a running marker, and a turn write must not
    # clobber a certain identity.
    store = ensure_project(project_root)
    store.mark_turn_running(session_id="main-O")
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    row = _row(store, "main-O")
    assert row["current_turn_started_at"] is not None
    assert row["role_attribution"] == "orchestrator"
    assert row["role_attribution_confidence"] == "certain"
    # A subsequent turn write keeps the certain identity.
    store.mark_turn_idle(session_id="main-O")
    store.mark_turn_running(session_id="main-O")
    row = _row(store, "main-O")
    assert row["role_attribution_confidence"] == "certain"
    assert row["role_attribution"] == "orchestrator"
