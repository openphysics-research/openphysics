"""Predicate-gated fragment inclusion in the composed bundle."""

from __future__ import annotations

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _bundle_for_role(result, role_id: str):
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and bundle.role_id == role_id:
            return bundle
    raise AssertionError(f"No staff bundle for {role_id}")


def test_digester_prenode_toggle_gates_tool_group_inclusion() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-digester", "subagent", ["digester"]),
    ]
    capabilities = {
        "literature": {"enabled": True},
        "latex": {"enabled": True},
    }

    # Toggle OFF: digester does not see prenode tools.
    off = compose_instruction_bundles(
        library, staff, capabilities,
        compose_state=ComposeState(state={"state.digester_emit_prenodes": False}),
    )
    digester_off = _bundle_for_role(off, "digester")
    assert "comm.judge_prenode" not in digester_off.composed_tool_ids
    assert "graph.store_prenode" not in digester_off.composed_tool_ids

    # Toggle ON: digester (author) gets prenode emission only. judge_prenode
    # is critic-only and must never reach the author.
    on = compose_instruction_bundles(
        library, staff, capabilities,
        compose_state=ComposeState(state={"state.digester_emit_prenodes": True}),
    )
    digester_on = _bundle_for_role(on, "digester")
    assert "graph.store_prenode" in digester_on.composed_tool_ids
    assert "comm.judge_prenode" not in digester_on.composed_tool_ids


def test_cartographer_cluster_toggle_gates_tool_group() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-cart", "subagent", ["cartographer"]),
    ]
    capabilities: dict = {}

    off = compose_instruction_bundles(
        library, staff, capabilities,
        compose_state=ComposeState(state={"state.cartography_enabled": False}),
    )
    bundle = _bundle_for_role(off, "cartographer")
    assert not any(t.startswith("cluster.") for t in bundle.composed_tool_ids)

    on = compose_instruction_bundles(
        library, staff, capabilities,
        compose_state=ComposeState(state={"state.cartography_enabled": True}),
    )
    bundle = _bundle_for_role(on, "cartographer")
    assert any(t.startswith("cluster.") for t in bundle.composed_tool_ids)


def test_list_valued_startup_brief_has_does_not_crash_compose() -> None:
    """Regression: a schema-valid fragment with a list-valued
    ``startup_brief_has`` predicate must gate by any-member semantics and
    never raise out of the compositor's fragment-gating path (it used to raise
    ``TypeError: unhashable type: 'list'`` and take down the whole compose)."""
    from openphysics.skills.compositor import _fragment_passes_predicate
    from openphysics.skills.fragments import Fragment, FragmentKind

    fragment = Fragment(
        fragment_id="behavior_rule.e1_repro",
        kind=FragmentKind.BEHAVIOR_RULE,
        display_name="E1 repro",
        body="body",
        path="behavior_rule/e1_repro.md",
        relative_path="behavior_rule/e1_repro.md",
        raw_hash="deadbeef",
        metadata={
            "applies_when": {"startup_brief_has": ["project_guidance", "other"]}
        },
    )
    diagnostics: list = []
    # Present → included (any-member); absent → excluded. Neither raises.
    present = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    assert _fragment_passes_predicate(fragment, present, diagnostics) is True
    absent = ComposeState(startup_brief_has=frozenset({"unrelated"}))
    assert _fragment_passes_predicate(fragment, absent, diagnostics) is False
    assert diagnostics == []


def test_escalation_to_the_user_composes_in_both_main_shapes() -> None:
    """The escalation rule lives in the dispatch-gates boundary (the ledger's
    D-7+8 home), ungated by the main shape."""
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
    ]
    capabilities: dict = {}

    for merged_main in (False, True):
        result = compose_instruction_bundles(
            library, staff, capabilities,
            compose_state=ComposeState(state={"state.merged_main": merged_main}),
        )
        orch = _bundle_for_role(result, "orchestrator")
        assert (
            "A brief you cannot bound — strategy, staffing, or context missing — "
            "is put to the user, never guessed at." in orch.body
        )
