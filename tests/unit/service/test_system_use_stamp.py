"""The install-level last-use stamp and the serve key it drives.

``system_use`` measures use in sittings: the previous sitting's end is the
reference every serve inside the current sitting reads, so the refresher and
staffing pokes fire on each main's opening serve of a sitting that follows a
first use or a long gap, and never again inside it.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openphysics import system_use
from openphysics.service import BackendService
from openphysics.system_use import (
    REFRESH_GAP_SECONDS,
    SITTING_WINDOW_SECONDS,
    read_system_use,
    touch_system_use,
)

_T0 = datetime(2026, 9, 7, 9, 0, tzinfo=timezone.utc)
_MAIN_KEY = "orchestrator--assistant"
_POKES = {"status_instruction.staffing_choice", "status_instruction.system_refresher"}


def _stamp(tmp_path: Path) -> Path:
    return tmp_path / "openphysics" / "last_use.json"


# --- the stamp on its own ---------------------------------------------------


def test_a_missing_stamp_is_a_first_use(tmp_path: Path) -> None:
    use = read_system_use(_stamp(tmp_path), now=_T0)
    assert use.first_use is True and use.gap_seconds is None and use.refresh_due


def test_the_first_sitting_stays_a_first_use_until_it_ends(tmp_path: Path) -> None:
    path = _stamp(tmp_path)
    touch_system_use(path, now=_T0)
    # A second main opening inside the sitting reads the same first use.
    assert read_system_use(path, now=_T0 + timedelta(hours=1)).first_use is True
    # The next sitting reads a gap measured from the first sitting's end.
    later = _T0 + timedelta(days=2)
    use = read_system_use(path, now=later)
    assert use.first_use is False
    assert use.gap_seconds == int((later - _T0).total_seconds())
    assert not use.refresh_due


def test_a_new_sitting_rolls_the_previous_one_forward(tmp_path: Path) -> None:
    path = _stamp(tmp_path)
    touch_system_use(path, now=_T0)
    touch_system_use(path, now=_T0 + timedelta(hours=2))  # same sitting
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["previous_sitting_ended_at"] is None
    end = _T0 + timedelta(hours=2)
    touch_system_use(path, now=end + timedelta(seconds=SITTING_WINDOW_SECONDS + 1))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert datetime.fromisoformat(data["previous_sitting_ended_at"]) == end


def test_a_long_gap_is_due_for_the_whole_next_sitting(tmp_path: Path) -> None:
    path = _stamp(tmp_path)
    touch_system_use(path, now=_T0)
    back = _T0 + timedelta(seconds=REFRESH_GAP_SECONDS)
    assert read_system_use(path, now=back).refresh_due
    touch_system_use(path, now=back)  # the Orchestrator's opening serve
    use = read_system_use(path, now=back + timedelta(minutes=5))  # the Assistant's
    assert use.refresh_due and use.gap_seconds == REFRESH_GAP_SECONDS + 300
    # Well after this sitting ends, the reference has moved: not due.
    assert not read_system_use(path, now=back + timedelta(days=1)).refresh_due


def test_a_corrupt_stamp_reads_as_a_first_use(tmp_path: Path) -> None:
    path = _stamp(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert read_system_use(path, now=_T0).first_use is True
    touch_system_use(path, now=_T0)  # overwrites rather than raising
    assert read_system_use(path, now=_T0 + timedelta(days=1)).first_use is False


def test_the_key_is_registered_for_serve_time() -> None:
    from openphysics.skills.composer.state_namespaces import (
        SERVE_STATE_KEYS,
        delivery_time_error,
    )

    assert "state.system_refresh_due" in SERVE_STATE_KEYS
    assert delivery_time_error("state.system_refresh_due", "serve") is None
    assert delivery_time_error("state.system_refresh_due", "compose") is not None


# --- through the serve ------------------------------------------------------


def _main(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()  # role-set subscription resolution reads the manifest
    return service


def _instruction_ids(result: dict) -> set[str]:
    return {
        item["fragment_id"]
        for block in result["subscriptions"].values()
        for item in block.get("instructions", [])
    }


def _age_stamp(days: int) -> None:
    """Rewrite the (fixture-isolated) stamp as a sitting that ended ``days`` ago."""
    path = system_use.last_use_path()
    ended = datetime.now(timezone.utc) - timedelta(days=days)
    path.write_text(
        json.dumps(
            {"sitting_last_touch_at": ended.isoformat(), "previous_sitting_ended_at": None}
        ),
        encoding="utf-8",
    )


def test_an_established_user_gets_neither_poke(project_root: Path) -> None:
    service = _main(project_root)
    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert not (_POKES & _instruction_ids(result))
    assert result["serve"]["system_use"]["first_use"] is False
    # Current use: the block is empty and the render says nothing about it.
    assert result["subscriptions"]["system_use"]["status"] == "empty"
    rendered = service.formatting.format_workflow_get_status(result)
    assert "last used" not in rendered and "First use of OpenPhysics" not in rendered


def test_a_first_use_ships_both_pokes_on_each_opening_serve(project_root: Path) -> None:
    service = _main(project_root)
    system_use.last_use_path().unlink()
    first = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert _POKES <= _instruction_ids(first)
    # The block states the datum the bodies act on; the pokes ride it.
    block = first["subscriptions"]["system_use"]
    assert block["status"] == "available"
    assert block["summary"] == "First use of OpenPhysics on this machine."
    assert {item["fragment_id"] for item in block["instructions"]} >= _POKES
    assert first["serve"]["system_use"]["first_use"] is True
    rendered = service.formatting.format_workflow_get_status(first)
    assert "First use of OpenPhysics on this machine." in rendered
    # The bodies ship with their skill tokens expanded for the harness.
    staffing = next(
        item["body"]
        for item in block["instructions"]
        if item["fragment_id"] == "status_instruction.staffing_choice"
    )
    assert "{{" not in staffing and "the `openphysics-config` skill" in staffing
    # Inside the session the edge is held: no instruction, no standing line —
    # the predicate needs the session's first serve.
    second = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert not (_POKES & _instruction_ids(second))
    assert not {e["fragment_id"] for e in second["serve"].get("standing", [])} & _POKES
    # Another main opening inside the same sitting still hears it.
    other = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s2")
    assert _POKES <= _instruction_ids(other)


def test_a_long_gap_ships_both_pokes_and_a_short_one_does_not(project_root: Path) -> None:
    service = _main(project_root)
    _age_stamp(days=100)
    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert _POKES <= _instruction_ids(result)
    assert result["serve"]["system_use"]["gap_seconds"] >= 100 * 86400
    assert result["subscriptions"]["system_use"]["summary"] == "OpenPhysics last used 100 days ago."
    _age_stamp(days=30)
    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s3")
    assert not (_POKES & _instruction_ids(result))


def test_the_serve_touches_the_stamp(project_root: Path) -> None:
    path = system_use.last_use_path()
    before = json.loads(path.read_text(encoding="utf-8"))["sitting_last_touch_at"]
    _main(project_root).get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    after = json.loads(path.read_text(encoding="utf-8"))["sitting_last_touch_at"]
    assert after >= before


def _split_mains(service: BackendService) -> None:
    """Two single-role mains in place of the merged one; subagents untouched."""
    config = service.store.load_config()
    subagents = [m for m in config["staff"] if m.get("slot") != "main"]
    mains = [
        {
            "uid": f"main-{role}",
            "slot": "main",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for role in ("orchestrator", "assistant")
    ]
    config["staff"] = mains + subagents
    service.store.save_config(config)
    service.compose_skills()


def test_a_split_orchestrator_points_at_the_assistant(project_root: Path) -> None:
    service = _main(project_root)
    _split_mains(service)
    system_use.last_use_path().unlink()
    orchestrator = _instruction_ids(
        service.get_workflow_status(role_set="orchestrator", session_id="o1")
    )
    assert "status_instruction.system_refresher_orchestrator" in orchestrator
    assert not (_POKES & orchestrator)
    assistant = _instruction_ids(
        service.get_workflow_status(role_set="assistant", session_id="a1")
    )
    assert _POKES <= assistant
    assert "status_instruction.system_refresher_orchestrator" not in assistant


def test_the_joint_main_emits_the_assistant_styled_poke(project_root: Path) -> None:
    service = _main(project_root)
    system_use.last_use_path().unlink()
    ids = _instruction_ids(service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1"))
    assert "status_instruction.system_refresher" in ids
    assert "status_instruction.system_refresher_orchestrator" not in ids
