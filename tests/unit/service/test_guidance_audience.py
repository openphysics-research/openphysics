"""Which project-guidance entries reach which caller.

An entry with no audience tag reaches every agent; one with audience tags
(``only-main``, ``only-<role_id>``) reaches the union of the audiences they
name (``data-model.md`` §Project Guidance, ``tags``). Read on a real service
over a composed staff, through the subscription's producer and through a
subagent's ``comm.get_brief``.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.mcp import comm_tools
from openphysics.service import BackendService

_JOINT_MAIN = "orchestrator--assistant"


def _backend(root: Path, *, split: bool) -> BackendService:
    service = BackendService(root)
    service.initialize_project()
    service.compose_skills()
    if split:
        service.set_assistant_orchestrator("split")
    config = service.store.load_config()
    # A composed author beside the single-role ones, and one catalogue role
    # (the Editor) that no member holds.
    config["staff"] = [
        member
        for member in config["staff"]
        if member.get("roles") != ["editor"]
    ] + [
        {"uid": "sub-cc", "slot": "subagent", "enabled": True, "roles": ["calculator", "coder"]}
    ]
    service.store.save_config(config)
    service.compose_skills()
    return service


def _install(service: BackendService, entry_id: str, tags: list[str]) -> None:
    service.store.apply_shared_guidance_entries(
        [
            {
                "id": entry_id,
                "title": None,
                "content": f"Installed {entry_id}.",
                "enabled": 1,
                "ordering": 100,
                "author_kind": "agent",
                "author_role": None,
                "author_user": "",
                "tags": tags,
                "created_at": "2026-11-01T00:00:00Z",
                "updated_at": "2026-11-01T00:00:00Z",
            }
        ]
    )


def _seed_entries(service: BackendService) -> None:
    service.store.update_project_guidance(
        [
            {"id": "all", "enabled": True, "content": "For everyone."},
            {"id": "label", "enabled": True, "content": "A labelled one.", "tags": ["convention"]},
            {"id": "calc", "enabled": True, "content": "For the Calculator.", "tags": ["only-calculator"]},
            {"id": "calc-critic", "enabled": True, "content": "For its Critic.", "tags": ["only-calculator-critic"]},
            {"id": "main", "enabled": True, "content": "For the mains.", "tags": ["only-main"]},
            {"id": "assistant", "enabled": True, "content": "For the Assistant.", "tags": ["only-assistant"]},
            {"id": "two", "enabled": True, "content": "Coder or Writer.", "tags": ["only-coder", "only-writer"]},
            {"id": "editor", "enabled": True, "content": "For the Editor.", "tags": ["only-editor"]},
            {"id": "off", "content": "Disabled.", "enabled": False},
        ],
        actor="human",
    )
    _install(service, "nobody", ["only-nobody"])
    _install(service, "nobody-main", ["only-nobody", "only-main"])
    _install(service, "upper-main", ["Only-Main"])


def _served(service: BackendService, key: str | None) -> set[str]:
    block = service._subscription_project_guidance(role_set_key=key)
    return {entry_id for entry_id, _hash in block["data"]["served_set"]}


def _composed_keys(service: BackendService) -> list[str]:
    return [str(entry["key"]) for entry in service._bundle_subscription_entries()]


_EVERYONE = {"all", "label"}
_MAINS = {"main", "nobody-main", "upper-main"}


def test_each_caller_of_a_split_staff_is_served_its_own_entries(tmp_path: Path) -> None:
    service = _backend(tmp_path / "split", split=True)
    _seed_entries(service)
    keys = _composed_keys(service)
    assert {"orchestrator", "assistant", "calculator--coder"} <= set(keys)
    assert "calculator-critic--coder-critic" in keys
    assert "editor" not in keys

    expected = {
        "orchestrator": _EVERYONE | _MAINS,
        "assistant": _EVERYONE | _MAINS | {"assistant"},
        "calculator": _EVERYONE | {"calc"},
        "calculator--coder": _EVERYONE | {"calc", "two"},
        "coder": _EVERYONE | {"two"},
        "writer": _EVERYONE | {"two"},
        "calculator-critic": _EVERYONE | {"calc-critic"},
        "calculator-critic--coder-critic": _EVERYONE | {"calc-critic"},
        "coder-critic": _EVERYONE,
        "scout": _EVERYONE,
    }
    for key, ids in expected.items():
        assert _served(service, key) == ids, key
    for key in keys:
        served = _served(service, key)
        # An audience no staffed agent holds, a stored audience that names no
        # role, and a disabled entry reach no one.
        assert not served & {"editor", "nobody", "off"}, key


def test_the_joint_main_is_served_the_main_and_the_assistant_entries(tmp_path: Path) -> None:
    service = _backend(tmp_path / "joint", split=False)
    _seed_entries(service)
    assert _served(service, _JOINT_MAIN) == _EVERYONE | _MAINS | {"assistant"}
    for key in _composed_keys(service):
        if key != _JOINT_MAIN:
            assert not _served(service, key) & (_MAINS | {"assistant"}), key


def test_no_key_and_an_unresolved_key_are_served_the_untagged_entries(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj", split=False)
    _seed_entries(service)
    assert _served(service, None) == _EVERYONE
    assert _served(service, "no-such-member") == _EVERYONE


def test_the_mirror_and_the_full_read_hold_every_entry(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj", split=False)
    _seed_entries(service)
    # A sharing install leaves the mirror to its derived-state pass.
    service.store.render_project_guidance()
    mirror = service.store.paths.project_guidance_path.read_text(encoding="utf-8")
    for content in (
        "For everyone.",
        "For the Calculator.",
        "For the mains.",
        "For the Editor.",
        "Installed nobody.",
    ):
        assert content in mirror
    ids = {entry["id"] for entry in service.store.get_project_guidance()["entries"]}
    assert ids == {
        "all", "label", "calc", "calc-critic", "main", "assistant", "two",
        "editor", "off", "nobody", "nobody-main", "upper-main",
    }


def test_a_calculator_brief_carries_its_own_and_the_untagged_lessons(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj", split=False)
    _seed_entries(service)
    target = service.store.target_create(label="Compute kernel I")
    brief = service.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={"success_criteria": ["evaluated residue"], "failure_modes": []},
    )
    text = comm_tools.get_brief(
        service, brief_id=brief["id"], subagent_session_id="calc-session"
    )
    assert "For everyone." in text
    assert "For the Calculator." in text
    assert "For the mains." not in text
    assert "Coder or Writer." not in text
