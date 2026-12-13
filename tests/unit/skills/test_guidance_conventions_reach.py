"""The guidance read for both mains, the correction entry's text in each main,
the conventions in every subagent's brief, and the project description in a
main's status."""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.mcp import comm_tools
from openphysics.providers.registry import provider_names
from openphysics.service import BackendService
from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)

_SUBAGENT_ROLES = (
    "calculator", "calculator-critic", "coder", "coder-critic", "writer",
    "writer-critic", "digester", "digester-critic", "scout", "curator",
    "reviewer", "editor", "cartographer",
)

_TEXT_19 = (
    "**A correction or a standing preference.** The user corrects you, or states "
    "something meant to outlive this conversation; or a report shows "
    "`has_guidance_candidates`, whose `proposed_guidance_entries` a "
    "`comm.get_report(full=true)` read carries. Apply a correction at once, then "
    "record it where it belongs. A physics convention — a sign, a metric "
    "signature, units, a normalization, e.g. \"always use mostly-minus\" — goes "
    "into the project's `conventions` setting (`setting.set_config`), never into a "
    "lesson. A way of working that binds the subagents, e.g. \"never expand in "
    "epsilon before the integral\", or a preference about how you work, e.g. \"ask "
    "before dispatching anything expensive\", is a lesson: record it via "
    "`guidance.propose`, tagged `only-<role_id>` for each role it concerns, or "
    "`only-main` where it concerns the main agents alone; it lands pending the "
    "user's approval. A correction about this conversation alone is neither, nor "
    "is a candidate that is one-off or restates existing guidance."
)
_TEXT_19_WITHOUT_THE_TOOL = _TEXT_19.replace(" (`setting.set_config`)", "")
_TEXT_31 = (
    "Project-guidance lessons via `guidance.propose`: the program's standing ways "
    "of working — corrections and preferences meant to outlive the conversation "
    "that produced them; a physics convention goes into the `conventions` setting "
    "instead. Tag each `only-<role_id>` for the roles it binds, or `only-main` for "
    "the main agents; entries land pending the user's approval."
)


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": slot, "enabled": True, "roles": roles,
            "model": None, "effort": None}


def _compose(*, joint: bool, harness: str) -> dict[tuple[str, ...], object]:
    library = load_builtin_source_library()
    if joint:
        staff = [_entry("main", "main", ["orchestrator", "assistant"])]
    else:
        staff = [
            _entry("main-o", "main", ["orchestrator"]),
            _entry("main-a", "main", ["assistant"]),
        ]
    for role in _SUBAGENT_ROLES + ("analyst",):
        meta = library.get_role_metadata(role)
        if meta is not None and meta.reviews:
            continue  # a Critic is induced by its author
        staff.append(_entry(f"sub-{role}", "subagent", [role]))
    capabilities = {
        c.capability_id: {"enabled": True} for c in library.list_capability_metadata()
    }
    result = compose_instruction_bundles(
        library,
        staff,
        capabilities,
        compose_state=ComposeState(
            state={"state.merged_main": joint, "state.harness": harness}
        ),
    )
    assert not [d for d in result.diagnostics if d.severity == "error"]
    return {
        tuple(bundle.roles): bundle
        for bundle in result.bundles
        if bundle.bundle_kind == "staff"
    }


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("harness", provider_names())
def test_both_mains_hold_the_guidance_read_and_no_subagent_does(harness: str) -> None:
    for joint in (False, True):
        for roles, bundle in _compose(joint=joint, harness=harness).items():
            holds = "guidance.get_guidance" in set(bundle.composed_tool_ids)
            assert holds == bool({"orchestrator", "assistant"} & set(roles)), roles


@pytest.mark.parametrize("harness", provider_names())
def test_the_correction_entry_names_the_settings_tool_to_the_assistant_alone(
    harness: str,
) -> None:
    split = _compose(joint=False, harness=harness)
    joint = _compose(joint=True, harness=harness)
    assistant = _flat(split[("assistant",)].body)
    orchestrator = _flat(split[("orchestrator",)].body)
    joint_main = _flat(joint[("orchestrator", "assistant")].body)
    assert _flat(_TEXT_19) in assistant
    assert _flat(_TEXT_19) in joint_main
    assert _flat(_TEXT_19_WITHOUT_THE_TOOL) in orchestrator
    assert "setting.set_config" not in orchestrator
    for bundles in (split, joint):
        for roles, bundle in bundles.items():
            body = _flat(bundle.body)
            in_main = bool({"orchestrator", "assistant"} & set(roles))
            assert ("**A correction or a standing preference.** The user" in body) == in_main, roles
            assert (_flat(_TEXT_31) in body) == in_main, roles


def _brief_text(service: BackendService, role: str, session: str) -> str:
    target = service.store.target_create(label=f"Target for {role} {session}")
    brief = service.store.upsert_communication(
        kind="brief",
        role_set=role,
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={"success_criteria": ["done"], "failure_modes": []},
    )
    return comm_tools.get_brief(
        service, brief_id=brief["id"], subagent_session_id=f"{role}-{session}"
    )


def _backend(root: Path) -> BackendService:
    service = BackendService(root)
    service.initialize_project()
    # Cartography ships off and unstaffed; the Cartographer's brief is among
    # those checked, so the project opts in and staffs one.
    service.store.update_workflow_feature_settings(**{"cartography.enabled": True})
    config = service.store.load_config()
    config["staff"] = [*config["staff"], _entry("sub-cartographer", "subagent", ["cartographer"])]
    service.store.save_config(config)
    service.compose_skills()
    service.store.update_project_guidance(
        [{"id": "g1", "enabled": True, "content": "A standing lesson for everyone."}],
        actor="human",
    )
    return service


_BRIEFED_ROLES = _SUBAGENT_ROLES + ("analyst",)


def _set_both(service: BackendService) -> None:
    service.patch_config_setting(
        path="research_question", value="The two-loop sunset.", actor="human"
    )
    service.patch_config_setting(
        path="conventions", value=["mostly-minus metric", "hbar = 1"], actor="human"
    )


def test_every_subagent_brief_carries_the_conventions_and_no_research_question(
    tmp_path: Path,
) -> None:
    service = _backend(tmp_path / "both")
    _set_both(service)
    for role in _BRIEFED_ROLES:
        text = _brief_text(service, role, "both")
        lesson = text.index("A standing lesson for everyone.")
        conventions = text.index("conventions: mostly-minus metric; hbar = 1")
        assert lesson < conventions, role
        assert "The two-loop sunset." not in text, role
        assert "research question:" not in text, role
        assert "project_description" not in text, role


def test_a_subagent_brief_carries_no_research_question_set_alone(tmp_path: Path) -> None:
    service = _backend(tmp_path / "question")
    service.patch_config_setting(
        path="research_question", value="The two-loop sunset.", actor="human"
    )
    for role in _BRIEFED_ROLES:
        text = _brief_text(service, role, "question")
        assert "The two-loop sunset." not in text, role
        assert "conventions:" not in text, role


def test_a_subagent_brief_carries_the_conventions_set_alone(tmp_path: Path) -> None:
    service = _backend(tmp_path / "one")
    service.patch_config_setting(
        path="conventions", value=["mostly-minus metric"], actor="human"
    )
    for role in _BRIEFED_ROLES:
        text = _brief_text(service, role, "one")
        assert "conventions: mostly-minus metric" in text, role
        assert "research question:" not in text, role


def test_a_subagent_brief_carries_no_line_where_neither_is_set(tmp_path: Path) -> None:
    service = _backend(tmp_path / "neither")
    for role in _BRIEFED_ROLES:
        text = _brief_text(service, role, "neither")
        assert "project_description" not in text, role
        assert "research question:" not in text, role
        assert "conventions:" not in text, role


def test_the_conventions_block_reads_its_empty_summary_where_none_is_set(
    tmp_path: Path,
) -> None:
    service = _backend(tmp_path / "empty")
    service.patch_config_setting(
        path="research_question", value="The two-loop sunset.", actor="human"
    )
    startup = service.get_startup_brief("calculator")
    assert "project_description" not in startup["subscriptions"]
    block = startup["subscriptions"]["conventions"]
    assert block["status"] == "empty"
    assert block["summary"] == "No conventions set."
    assert block["data"] == {}
    _set_both(service)
    block = service.get_startup_brief("calculator")["subscriptions"]["conventions"]
    assert block["status"] == "available"
    assert block["summary"] == "Project conventions."
    assert block["data"] == {"conventions": ["mostly-minus metric", "hbar = 1"]}


@pytest.mark.parametrize("staffing", ["joint", "split"])
def test_a_main_first_status_keeps_the_project_description_whole(
    tmp_path: Path, staffing: str
) -> None:
    service = _backend(tmp_path / staffing)
    _set_both(service)
    if staffing == "split":
        service.set_assistant_orchestrator("split")
        service.compose_skills()
        role_sets = ("orchestrator", "assistant")
    else:
        role_sets = ("orchestrator--assistant",)
    for role_set in role_sets:
        result = service.get_workflow_status(role_set=role_set, session_id=f"{role_set}-first")
        assert not any("role-set key" in w for w in result["warnings"]), role_set
        assert "conventions" not in result["subscriptions"], role_set
        block = result["subscriptions"]["project_description"]
        assert block["data"] == {
            "research_question": "The two-loop sunset.",
            "conventions": ["mostly-minus metric", "hbar = 1"],
        }
        text = service.formatting.format_workflow_get_status(result)
        assert "Project: The two-loop sunset.\nConventions: mostly-minus metric; hbar = 1" in text
