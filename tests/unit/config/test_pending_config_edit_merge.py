"""A later `set_config` batch merges into the pending config edit.

One pending edit per project, but an agent's second proposal must not
silently discard its first: paths the new batch names overwrite their staged
values, paths it does not name stay staged, and accept applies the union.
"""

from openphysics.service import BackendService


def _service(project_root) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    # An already-set path stages instead of applying at once.
    service.patch_config_setting(path="workflow.max_rounds", value=5, actor="human")
    return service


def test_second_batch_keeps_unrelated_staged_paths(project_root):
    service = _service(project_root)
    first = service.set_config(values={"workflow.max_rounds": 7})
    assert first["outcomes"][0]["status"] == "staged"

    second = service.set_config(values={"staff": {"calculator": {"model": "haiku"}}})
    assert second["outcomes"][0]["status"] == "staged"

    fields = service.get_pending_config_edit()["fields"]
    assert fields["workflow.max_rounds"] == 7
    assert fields["staff"] == {"calculator": {"model": "haiku"}}


def test_second_batch_overwrites_overlapping_paths(project_root):
    service = _service(project_root)
    service.set_config(values={"workflow.max_rounds": 7})
    service.set_config(values={"workflow.max_rounds": 8})
    assert service.get_pending_config_edit()["fields"] == {"workflow.max_rounds": 8}


def test_accept_applies_the_merged_set(project_root):
    service = _service(project_root)
    service.set_config(values={"workflow.max_rounds": 7})
    service.set_config(values={"staff": {"calculator": {"model": "haiku"}}})

    resolved = service.resolve_pending_config_edit(accept=True)
    assert resolved["ok"] is True and resolved["accepted"] is True
    settings = service.get_settings()
    assert settings["workflow"]["max_rounds"] == 7
    by_roles = {tuple(m["roles"]): m for m in settings["staff"]}
    assert by_roles[("calculator",)]["model"] == "haiku"
    assert service.get_pending_config_edit() is None


def test_staff_patches_accumulate_member_wise(project_root):
    """The staffing patch is one path whose value is a mapping keyed by member:
    a second patch naming another member joins the pending proposal, a second
    patch on the same member overwrites only the fields it names."""
    service = _service(project_root)
    service.set_config(values={"staff": {"calculator": {"model": "haiku", "effort": "low"}}})
    service.set_config(values={"staff": {"coder": {"model": "opus"}}})
    service.set_config(values={"staff": {"calculator": {"effort": "high"}}})
    assert service.get_pending_config_edit()["fields"]["staff"] == {
        "calculator": {"model": "haiku", "effort": "high"},
        "coder": {"model": "opus"},
    }



def test_invalid_values_are_refused_at_stage_not_parked(project_root):
    """A value that would fail validation at accept is rejected at write —
    otherwise it sits as a pending edit the user cannot accept."""
    service = _service(project_root)
    service.set_config(values={"research_question": "What fixes the anomalous dimension?"})

    cleared = service.set_config(values={"research_question": ""})
    assert cleared["outcomes"][0]["status"] == "rejected"
    assert "non-empty" in cleared["outcomes"][0]["message"]

    bad_type = service.set_config(values={"workflow.max_rounds": "abc"})
    assert bad_type["outcomes"][0]["status"] == "rejected"
    assert "integer" in bad_type["outcomes"][0]["message"]

    assert service.get_pending_config_edit() is None
    fine = service.set_config(values={"workflow.max_rounds": 7})
    assert fine["outcomes"][0]["status"] == "staged"
