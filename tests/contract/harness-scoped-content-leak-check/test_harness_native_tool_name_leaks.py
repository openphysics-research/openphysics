"""One harness's native tool names must never compose into another harness's bundles.

A fragment naming a provider's native delegation tools is correct only under
that provider. Strip its ``applies_when: {state.harness: ...}`` gate — or author
one without a gate — and the name composes everywhere, telling an agent to call
a tool its harness does not have. That is a live failure mode, not a
hypothetical: un-gating the subagent-reuse rule once put Codex's
``followup_task`` label into Claude Code's main bundles.

The golden-snapshot fixture deliberately leaves ``state.harness`` unset, so no
snapshot discriminates bundle content by harness. This check does: it composes
the whole library with every role staffed and every capability enabled, once per
cell of a compose-state matrix, then asserts that no composed surface carries the
*other* provider's registered native names.

The matrix covers every arm of the compose-state keys whose arms are mutually
exclusive, so no fragment hides in an arm the sweep never composes:

- ``state.harness`` — ``claude_code``, ``codex``, and ``opencode``: the axis
  under test.
- ``state.knowledge_source_strictness`` — all three vocab values. The
  ``graph-papers-or-llm`` arm is the only one composing
  ``behavior_rule.llm_suggestion_must_be_verified`` and the two
  ``register_*_llm_suggestion`` failure modes, and
  ``behavior_rule.critic_source_discipline`` carries a different inline body per
  value.
- ``state.allow_adhoc_dependencies`` — both arms, which are a true/false
  fragment pair (``behavior_rule.adhoc_dependencies_allowed`` /
  ``...restricted``) plus an inline block in the Python capability.

Every remaining compose-state toggle is set to the value that composes strictly
more content, and split mains is the arm every ``state.merged_main`` predicate
in the library gates on.

Swept surfaces, per cell:

- ``canon_body`` — root guidance, delivered outside the per-member bundle set
  and carrying its own inline harness-gated block.
- every bundle body — staff bundles (one per staffed role, critics included),
  capability standalone bundles, and guide standalone bundles.
- every bundle's ``report_checklist`` bodies. The ``success_criteria`` and
  ``failure_modes`` sections are dropped from the rendered body on purpose and
  reach the agent through the brief's seeded checklist instead, so a body-only
  sweep would miss a leak authored into one of those fragments. These bodies are
  swept as raw fragment text: the ``- `` list marker is added by the body-section
  renderer, which never runs for them.

Out of scope, and reached by a different delivery path: ``status_instruction``
fragment bodies are served through ``workflow.get_status`` per call rather than
composed into any bundle, so they are agent-visible content this gate does not
see.
"""

from __future__ import annotations

import itertools
import re
from typing import Iterator

import pytest

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)
from openphysics.skills.composer.state_namespaces import CAPABILITY_IDS, COMPOSE_STATE_KEYS


HARNESSES = ("claude_code", "codex", "opencode")
KNOWLEDGE_SOURCE_STRICTNESS_VALUES = ("graph-only", "graph-or-papers", "graph-papers-or-llm")
ALLOW_ADHOC_DEPENDENCIES_VALUES = (True, False)

# One cell per combination; every cell is composed and swept.
COMPOSE_MATRIX = tuple(
    itertools.product(
        HARNESSES, KNOWLEDGE_SOURCE_STRICTNESS_VALUES, ALLOW_ADHOC_DEPENDENCIES_VALUES
    )
)


# Per-provider registry of distinctive *native* tool names. Each entry is a
# compiled pattern so a name that also occurs as ordinary English can be anchored
# to the contexts in which it is really a tool reference.
#
# Deliberately excluded: generic names a harness happens to use but does not own
# — `shell`, `plan`, `Read`, `Bash`, `Write`, `Edit`, `Grep`. They collide with
# ordinary instruction prose ("read the brief", "write the report", "plan the
# dispatch"), so matching them would produce noise, not leak detection.
_CODEX_NATIVE_TOOL_NAMES = (
    # Codex's multi-agent tool surface, evidence-of-record: the Codex source map
    # under the maintainer merge-prep notes enumerates these nine from
    # `multi_agents_spec.rs`.
    "spawn_agent",
    "send_message",
    "followup_task",
    "wait_agent",
    "interrupt_agent",
    "list_agents",
    "send_input",
    "resume_agent",
    "close_agent",
    # `fork_turns` is the spawn parameter the Codex-gated fragment
    # `fragments/behavior_rule/codex_no_full_context_forks.md` instructs against;
    # it is NOT in the source map's tool enumeration, so its provenance is that
    # fragment.
    "fork_turns",
)

# Claude Code's subagent dispatch tool is named `Agent`, which is also an
# ordinary English word in this corpus — `fragments/behavior_rule/
# agent_target_edit_gate.md` opens "Agent edits to a target's ..." and composes
# on every harness — so a bare-word match fires on legitimate prose. The name
# counts only where it reads as a tool reference. Three forms, because a leak
# does not have to arrive pre-formatted: the list marker in the label form is
# optional (report-checklist bodies are swept as raw fragment text and never
# carry one), and the unquoted "Agent tool" phrase needs no punctuation at all.
_CLAUDE_CODE_AGENT_PATTERNS = (
    ("Agent (code-quoted)", re.compile(r"`Agent`")),
    ("Agent (label)", re.compile(r"^[ \t]*(?:[-*][ \t]+)?Agent:", re.MULTILINE)),
    ("Agent (tool phrase)", re.compile(r"\bAgent tool\b")),
)

# OpenCode's dispatch tool is `task` and its skill loader is `skill`. Both are
# ordinary words in this corpus ("the task the brief names", "a skill the role
# reads"), so each counts only where the surrounding text makes it a tool
# reference. `todowrite` is OpenCode's own lowercase spelling of the tool Claude
# Code spells `TodoWrite` (it is the permission key in
# `packages/core/src/v1/config/permission.ts`), so a case-sensitive bare-word
# match on it names OpenCode unambiguously.
_OPENCODE_NATIVE_TOOL_PATTERNS = (
    ("task (tool phrase)", re.compile(r"`task`\s+tool\b")),
    ("skill (tool phrase)", re.compile(r"`skill`\s+tool\b")),
    ("todowrite", re.compile(r"\btodowrite\b")),
)

NATIVE_TOOL_PATTERNS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "codex": tuple(
        (name, re.compile(rf"\b{re.escape(name)}\b")) for name in _CODEX_NATIVE_TOOL_NAMES
    ),
    "claude_code": _CLAUDE_CODE_AGENT_PATTERNS,
    "opencode": _OPENCODE_NATIVE_TOOL_PATTERNS,
}


@pytest.fixture(scope="module", autouse=True)
def _stub_capability_version_probes() -> Iterator[None]:
    """Stub the capability version/library probes for every compose in this module.

    Unstubbed, ``mathematica.get_version`` shells out to ``wolframscript`` on each
    compose — seconds per cell, and a host-dependent result inside a check whose
    subject is authored text. The values are the snapshot fixture's.
    """
    from openphysics.capabilities import julia as julia_module
    from openphysics.capabilities import maple as maple_module
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.capabilities import python as python_module

    patches = (
        (mathematica_module, "get_version", lambda: {"version": "14.0.0", "raw": "WolframScript 14.0.0"}),
        (mathematica_module, "list_libraries", lambda: []),
        (maple_module, "get_version", lambda: {"version": "2026.0"}),
        (maple_module, "list_libraries", lambda: []),
        (python_module, "get_version", lambda: {"interpreter": "python3", "version": "3.12.0", "raw": "Python 3.12.0"}),
        (julia_module, "get_version", lambda: {"interpreter": "julia", "version": "1.11.0", "raw": "julia version 1.11.0"}),
    )
    originals = [(module, name, getattr(module, name)) for module, name, _ in patches]
    for module, name, stub in patches:
        setattr(module, name, stub)
    try:
        yield
    finally:
        for module, name, original in originals:
            setattr(module, name, original)


def _staff_every_role(library) -> list[dict]:
    """One staff member per authored role.

    Critics are not staffed directly — the composer induces one per author — so
    the roles carrying a ``reviews`` field are skipped here and arrive through
    their author. ``must_be_main`` roles take the ``main`` slot; the two of them
    staffed as separate members is the split-mains arrangement.
    """
    return [
        {
            "uid": f"leak-sweep-{meta.role_id}",
            "slot": "main" if meta.must_be_main else "subagent",
            "enabled": True,
            "roles": [meta.role_id],
            "model": None,
            "effort": None,
        }
        for meta in library.list_role_metadata()
        if not meta.reviews
    ]


def _compose_state_for(
    harness: str,
    knowledge_source_strictness: str = "graph-or-papers",
    allow_adhoc_dependencies: bool = True,
) -> dict[str, object]:
    """Every compose-state key, set to the cell's values.

    Building from ``COMPOSE_STATE_KEYS`` rather than a hand-listed set means a
    key added to the registry is carried here automatically instead of silently
    blanking whatever gates on it. Keys outside the matrix take ``True``, the arm
    that composes more content.
    """
    state: dict[str, object] = dict.fromkeys(COMPOSE_STATE_KEYS, True)
    state["state.harness"] = harness
    state["state.knowledge_source_strictness"] = knowledge_source_strictness
    state["state.allow_adhoc_dependencies"] = allow_adhoc_dependencies
    # Split mains (Assistant and Orchestrator on separate members). Every
    # `state.merged_main` predicate in the library gates on `false`, so this arm
    # composes the coordination content the merged arm drops.
    state["state.merged_main"] = False
    return state


def _compose(
    harness: str,
    knowledge_source_strictness: str = "graph-or-papers",
    allow_adhoc_dependencies: bool = True,
    *,
    library=None,
    fragment_registry=None,
    section_registry=None,
):
    library = library if library is not None else load_builtin_source_library()
    result = compose_instruction_bundles(
        library,
        _staff_every_role(library),
        {capability_id: {"enabled": True} for capability_id in CAPABILITY_IDS},
        fragment_registry=fragment_registry,
        section_registry=section_registry,
        compose_state=ComposeState(
            state=_compose_state_for(
                harness, knowledge_source_strictness, allow_adhoc_dependencies
            )
        ),
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]
    return result


def composed_surfaces(result) -> Iterator[tuple[str, str]]:
    """``(surface_id, text)`` for every agent-facing surface the compose produced."""
    yield "canon", result.canon_body
    for bundle in result.bundles:
        yield bundle.bundle_id, str(bundle.body)
        for section_id, bodies in bundle.report_checklist.items():
            for index, body in enumerate(bodies):
                yield f"{bundle.bundle_id}:{section_id}[{index}]", body


def foreign_tool_name_hits(result, harness: str) -> list[str]:
    """Every other provider's native tool name found in this compose's surfaces."""
    hits: list[str] = []
    for provider, patterns in NATIVE_TOOL_PATTERNS.items():
        if provider == harness:
            continue
        for surface_id, text in composed_surfaces(result):
            for name, pattern in patterns:
                if pattern.search(text):
                    hits.append(f"{surface_id}: {provider} native name {name!r}")
    return hits


@pytest.mark.parametrize("harness,strictness,allow_adhoc", COMPOSE_MATRIX)
def test_no_foreign_harness_native_tool_names_compose(
    harness: str, strictness: str, allow_adhoc: bool
) -> None:
    result = _compose(harness, strictness, allow_adhoc)
    hits = foreign_tool_name_hits(result, harness)
    assert not hits, (
        f"Composing for harness {harness!r} (knowledge_source_strictness="
        f"{strictness!r}, allow_adhoc_dependencies={allow_adhoc!r}) produced "
        f"surfaces naming another provider's native tools: {hits}. A "
        "harness-specific instruction needs `applies_when: {state.harness: "
        "<provider>}` on the fragment or at its reference site; without one it "
        "reaches agents whose harness has no such tool."
    )


@pytest.mark.parametrize("harness", HARNESSES)
def test_the_sweep_reaches_the_bundle_set_it_claims(harness: str) -> None:
    """The sweep is only as good as its surface coverage.

    A compose that silently stopped emitting staff bundles, standalone bundles,
    or canon would leave the leak assertion passing vacuously.
    """
    result = _compose(harness)
    kinds = {bundle.bundle_kind for bundle in result.bundles}
    assert {"staff", "capability_standalone", "guide_standalone"} <= kinds, sorted(kinds)

    staffed_roles = {
        bundle.role_id for bundle in result.bundles if bundle.bundle_kind == "staff"
    }
    authored_roles = {meta.role_id for meta in load_builtin_source_library().list_role_metadata()}
    assert staffed_roles == authored_roles, (
        "Every authored role must compose a staff bundle for the sweep to cover "
        f"it; missing: {sorted(authored_roles - staffed_roles)}, unexpected: "
        f"{sorted(staffed_roles - authored_roles)}."
    )

    assert result.canon_body.strip(), "Canon composed empty; the sweep would miss it."
    assert any(
        bundle.report_checklist.get("failure_modes")
        or bundle.report_checklist.get("success_criteria")
        for bundle in result.bundles
    ), "No bundle carried report-checklist bodies; that surface would go unswept."


def test_the_matrix_composes_every_arm_gated_fragment() -> None:
    """Fragments living in one arm of a matrix axis must reach a composed surface.

    Each of these is invisible under some cell; if the matrix stopped covering
    the arm that composes it, its body would silently drop out of the sweep.
    """
    from openphysics.skills.fragments import load_builtin_fragment_registry

    registry, _ = load_builtin_fragment_registry()
    fragments = {fragment.fragment_id: fragment for fragment in registry.fragments}

    swept = " ".join(
        re.sub(r"\s+", " ", text)
        for cell in COMPOSE_MATRIX
        for _, text in composed_surfaces(_compose(*cell))
    )

    arm_gated = (
        # Only composed at knowledge_source_strictness=graph-papers-or-llm.
        "behavior_rule.llm_suggestion_must_be_verified",
        "failure_mode.register_unprefixed_llm_suggestion",
        "failure_mode.register_unverified_llm_suggestion",
        # A true/false pair on allow_adhoc_dependencies: one per arm.
        "behavior_rule.adhoc_dependencies_allowed",
        "behavior_rule.adhoc_dependencies_restricted",
    )
    missing = []
    for fragment_id in arm_gated:
        body = re.sub(r"\s+", " ", fragments[fragment_id].body).strip()
        probe = body[10:70] if len(body) > 80 else body
        if probe not in swept:
            missing.append(fragment_id)
    assert not missing, (
        f"Arm-gated fragments never reached a composed surface: {missing}. The "
        "compose matrix no longer covers the arm that composes them."
    )

    # `critic_source_discipline` carries one inline body per strictness value
    # rather than one gated file, so its arms are checked as text.
    discipline = fragments["behavior_rule.critic_source_discipline"].body
    arms = re.findall(
        r"state\.knowledge_source_strictness: ([a-z-]+) \},\s*(.{0,60})", discipline
    )
    assert len(arms) == len(KNOWLEDGE_SOURCE_STRICTNESS_VALUES), arms
    for value, text in arms:
        probe = re.sub(r"\s+", " ", text).strip()
        assert probe in swept, (
            f"The {value!r} arm of behavior_rule.critic_source_discipline is not "
            "swept by any matrix cell."
        )


def test_each_provider_registry_is_non_empty() -> None:
    """Both harness values under test carry a registry, and every harness with a
    registry is composed."""
    assert set(NATIVE_TOOL_PATTERNS) == set(HARNESSES)
    for provider, patterns in NATIVE_TOOL_PATTERNS.items():
        assert patterns, f"No native tool names registered for {provider!r}."


# Tool references shaped as they arrive in real authored content. The
# report-checklist entries carry NO list marker: that surface is swept as raw
# fragment text, and a pattern requiring a marker misses every leak authored
# into a `failure_mode` or `success_criterion` body.
_CLAUDE_CODE_LEAK_SHAPES = (
    "Call the `Agent` tool to dispatch a reviewer.",
    "- Agent: dispatch a subagent for the calculation.",
    "  - Agent: dispatch a subagent for the calculation.",
    "Agent: DO NOT re-dispatch a reviewer yourself.",
    "DO NOT ask the Agent tool to re-dispatch a reviewer.",
    "Use the Agent tool for parallel work.",
)

# Legitimate corpus prose that must never be read as a tool reference. The first
# is live content (`behavior_rule.agent_target_edit_gate`, composed on every
# harness); the rest are the ordinary-English shapes around it.
_ORDINARY_AGENT_PROSE = (
    "- Agent edits to a target's `label`, `type`, `dependencies` always apply directly.",
    "Agents are instructed to never edit files here.",
    "the agent must verify the claim before relying on it",
    "an agent tool call is recorded in the change log",
    "escalate to the orchestrating agent",
)


@pytest.mark.parametrize("harness", HARNESSES)
def test_each_registered_pattern_would_catch_its_own_name(harness: str) -> None:
    """The registered patterns still match the tool references they exist to catch.

    An over-tightened anchor is the quiet failure mode of this gate: it keeps
    passing while catching nothing.
    """
    for name, pattern in NATIVE_TOOL_PATTERNS[harness]:
        if harness == "codex":
            assert pattern.search(f"Call `{name}` to dispatch."), name
            assert pattern.search(f"DO NOT stall waiting on {name} to return."), name


def test_the_claude_code_patterns_catch_every_leak_shape() -> None:
    for shape in _CLAUDE_CODE_LEAK_SHAPES:
        assert any(
            pattern.search(shape) for _, pattern in _CLAUDE_CODE_AGENT_PATTERNS
        ), f"No registered pattern catches the tool reference {shape!r}."


def test_the_claude_code_patterns_ignore_ordinary_agent_prose() -> None:
    for prose in _ORDINARY_AGENT_PROSE:
        matched = [
            name for name, pattern in _CLAUDE_CODE_AGENT_PATTERNS if pattern.search(prose)
        ]
        assert not matched, (
            f"{matched} read ordinary prose as a tool reference: {prose!r}. The "
            "corpus uses 'agent'/'Agent' as an English word; a pattern that fires "
            "on it makes the gate unusable."
        )
