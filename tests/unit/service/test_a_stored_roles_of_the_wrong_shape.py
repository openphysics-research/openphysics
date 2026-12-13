"""A stored roster member whose `roles` is no list of text is answered in
words: every reader takes it as a member with no role (`common.
staff_member_roles`), a compose answers the composer's own diagnostic, and the
Settings split or joint switch rebuilds the main members, as it rebuilds every
main it replaces.

Such a roster comes from a hand edit or an older writer; the staffing save
refuses one in its body (`test_staffing_save_names_what_it_changes.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import common
from openphysics.daemon import create_app
from openphysics.service import BackendService

_JOINT_MAIN = "00000000-0000-4000-8000-000000000001"
_CALCULATOR = "00000000-0000-4000-8000-000000000005"
_SHAPES = [5, True, [["calculator"]], ["calculator", 5]]


@pytest.fixture()
def client(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend), raise_server_exceptions=False)


def _with_main_roles(backend: BackendService, roles: Any) -> list[dict[str, Any]]:
    """The roster with the joint main's `roles` set to ``roles``, past the
    route's checks; returns the roster as it stood before."""
    roster = list(backend.store.load_config()["staff"])
    assert roster[0]["uid"] == _JOINT_MAIN
    backend.store.update_staff_roster(lambda _roster: [{**roster[0], "roles": roles}, *roster[1:]])
    return roster


@pytest.mark.parametrize(
    ("roles", "diagnostic"),
    [
        (5, f"Staff entry '{_JOINT_MAIN}' must have a non-empty 'roles' list."),
        ([["orchestrator"], "assistant"], f"Staff entry '{_JOINT_MAIN}' references unknown role '['orchestrator']'."),
    ],
)
def test_a_compose_answers_the_composers_diagnostic(
    client: tuple[BackendService, TestClient], roles: Any, diagnostic: str
) -> None:
    backend, http = client
    _with_main_roles(backend, roles)

    response = http.post("/skills/compose", json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert diagnostic in [entry["message"] for entry in body["diagnostics"]]


@pytest.mark.parametrize("roles", [5, [["orchestrator"], "assistant"]])
@pytest.mark.parametrize("value", ["joint", "split"])
def test_the_switch_rebuilds_the_main_members(
    client: tuple[BackendService, TestClient], roles: Any, value: str
) -> None:
    backend, http = client
    roster = _with_main_roles(backend, roles)

    response = http.post("/settings/assistant-orchestrator", json={"value": value})

    assert response.status_code == 200, response.text
    staff = backend.store.load_config()["staff"]
    mains = [member for member in staff if member["slot"] == "main"]
    if value == "joint":
        assert [member["roles"] for member in mains] == [["orchestrator", "assistant"]]
    else:
        assert [member["roles"] for member in mains] == [["orchestrator"], ["assistant"]]
    assert [member for member in staff if member["slot"] != "main"] == roster[1:]
    assert http.post("/skills/compose", json={}).json()["ok"] is True


def _with_roles(backend: BackendService, uid: str, roles: Any) -> list[dict[str, Any]]:
    """The roster with the member ``uid``'s `roles` set to ``roles``, past the
    route's checks; returns the roster as it stood before."""
    roster = list(backend.store.load_config()["staff"])
    backend.store.update_staff_roster(
        lambda _roster: [{**m, "roles": roles} if m.get("uid") == uid else m for m in roster]
    )
    backend.invalidate_runtime_state("staffing")
    return roster


@pytest.mark.parametrize(
    "roles", [5, True, "calculator", {"a": 1}, [["calculator"]], ["calculator", 5], None, []]
)
def test_the_one_reader_takes_a_roles_that_is_no_list_of_text_as_none(roles: Any) -> None:
    assert common.staff_member_roles({"roles": roles}) == []
    assert common.staff_member_roles({"roles": ["calculator", "coder"]}) == ["calculator", "coder"]


@pytest.mark.parametrize("roles", [5, True, [["x"]], ["calculator", 5]])
def test_with_cartography_off_a_member_of_the_wrong_shape_reaches_the_composer(roles: Any) -> None:
    member = {"uid": "m", "slot": "subagent", "roles": roles}
    config = {"capabilities": {"cartography": {"enabled": False}}, "staff": [member]}
    assert common.effective_staff(config) == [member]


@pytest.mark.parametrize("uid", [_JOINT_MAIN, _CALCULATOR])
@pytest.mark.parametrize("roles", _SHAPES)
def test_with_cartography_off_a_compose_and_the_diagnostics_answer_in_words(
    client: tuple[BackendService, TestClient], uid: str, roles: Any
) -> None:
    backend, http = client
    backend.patch_config_setting(path="capabilities.cartography.enabled", value=False)
    _with_roles(backend, uid, roles)

    compose = http.post("/skills/compose", json={})
    diagnostics = http.get("/skills/diagnostics")

    assert compose.status_code == 200, compose.text
    assert compose.json()["ok"] is False
    assert diagnostics.status_code == 200, diagnostics.text


@pytest.mark.parametrize("provider", ["claude_code", "codex", "opencode"])
@pytest.mark.parametrize("uid", [_JOINT_MAIN, _CALCULATOR])
@pytest.mark.parametrize("roles", _SHAPES)
def test_the_settings_pages_read_answers_under_each_adapter(
    client: tuple[BackendService, TestClient], provider: str, uid: str, roles: Any
) -> None:
    backend, http = client
    backend.store.update_provider_setting(provider)
    backend.invalidate_runtime_state("provider", "transcripts")
    _with_roles(backend, uid, roles)

    response = http.get("/provider/capabilities")

    assert response.status_code == 200, response.text
    resolved = response.json()["model_effort_resolution"][uid]
    assert resolved["roles"] == []


@pytest.mark.parametrize("uid", [_JOINT_MAIN, _CALCULATOR])
@pytest.mark.parametrize("roles", _SHAPES)
def test_a_member_patch_a_preset_and_a_provider_switch_answer_in_words(
    client: tuple[BackendService, TestClient], uid: str, roles: Any
) -> None:
    backend, http = client
    roster = _with_roles(backend, uid, roles)
    presets = http.get("/provider/capabilities").json()["capabilities"]["staffing_presets"]

    patch = http.post(
        "/settings/patch",
        json={"path": "staff", "value": {"coder": {"model": "opus"}}, "scope": "project"},
    )
    assert patch.status_code in (200, 400), patch.text
    _with_roles(backend, uid, roles)
    preset = http.post("/settings/staff/preset", json={"preset": presets[0]["id"]})
    assert preset.status_code in (200, 400), preset.text
    _with_roles(backend, uid, roles)
    switch = http.post("/settings/provider", json={"provider": "codex"})
    assert switch.status_code == 200, switch.text
    assert backend.store.load_config()["provider"] == "codex"
    assert len(roster) == len(backend.store.load_config()["staff"])


@pytest.mark.parametrize("roles", _SHAPES)
@pytest.mark.parametrize("value", ["joint", "split"])
def test_the_switch_keeps_a_subagent_whose_roles_is_of_the_wrong_shape(
    client: tuple[BackendService, TestClient], roles: Any, value: str
) -> None:
    backend, http = client
    _with_roles(backend, _CALCULATOR, roles)
    subagents = [m for m in backend.store.load_config()["staff"] if m["slot"] != "main"]

    response = http.post("/settings/assistant-orchestrator", json={"value": value})

    assert response.status_code == 200, response.text
    staff = backend.store.load_config()["staff"]
    assert [m for m in staff if m["slot"] != "main"] == subagents
    assert next(m for m in staff if m["uid"] == _CALCULATOR)["roles"] == roles
