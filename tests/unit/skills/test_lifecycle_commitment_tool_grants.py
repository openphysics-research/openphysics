"""Who holds the lifecycle tools (`principles.md` §2.7).

The Assistant and the Orchestrator hold the same five: `target.transition`,
`target.accept_incomplete`, `target.resume`, `target.accept_blocked` and
`target.complete`, as two threads and as the joint main alike. Which of them
an agent may commit is the effective `workflow.auto_target` setting's to say,
at the engine, so no text tells one main to hand a decision to the other; both
mains carry the auto-target situation in either staffing. No subagent holds a
lifecycle tool.

Pinned at the composed-bundle level (`composed_tool_ids`), the surface a role
actually sees — the T22 gating contract's own unit of truth.
"""

from __future__ import annotations

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)

#: The tools that commit a target's lifecycle decisions.
LIFECYCLE_TOOLS = (
    "target.transition",
    "target.accept_incomplete",
    "target.resume",
    "target.accept_blocked",
    "target.complete",
)

#: The heading of `situation.auto_target` as a bundle renders it.
AUTO_TARGET_SITUATION = "**Auto-target is on and the user has stated a goal.**"


def _entry(uid: str, roles: list[str], slot: str = "main") -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _bundle(staff: list[dict], role_id: str, *, merged_main: bool):
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        {},
        running_server_tool_ids=None,
        compose_state=ComposeState(state={"state.merged_main": merged_main}),
    )
    return next(
        b for b in result.bundles if b.bundle_kind == "staff" and b.role_id == role_id
    )


def _split_ao() -> list[dict]:
    return [_entry("main-a", ["assistant"]), _entry("main-o", ["orchestrator"])]


def test_both_split_mains_hold_the_same_lifecycle_tools() -> None:
    held = {
        role_id: {
            tool
            for tool in _bundle(_split_ao(), role_id, merged_main=False).composed_tool_ids
            if tool in LIFECYCLE_TOOLS
        }
        for role_id in ("assistant", "orchestrator")
    }
    assert held == {
        "assistant": set(LIFECYCLE_TOOLS),
        "orchestrator": set(LIFECYCLE_TOOLS),
    }


def test_the_joint_main_holds_the_lifecycle_tools() -> None:
    staff = [_entry("main", ["orchestrator", "assistant"])]
    tools = set(_bundle(staff, "orchestrator", merged_main=True).composed_tool_ids)
    missing = [tool for tool in LIFECYCLE_TOOLS if tool not in tools]
    assert not missing, f"the merged main must hold {missing}"


def test_both_mains_carry_the_auto_target_situation_in_either_staffing() -> None:
    for role_id in ("assistant", "orchestrator"):
        body = _bundle(_split_ao(), role_id, merged_main=False).body
        assert body.count(AUTO_TARGET_SITUATION) == 1, role_id
    joint = _bundle(
        [_entry("main", ["orchestrator", "assistant"])], "orchestrator", merged_main=True
    ).body
    assert joint.count(AUTO_TARGET_SITUATION) == 1


def test_no_subagent_holds_a_lifecycle_tool() -> None:
    library = load_builtin_source_library()
    for meta in library.list_role_metadata():
        if meta.must_be_main:
            continue
        staff = [
            _entry("main", ["orchestrator", "assistant"]),
            _entry("sub", [meta.role_id], slot="subagent"),
        ]
        result = compose_instruction_bundles(
            library, staff, {}, running_server_tool_ids=None
        )
        for bundle in result.bundles:
            if bundle.bundle_kind == "staff" and meta.role_id in (bundle.role_id or ""):
                held = set(bundle.composed_tool_ids) & set(LIFECYCLE_TOOLS)
                assert not held, (meta.role_id, sorted(held))
