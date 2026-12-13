"""Instruction/tool-grant consistency contract.

Root cause of a recurring defect class: an agent-facing instruction names
a tool the recipient role-set does not actually hold. Nothing cross-checked a
role's rendered instructions against its composed tool grant, so each instance was
caught only by manual transcript review.

Two halves, both operating at the **role-set (composed bundle) level** against the
fully-resolved ``bundle.composed_tool_ids`` (primary + capability + tool_group):

- **Half 1 — bundle-body scan.** Every registered-tool-id token in a composed
  bundle body must be in that bundle's grant, swept across the capability axis AND
  every tool-gating ``applies_when`` state key (a predicate-gated fragment escapes a
  single-state compose). Two categories are exempt, each via its own small,
  load-bearing, per-bundle allowlist that cannot silently grow or mask a real
  reader-instruction. Category (b) — an instruction *about another party's tool*
  (dispatch/handoff fragments). Category (c) — an instruction that names a tool the
  reader lacks *in order to explain why the route the reader does hold is the one to
  use*: the named tool is the wall, and saying so is what makes the offered route
  legible. Both allowlists are exempt only on the residual test below, so neither
  can hide a genuine reader-instruction for the same token.

- **Half 2 — formatter-output scan.** Agent-facing formatters that render forward
  tool instructions (today: ``comm.get_brief``) are executed over a synthetic
  payload exercising every tool-emitting branch; each tool-id token in the output
  must be in the RECIPIENT role-set's grant.

Also scanned: ``capability_standalone`` skill-file bodies, against the grant of the
roles that attach the capability (the drift-prone surface where a capability's
``provides_tools`` and its body prose are edited independently).

Scope: every staff member is composed as a single role, AND the multi-role joint
bundles real projects staff — a ``calculator--coder`` composed author, its
induced ``calculator-critic--coder-critic``, and a joint-AO
``orchestrator--assistant`` main slot. Role unioning only *grows* a grant, so a
joint bundle is less likely to false-positive than its constituents; what the
joint pass catches is a defect specific to the merged body (a fragment that
composes only under the joint role-set, or a formatter branch keyed on the dual
``calc_*``/``code_*`` brief fields). Both halves classify a bundle by its FULL
role tuple, not ``bundle.role_id`` (the primary role only), so a joint critic is
recognized as a critic and a joint author as a reviewed author.
``guide_standalone`` bundles are category (b) (user-invoked guidance with no
single reader-grant) and are not scanned.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from openphysics.formatting.comm import format_comm_get_brief
from openphysics.mcp.server import build_registry
from openphysics.providers.registry import provider_names
from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_fragment_registry,
    load_builtin_source_library,
)
from openphysics.skills.compositor import _expand_conditional_blocks, role_set_key

# Every role, so every composed bundle is scanned. (Same census as the sibling
# prenode-access contract; a critic is induced by staffing its author.)
ALL_ROLES = (
    "scout", "digester", "digester-critic", "calculator", "calculator-critic",
    "coder", "coder-critic", "writer", "writer-critic", "editor", "reviewer",
    "cartographer", "analyst", "curator", "assistant", "orchestrator",
)

# Multi-role joint bundles real projects staff. Composed IN ADDITION to the
# single-role members, in their own compose (a role-set must be unique among
# enabled staff, so a joint member cannot share a compose with the single-role
# members its roles come from). The joint AUTHOR induces its joint critic, so
# `calculator-critic--coder-critic` is scanned without being staffed.
JOINT_SUBAGENT_ROLE_SETS = (
    ("calculator", "coder"),
)
# The joint-AO main slot: one `main` member carrying both must_be_main roles.
JOINT_MAIN_ROLE_SET = ("orchestrator", "assistant")


# --- category (b) exemption -------------------------------------------------
# A dispatch/handoff fragment instructs the reader ABOUT the tool a DIFFERENT
# party (the subagent it briefs) must call — naming it is correct even though the
# reader (orchestrator/assistant) does not hold it. This is the COMPLETE live
# false-positive set (verified by scanning every composed bundle): `comm.get_brief`
# named on orchestrator/assistant, contributed only by these two fragments.
DISPATCH_FRAGMENT_ALLOWLIST = {
    "behavior_rule.target_required_for_review_loops",
}

# --- category (c) exemption -------------------------------------------------
# A fragment names a tool the reader does NOT hold in order to say why the route
# it DOES hold is the route. Naming the wall is the instruction's content, so
# the mention is correct on a bundle that lacks the tool. Separate from (b)
# because the justification is different: (b) instructs the reader about a tool
# a DIFFERENT party will call; (c) explains a route the reader themself cannot
# take. Owner-approved as a category (2026-09-07).
#
# Empty. `tool_group.graph_propose` held the category while its body told the
# Assistant and the Orchestrator that repair mode never opened an unflagged
# verified node to `graph.store_node`. Approvals 9.2 replaced that clause with
# one naming the permission rather than the tool ("unless the project allows
# agent node edits, an unflagged verified node is proposed, not written"), so
# the fragment names no out-of-grant tool and needs no exemption.
EXPLANATORY_FRAGMENT_ALLOWLIST: set[str] = set()

# Both categories share the residual machinery below: a token is exempt only when
# an allowlisted fragment names it AND stripping those fragments' contributions
# leaves it unnamed. The union is what the residual scan strips, so each allowlist
# exempts exactly the fragments it names and nothing else.
ALLOWLISTED_FRAGMENTS = DISPATCH_FRAGMENT_ALLOWLIST | EXPLANATORY_FRAGMENT_ALLOWLIST
# `behavior_rule.dispatch_message_is_brief_id_only` was allowlisted while its body
# told the orchestrator to include a `comm.get_brief` instruction in the dispatch
# message. That clause is gone (it duplicated `startup_step.call_comm_get_brief`,
# which every subagent bundle already carries, and it contradicted the newer
# `failure_mode.explain_the_brief_in_the_dispatch_message`), so the fragment names
# no tool and needs no exemption.


# --- state-key sweep --------------------------------------------------------
# Every state key that gates a tool-naming fragment or a tool_group, swept across
# its value space. A predicate-gated fragment does not compose under a single
# default state, so its instruction would never be scanned without this sweep.
# (`cartography_enabled` gates the cluster tool_groups; `digester_emit_prenodes`
# gates the prenode tools; the rest gate tool-naming behavior/failure fragments.)
_BOOL_STATE_KEYS = (
    "state.allow_adhoc_dependencies",
    "state.cartography_enabled",
    "state.digester_emit_prenodes",
    "state.digester_notes_enabled",
    "state.merged_main",
)
_STRICTNESS = ("graph-only", "graph-or-papers", "graph-papers-or-llm")


def _state_variations() -> list[dict[str, object]]:
    """One baseline plus one variation per discrete value of each gating key.

    A tool-naming fragment gates on a single key, so surfacing every value of
    every key independently (over a permissive baseline) composes every such
    fragment. Not the full cross-product — a single-key gate needs only its own
    key set, and holding the others permissive keeps sibling fragments present.

    ``state.harness`` is one of those keys, and its arms are the registered
    providers: a harness-gated fragment naming that harness's OpenPhysics tools
    composes only under its own arm, so leaving the key unset (as the baseline
    does) would scan none of them.
    """
    # Permissive baseline: all toggles on, loosest strictness. Maximizes fragment
    # inclusion so no fragment is missing from the baseline scan.
    baseline = {k: True for k in _BOOL_STATE_KEYS}
    baseline["state.knowledge_source_strictness"] = "graph-papers-or-llm"
    variations = [dict(baseline)]
    for key in _BOOL_STATE_KEYS:
        for value in (True, False):
            v = dict(baseline)
            v[key] = value
            variations.append(v)
    for strictness in _STRICTNESS:
        v = dict(baseline)
        v["state.knowledge_source_strictness"] = strictness
        variations.append(v)
    for harness in provider_names():
        v = dict(baseline)
        v["state.harness"] = harness
        variations.append(v)
    return variations


# --- token extraction -------------------------------------------------------

def _registered_tool_ids() -> frozenset[str]:
    """Every tool id in the MCP registry — the notion of a 'tool-shaped token'."""
    return frozenset(build_registry().keys())


def _tokens_in(text: str, tool_ids: frozenset[str]) -> set[str]:
    """Registered tool ids that appear in ``text`` as bounded tokens.

    Bounded so a shorter id is not matched inside a longer dotted path
    (``graph.get_node`` must not match inside ``graph.get_nodes_by_status``) — the
    item-6b token-boundary lesson. A token counts only when not flanked by a char
    that could extend a dotted tool path.
    """
    found: set[str] = set()
    for tool_id in tool_ids:
        pattern = re.compile(rf"(?<![A-Za-z0-9_.]){re.escape(tool_id)}(?![A-Za-z0-9_.])")
        if pattern.search(text):
            found.add(tool_id)
    return found


# --- compose helpers (mirror the sibling prenode-access contract) -----------

def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": slot, "enabled": True, "roles": roles,
            "model": None, "effort": None}


def _staff_role(library, role_id: str) -> str:
    meta = library.get_role_metadata(role_id)
    return meta.reviews if (meta and meta.reviews) else role_id


def _all_capabilities() -> dict:
    # Widest tool surface — a role naming its own capability tool must find it
    # granted, and every standalone capability skill file must compose so it can be
    # scanned. Narrowing this reappears capability-gated false positives.
    library = load_builtin_source_library()
    return {c.capability_id: {"enabled": True} for c in library.list_capability_metadata()}


def _compose_all(state: dict[str, object]):
    """Compose one bundle per distinct role-set, all capabilities on.

    A critic bundle is INDUCED by staffing its author (composer Rule 7), so
    critics are not staffed directly — mapping each role through ``_staff_role``
    and deduping the resulting role-sets yields exactly the author + main roster
    that induces every bundle (staffing a critic directly would collide with its
    author's role-set).
    """
    library = load_builtin_source_library()
    seen: set[str] = set()
    staff: list[dict] = []
    for role in ALL_ROLES:
        staff_role = _staff_role(library, role)
        if staff_role in seen:
            continue
        seen.add(staff_role)
        staff_meta = library.get_role_metadata(staff_role)
        slot = "main" if (staff_meta and staff_meta.must_be_main) else "subagent"
        staff.append(_entry(f"{slot}-{staff_role}", slot, [staff_role]))
    result = compose_instruction_bundles(
        library, staff, _all_capabilities(),
        compose_state=ComposeState(state=state),
    )
    # A compose that errors returns no bundles, which would make a scan pass
    # vacuously (zero bundles to iterate). Fail loudly instead — an error under a
    # legitimate swept state is itself a defect the lint must surface.
    errors = [d for d in result.diagnostics if d.severity == "error"]
    assert not errors, (
        f"Composition errored under state {state}:\n"
        + "\n".join(f"  {d.code}: {d.message}" for d in errors)
    )
    assert result.bundles, f"No bundles composed under state {state}."
    return result


def _joint_state(state: dict[str, object]) -> dict[str, object]:
    """The swept state with ``merged_main`` forced to the joint-AO value.

    The joint compose staffs one main member carrying both ``must_be_main``
    roles, which is exactly what ``_derive_merged_main`` reports as true. The
    derivation does not run here, so the key is set explicitly — otherwise the
    fragments gated on the merged-main contract compose as they do for a
    split-AO project, which this staffing is not.
    """
    joint = dict(state)
    joint["state.merged_main"] = True
    return joint


def _compose_joint(state: dict[str, object]):
    """Compose the joint role-sets: a joint-AO main plus each joint subagent.

    Separate from ``_compose_all`` because a role-set must be unique among
    enabled staff members — ``calculator--coder`` cannot coexist with the
    single-role ``calculator`` and ``coder`` members.
    """
    library = load_builtin_source_library()
    staff = [_entry("main-joint", "main", list(JOINT_MAIN_ROLE_SET))]
    for role_set in JOINT_SUBAGENT_ROLE_SETS:
        staff.append(_entry(f"sub-{'-'.join(role_set)}", "subagent", list(role_set)))
    joint_state = _joint_state(state)
    result = compose_instruction_bundles(
        library, staff, _all_capabilities(),
        compose_state=ComposeState(state=joint_state),
    )
    errors = [d for d in result.diagnostics if d.severity == "error"]
    assert not errors, (
        f"Joint composition errored under state {joint_state}:\n"
        + "\n".join(f"  {d.code}: {d.message}" for d in errors)
    )
    assert result.bundles, f"No joint bundles composed under state {joint_state}."
    return result


def _compose_variants(state: dict[str, object]):
    """Both composes for one state, each paired with the state it composed under.

    The joint compose overrides ``state.merged_main``, and a body-level
    conditional keyed on it changes the text of fragments that reach the bundle
    — including an allowlisted one. Carrying the effective state back means the
    residual-stripping expands an allowlist body under the same state that
    produced the bundle's lines, so the exemption still matches line-for-line.
    """
    return (
        (_compose_all(state), state),
        (_compose_joint(state), _joint_state(state)),
    )


def _staff_bundles(result):
    return [b for b in result.bundles if b.bundle_kind == "staff"]


def _capability_attacher_grant(result, library, capability_id: str) -> set[str]:
    """Union of composed_tool_ids over every staffed role-set that attaches this capability.

    A standalone capability skill file is read by the roles that attach the
    capability (via ``capability_skills``); its prose may name a tool the reader
    holds through a DIFFERENT channel than the capability's own ``provides_tools``
    — e.g. cartography's body names ``cluster.get_cluster``, which the Cartographer
    holds via ``tool_group.cluster_read``, not via cartography's provides_tools. So
    the grant to check a standalone body against is the attaching role-sets' full
    composed grant, not the capability's provides_tools.
    """
    attachers = {
        role for role in ALL_ROLES
        if (meta := library.get_role_metadata(role))
        and any(att.id == capability_id for att in (meta.capability_skills or ()))
    }
    grant: set[str] = set()
    for bundle in _staff_bundles(result):
        if any(r in attachers for r in bundle.roles):
            grant.update(bundle.composed_tool_ids)
    return grant


# --- allowlisted-fragment residual (per-bundle category-(b) exemption) ------

def _allowlist_bodies() -> list[str]:
    registry, _ = load_builtin_fragment_registry()
    bodies = []
    for fid in ALLOWLISTED_FRAGMENTS:
        frag = registry.get(fid)
        assert frag is not None, f"Allowlisted fragment {fid!r} not in registry."
        bodies.append(frag.body)
    return bodies


def _residual_body(
    body: str,
    allowlist_bodies: list[str],
    *,
    state: dict[str, object],
    bundle_roles: tuple[str, ...],
) -> str:
    """``body`` with every line contributed by an allowlisted fragment removed.

    Fragment bodies land in the composed bundle line-for-line only after the
    compositor's inline-conditional pass, so each allowlisted body is expanded
    against the same compose state (and this bundle's roles, for ``role:``
    predicates) before line matching. Removing the matched lines leaves the
    residual: any tool token still present came from a NON-allowlisted source,
    so the exemption cannot mask a genuine reader-instruction for the same
    token on the same bundle.

    A line is dropped when it *equals* an allowlisted body line or *contains*
    one whole. The containment arm is what the ``tools`` render mode needs: it
    wraps a ``tool_group`` body in a bullet label and a trailing
    ``Tools: ...`` list, so the body is never a standalone line. Requiring the
    whole body inside the line keeps the arm load-bearing — a line carrying the
    entire allowlisted text is that fragment's contribution — and the trailing
    tool list it takes with it is the group's own ``tool_ids``, which are in the
    grant by construction.
    """
    allow_lines = set()
    for ab in allowlist_bodies:
        expanded, _ = _expand_conditional_blocks(
            ab,
            compose_state=ComposeState(state=state),
            source_path=None,
            bundle_id="allowlist-residual",
            bundle_roles=bundle_roles,
        )
        allow_lines.update(
            line.strip() for line in expanded.splitlines() if line.strip()
        )

    def _contributed(line: str) -> bool:
        stripped = line.strip()
        return any(
            stripped == allowed or allowed in stripped for allowed in allow_lines
        )

    return "\n".join(line for line in body.splitlines() if not _contributed(line))


def _exempt_tokens(
    body: str,
    allowlist_bodies: list[str],
    *,
    state: dict[str, object],
    bundle_roles: tuple[str, ...],
    tool_ids: frozenset[str],
) -> set[str]:
    """The tool tokens ``body`` may name outside its bundle's grant.

    The two-gate exemption, in one place so the scan below and the regression
    tests exercise the same code. A token is exempt iff it IS named by an
    allowlisted fragment's own source body AND it does NOT survive stripping
    those fragments' contributions from ``body``. Gate 1 stops the exemption
    firing on a token the allowlists do not name — a line the residual strips
    can carry other tokens along with it, and those are not exempted by the
    ride. Gate 2 stops it masking a genuine reader-instruction for the same
    token from a non-allowlisted source on the same bundle.
    """
    residual_named = _tokens_in(
        _residual_body(
            body, allowlist_bodies, state=state, bundle_roles=bundle_roles
        ),
        tool_ids,
    )
    allowlist_named = _tokens_in("\n".join(allowlist_bodies), tool_ids)
    return allowlist_named - residual_named


# ---------------------------------------------------------------------------
# Half 1 — bundle-body scan
# ---------------------------------------------------------------------------

def test_bundle_instructions_only_name_granted_tools() -> None:
    tool_ids = _registered_tool_ids()
    allowlist_bodies = _allowlist_bodies()
    violations: list[str] = []
    for state in _state_variations():
        for result, effective_state in _compose_variants(state):
            for bundle in _staff_bundles(result):
                grant = set(bundle.composed_tool_ids)
                named = _tokens_in(bundle.body, tool_ids)
                ungranted = named - grant
                if not ungranted:
                    continue
                # Categories (b) and (c): a token contributed ONLY by an
                # allowlisted fragment is exempt for this bundle
                # (:func:`_exempt_tokens` carries the two gates and the reason
                # each is load-bearing).
                exempt = _exempt_tokens(
                    bundle.body, allowlist_bodies,
                    state=effective_state, bundle_roles=bundle.roles,
                    tool_ids=tool_ids,
                )
                for tool_id in sorted(ungranted):
                    if tool_id not in exempt:
                        violations.append(
                            f"[{effective_state}] bundle "
                            f"{role_set_key(bundle.roles)!r} instructs "
                            f"{tool_id!r} but its grant lacks it."
                        )
    assert not violations, "Instruction/tool-grant mismatches:\n" + "\n".join(violations)


#: The fragment both gate tests below are built on: the one live allowlist
#: entry, naming `comm.get_brief` — a tool the subagent it briefs calls and the
#: main reading it does not hold.
_GATE_FRAGMENT = "behavior_rule.target_required_for_review_loops"
_GATE_TOKEN = "comm.get_brief"


def _gate_fragment_body() -> str:
    registry, _ = load_builtin_fragment_registry()
    frag = registry.get(_GATE_FRAGMENT)
    assert frag is not None, f"{_GATE_FRAGMENT} is not in the registry."
    body = frag.body.strip()
    assert _GATE_TOKEN in body, (
        f"fixture stale: {_GATE_FRAGMENT} no longer names {_GATE_TOKEN}, so the "
        "gate tests below have no allowlisted token to discriminate on."
    )
    return body


def _assistant_bundle():
    """The composed Assistant bundle, with the state it composed under."""
    state = {k: True for k in _BOOL_STATE_KEYS}
    result = _compose_all(state)
    bundle = next(
        b for b in _staff_bundles(result) if role_set_key(b.roles) == "assistant"
    )
    return bundle, state


def test_the_containment_arm_does_not_exempt_a_token_riding_the_stripped_line() -> None:
    """Gate 1, pinned: stripping a line is not the same as exempting it.

    The residual stripper drops a whole line that *contains* an allowlisted body,
    because a render mode can wrap a fragment body in a label and a trailing tool
    list. That is a real widening — a token sitting on the same line rides out of
    the residual with it — so the exemption asks a second question the containment
    arm cannot answer: is the token named by the allowlisted fragment's OWN source
    body? ``graph.delete_node`` is not, so it stays a violation even though the
    line carrying it is gone from the residual.
    """
    tool_ids = _registered_tool_ids()
    allowlist_bodies = _allowlist_bodies()
    bundle, state = _assistant_bundle()
    assert "graph.delete_node" not in set(bundle.composed_tool_ids), (
        "fixture stale: the Assistant is expected not to hold graph.delete_node"
    )

    # The rendered shape, with an unrelated out-of-grant token smuggled in.
    line = (
        f"- **Dispatch** — {_gate_fragment_body()} "
        "Then clean up with graph.delete_node once the user accepts. "
        "Tools: `comm.write_brief`."
    )

    # Non-vacuity: the smuggled id must actually read as a token, or every
    # assertion below passes for the wrong reason (the boundary rule rejects an
    # id followed by `.`).
    assert {_GATE_TOKEN, "graph.delete_node"} <= _tokens_in(line, tool_ids)

    residual = _residual_body(
        line, allowlist_bodies, state=state, bundle_roles=bundle.roles
    )
    # The containment arm strips the line whole — the token is out of the
    # residual, so gate 2 alone would have exempted it.
    assert residual.strip() == ""
    assert "graph.delete_node" not in _tokens_in(residual, tool_ids)

    exempt = _exempt_tokens(
        line, allowlist_bodies, state=state,
        bundle_roles=bundle.roles, tool_ids=tool_ids,
    )
    # Gate 1 refuses it: the allowlisted fragment's source body never names it.
    assert "graph.delete_node" not in exempt
    # ... while the token the fragment does name stays exempt, so the guard is
    # discriminating rather than simply off.
    assert _GATE_TOKEN in exempt


def test_a_non_allowlisted_sentence_naming_the_same_token_is_still_reported() -> None:
    """Gate 2, pinned: the exemption cannot cover a second source.

    ``comm.get_brief`` is exempt on the Assistant because
    ``behavior_rule.target_required_for_review_loops`` is the only thing that
    names it there. Add a sentence from anywhere else and the token survives the
    residual, so the exemption drops and the bundle is in violation again —
    which is what stops an allowlist entry from becoming a blanket licence for
    the token.
    """
    tool_ids = _registered_tool_ids()
    allowlist_bodies = _allowlist_bodies()
    bundle, state = _assistant_bundle()
    grant = set(bundle.composed_tool_ids)
    assert _GATE_TOKEN not in grant, (
        f"fixture stale: the Assistant is expected not to hold {_GATE_TOKEN}"
    )

    # As composed, the token is exempt: the allowlisted fragment is its only
    # source on this bundle.
    assert _GATE_TOKEN in _exempt_tokens(
        bundle.body, allowlist_bodies, state=state,
        bundle_roles=bundle.roles, tool_ids=tool_ids,
    )

    doctored = (
        bundle.body
        + f"\n\nRead the checklist yourself with {_GATE_TOKEN} when briefed.\n"
    )

    residual_named = _tokens_in(
        _residual_body(
            doctored, allowlist_bodies, state=state, bundle_roles=bundle.roles
        ),
        tool_ids,
    )
    assert _GATE_TOKEN in residual_named, "the second source must survive"
    assert _GATE_TOKEN not in _exempt_tokens(
        doctored, allowlist_bodies, state=state,
        bundle_roles=bundle.roles, tool_ids=tool_ids,
    )
    # ... which is exactly what the scan reports as a violation.
    assert _GATE_TOKEN in (_tokens_in(doctored, tool_ids) - grant)


def test_dispatch_allowlist_does_not_silently_grow() -> None:
    # The allowlist is the complete category-(b) false-positive set today. A new
    # entry must be a deliberate, justified addition — pin it so a silent widening
    # (which could mask a real (a)-defect) fails the build.
    assert DISPATCH_FRAGMENT_ALLOWLIST == {
        "behavior_rule.target_required_for_review_loops",
    }


def test_explanatory_allowlist_does_not_silently_grow() -> None:
    # The same discipline for category (c), pinned in its own test so growing one
    # category never rides in on the other's edit. A fragment reaches this set only
    # when naming the tool the reader lacks is the instruction's own content.
    assert EXPLANATORY_FRAGMENT_ALLOWLIST == set()


def test_the_two_allowlists_stay_disjoint() -> None:
    # A fragment is exempt under one justification or the other; carrying it in
    # both would let a dropped entry keep its exemption from the other set.
    assert not (DISPATCH_FRAGMENT_ALLOWLIST & EXPLANATORY_FRAGMENT_ALLOWLIST)
    assert ALLOWLISTED_FRAGMENTS == (
        DISPATCH_FRAGMENT_ALLOWLIST | EXPLANATORY_FRAGMENT_ALLOWLIST
    )


def test_allowlisted_fragments_are_the_only_source_of_their_exempt_token() -> None:
    # Guards the residual-exemption's safety premise (WATCH-ITEM from review): the
    # exemption is only meaningful because `comm.get_brief` on a main bundle comes
    # solely from the allowlisted fragments. Assert each allowlisted fragment names
    # a tool that its host main-role bundle does NOT grant (else it exempts nothing
    # and should be dropped).
    tool_ids = _registered_tool_ids()
    library = load_builtin_source_library()
    # Both composes: the split-AO mains and the joint-AO merged main, so the
    # exemption is justified against every main shape the allowlists cover.
    main_bundles = {
        role_set_key(b.roles): b
        for result, _ in _compose_variants({k: True for k in _BOOL_STATE_KEYS})
        for b in _staff_bundles(result)
        if _is_main_bundle(library, b.roles)
    }
    assert main_bundles
    registry, _ = load_builtin_fragment_registry()
    for fid in ALLOWLISTED_FRAGMENTS:
        frag = registry.get(fid)
        named = _tokens_in(frag.body, tool_ids)
        assert named, f"Allowlisted {fid!r} names no registered tool — drop it."
        # At least one named tool is absent from a main bundle that carries it.
        exempts_something = any(
            named - set(b.composed_tool_ids) for b in main_bundles.values()
        )
        assert exempts_something, (
            f"Allowlisted {fid!r} exempts nothing — every tool it names is already "
            "granted to the main bundles; it is inert and should be dropped."
        )


def test_capability_standalone_bodies_only_name_attacher_granted_tools() -> None:
    # A capability's standalone skill file (bundle_kind capability_standalone) is
    # agent-facing prose read by the roles that attach the capability — the surface
    # most likely to drift, since a capability's provides_tools and its body prose
    # are edited independently. Each registered-tool-id token in the body must be in
    # the grant of some role-set that attaches the capability (see
    # _capability_attacher_grant: the reader's channel, not the capability's own
    # provides_tools). Guide standalone bundles are category (b) — user-invoked
    # workflow guidance naming tools the reading role holds through its own grant,
    # with no single reader — so they carry no grant to check and are not scanned.
    tool_ids = _registered_tool_ids()
    library = load_builtin_source_library()
    result = _compose_all({k: True for k in _BOOL_STATE_KEYS})
    standalone = [
        b for b in result.bundles if b.bundle_kind == "capability_standalone"
    ]
    assert standalone, "No capability_standalone bundle composed — fixture stale."
    violations: list[str] = []
    for bundle in standalone:
        grant = _capability_attacher_grant(result, library, bundle.capability_id)
        for tool_id in sorted(_tokens_in(bundle.body, tool_ids) - grant):
            violations.append(
                f"capability {bundle.capability_id!r} skill file names {tool_id!r}, "
                "not granted to any role that attaches it."
            )
    assert not violations, (
        "Capability skill files name un-attacher-granted tools:\n" + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# Half 2 — formatter-output scan
# ---------------------------------------------------------------------------

def _synthetic_brief_payload() -> dict:
    """A brief payload that exercises EVERY tool-emitting branch of get_brief.

    Free-text fields carry NO dotted-tool-id-shaped strings — they echo verbatim
    into the output, and a tool-shaped placeholder would flag the fixture's own
    prose as a formatter-authored instruction (a fixture false positive).
    """
    return {
        "objective": "Derive the two-point function.",
        "deliverables": ["a closed-form expression"],
        "suggested_stages": ["set up the integral"],
        "one_off_instructions": ["mind the branch cut"],
        # The report-checklist branch fires for every brief (all role-sets get a
        # checklist); it emits comm.write_report.
        "resolved_success_criteria": ["the result is finite"],
        "resolved_failure_modes": ["I DID NOT check convergence"],
    }


# The two target-bound blocks ride on the get_brief *result* envelope rather
# than the brief payload, so the fixture has to build the envelope to reach
# them: the target's suggested nodes (emits graph.get_nodes) and the open
# prenode worklist, whose oversize form routes the judgment bodies to
# graph.get_prenode. Both were unset, so neither branch was ever scanned.
_TARGET_NODE_LABELS = ("TWO_POINT_FUNCTION", "DIMREG_CONVENTIONS")
_WORKLIST_HANDLE = "draft:TWO_POINT_FUNCTION"


def _synthetic_brief_result(
    payload: dict, *, worklist: bool, oversize: bool, file_products: bool = False
) -> dict:
    """The get_brief envelope for one scanned role-set.

    ``worklist`` mirrors the backend's own gate: only a review-loop role-set is
    served the target's open prenodes (``_open_prenode_worklist``; a target
    named for context on an Analyst brief renders none). ``oversize`` inflates
    the judgment body past ``GET_BRIEF_INLINE_BUDGET_BYTES`` so the compact
    worklist — the branch that names ``graph.get_prenode`` — renders.
    ``file_products`` mirrors ``_author_file_products``'s gate (an author of a
    review loop, never its critic); its header names ``comm.get_judgments``, so
    without it that token is never scanned.
    """
    result: dict = {
        "brief": {"target_id": "t1", "role_set": "scanned", "payload": payload},
        "startup": None,
        "target_node_labels": list(_TARGET_NODE_LABELS),
    }
    if file_products:
        result["file_products"] = [{
            "ref": "write-up/section-3.md",
            "kind": "file",
            "verdicts": [{
                "critic_role_set": "scanned-critic", "round": 0,
                "verdict": "SERIOUS", "counts": True, "vanished": False,
                "feedback": "the section states the result but not the argument",
                "suggested_diff": "add the derivation after the counting line",
            }],
        }]
    if worklist:
        result["open_prenodes"] = [
            SimpleNamespace(
                draft_handle=_WORKLIST_HANDLE, description="Residue at the pole"
            )
        ]
        feedback = "the contour is wrong" if not oversize else "x" * 60_000
        result["worklist_judgments"] = {
            _WORKLIST_HANDLE: [{
                "critic_role_set": "scanned-critic", "round": 0,
                "verdict": "SERIOUS", "feedback": feedback,
            }]
        }
    return result


def _receives_worklist(library, roles: tuple[str, ...], grant: set[str]) -> bool:
    """Whether the backend serves this role-set the open-prenode worklist.

    Mirrors ``comm_tools._open_prenode_worklist``'s gate, which is a
    conjunction: review-loop membership
    (``BackendService._role_set_is_review_loop`` — a critic, or an author some
    critic reviews; the two halves are already classified here for the report
    pointers) **and** a composed grant holding ``graph.get_prenode``, the tool
    the block routes its reader to. Both halves matter to this scan: dropping
    the second would simulate a worklist for the writer family, which the
    backend does not serve, and the emptied exemption set below would read the
    simulation as a fresh violation.
    """
    in_loop = _is_critic(library, roles) or _is_reviewed_author(library, roles)
    return in_loop and "graph.get_prenode" in grant


# Role-sets the brief render names a tool to that their composed grant lacks.
# Empty, and pinned empty: every gap the extended scan found is closed at the
# serving end (the worklist gate is now the conjunction `_receives_worklist`
# mirrors, and scout carries `tool_group.graph_navigation`), so an entry here
# would exempt a live defect rather than record a known one.
KNOWN_BRIEF_GRANT_GAPS: frozenset[tuple[str, str]] = frozenset()


def _is_critic(library, roles: tuple[str, ...]) -> bool:
    # Classify on the FULL role tuple: a joint bundle's `role_id` is only its
    # primary role, so `calculator-critic--coder-critic` must be recognized as a
    # critic through any of its roles.
    return any(
        (meta := library.get_role_metadata(role)) and meta.reviews
        for role in roles
    )


def _is_reviewed_author(library, roles: tuple[str, ...]) -> bool:
    # A role-set is a reviewed author when some critic role's `reviews` names any
    # of its roles — so a joint `calculator--coder` author is reviewed even
    # though only its primary role would be seen through `bundle.role_id`.
    reviewed = {
        m.reviews
        for r in ALL_ROLES
        if (m := library.get_role_metadata(r)) and m.reviews
    }
    return any(role in reviewed for role in roles)


def _is_main_bundle(library, roles: tuple[str, ...]) -> bool:
    """A main-thread bundle: any of its roles is `must_be_main`.

    Reads the role metadata rather than matching role ids, so the joint-AO
    `orchestrator--assistant` bundle is excluded from the dispatched-brief scans
    the same way its single-role constituents are.
    """
    return any(
        (meta := library.get_role_metadata(role)) and meta.must_be_main
        for role in roles
    )


def test_role_scoped_brief_names_only_recipient_granted_tools() -> None:
    # get_brief renders the brief a dispatched role-set reads; a tool named in it
    # must be in THAT role-set's grant. The report-pointer branches only fire for
    # role-sets that actually receive a pointer: a critic reads the report under
    # review (author_report_id → comm.get_report); a reviewed author reads its
    # critic's feedback (critic_report_id → comm.get_report); an author no
    # Critic reviews reads its own previous report (prior_report_id →
    # comm.get_report). Rendering a role-set
    # only with the pointers it can receive keeps the check faithful to the
    # formatter's contract while still catching the empty-grant case — revert item 4 and the
    # reviewed-author role-sets lose comm.get_report while the branch still emits it.
    tool_ids = _registered_tool_ids()
    library = load_builtin_source_library()
    violations: list[str] = []
    covered_get_report = False
    covered_joint = False
    covered_target_nodes = False
    covered_oversize_worklist = False
    for result, _ in _compose_variants({k: True for k in _BOOL_STATE_KEYS}):
        for bundle in _staff_bundles(result):
            if _is_main_bundle(library, bundle.roles):
                continue  # main threads are not dispatched a subagent brief
            key = role_set_key(bundle.roles)
            payload = _synthetic_brief_payload()
            # Classified on the full role tuple, so a joint critic still gets the
            # author-report pointer and a joint author still gets the critic one.
            if _is_critic(library, bundle.roles):
                payload["author_report_id"] = "rep-under-review-1"
            if _is_reviewed_author(library, bundle.roles):
                payload["critic_report_id"] = "rep-critic-feedback-1"
            elif not _is_critic(library, bundle.roles) and "analyst" not in bundle.roles:
                # An author no Critic reviews reads its own previous report.
                payload["prior_report_id"] = "rep-prior-round-1"
            grant = set(bundle.composed_tool_ids)
            worklist = _receives_worklist(library, bundle.roles, grant)
            file_products = _is_reviewed_author(
                library, bundle.roles
            ) and not _is_critic(library, bundle.roles)
            # Both worklist forms: the inline one the ordinary brief carries and
            # the compact one the size guard swaps in, which is where the
            # graph.get_prenode routing lives.
            emitted: set[str] = set()
            for oversize in (False, True):
                rendered = format_comm_get_brief(
                    _synthetic_brief_result(
                        payload,
                        worklist=worklist,
                        oversize=oversize,
                        file_products=file_products,
                    )
                )
                if oversize and worklist:
                    assert "too large to inline" in rendered, (
                        f"the oversize worklist never engaged for {key!r} — the "
                        "fixture's judgment body no longer overruns the budget"
                    )
                    covered_oversize_worklist = True
                if _TARGET_NODE_LABELS[0] in rendered:
                    covered_target_nodes = True
                emitted |= _tokens_in(rendered, tool_ids)
            if "comm.get_report" in emitted:
                covered_get_report = True
                if len(bundle.roles) > 1:
                    covered_joint = True
            for tool_id in sorted(emitted - grant):
                if (key, tool_id) in KNOWN_BRIEF_GRANT_GAPS:
                    continue
                violations.append(
                    f"brief for {key!r} names {tool_id!r}, not in its grant."
                )
    assert not violations, "Brief names ungranted tools:\n" + "\n".join(violations)
    # The two branches this scan was blind to until the envelope was built.
    assert covered_target_nodes, (
        "no role-set rendered the target-nodes line — the suggested-nodes "
        "branch is unscanned again."
    )
    assert covered_oversize_worklist, (
        "no role-set rendered the compact worklist — the graph.get_prenode "
        "routing branch is unscanned again."
    )
    # Guard: at least one role-set exercised the comm.get_report branch, so the
    # catch is live (not vacuously passing because the branch never fired).
    assert covered_get_report, (
        "No role-set exercised the report-pointer branch — the B3-15 catch is "
        "vacuous; the reviewed-author/critic detection is stale."
    )
    # And at least one JOINT role-set did, so the full-role-tuple classification
    # is exercised rather than silently degrading to primary-role-only.
    assert covered_joint, (
        "No multi-role bundle exercised the report-pointer branch — the joint "
        "classification is stale or the joint role-sets stopped composing."
    )


def test_known_brief_grant_gaps_do_not_silently_grow() -> None:
    # The set is empty and stays empty. A new entry must be a deliberate
    # addition, so a silent widening (which would mask exactly the class this
    # scan exists to catch) fails here.
    assert KNOWN_BRIEF_GRANT_GAPS == frozenset()


def test_known_brief_grant_gaps_are_all_still_live() -> None:
    # The mirror of the growth pin: an entry whose gap has been closed (the
    # grant widened, or the serve gate narrowed) is inert and must be dropped,
    # or it would exempt a future regression of the same pair. Vacuous while the
    # set is empty, and kept for the entry that is one day added.
    library = load_builtin_source_library()
    grants: dict[str, set[str]] = {}
    for result, _ in _compose_variants({k: True for k in _BOOL_STATE_KEYS}):
        for bundle in _staff_bundles(result):
            grants[role_set_key(bundle.roles)] = set(bundle.composed_tool_ids)
    assert library is not None
    for key, tool_id in sorted(KNOWN_BRIEF_GRANT_GAPS):
        assert key in grants, f"exempted role-set {key!r} no longer composes."
        assert tool_id not in grants[key], (
            f"{key!r} now holds {tool_id!r} — the exemption is inert; drop it."
        )


def test_the_scan_covers_the_role_sets_the_closed_gaps_named() -> None:
    """The three gaps this scan surfaced are closed at the serving end, not by
    exemption — so the pairs must still be *reachable* by the scan, or the
    emptied set would be passing because nothing renders rather than because
    nothing is ungranted.

    Scout holds `graph.get_nodes` outright now; the writer family no longer
    receives the worklist at all, which is what `_receives_worklist` mirrors.
    """
    library = load_builtin_source_library()
    grants: dict[str, set[str]] = {}
    worklist: dict[str, bool] = {}
    for result, _ in _compose_variants({k: True for k in _BOOL_STATE_KEYS}):
        for bundle in _staff_bundles(result):
            key = role_set_key(bundle.roles)
            grants[key] = set(bundle.composed_tool_ids)
            worklist[key] = _receives_worklist(
                library, bundle.roles, grants[key]
            )
    assert "graph.get_nodes" in grants["scout"]
    for key in ("writer", "writer-critic"):
        assert "graph.get_prenode" not in grants[key]
        assert not worklist[key], (
            f"{key!r} is served a worklist it cannot read"
        )
    # And the gate is not simply off for everyone: the loop that does hold the
    # prenode tools still receives it.
    assert worklist["calculator"] and worklist["calculator-critic"]


def test_a_digester_loop_loses_the_worklist_when_prenode_emission_is_off() -> None:
    """The digester family's prenode tool groups are gated on
    `state.digester_emit_prenodes`, so with the toggle off its composed grant
    holds no prenode tool and the serve gate withholds the worklist — the same
    fix on the same rationale as the writer family's, reached through project
    configuration rather than through the role library.

    Its own composition: the sweep above holds every boolean state key true
    throughout, which is exactly the arm where the digester *does* hold them.
    """
    library = load_builtin_source_library()
    on = {k: True for k in _BOOL_STATE_KEYS}
    off = {**on, "state.digester_emit_prenodes": False}
    served: dict[bool, dict[str, bool]] = {}
    for toggle, state in ((True, on), (False, off)):
        seen: dict[str, bool] = {}
        for bundle in _staff_bundles(_compose_all(state)):
            key = role_set_key(bundle.roles)
            seen[key] = _receives_worklist(
                library, bundle.roles, set(bundle.composed_tool_ids)
            )
        served[toggle] = seen
    for key in ("digester", "digester-critic"):
        assert served[True][key], (
            f"{key!r} stopped receiving the worklist with prenode emission ON — "
            "the toggle-off pin below would then be vacuous"
        )
        assert not served[False][key]
    # The toggle is the digester family's alone: the calculator loop is
    # unaffected by it, so this is not a global switch-off.
    assert served[False]["calculator"] and served[False]["calculator-critic"]

