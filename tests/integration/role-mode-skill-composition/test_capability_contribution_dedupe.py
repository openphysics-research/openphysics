"""Identical fragment contributions from several capabilities dedupe.

A dual-CAS Calculator (mathematica + maple attached and active) receives
`behavior_rule.never_assume_libraries_loaded` from both capabilities; a
code-running role receives the ad-hoc-dependency rules from both python and
julia. Contributing a shared fragment is idempotent — one rendered instance,
no diagnostic — so capability-homed shared fragments no longer force
role-homing workarounds.
"""

from __future__ import annotations

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)

_NEVER_ASSUME_SNIPPET = "Never assume external libraries or kernels are loaded."
_ADHOC_ALLOWED_SNIPPET = "You may add packages beyond the listed capabilities"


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


def test_dual_cas_attachment_composes_with_single_shared_rule() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-calc", "subagent", ["calculator"]),
    ]
    result = compose_instruction_bundles(
        library,
        staff,
        {"mathematica": {"enabled": True}, "maple": {"enabled": True}},
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]
    bundle = _bundle_for_role(result, "calculator")
    # Both CAS tool sets injected; the shared behavior rule renders once.
    assert "cap.mathematica.evaluate" in bundle.composed_tool_ids
    assert "cap.maple.evaluate" in bundle.composed_tool_ids
    assert bundle.body.count(_NEVER_ASSUME_SNIPPET) == 1


def test_adhoc_dependency_rules_ride_python_julia_capabilities() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-coder", "subagent", ["coder"]),
    ]

    # Both languages active, ad-hoc installs allowed: the rule renders once.
    on = compose_instruction_bundles(
        library,
        staff,
        {"python": {"enabled": True}, "julia": {"enabled": True}},
        compose_state=ComposeState(state={"state.allow_adhoc_dependencies": True}),
    )
    assert on.ok, [d for d in on.diagnostics if d.severity == "error"]
    bundle = _bundle_for_role(on, "coder")
    assert bundle.body.count(_ADHOC_ALLOWED_SNIPPET) == 1

    # No language capability active: no ad-hoc-deps prose at all.
    off = compose_instruction_bundles(
        library,
        staff,
        {},
        compose_state=ComposeState(state={"state.allow_adhoc_dependencies": True}),
    )
    bundle = _bundle_for_role(off, "coder")
    assert _ADHOC_ALLOWED_SNIPPET not in bundle.body
