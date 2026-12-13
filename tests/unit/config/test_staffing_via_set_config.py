"""Staffing through `setting.set_config`: the always-staged member patch.

The `staff` path takes a mapping keyed by subagent member role-set key,
patching model and effort. It never applies directly — every write stages as
the ordinary pending config edit and rides its accept gate. Main members are
not addressable (their model and effort are the harness session's own) and no
member is switched off through the patch. The user-global layer is isolated by
the autouse fixture.
"""

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


def _service(project_root) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _subagent_models(service: BackendService) -> set:
    return {
        m.get("model")
        for m in service.get_settings()["staff"]
        if m["slot"] == "subagent"
    }


def test_staff_patch_always_stages_even_at_default(project_root):
    service = _service(project_root)

    result = service.set_config(
        values={"staff": {"calculator": {"model": "haiku"}}}
    )
    assert result["ok"] is True
    (outcome,) = result["outcomes"]
    assert outcome == {"path": "staff", "status": "staged"}
    # Nothing applied: the roster still inherits.
    assert "haiku" not in _subagent_models(service)
    # It rides the ordinary pending edit and its attention item.
    pending = service.get_pending_config_edit()
    assert "staff" in pending["fields"]
    attention = service.get_attention()
    assert any(
        i.get("type") == "config_pending_edit" and "staff" in i.get("id", "")
        for i in attention.get("items", [])
    )


def test_accept_applies_patch_onto_current_roster(project_root):
    service = _service(project_root)
    service.set_config(
        values={"staff": {"calculator": {"model": "haiku", "effort": "low"}}}
    )

    # The roster moves between stage and accept: the patch applies onto the
    # roster as it stands at accept (the click is the decision).
    drifted = [dict(m) for m in service.get_settings()["staff"]]
    for m in drifted:
        if m["roles"] == ["coder"]:
            m["model"] = "opus"
    service.update_staff_setting(drifted)

    resolved = service.resolve_pending_config_edit(accept=True)
    assert resolved["ok"] is True and resolved["accepted"] is True
    by_roles = {tuple(m["roles"]): m for m in service.get_settings()["staff"]}
    assert by_roles[("calculator",)]["model"] == "haiku"
    assert by_roles[("calculator",)]["effort"] == "low"
    assert by_roles[("coder",)]["model"] == "opus"  # drift preserved
    assert service.get_pending_config_edit() is None


def test_reject_discards_without_applying(project_root):
    service = _service(project_root)
    service.set_config(values={"staff": {"calculator": {"model": "haiku"}}})
    resolved = service.resolve_pending_config_edit(accept=False)
    assert resolved["ok"] is True and resolved["accepted"] is False
    assert "haiku" not in _subagent_models(service)
    assert service.get_pending_config_edit() is None


def test_bad_selectors_and_fields_reject_whole(project_root):
    service = _service(project_root)

    # Main agents are the harness session's own: neither the merged main's
    # key nor a role inside it addresses anything.
    result = service.set_config(
        values={"staff": {"orchestrator--assistant": {"model": "opus"}}}
    )
    (outcome,) = result["outcomes"]
    assert outcome["status"] == "rejected"
    assert "main agent" in outcome["message"]
    assert service.get_pending_config_edit() is None
    result = service.set_config(values={"staff": {"orchestrator": {"model": "opus"}}})
    assert result["outcomes"][0]["status"] == "rejected"
    assert "no staffed subagent member" in result["outcomes"][0]["message"]

    # Unknown member.
    result = service.set_config(values={"staff": {"archivist": {"model": "opus"}}})
    assert result["outcomes"][0]["status"] == "rejected"
    assert "matches no staffed subagent member" in result["outcomes"][0]["message"]

    # Roster surgery is not a patchable field.
    result = service.set_config(
        values={"staff": {"calculator": {"roles": ["coder"]}}}
    )
    assert result["outcomes"][0]["status"] == "rejected"
    assert "roster surgery stays with the user" in result["outcomes"][0]["message"]

    # Sub-paths are not addressable.
    result = service.set_config(values={"staff.calculator.model": "haiku"})
    assert result["outcomes"][0]["status"] == "rejected"

    # No member is switched off through the patch.
    result = service.set_config(values={"staff": {"calculator": {"enabled": False}}})
    assert result["outcomes"][0]["status"] == "rejected"
    assert "only model and effort" in result["outcomes"][0]["message"]


def test_accept_revalidates_against_current_roster(project_root):
    service = _service(project_root)
    service.set_config(values={"staff": {"scout": {"model": "haiku"}}})

    # The named member vanishes before the user accepts.
    survivors = [
        m for m in service.get_settings()["staff"] if m["roles"] != ["scout"]
    ]
    service.update_staff_setting(survivors)

    resolved = service.resolve_pending_config_edit(accept=True)
    assert resolved["ok"] is False
    assert any("staff" in e for e in resolved["errors"])
    # All-or-nothing: the pending edit survives for reject or restage.
    assert service.get_pending_config_edit() is not None


def test_staff_rides_a_mixed_batch_independently(project_root):
    service = _service(project_root)
    result = service.set_config(
        values={
            "staff": {"calculator": {"model": "haiku"}},
            "summaries.prenode_queue_display_cap": 25,
        }
    )
    by_path = {o["path"]: o for o in result["outcomes"]}
    assert by_path["staff"]["status"] == "staged"
    # An untouched scalar knob keeps its normal at-default gate.
    assert by_path["summaries.prenode_queue_display_cap"]["status"] == "applied"
    assert service.get_settings()["summaries"]["prenode_queue_display_cap"] == 25


def test_human_actor_still_refused(project_root):
    service = _service(project_root)
    result = service.set_config(
        values={"staff": {"calculator": {"model": "haiku"}}}, actor="human"
    )
    assert result["outcomes"][0]["status"] == "rejected"
    assert "staffing panel" in result["outcomes"][0]["message"].lower()
