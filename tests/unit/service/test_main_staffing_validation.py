"""Write-layer guards on the main staffing (``BackendService.update_staff_setting``).

The daemon ``POST /settings/staff`` and the AO flip both route through
``update_staff_setting``; it is the only path a user persists a staffing, so the
v0.1 main-slot guards sit here rather than in ``build_staff_plan`` (which composes
on every turn over partial rosters). Two guards: a non-main-agent role may not ride
a main, and the Orchestrator must be staffed on a main. The deferred relaxation for
richer main configurations is deferred cleanup.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _main(uid: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": "main", "enabled": True, "roles": roles,
            "model": None, "effort": None}


def _sub(uid: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": "subagent", "enabled": True, "roles": roles,
            "model": None, "effort": None}


def test_split_ao_staffing_is_accepted(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Orchestrator + Assistant as two mains plus a subagent — the canonical split-AO.
    service.update_staff_setting(
        [_main("m-orch", ["orchestrator"]), _main("m-asst", ["assistant"]),
         _sub("s-calc", ["calculator"])]
    )


def test_joint_ao_staffing_is_accepted(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_staff_setting([_main("m", ["orchestrator", "assistant"])])


def test_non_main_role_on_main_slot_is_rejected(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    with pytest.raises(ValidationError, match="calculator"):
        service.update_staff_setting([_main("m", ["orchestrator", "calculator"])])


def test_missing_orchestrator_is_rejected(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Assistant-only main — no dispatcher.
    with pytest.raises(ValidationError, match="Orchestrator"):
        service.update_staff_setting([_main("m", ["assistant"])])


def test_orchestrator_without_assistant_is_accepted(project_root: Path) -> None:
    # v0.1: the Assistant is optional on the main (degraded but runnable). Whether
    # to require it too is a pending cleanup.
    service = BackendService(project_root)
    service.initialize_project()
    service.update_staff_setting([_main("m", ["orchestrator"])])


def test_empty_staff_is_rejected(project_root: Path) -> None:
    # An empty staff has no Orchestrator (no main at all) — the unrunnable case the
    # second guard exists to prevent. It must not slip past on an emptiness short-circuit.
    service = BackendService(project_root)
    service.initialize_project()
    with pytest.raises(ValidationError, match="Orchestrator"):
        service.update_staff_setting([])


def test_only_subagents_is_rejected(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    with pytest.raises(ValidationError, match="Orchestrator"):
        service.update_staff_setting([_sub("s", ["calculator"])])


def test_assistant_orchestrator_flip_routes_through_validation(project_root: Path) -> None:
    """The AO flip persists through the validated write path, so the main-staffing
    guards hold for it too — a well-formed flip always passes (rewrite_main_staff
    emits a full AO main)."""
    service = BackendService(project_root)
    service.initialize_project()
    # Start from a custom shape (calculator riding a main) written below the guard,
    # then flip: the rewrite demotes calculator and the validated write accepts it.
    service.store.update_staff_setting(
        [_main("m", ["orchestrator", "calculator"]), _main("a", ["assistant"])]
    )
    service.set_assistant_orchestrator("split")
    staff = service.get_settings()["staff"]
    main_roles = {r for e in staff if e["slot"] == "main" for r in e["roles"]}
    assert main_roles == {"orchestrator", "assistant"}
    assert any(e["slot"] == "subagent" and "calculator" in e["roles"] for e in staff)
