"""Composition-time prenode tool-list gating contract.

Prenode-specific MCP tools are composed into Calculator, Calculator-Critic,
Coder, Coder-Critic, Curator, Assistant, and Orchestrator unconditionally; into
Digester and Digester-Critic only when ``state.digester_emit_prenodes`` is true;
and into no other role — except the Analyst, which holds the two prenode reads
(``graph.get_prenode_queue`` for discovery, ``graph.get_prenode`` for content)
and nothing else.
"""

from __future__ import annotations

import pytest

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)
from openphysics.skills.composer import prenode_specific_tool_ids


PRENODE_ALLOWED_ROLES = (
    "calculator",
    "calculator-critic",
    "coder",
    "coder-critic",
    "curator",
    "assistant",
    "orchestrator",
)
PRENODE_TOGGLED_ROLES = ("digester", "digester-critic")
# The Analyst is the named read-only exception, checked on its own below.
NON_PRENODE_ROLES = (
    "scout",
    "writer",
    "writer-critic",
    "editor",
    "reviewer",
    "cartographer",
)
#: The Analyst's whole prenode grant: discovery plus content, no writes.
ANALYST_PRENODE_TOOLS = {"graph.get_prenode_queue", "graph.get_prenode"}
#: The two reads every prenode holder gets, whatever else it holds.
PRENODE_READ_TOOLS = ("graph.get_prenode", "graph.get_prenode_queue")


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _staff_role(library, role_id: str) -> str:
    """The role to staff so that ``role_id``'s bundle is composed.

    Critic roles are not staffed directly (composer Rule 7); staffing their
    author induces the matching critic staff member. Returns the author for a
    critic, else the role itself.
    """
    meta = library.get_role_metadata(role_id)
    return meta.reviews if (meta and meta.reviews) else role_id


def _compose(extra: list[str], *, digester_emit_prenodes: bool = False):
    library = load_builtin_source_library()
    # A ``must_be_main`` role under test is staffed in its own ``main`` member
    # (the composer rejects a main-only role in a subagent slot); everything else
    # is a subagent. The orchestrator main member is added only when the tested
    # role is not itself the orchestrator, to avoid a duplicate main orchestrator.
    main_roles = [
        role for role in extra
        if (meta := library.get_role_metadata(role)) and meta.must_be_main
    ]
    sub_roles = [role for role in extra if role not in main_roles]
    staff: list[dict] = []
    if "orchestrator" not in main_roles:
        staff.append(_entry("main", "main", ["orchestrator"]))
    for i, role in enumerate(main_roles):
        staff.append(_entry(f"main-{i}-{role}", "main", [role]))
    for i, role in enumerate(sub_roles):
        staff.append(_entry(f"sub-{i}-{role}", "subagent", [_staff_role(library, role)]))
    capabilities = {
        "mathematica": {"enabled": True},
        "latex": {"enabled": True},
        "literature": {"enabled": True},
    }
    return compose_instruction_bundles(
        library,
        staff,
        capabilities,
        compose_state=ComposeState(
            state={"state.digester_emit_prenodes": digester_emit_prenodes},
        ),
    )


def _bundle_for(result, role_id: str):
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and bundle.role_id == role_id:
            return bundle
    raise AssertionError(f"No staff bundle for {role_id}")


@pytest.mark.parametrize("role_id", PRENODE_ALLOWED_ROLES)
def test_prenode_tools_present_for_the_participant_set(role_id: str) -> None:
    result = _compose([role_id])
    prenode_tools = prenode_specific_tool_ids()
    bundle = _bundle_for(result, role_id)
    have = set(bundle.composed_tool_ids) & prenode_tools
    assert have, (
        f"Role '{role_id}' must compose at least one prenode-specific tool; "
        f"none of {sorted(prenode_tools)} appeared in {bundle.composed_tool_ids}."
    )


@pytest.mark.parametrize("role_id", PRENODE_TOGGLED_ROLES)
def test_digester_prenode_tools_off_by_default(role_id: str) -> None:
    result = _compose([role_id], digester_emit_prenodes=False)
    prenode_tools = prenode_specific_tool_ids()
    bundle = _bundle_for(result, role_id)
    intersection = set(bundle.composed_tool_ids) & prenode_tools
    assert not intersection, (
        f"Role '{role_id}' must not see prenode tools when "
        f"state.digester_emit_prenodes is False; got {sorted(intersection)}."
    )


@pytest.mark.parametrize("role_id", PRENODE_TOGGLED_ROLES)
def test_digester_prenode_tools_on_when_toggled(role_id: str) -> None:
    result = _compose([role_id], digester_emit_prenodes=True)
    prenode_tools = prenode_specific_tool_ids()
    bundle = _bundle_for(result, role_id)
    intersection = set(bundle.composed_tool_ids) & prenode_tools
    assert intersection, (
        f"Role '{role_id}' must see prenode tools when "
        f"state.digester_emit_prenodes is True."
    )


@pytest.mark.parametrize("role_id", NON_PRENODE_ROLES)
def test_non_prenode_roles_never_see_prenode_tools(role_id: str) -> None:
    # Even with the digester toggle ON, non-prenode roles must not see them.
    result = _compose([role_id], digester_emit_prenodes=True)
    prenode_tools = prenode_specific_tool_ids()
    bundle = _bundle_for(result, role_id)
    intersection = set(bundle.composed_tool_ids) & prenode_tools
    assert not intersection, (
        f"Role '{role_id}' must not see prenode tools; "
        f"got {sorted(intersection)}."
    )


def test_analyst_holds_the_two_prenode_reads_and_nothing_else() -> None:
    """The read-only exception: the Analyst investigates the graph, so it sees
    the queue and each prenode's content, but authors, deletes, and judges
    nothing."""
    result = _compose(["analyst"], digester_emit_prenodes=True)
    bundle = _bundle_for(result, "analyst")
    intersection = set(bundle.composed_tool_ids) & prenode_specific_tool_ids()
    assert intersection == ANALYST_PRENODE_TOOLS, (
        "the Analyst's prenode grant is exactly the two reads; got "
        f"{sorted(intersection)}."
    )


@pytest.mark.parametrize("tool_id", PRENODE_READ_TOOLS)
def test_the_prenode_reads_compose_for_the_participant_set_plus_analyst(
    tool_id: str,
) -> None:
    """Discovery and content reach every participant and the Analyst, and no
    one else."""
    expected = set(PRENODE_ALLOWED_ROLES) | {"analyst"}
    holders = set()
    for role_id in (*PRENODE_ALLOWED_ROLES, *NON_PRENODE_ROLES, "analyst"):
        result = _compose([role_id])
        if tool_id in _bundle_for(result, role_id).composed_tool_ids:
            holders.add(role_id)
    assert holders == expected, (
        f"{tool_id} composes for {sorted(holders)}; expected {sorted(expected)}."
    )
