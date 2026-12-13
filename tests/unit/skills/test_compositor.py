"""v2 compositor tests."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, replace
from pathlib import Path

from openphysics.common import stable_hash
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.base import ProviderCapabilities
from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    first_differing_input,
    load_builtin_source_library,
    load_source_library,
    stale_check_inputs,
)


def _standalone_ids(result) -> set[str]:
    """Ids of the ``capability_standalone`` bundles a compose produced."""
    return {
        b.bundle_id
        for b in result.bundles
        if b.bundle_kind == "capability_standalone"
    }


def _compose_with_active(active: dict[str, bool]):
    """Compose the default calculator staff under an explicit ``state.<cap>_active``
    overlay. The calculator attaches mathematica/latex/python/julia; maple rides in
    via ``render_when_unattached``. All five are ``render_as_separate_skill_file``."""
    staff = [_entry("main", "main", ["orchestrator", "calculator"])]
    _, capabilities = _config()
    return compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        capabilities,
        compose_state=ComposeState(state=active),
    )


def _entry(uid: str, slot: str, roles: list[str], **overrides) -> dict:
    base = {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }
    base.update(overrides)
    return base


def _config() -> tuple[list, dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return config["staff"], config["capabilities"]


def test_compose_emits_mcp_tool_unavailable_diagnostic_on_mismatch() -> None:
    """GUI #11: a role bundle listing a tool the running MCP server has not
    registered raises ``mcp_tool_unavailable_until_restart`` at compose time."""
    staff = [_entry("main", "main", ["orchestrator"])]
    # An empty running set: every tool the orchestrator bundle lists is "missing"
    # from the live server, so the warning fires per missing tool.
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        {},
        running_server_tool_ids=frozenset(),
    )
    diagnostics = [
        d for d in result.diagnostics if d.code == "mcp_tool_unavailable_until_restart"
    ]
    assert diagnostics
    assert all(d.severity == "warning" for d in diagnostics)


def test_compose_no_diagnostic_when_no_handshake() -> None:
    """No handshake (running set is ``None``) → no staleness diagnostic; absence
    of evidence is not staleness."""
    staff = [_entry("main", "main", ["orchestrator"])]
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, {}, running_server_tool_ids=None
    )
    assert not [
        d for d in result.diagnostics if d.code == "mcp_tool_unavailable_until_restart"
    ]


def test_compose_no_diagnostic_when_running_set_covers_tools() -> None:
    """When the running server registered every tool the bundle lists, no
    staleness diagnostic fires."""
    staff = [_entry("main", "main", ["orchestrator"])]
    baseline = compose_instruction_bundles(
        load_builtin_source_library(), staff, {}, running_server_tool_ids=None
    )
    orchestrator = next(
        b for b in baseline.bundles if b.bundle_kind == "staff"
    )
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        {},
        running_server_tool_ids=frozenset(orchestrator.composed_tool_ids),
    )
    assert not [
        d for d in result.diagnostics if d.code == "mcp_tool_unavailable_until_restart"
    ]


def test_mcp_tool_unavailable_diagnostic_is_excluded_from_stale_check_hash() -> None:
    """The handshake-derived diagnostic must not move the stale-check hash.

    ``compose_skills`` stamps the manifest while passing the running server's
    tool ids; a readiness recompute in another process sees a different (or no)
    handshake. If the diagnostic were hashed, the stamped hash would be
    unreproducible and the project would read stale forever, with every
    auto-compose restamping a hash the next check still cannot match.
    """
    staff = [_entry("main", "main", ["orchestrator"])]
    _, capabilities = _config()
    library = load_builtin_source_library()

    # An empty running set fires the diagnostic on every listed tool; ``None``
    # is the no-handshake case that fires none.
    with_delta = compose_instruction_bundles(
        library, staff, capabilities, running_server_tool_ids=frozenset()
    )
    without = compose_instruction_bundles(
        library, staff, capabilities, running_server_tool_ids=None
    )

    assert [
        d for d in with_delta.diagnostics
        if d.code == "mcp_tool_unavailable_until_restart"
    ], "precondition: the tool-ids delta must fire the diagnostic"
    assert with_delta.manifest is not None
    assert without.manifest is not None
    assert with_delta.manifest.stale_check_hash == without.manifest.stale_check_hash

    # The diagnostics themselves still reach callers and the manifest untouched.
    assert [
        d for d in with_delta.manifest.diagnostics
        if d.code == "mcp_tool_unavailable_until_restart"
    ]


def test_absent_and_explicit_default_settings_leaf_hash_alike() -> None:
    """A leaf written at its default and the same leaf absent are one input.

    Config reads materialize defaults on some paths and not others, so a leaf
    that flips between the two forms would otherwise split the compose-time and
    the readiness-time hash over inputs that never changed — the recompose loop
    of ``recompose-loop-stale-manifest-hash``, observed on
    ``capabilities.git.use_global_identity``.
    """
    staff, capabilities = _config()
    library = load_builtin_source_library()
    assert capabilities["git"]["use_global_identity"] is True, (
        "precondition: the leaf is present at its default"
    )
    without_leaf = copy.deepcopy(capabilities)
    del without_leaf["git"]["use_global_identity"]

    explicit = compose_instruction_bundles(library, staff, capabilities)
    absent = compose_instruction_bundles(library, staff, without_leaf)

    assert explicit.manifest is not None
    assert absent.manifest is not None
    assert explicit.manifest.stale_check_hash == absent.manifest.stale_check_hash

    # A leaf that deviates from its default is still a different input.
    deviating = copy.deepcopy(capabilities)
    deviating["git"]["use_global_identity"] = False
    changed = compose_instruction_bundles(library, staff, deviating)
    assert changed.manifest is not None
    assert changed.manifest.stale_check_hash != explicit.manifest.stale_check_hash


def test_first_differing_input_names_the_leaf_that_moved() -> None:
    """The stale-after-recompose log names an input, not two hash prefixes."""
    staff, capabilities = _config()
    library = load_builtin_source_library()
    deviating = copy.deepcopy(capabilities)
    deviating["git"]["use_global_identity"] = False

    stamped = compose_instruction_bundles(library, staff, capabilities)
    current = compose_instruction_bundles(library, staff, deviating)

    difference = first_differing_input(
        stale_check_inputs(stamped.manifest), stale_check_inputs(current.manifest)
    )

    assert difference == {
        "key": "capability_snapshot.git.use_global_identity",
        "manifest_value": "<absent>",
        "current_value": "false",
    }


def test_stale_check_inputs_round_trip_from_a_persisted_manifest() -> None:
    """The persisted ``composition`` block re-derives the hash it was stamped
    with, so a stored manifest and a fresh composition are comparable input by
    input."""
    staff, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )

    assert result.manifest is not None
    persisted = json.loads(json.dumps(asdict(result.manifest)))

    assert (
        stable_hash(stale_check_inputs(persisted)) == result.manifest.stale_check_hash
    )


def _bundle_by_id(result, bundle_id: str):
    return {bundle.bundle_id: bundle for bundle in result.bundles}[bundle_id]


def _diagnostic_codes(result) -> list[str]:
    return [d.code for d in result.diagnostics]


def test_curator_bundle_exposes_repair_tooling() -> None:
    """The Curator is the graph-repair agent (#82/#83): its bundle must document
    the repair-gated tools and the salvage-then-clear workflow."""
    staff, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities,
    )

    assert result.ok is True
    curator = next(b for b in result.bundles if b.bundle_id == "staff.curator")
    assert "graph.delete_node" in curator.body
    assert "graph.unflag_node" in curator.body
    # the repair-surgery behavior rule must ride along. Pinned on the tool
    # mechanics the rule teaches, not its prose: authoring rephrases freely,
    # but a repair fragment that stopped naming these calls would be broken.
    assert "graph.delete_node(repair=true)" in curator.body
    assert any(
        "`graph.unflag_node`" in line and "own flag" in line and "`graph.get_node`" in line
        for line in curator.body.splitlines()
    )


def test_default_staff_produces_joint_ao_main_bundle() -> None:
    staff, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities,
    )

    assert result.ok is True
    bundle_ids = [b.bundle_id for b in result.bundles]
    # Default staff seed: the Orchestrator and Assistant are one merged main
    # member (joint-AO), so a single merged bundle is emitted (not two).
    assert "staff.orchestrator--assistant" in bundle_ids
    assert "staff.orchestrator" not in bundle_ids
    assert "staff.assistant" not in bundle_ids
    # mathematica + latex declare render_when_unattached: true, so they show
    # up as standalone bundles even when no enabled role attaches them.
    assert "capability.mathematica" in bundle_ids
    assert "capability.latex" in bundle_ids

    merged = _bundle_by_id(result, "staff.orchestrator--assistant")
    assert merged.bundle_kind == "staff"
    assert merged.member_slot == "main"


def test_default_staff_seeds_every_author_subagent_and_induces_critics() -> None:
    """The default roster staffs every author role a default project composes
    as its own subagent and the composer induces the four critics from their
    authors (never staffed directly). A fresh project can therefore dispatch
    the whole workflow. The Cartographer is staffed by hand: cartography ships
    off."""
    staff, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities,
    )

    assert result.ok is True, _diagnostic_codes(result)
    staff_roles = {b.role_id for b in result.bundles if b.bundle_kind == "staff"}
    # Every seeded author role is independently staffed.
    for role in (
        "scout", "analyst", "digester", "calculator", "coder",
        "curator", "reviewer", "editor", "writer",
    ):
        assert role in staff_roles, role
    assert "cartographer" not in staff_roles
    # The four critics are induced from their authors, not seeded in config.
    for critic in (
        "calculator-critic", "coder-critic", "digester-critic", "writer-critic",
    ):
        assert critic in staff_roles, critic


def test_subagent_with_multiple_roles_merges_into_one_bundle() -> None:
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["calculator", "curator"]),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )

    assert result.ok is True
    bundle_ids = [b.bundle_id for b in result.bundles]
    assert "staff.calculator--curator" in bundle_ids
    member = _bundle_by_id(result, "staff.calculator--curator")
    assert member.member_name == "openphysics-calculator--curator"
    # Roles ordered by display_order (calculator=10, curator=20).
    assert member.roles == ("calculator", "curator")
    # Multi-role bundles include per-role headers.
    assert "## Role: Calculator" in member.body
    assert "## Role: Curator" in member.body
    # Capability standalone produced once (calculator pulls in mathematica).
    assert "capability.mathematica" in bundle_ids


def _subs_by_roleset(result) -> dict[frozenset, set]:
    """Manifest ``bundle_subscriptions`` indexed by role set, for assertions."""
    return {
        frozenset(entry["roles"]): set(entry["state_subscriptions"])
        for entry in result.manifest.bundle_subscriptions
    }


def test_joint_ao_bundle_subscriptions_are_role_union() -> None:
    """A joint-AO merged bundle's ``state_subscriptions`` is the union of its
    roles' declared ``startup_state_subscription`` — carried on the bundle and
    persisted on the manifest. The correctness the role-driven get_status rests
    on: the merged thread receives BOTH roles' sets, not one role's. Where the
    union holds both forms of one datum, the full form stands alone: the
    Orchestrator's ``readiness`` takes the place of the Assistant's
    ``readiness_summary``.
    """
    library = load_builtin_source_library()
    by_role = {r.role_id: set(r.startup_state_subscription) for r in library.list_role_metadata()}

    # Joint-AO: one main member wearing both roles -> one merged bundle.
    staff = [_entry("main-1", "main", ["orchestrator", "assistant"])]
    _, capabilities = _config()

    result = compose_instruction_bundles(library, staff, capabilities)
    assert result.ok is True, _diagnostic_codes(result)

    merged = _bundle_by_id(result, "staff.orchestrator--assistant")
    expected_union = (by_role["orchestrator"] | by_role["assistant"]) - {
        "state_subscription.readiness_summary"
    }
    assert "state_subscription.readiness" in by_role["orchestrator"]
    assert "state_subscription.readiness_summary" in by_role["assistant"]
    # Bundle-level union, strictly a superset of either role alone but for
    # the summary form the full form replaces.
    assert set(merged.state_subscriptions) == expected_union
    assert by_role["orchestrator"] < set(merged.state_subscriptions)
    assert by_role["assistant"] - {"state_subscription.readiness_summary"} < set(
        merged.state_subscriptions
    )
    # Persisted on the manifest, keyed by role set (what the resolver matches).
    assert _subs_by_roleset(result)[frozenset({"orchestrator", "assistant"})] == expected_union


def test_split_ao_bundle_subscriptions_are_per_role() -> None:
    """Split-AO staffs the Assistant and Orchestrator as two main members; each
    emits its own bundle carrying ONLY its own role's subscriptions — not a slot
    union. A caller passing its single running role matches its own bundle.
    """
    library = load_builtin_source_library()
    by_role = {r.role_id: set(r.startup_state_subscription) for r in library.list_role_metadata()}

    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub-analyst", "subagent", ["analyst"]),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(library, staff, capabilities)
    assert result.ok is True, _diagnostic_codes(result)

    # Each main bundle carries exactly its own role's set.
    assert set(_bundle_by_id(result, "staff.orchestrator").state_subscriptions) == by_role["orchestrator"]
    assert set(_bundle_by_id(result, "staff.assistant").state_subscriptions) == by_role["assistant"]
    assert set(_bundle_by_id(result, "staff.analyst").state_subscriptions) == by_role["analyst"]

    # Manifest persists one entry per emitted bundle, keyed by its role set.
    persisted = _subs_by_roleset(result)
    assert persisted[frozenset({"orchestrator"})] == by_role["orchestrator"]
    assert persisted[frozenset({"assistant"})] == by_role["assistant"]
    assert persisted[frozenset({"analyst"})] == by_role["analyst"]
    # No merged [orchestrator, assistant] entry exists in split-AO.
    assert frozenset({"orchestrator", "assistant"}) not in persisted


def test_get_status_callers_surface_their_staff_member_key() -> None:
    """Bundles whose startup contract calls workflow.get_status carry their
    staff-member key for the ``role_set`` argument; brief-only subagents do not.
    """
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub-analyst", "subagent", ["analyst"]),  # brief-only
        _entry("sub-curator", "subagent", ["curator"]),  # brief-only
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is True, _diagnostic_codes(result)

    # Each split main persona surfaces its own single-role key.
    assert "staff-member key (workflow.get_status `role_set`): orchestrator" in _bundle_by_id(result, "staff.orchestrator").body
    assert "staff-member key (workflow.get_status `role_set`): assistant" in _bundle_by_id(result, "staff.assistant").body
    # Brief-only subagents never call get_status → no line. The Analyst reads
    # blockers and reports from its brief's startup state instead.
    assert "staff-member key" not in _bundle_by_id(result, "staff.analyst").body
    assert "staff-member key" not in _bundle_by_id(result, "staff.curator").body


def test_joint_ao_surfaces_merged_staff_member_key() -> None:
    """A joint-AO merged bundle surfaces its merged key — the token the resolver
    matches its merged bundle against (display_order-sorted)."""
    # Joint-AO: one main member wearing both roles.
    staff = [_entry("main-1", "main", ["orchestrator", "assistant"])]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    merged = _bundle_by_id(result, "staff.orchestrator--assistant")
    assert "staff-member key (workflow.get_status `role_set`): orchestrator--assistant" in merged.body


def test_disabled_subagent_has_no_bundle() -> None:
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub", "subagent", ["calculator"], enabled=False),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )

    bundle_ids = [b.bundle_id for b in result.bundles]
    assert "staff.calculator" not in bundle_ids


def test_orchestrator_on_subagent_is_must_be_main_error() -> None:
    staff = [
        _entry("main", "main", ["calculator"]),
        _entry("sub", "subagent", ["orchestrator"]),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )

    assert result.ok is False
    assert "role_must_be_main" in _diagnostic_codes(result)


def test_zero_main_slot_is_error() -> None:
    staff = [_entry("sub", "subagent", ["orchestrator"])]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is False
    assert "missing_main_staff" in _diagnostic_codes(result)


def test_multiple_main_slots_is_legal() -> None:
    # Two main members (Assistant + Orchestrator, one role each) is split-AO —
    # the default shape, no longer an error.
    staff = [
        _entry("a", "main", ["orchestrator"]),
        _entry("b", "main", ["assistant"]),
        _entry("sub", "subagent", ["calculator"]),
    ]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is True, _diagnostic_codes(result)
    assert "multiple_main_staff" not in _diagnostic_codes(result)
    staff_bundle_ids = {b.bundle_id for b in result.bundles if b.bundle_kind == "staff"}
    assert {"staff.orchestrator", "staff.assistant"} <= staff_bundle_ids


def test_duplicate_role_set_among_enabled_is_error() -> None:
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("a", "subagent", ["calculator", "curator"]),
        _entry("b", "subagent", ["curator", "calculator"]),
    ]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is False
    assert "duplicate_staff_role_set" in _diagnostic_codes(result)


def test_unknown_role_is_error() -> None:
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub", "subagent", ["nonexistent_role"]),
    ]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is False
    assert "unknown_staffed_role" in _diagnostic_codes(result)


def test_disabled_main_is_error() -> None:
    staff = [_entry("main", "main", ["orchestrator"], enabled=False)]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is False
    assert "main_must_be_enabled" in _diagnostic_codes(result)


def test_dispatch_capable_main_without_subagents_is_warning() -> None:
    # A dispatch-capable main (split-AO Orchestrator + Assistant) with no enabled
    # subagents warns.
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
    ]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is True
    assert "dispatch_capable_main_without_subagents" in _diagnostic_codes(result)


def test_joint_ao_main_without_subagents_warns() -> None:
    # #55.3: the warning is dispatch-capable-generic, not orchestrator-specific — a
    # joint-AO main (Orchestrator + Assistant merged) with no subagents trips it too.
    staff = [_entry("main", "main", ["orchestrator", "assistant"])]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is True
    assert "dispatch_capable_main_without_subagents" in _diagnostic_codes(result)


def test_main_with_analyst_subagent_does_not_warn() -> None:
    # #55.3: an enabled subagent (the Analyst) suppresses the warning.
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["analyst"]),
    ]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert result.ok is True
    assert "dispatch_capable_main_without_subagents" not in _diagnostic_codes(result)


def test_required_capability_disabled_is_warning() -> None:
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["calculator"]),
    ]
    _, capabilities = _config()
    capabilities["mathematica"]["enabled"] = False
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    assert "required_capability_disabled" in _diagnostic_codes(result)


# --- Active-gating: enabled ∧ available composes; confident-absent omits ---


def test_active_capability_composes_standalone() -> None:
    """An enabled + host-available capability (``state.<cap>_active`` true) renders its
    standalone skill bundle — the baseline the gate must preserve."""
    result = _compose_with_active(
        {f"state.{cap}_active": True for cap in ("mathematica", "latex", "python", "julia", "maple")}
    )
    assert result.ok is True
    ids = _standalone_ids(result)
    assert "capability.julia" in ids
    assert "capability.mathematica" in ids


def test_confidently_absent_capability_is_omitted() -> None:
    """A capability whose ``state.<cap>_active`` is explicitly ``False`` (confident
    host-absent) composes no standalone file, while its enabled peers still do."""
    active = {f"state.{cap}_active": True for cap in ("mathematica", "latex", "python", "julia", "maple")}
    active["state.julia_active"] = False
    result = _compose_with_active(active)
    ids = _standalone_ids(result)
    assert "capability.julia" not in ids  # dropped on confident absent
    assert "capability.mathematica" in ids  # peers unaffected


def test_absent_active_key_leaves_enabled_capability_in() -> None:
    """An **absent** ``state.<cap>_active`` key (no availability derived — e.g. a bare
    compose with no compose state) leaves the enabled capability composing, so the gate
    is backward-compatible and a skipped derivation never strips a cap."""
    result = _compose_with_active({})  # no active keys at all
    ids = _standalone_ids(result)
    assert {"capability.mathematica", "capability.latex", "capability.python",
            "capability.julia", "capability.maple"} <= ids


def test_cartography_standalone_follows_the_capability_gate() -> None:
    """Cartography rides the standard capability gate: enabled at
    ``capabilities.cartography.enabled`` and active, its
    ``render_when_unattached`` body renders as a standalone skill file — the
    Cartographer's authoring guidance reaches agents. Disabled (the
    DEFAULT_CONFIG default), the enabled gate filters it before availability
    is consulted, so even a forced ``state.cartography_active=True`` composes
    nothing."""
    result = _compose_with_active({"state.cartography_active": True})
    assert "capability.cartography" not in _standalone_ids(result)

    staff = [_entry("main", "main", ["orchestrator", "calculator"])]
    _, capabilities = _config()
    capabilities["cartography"]["enabled"] = True
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        capabilities,
        compose_state=ComposeState(state={"state.cartography_active": True}),
    )
    assert "capability.cartography" in _standalone_ids(result)


def test_source_validation_errors_stop_composition(tmp_path: Path) -> None:
    roles_dir = tmp_path / "roles"
    roles_dir.mkdir()
    (roles_dir / "bad.md").write_text("# Missing front matter\n", encoding="utf-8")
    staff, capabilities = _config()
    result = compose_instruction_bundles(
        load_source_library(tmp_path), staff, capabilities
    )
    assert result.bundles == ()
    assert result.manifest is None
    assert "missing_front_matter" in _diagnostic_codes(result)


def test_disabled_mathematica_capability_excludes_capability_bundle() -> None:
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["calculator", "curator"]),
    ]
    _, capabilities = _config()
    capabilities["mathematica"]["enabled"] = False
    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    bundle_ids = [b.bundle_id for b in result.bundles]
    assert "capability.mathematica" not in bundle_ids
    member = _bundle_by_id(result, "staff.calculator--curator")
    assert "Capability: Mathematica" not in member.body


def test_composition_hashes_are_deterministic_across_repeated_runs() -> None:
    staff, capabilities = _config()
    library = load_builtin_source_library()

    first = compose_instruction_bundles(library, staff, capabilities)
    second = compose_instruction_bundles(library, staff, capabilities)

    assert first.manifest is not None
    assert second.manifest is not None
    assert [b.content_hash for b in first.bundles] == [b.content_hash for b in second.bundles]
    assert first.manifest.source_inputs_hash == second.manifest.source_inputs_hash
    assert first.manifest.stale_check_hash == second.manifest.stale_check_hash


def test_canon_body_is_composed_against_harness_state() -> None:
    staff, capabilities = _config()
    library = load_builtin_source_library()

    claude = compose_instruction_bundles(
        library,
        staff,
        capabilities,
        compose_state=ComposeState(state={"state.harness": "claude_code"}),
    )
    codex = compose_instruction_bundles(
        library,
        staff,
        capabilities,
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )

    assert claude.ok and codex.ok
    assert "## Code Mode" not in claude.canon_body
    assert "## Code Mode" in codex.canon_body
    assert "applies_when" not in claude.canon_body
    assert "applies_when" not in codex.canon_body


def test_malformed_canon_conditional_is_a_composition_error() -> None:
    staff, capabilities = _config()
    library = load_builtin_source_library()
    canon = library.canon_blocks()[0]
    malformed = replace(
        canon,
        body="{{applies_when: { state.harness: codex } missing comma}}",
    )
    bad_library = replace(
        library,
        blocks=tuple(
            malformed if block.block_id == canon.block_id else block
            for block in library.blocks
        ),
    )

    result = compose_instruction_bundles(
        bad_library,
        staff,
        capabilities,
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )

    assert result.ok is False
    assert "conditional_block_malformed" in _diagnostic_codes(result)


def test_staff_changes_alter_stale_check_hash() -> None:
    staff, capabilities = _config()
    changed = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["curator"]),
    ]

    default_result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities
    )
    changed_result = compose_instruction_bundles(
        load_builtin_source_library(), changed, capabilities
    )

    assert default_result.manifest is not None
    assert changed_result.manifest is not None
    assert default_result.manifest.stale_check_hash != changed_result.manifest.stale_check_hash


def test_provider_advisory_only_skills_adds_visibility_warning() -> None:
    staff, capabilities = _config()
    provider_capabilities = ProviderCapabilities(
        skills="advisory_only",
        native_delegation="approximate",
        transcript_observation="exact",
    )
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        capabilities,
        provider_capabilities=provider_capabilities,
    )
    assert result.ok is True
    assert "provider_skill_visibility_degraded" in _diagnostic_codes(result)
    member = _bundle_by_id(result, "staff.orchestrator--assistant")
    assert member.visibility_request.visibility_status == "advisory_only"


def test_split_ao_two_main_members_emit_one_bundle_each() -> None:
    """Split-AO staffs the Orchestrator and Assistant as two main members; each
    renders its own bundle, not a single merged one."""
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities,
    )

    assert result.ok is True, _diagnostic_codes(result)
    staff_bundle_ids = {b.bundle_id for b in result.bundles if b.bundle_kind == "staff"}
    assert "staff.orchestrator" in staff_bundle_ids
    assert "staff.assistant" in staff_bundle_ids


def test_joint_ao_one_main_member_emits_one_merged_bundle() -> None:
    """Joint-AO staffs both roles on one main member, rendering one merged
    bundle (the normal composed role-set path)."""
    staff = [
        _entry("main", "main", ["orchestrator", "assistant"]),
    ]
    _, capabilities = _config()

    result = compose_instruction_bundles(
        load_builtin_source_library(), staff, capabilities,
    )

    assert result.ok is True, _diagnostic_codes(result)
    staff_bundles = [b for b in result.bundles if b.bundle_kind == "staff"]
    assert len(staff_bundles) == 1
    assert staff_bundles[0].bundle_id == "staff.orchestrator--assistant"


def test_capability_pointer_render_when_separate_skill_file() -> None:
    staff = [
        _entry("main-orch", "main", ["orchestrator"]),
        _entry("main-asst", "main", ["assistant"]),
        _entry("sub", "subagent", ["calculator", "curator"]),
    ]
    _, capabilities = _config()
    library = load_builtin_source_library()

    cap = next(
        (c for c in library.list_capability_metadata() if c.capability_id == "mathematica"),
        None,
    )
    assert cap is not None
    assert cap.render_as_separate_skill_file is True

    result = compose_instruction_bundles(library, staff, capabilities)
    member = _bundle_by_id(result, "staff.calculator--curator")
    assert "<!-- pointer-target:mathematica -->" in member.body


# --- Capability-composes-capability (child body injection + pointers) --------


from openphysics.skills.library import CapabilityMetadata  # noqa: E402
from openphysics.skills.compositor import (  # noqa: E402
    ComposeContext,
    _active_composed_children,
    _build_capability_standalone_bundle,
)


def _parent_child_caps() -> dict[str, CapabilityMetadata]:
    """A parent composing two children — the unit fixture."""
    parent = CapabilityMetadata(
        block_id="capability.par",
        capability_id="par",
        display_name="Parent",
        render_as_separate_skill_file=True,
        render_when_unattached=True,
        composes_capabilities=("kid", "kid2"),
        skill_summary="s",
        pointer="parent pointer",
        body="Parent body prose.",
    )
    kid = CapabilityMetadata(
        block_id="capability.kid", capability_id="kid", display_name="Kid",
        pointer="kid pointer prose", body="Kid body prose.",
    )
    kid2 = CapabilityMetadata(
        block_id="capability.kid2", capability_id="kid2", display_name="Kid2",
        pointer="kid2 pointer prose", body="Kid2 body prose.",
    )
    return {"par": parent, "kid": kid, "kid2": kid2}


def test_active_child_injects_into_parent_bundle() -> None:
    caps = _parent_child_caps()
    state = ComposeState(state={
        "state.par_active": True, "state.kid_active": True, "state.kid2_active": True,
    })
    bundle, diags = _build_capability_standalone_bundle(
        capability=caps["par"], capabilities_by_id=caps, provider_capabilities=None,
        substitution_cache={}, substitution_declarations={}, context_tokens={},
        compose_state=state, compose_context=ComposeContext(),
    )
    assert not [d for d in diags if d.severity == "error"]
    assert "## Kid" in bundle.body and "Kid body prose." in bundle.body
    assert "## Kid2" in bundle.body and "Kid2 body prose." in bundle.body


def test_confidently_absent_child_is_omitted_from_parent_bundle() -> None:
    caps = _parent_child_caps()
    state = ComposeState(state={"state.kid_active": False, "state.kid2_active": True})
    bundle, _ = _build_capability_standalone_bundle(
        capability=caps["par"], capabilities_by_id=caps, provider_capabilities=None,
        substitution_cache={}, substitution_declarations={}, context_tokens={},
        compose_state=state, compose_context=ComposeContext(),
    )
    assert "## Kid2" in bundle.body  # active peer stays
    assert "## Kid\n" not in bundle.body and "Kid body prose." not in bundle.body


def test_absent_child_active_key_keeps_child() -> None:
    """No availability derived (empty state) leaves children in — backward-compatible,
    matches the parent gate's absent-key behavior."""
    caps = _parent_child_caps()
    children = _active_composed_children(caps["par"], caps, ComposeState(state={}))
    assert [c.capability_id for c in children] == ["kid", "kid2"]


def test_unresolved_child_is_skipped_in_injection() -> None:
    """A child id with no metadata (loader already errored) is skipped, not crashed."""
    caps = _parent_child_caps()
    caps["par"] = CapabilityMetadata(
        block_id="capability.par", capability_id="par", display_name="Parent",
        render_as_separate_skill_file=True, composes_capabilities=("ghost",),
        skill_summary="s", pointer="p", body="Parent body.",
    )
    del caps["kid"]
    del caps["kid2"]
    children = _active_composed_children(caps["par"], caps, ComposeState(state={}))
    assert children == []


def test_child_pointer_appears_in_role_bundle_gated_on_active(tmp_path: Path) -> None:
    """A role attaching a parent gets a per-child pointer, gated on
    state.<child>_active. Uses the builtin library with a monkeypatched parent that
    composes a synthetic child. Builds a real on-disk library by copying the builtin
    skill-source (for valid sections/fragments) and augmenting the python
    capability to compose a 'demokid' child."""
    import shutil

    from openphysics.skills.roots import skill_source_root

    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)

    # Augment python.md's composes_capabilities to also compose a synthetic child;
    # add the child capability .md. python.md already composes [sympy, mpmath], so
    # extend that list rather than adding a second key.
    python_md = dst / "capabilities" / "python.md"
    text = python_md.read_text(encoding="utf-8")
    assert "composes_capabilities: [sympy, mpmath]\n" in text
    text = text.replace(
        "composes_capabilities: [sympy, mpmath]\n",
        "composes_capabilities: [sympy, mpmath, demokid]\n",
        1,
    )
    python_md.write_text(text, encoding="utf-8")
    (dst / "capabilities" / "demokid.md").write_text(
        "---\n"
        "block_id: capability.demokid\n"
        "kind: capability\n"
        "capability_id: demokid\n"
        "display_name: DemoKid\n"
        "pointer: demokid pointer prose\n"
        "---\n"
        "demokid body prose.\n",
        encoding="utf-8",
    )

    library = load_source_library(dst)
    staff = [_entry("sub", "subagent", ["calculator"]),
             _entry("mo", "main", ["orchestrator"]),
             _entry("ma", "main", ["assistant"])]
    _, capabilities = _config()
    state = ComposeState(state={"state.python_active": True, "state.demokid_active": True})
    result = compose_instruction_bundles(
        library, staff, capabilities, compose_state=state,
    )
    assert result.ok is True, [d.code for d in result.diagnostics if d.severity == "error"]
    calc = next((b for b in result.bundles if b.bundle_id == "staff.calculator"), None)
    assert calc is not None
    # The role bundle's per-child pointer surfaces the child guidance.
    assert "demokid pointer prose" in calc.body
    # The parent's standalone bundle inlines the child body.
    py_standalone = next((b for b in result.bundles if b.bundle_id == "capability.python"), None)
    assert py_standalone is not None
    assert "## DemoKid" in py_standalone.body
    assert "demokid body prose." in py_standalone.body

    # Flip the child inactive → its body + pointer both vanish.
    state_off = ComposeState(state={"state.python_active": True, "state.demokid_active": False})
    result_off = compose_instruction_bundles(
        library, staff, capabilities, compose_state=state_off,
    )
    calc_off = next((b for b in result_off.bundles if b.bundle_id == "staff.calculator"), None)
    py_off = next((b for b in result_off.bundles if b.bundle_id == "capability.python"), None)
    assert "demokid pointer prose" not in calc_off.body
    assert "## DemoKid" not in py_off.body


def test_main_thread_work_ban_lives_in_boundaries_in_both_modes() -> None:
    """Subagent work is banned from the main thread by the Boundaries
    dispatch-gates paragraph, worded once for both AO modes (it names
    graph-bound derivation, so the joint main keeps the Assistant's exploration
    lane); the Analyst-only dispatch clause reaches the split Assistant alone."""
    _, capabilities = _config()
    library = load_builtin_source_library()
    ban = "deriving graph-bound mathematics, coding, curating, drafting write-up"
    analyst_only = "The Analyst is your only dispatch"

    split = compose_instruction_bundles(
        library,
        [
            _entry("mo", "main", ["orchestrator"]),
            _entry("ma", "main", ["assistant"]),
        ],
        capabilities,
        compose_state=ComposeState(state={"state.merged_main": False}),
    )
    assert split.ok is True, _diagnostic_codes(split)
    orch = _bundle_by_id(split, "staff.orchestrator").body
    assistant = _bundle_by_id(split, "staff.assistant").body
    assert ban in orch and analyst_only not in orch
    assert ban in assistant and analyst_only in assistant

    joint = compose_instruction_bundles(
        library,
        [_entry("main", "main", ["orchestrator", "assistant"])],
        capabilities,
        compose_state=ComposeState(state={"state.merged_main": True}),
    )
    assert joint.ok is True, _diagnostic_codes(joint)
    merged = _bundle_by_id(joint, "staff.orchestrator--assistant").body
    assert ban in merged and analyst_only not in merged


def test_adhoc_dependencies_gate_flips(project_root=None) -> None:
    """The Calculator bundle carries the 'may add packages' rule when
    state.allow_adhoc_dependencies is true, and the 'use only provided' rule when
    false — a clean predicate flip."""
    staff = [
        _entry("sub", "subagent", ["calculator"]),
        _entry("mo", "main", ["orchestrator"]),
        _entry("ma", "main", ["assistant"]),
    ]
    _, capabilities = _config()

    def calc(allow):
        result = compose_instruction_bundles(
            load_builtin_source_library(), staff, capabilities,
            compose_state=ComposeState(state={"state.allow_adhoc_dependencies": allow}),
        )
        assert result.ok, _diagnostic_codes(result)
        return _bundle_by_id(result, "staff.calculator").body

    allow_body = calc(True)
    restrict_body = calc(False)
    assert "may add packages beyond" in allow_body
    assert "may add packages beyond" not in restrict_body
    assert "Use only the packages" in restrict_body
    assert "Use only the packages" not in allow_body


def test_allow_adhoc_dependencies_is_known_predicate_key() -> None:
    from openphysics.skills.composer.state_namespaces import validate_predicate_key

    assert validate_predicate_key("state.allow_adhoc_dependencies")


def test_allow_adhoc_dependencies_lifted_from_config() -> None:
    """compose_state_builder lifts integration.allow_adhoc_dependencies →
    state.allow_adhoc_dependencies."""
    from openphysics.skills.composer.compose_state_builder import build_compose_state

    state = build_compose_state({"integration": {"allow_adhoc_dependencies": False}})
    assert state.state.get("state.allow_adhoc_dependencies") is False


# --- reference-site override merge across a composed role-set ---------------
# A role-set composes several roles into one bundle. When two of its roles
# reference the SAME fragment in the same section with DIFFERENT reference-site
# `applies_when` predicates, the fragment composes when EITHER role's predicate
# passes: each role independently asserted the fragment applies under its own
# condition, so honouring only one of them drops instruction the other role
# asked for. Formerly, first-wins silently discarded the second role's
# predicate.

_SHARED_FRAGMENT = "behavior_rule.escalate_on_unbounded_work"


def _override_role(role_id: str, *, display_order: int, predicate: str | None) -> str:
    """A minimal subagent role referencing the shared fragment.

    ``predicate`` is a ``key: value`` pair rendered as the reference-site
    override; ``None`` writes a bare reference instead.
    """
    if predicate is None:
        reference = f"  - {_SHARED_FRAGMENT}\n"
    else:
        reference = (
            f"  - id: {_SHARED_FRAGMENT}\n"
            "    applies_when:\n"
            f"      {predicate}\n"
        )
    return (
        "---\n"
        f"block_id: role.{role_id}\n"
        "kind: role\n"
        f"role_id: {role_id}\n"
        f"display_name: {role_id.title()}\n"
        f'role_summary: "A {role_id} role."\n'
        'delegation_summary: "Delegate bounded test work."\n'
        f"display_order: {display_order}\n"
        "primary_tools:\n"
        "  - comm.get_brief\n"
        "startup_state_subscription:\n"
        "  - state_subscription.target_state\n"
        "startup_contract:\n"
        "  - startup_step.call_comm_get_brief\n"
        "role_returns:\n"
        "  - handoff_slot.completed_report\n"
        "behavior_rules:\n"
        f"{reference}"
        "---\n\n"
        f"Body for {role_id}.\n"
    )


def _compose_override_pair(
    tmp_path: Path,
    *,
    first_predicate: str | None,
    second_predicate: str | None,
    state: dict,
):
    """Compose a two-role subagent member from a fixture library.

    Both roles are staffed on ONE member, so the compositor merges their
    section lists and their reference-site overrides into a single bundle.
    """
    roles_dir = tmp_path / "roles"
    roles_dir.mkdir(parents=True, exist_ok=True)
    (roles_dir / "alpha.md").write_text(
        _override_role("alpha", display_order=10, predicate=first_predicate),
        encoding="utf-8",
    )
    (roles_dir / "beta.md").write_text(
        _override_role("beta", display_order=20, predicate=second_predicate),
        encoding="utf-8",
    )
    (roles_dir / "mainrole.md").write_text(
        (
            "---\n"
            "block_id: role.mainrole\n"
            "kind: role\n"
            "role_id: mainrole\n"
            "display_name: Mainrole\n"
            'role_summary: "The main role."\n'
            'delegation_summary: "Not delegated."\n'
            'skill_summary: "Take the main role."\n'
            "display_order: 1\n"
            "must_be_main: true\n"
            "primary_tools:\n"
            "  - comm.get_brief\n"
            "startup_state_subscription:\n"
            "  - state_subscription.target_state\n"
            "startup_contract:\n"
            "  - startup_step.call_comm_get_brief\n"
            "role_returns: []\n"
            "---\n\n"
            "Main body.\n"
        ),
        encoding="utf-8",
    )
    staff = [
        _entry("main", "main", ["mainrole"]),
        _entry("pair", "subagent", ["alpha", "beta"]),
    ]
    result = compose_instruction_bundles(
        load_source_library(tmp_path),
        staff,
        {},
        compose_state=ComposeState(state=state),
    )
    assert not [d for d in result.diagnostics if d.severity == "error"], (
        _diagnostic_codes(result)
    )
    return _bundle_by_id(result, "staff.alpha--beta")


def _has_shared_fragment(bundle) -> bool:
    return "Escalate via a blocker report" in bundle.body


def test_override_merge_composes_when_only_the_first_roles_predicate_passes(
    tmp_path: Path,
) -> None:
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate="state.labels_locked: true",
        second_predicate="state.digester_notes_enabled: true",
        state={"state.labels_locked": True, "state.digester_notes_enabled": False},
    )
    assert _has_shared_fragment(bundle)


def test_override_merge_composes_when_only_the_second_roles_predicate_passes(
    tmp_path: Path,
) -> None:
    """The regression the issue names: under first-wins only Alpha's predicate
    was consulted, so Beta's passing condition composed nothing."""
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate="state.labels_locked: true",
        second_predicate="state.digester_notes_enabled: true",
        state={"state.labels_locked": False, "state.digester_notes_enabled": True},
    )
    assert _has_shared_fragment(bundle)


def test_override_merge_drops_the_fragment_when_neither_predicate_passes(
    tmp_path: Path,
) -> None:
    """OR is a disjunction, not an unconditional include: both roles' predicates
    failing still excludes the fragment."""
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate="state.labels_locked: true",
        second_predicate="state.digester_notes_enabled: true",
        state={"state.labels_locked": False, "state.digester_notes_enabled": False},
    )
    assert not _has_shared_fragment(bundle)


def test_override_merge_composes_when_both_predicates_pass(tmp_path: Path) -> None:
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate="state.labels_locked: true",
        second_predicate="state.digester_notes_enabled: true",
        state={"state.labels_locked": True, "state.digester_notes_enabled": True},
    )
    assert _has_shared_fragment(bundle)


def test_bare_reference_from_one_role_makes_the_fragment_unconditional(
    tmp_path: Path,
) -> None:
    """A role referencing the fragment bare asserts it unconditionally, which no
    sibling's reference-site predicate may restrict."""
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate=None,
        second_predicate="state.digester_notes_enabled: true",
        state={"state.digester_notes_enabled": False},
    )
    assert _has_shared_fragment(bundle)


def test_bare_reference_from_the_later_role_also_makes_it_unconditional(
    tmp_path: Path,
) -> None:
    """Order-independent: the bare reference wins whether it is read first or
    second, so the merge does not depend on role display_order."""
    bundle = _compose_override_pair(
        tmp_path,
        first_predicate="state.labels_locked: true",
        second_predicate=None,
        state={"state.labels_locked": False},
    )
    assert _has_shared_fragment(bundle)


def test_single_role_reference_site_override_still_gates(tmp_path: Path) -> None:
    """The one-role case is unchanged: a lone reference-site predicate still
    ANDs with the fragment's own and excludes the fragment when it fails."""
    roles_dir = tmp_path / "roles"
    roles_dir.mkdir(parents=True, exist_ok=True)
    (roles_dir / "alpha.md").write_text(
        _override_role("alpha", display_order=10, predicate="state.labels_locked: true"),
        encoding="utf-8",
    )
    (roles_dir / "mainrole.md").write_text(
        (
            "---\n"
            "block_id: role.mainrole\n"
            "kind: role\n"
            "role_id: mainrole\n"
            "display_name: Mainrole\n"
            'role_summary: "The main role."\n'
            'delegation_summary: "Not delegated."\n'
            'skill_summary: "Take the main role."\n'
            "display_order: 1\n"
            "must_be_main: true\n"
            "primary_tools:\n"
            "  - comm.get_brief\n"
            "startup_state_subscription:\n"
            "  - state_subscription.target_state\n"
            "startup_contract:\n"
            "  - startup_step.call_comm_get_brief\n"
            "role_returns: []\n"
            "---\n\n"
            "Main body.\n"
        ),
        encoding="utf-8",
    )
    staff = [
        _entry("main", "main", ["mainrole"]),
        _entry("solo", "subagent", ["alpha"]),
    ]

    def compose(locked: bool):
        result = compose_instruction_bundles(
            load_source_library(tmp_path),
            staff,
            {},
            compose_state=ComposeState(state={"state.labels_locked": locked}),
        )
        assert not [d for d in result.diagnostics if d.severity == "error"], (
            _diagnostic_codes(result)
        )
        return _bundle_by_id(result, "staff.alpha")

    assert _has_shared_fragment(compose(True))
    assert not _has_shared_fragment(compose(False))


def _main_member(uid: str, roles: list[str]):
    from openphysics.skills.compositor import StaffMember

    return StaffMember(uid=uid, slot="main", enabled=True, roles=tuple(roles))


def test_main_role_set_key_tokens_track_the_ao_shape() -> None:
    """`system:*_main_role_set_key` render the key get_status accepts: the
    elementary role under split-AO, the merged `orchestrator--assistant`
    under joint-AO — so an authored entry prompt is always correct."""
    from openphysics.skills.compositor import ComposeState, _compose_context_tokens

    split = _compose_context_tokens(
        ComposeState(state={"state.merged_main": False}),
        (_main_member("a", ["assistant"]), _main_member("o", ["orchestrator"])),
    )
    assert split["system:assistant_main_role_set_key"] == "assistant"
    assert split["system:orchestrator_main_role_set_key"] == "orchestrator"

    merged = _compose_context_tokens(
        ComposeState(state={"state.merged_main": True}),
        (_main_member("m", ["orchestrator", "assistant"]),),
    )
    assert merged["system:assistant_main_role_set_key"] == "orchestrator--assistant"
    assert merged["system:orchestrator_main_role_set_key"] == "orchestrator--assistant"


def test_main_role_set_key_tokens_read_the_members_extra_roles() -> None:
    """The key is the member's, not the AO pair's: a main staffed with roles
    beyond assistant/orchestrator composes its bundle under the full role set,
    and `get_status` string-compares the token against exactly that key."""
    from openphysics.skills.compositor import ComposeState, _compose_context_tokens

    merged = _compose_context_tokens(
        ComposeState(state={"state.merged_main": True}),
        (_main_member("m", ["orchestrator", "assistant", "calculator"]),),
    )
    assert merged["system:assistant_main_role_set_key"] == (
        "orchestrator--assistant--calculator"
    )
    assert merged["system:orchestrator_main_role_set_key"] == (
        "orchestrator--assistant--calculator"
    )

    split = _compose_context_tokens(
        ComposeState(state={"state.merged_main": False}),
        (_main_member("a", ["assistant", "calculator"]), _main_member("o", ["orchestrator"])),
    )
    assert split["system:assistant_main_role_set_key"] == "assistant--calculator"
    assert split["system:orchestrator_main_role_set_key"] == "orchestrator"


def test_main_role_set_key_tokens_fall_back_to_the_ao_shape() -> None:
    """No main carries the role — an orchestrator-only main leaves the Assistant
    token nothing to read — so the AO shape names it rather than rendering
    empty."""
    from openphysics.skills.compositor import ComposeState, _compose_context_tokens

    tokens = _compose_context_tokens(
        ComposeState(state={"state.merged_main": False}),
        (_main_member("o", ["orchestrator"]),),
    )
    assert tokens["system:assistant_main_role_set_key"] == "assistant"
    assert tokens["system:orchestrator_main_role_set_key"] == "orchestrator"


def test_main_role_set_key_token_matches_the_composed_bundle_key() -> None:
    """End-to-end: the token an authored body renders is the `bundle_id` minus
    `staff.` of the main bundle the same compose emitted."""
    from openphysics.skills.compositor import _compose_context_tokens

    staff = [_entry("main", "main", ["orchestrator", "assistant", "calculator"])]
    _, capabilities = _config()
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        capabilities,
        compose_state=ComposeState(state={"state.merged_main": True}),
    )
    assert not [d for d in result.diagnostics if d.severity == "error"], (
        _diagnostic_codes(result)
    )
    main_bundle = next(b for b in result.bundles if b.member_slot == "main")

    tokens = _compose_context_tokens(
        ComposeState(state={"state.merged_main": True}),
        result.staff_plan.mains,
    )
    key = main_bundle.bundle_id.removeprefix("staff.")
    assert tokens["system:orchestrator_main_role_set_key"] == key
    assert tokens["system:assistant_main_role_set_key"] == key


def test_the_compositor_decides_which_standalone_a_main_persona_supersedes() -> None:
    """The claimed-stem rule is one fact about the composed set, so it is settled
    here rather than recomputed by each adapter.

    The bare ``openphysics`` stem is the authored ask-the-user guide under
    split-AO and the merged persona under joint-AO; under joint-AO the guide
    bundle is marked, and nothing else ever is.
    """
    _, capabilities = _config()
    library = load_builtin_source_library()

    joint = compose_instruction_bundles(
        library,
        [_entry("main", "main", ["orchestrator", "assistant"])],
        capabilities,
        compose_state=ComposeState(state={"state.merged_main": True}),
    )
    assert [b.bundle_id for b in joint.bundles if b.superseded_by_main] == [
        "guide.openphysics"
    ]

    split = compose_instruction_bundles(
        library,
        [
            _entry("a", "main", ["assistant"]),
            _entry("o", "main", ["orchestrator"]),
        ],
        capabilities,
        compose_state=ComposeState(state={"state.merged_main": False}),
    )
    assert [b.bundle_id for b in split.bundles if b.superseded_by_main] == []
