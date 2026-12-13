"""The shared adversarial core, as each Critic actually composes it.

`principles.md` §3.3 names the elements the four Critic roles share and §2.4
fixes which of them bind every Critic and which bind only the calculation and
code Critics. Those are role-file attachment decisions, and a role file records
them as a fragment id in a list — a form that reads the same whether the
fragment reaches the agent or not. These tests read the composed bundle
instead: the rendered body for behavior rules, and the report checklist for
failure modes, which are dropped from the body on purpose and reach the agent
through the brief.

Each element is asserted both where it belongs and where it deliberately does
not, so a later attachment sweep that over-applies one is caught as directly as
one that drops it.
"""

from __future__ import annotations

import pytest

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)

# Probe strings, each a clause unique to the fragment body under test. A
# behavior rule renders verbatim into the body; a failure mode is seeded into
# the report checklist as raw fragment text.
#
# The mandate's own opening sentence is NOT a usable probe: `v_workflow.
# fidelity_v` opens its severity gloss with the same "Judge each by true
# severity on the scale ..." wording, and the Digester-Critic composes both. A
# probe on that shared sentence passes out of the V Workflow section whatever
# the behavior rule does. These three clauses appear in the mandate and nowhere
# else in the library, and they are the elements the toggle used to strip:
# author pushback, downstream tracing, suggested-diff output.
MANDATE_PUSHBACK = "When the author pushes back, re-judge on the merits"
MANDATE_DOWNSTREAM = "trace the dependency and name what downstream work it taints"
MANDATE_SUGGESTED_DIFF = "State every issue as a concrete `suggested_diff`"
MANDATE_CLAUSES = (MANDATE_PUSHBACK, MANDATE_DOWNSTREAM, MANDATE_SUGGESTED_DIFF)
CALCULATOR_NO_SPECULATION = "Check the Calculator treated its brief inputs as axioms"
CODER_NO_SPECULATION = "Check the Coder treated its brief inputs as axioms"
WRITER_NO_SPECULATION = "Check the write-up asserts only what its sources carry"
FAITHFUL_LABELLING = "Your taxonomy check: every source claim the deliverable carries"
DIGESTER_OWN_REASONING = "The Digester's own reasoning gets no such license"
ATTACK_VECTORS = "behavior_rule.critic_attack_vectors"
ANTI_THEATER = "Attack verifications, not just results"
SOURCE_CROSS_CHECK = "open the registered source and check every"
CALCULATION_TAXONOMY = "DO NOT record a clean verdict on a calculation you did not re-derive"
CODE_TAXONOMY = "DO NOT record a clean verdict on code you did not exercise"
WRITEUP_TAXONOMY = "DO NOT record a clean verdict on a section you did not check"

# Every Critic in the family, keyed by the author whose staffing induces it.
CRITIC_AUTHORS = {
    "calculator-critic": "calculator",
    "coder-critic": "coder",
    "digester-critic": "digester",
    "writer-critic": "writer",
}

_CAPABILITIES = {
    "literature": {"enabled": True},
    "latex": {"enabled": True},
    "python": {"enabled": True},
    "julia": {"enabled": True},
    "mathematica": {"enabled": True},
    "maple": {"enabled": True},
}


def _compose_critic(critic_role_id: str, **state: object):
    """Compose the bundle of one induced Critic.

    Critics are never staffed directly (`user_authored_critic_staff`); staffing
    the author induces the Critic staff member.
    """
    library = load_builtin_source_library()
    staff = [
        {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"], "model": None, "effort": None},
        {
            "uid": f"author-{CRITIC_AUTHORS[critic_role_id]}",
            "slot": "subagent",
            "enabled": True,
            "roles": [CRITIC_AUTHORS[critic_role_id]],
            "model": None,
            "effort": None,
        },
    ]
    result = compose_instruction_bundles(
        library, staff, _CAPABILITIES, compose_state=ComposeState(state=dict(state))
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and bundle.role_id == critic_role_id:
            return bundle
    raise AssertionError(f"No staff bundle for {critic_role_id}")


def _checklist(bundle) -> str:
    """The bundle's report-checklist bodies as one searchable blob.

    `failure_modes` and `success_criteria` never render into the body; the
    compositor captures them here and `comm.get_brief` seeds them into the
    report checklist.
    """
    return "\n".join(
        body for bodies in bundle.report_checklist.values() for body in bodies
    )


# --- No-speculation audits: one per author artifact, on that author's Critic ---


@pytest.mark.parametrize(
    "critic_role_id,expected",
    [
        ("calculator-critic", CALCULATOR_NO_SPECULATION),
        ("coder-critic", CODER_NO_SPECULATION),
        ("writer-critic", WRITER_NO_SPECULATION),
    ],
)
def test_each_authored_artifact_critic_audits_its_author_for_speculation(
    critic_role_id: str, expected: str
) -> None:
    body = str(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}).body)
    assert expected in body


def test_the_digester_critic_audits_speculation_through_faithful_labelling() -> None:
    """The Digester's exception is labelling, not silence, so its Critic's
    no-speculation audit is the labelling fidelity rule — including the clause
    denying the Digester's own reasoning that license."""
    body = str(_compose_critic("digester-critic", **{"state.digester_emit_prenodes": True}).body)
    assert FAITHFUL_LABELLING in body
    assert DIGESTER_OWN_REASONING in body
    assert CALCULATOR_NO_SPECULATION not in body
    assert CODER_NO_SPECULATION not in body
    assert WRITER_NO_SPECULATION not in body


@pytest.mark.parametrize("critic_role_id", sorted(CRITIC_AUTHORS))
def test_no_critic_carries_another_critics_no_speculation_audit(critic_role_id: str) -> None:
    body = str(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}).body)
    mine = {
        "calculator-critic": CALCULATOR_NO_SPECULATION,
        "coder-critic": CODER_NO_SPECULATION,
        "writer-critic": WRITER_NO_SPECULATION,
        "digester-critic": FAITHFUL_LABELLING,
    }[critic_role_id]
    foreign = [
        probe
        for probe in (
            CALCULATOR_NO_SPECULATION,
            CODER_NO_SPECULATION,
            WRITER_NO_SPECULATION,
            FAITHFUL_LABELLING,
        )
        if probe != mine and probe in body
    ]
    assert not foreign, f"{critic_role_id} composes another Critic's audit: {foreign}"


# --- Taxonomy floors: one per Critic, all four ---


@pytest.mark.parametrize(
    "critic_role_id,expected",
    [
        ("calculator-critic", CALCULATION_TAXONOMY),
        ("coder-critic", CODE_TAXONOMY),
        ("writer-critic", WRITEUP_TAXONOMY),
    ],
)
def test_the_taxonomy_floor_reaches_the_report_checklist(
    critic_role_id: str, expected: str
) -> None:
    checklist = _checklist(_compose_critic(critic_role_id))
    assert expected in checklist


@pytest.mark.parametrize(
    "critic_role_id,foreign",
    [
        ("calculator-critic", (CODE_TAXONOMY, WRITEUP_TAXONOMY)),
        ("coder-critic", (CALCULATION_TAXONOMY, WRITEUP_TAXONOMY)),
        ("writer-critic", (CALCULATION_TAXONOMY, CODE_TAXONOMY)),
        ("digester-critic", (CALCULATION_TAXONOMY, CODE_TAXONOMY, WRITEUP_TAXONOMY)),
    ],
)
def test_no_critic_carries_another_artifacts_taxonomy_floor(
    critic_role_id: str, foreign: tuple[str, ...]
) -> None:
    checklist = _checklist(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}))
    hits = [probe for probe in foreign if probe in checklist]
    assert not hits, f"{critic_role_id} composes another artifact's taxonomy floor: {hits}"


def test_the_digester_critics_taxonomy_check_is_the_labelling_rule() -> None:
    """Its taxonomy floor is prose in the labelling audit, not a failure mode —
    the fragment body opens by naming itself the taxonomy check."""
    body = str(_compose_critic("digester-critic", **{"state.digester_emit_prenodes": False}).body)
    assert FAITHFUL_LABELLING in body


# --- The adversarial mandate: unconditional on all four ---


@pytest.mark.parametrize("critic_role_id", sorted(CRITIC_AUTHORS))
def test_every_critic_composes_the_adversarial_mandate(critic_role_id: str) -> None:
    body = str(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}).body)
    missing = [clause for clause in MANDATE_CLAUSES if clause not in body]
    assert not missing, f"{critic_role_id} is missing mandate clauses: {missing}"


@pytest.mark.parametrize("emit_prenodes", [True, False])
def test_the_digester_critic_composes_the_mandate_in_both_toggle_states(
    emit_prenodes: bool,
) -> None:
    """Severity scale, author pushback, downstream tracing, and suggested-diff
    output ride in one fragment. Gated on the emit-prenodes toggle, the
    Digester-Critic lost the latter three the moment the toggle went off —
    while still reviewing notes adversarially. (The severity scale survived the
    old gate through `v_workflow.fidelity_v`'s own gloss; the other three had
    no substitute anywhere in the bundle.)"""
    body = str(
        _compose_critic(
            "digester-critic", **{"state.digester_emit_prenodes": emit_prenodes}
        ).body
    )
    missing = [clause for clause in MANDATE_CLAUSES if clause not in body]
    assert not missing, (
        f"digester_emit_prenodes={emit_prenodes} drops mandate clauses: {missing}"
    )


# --- The calc/code-scoped elements stay calc/code-scoped ---


@pytest.mark.parametrize(
    "critic_role_id,expected",
    [
        ("calculator-critic", True),
        ("coder-critic", True),
        ("digester-critic", False),
        ("writer-critic", False),
    ],
)
def test_the_verification_theater_audit_is_calculation_and_code_scoped(
    critic_role_id: str, expected: bool
) -> None:
    body = str(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}).body)
    assert (ANTI_THEATER in body) is expected


@pytest.mark.parametrize(
    "critic_role_id,expected",
    [
        ("calculator-critic", True),
        ("coder-critic", True),
        ("digester-critic", False),
        ("writer-critic", False),
    ],
)
def test_the_attack_vector_rule_is_calculation_and_code_scoped(
    critic_role_id: str, expected: bool
) -> None:
    """Attack vectors read as an instruction to break a derivation or an
    algorithm; the Digester's and Writer's artifacts are reviewed for fidelity
    to sources instead."""
    from openphysics.skills.fragments import load_builtin_fragment_registry

    registry, _ = load_builtin_fragment_registry()
    fragment = {f.fragment_id: f for f in registry.fragments}[ATTACK_VECTORS]
    probe = fragment.body.strip().splitlines()[0][:60]

    body = str(_compose_critic(critic_role_id, **{"state.digester_emit_prenodes": True}).body)
    assert (probe in body) is expected


# --- The paper-reference cross-check: every Critic, wherever papers are admitted ---

# `behavior_rule.critic_source_discipline` is a switch over
# `state.knowledge_source_strictness`, and only its two paper-bearing arms carry
# the cross-check clause. The probe is that clause's opening, which appears in
# both those arms and nowhere else in the library, so one probe pins both.


@pytest.mark.parametrize(
    "strictness", ["graph-or-papers", "graph-papers-or-llm"]
)
@pytest.mark.parametrize("critic_role_id", sorted(CRITIC_AUTHORS))
def test_every_critic_cross_checks_paper_references_where_papers_are_admitted(
    critic_role_id: str, strictness: str
) -> None:
    """`principles.md` §2.4 binds every Critic to verify `paper_reference`
    entries against the registered source. The fragment attaches to all four
    unconditionally, but the clause itself is strictness-gated, so attachment
    alone does not put it in front of the agent."""
    body = str(_compose_critic(critic_role_id, **{"state.knowledge_source_strictness": strictness}).body)
    assert SOURCE_CROSS_CHECK in body


@pytest.mark.parametrize("critic_role_id", sorted(CRITIC_AUTHORS))
def test_no_critic_cross_checks_paper_references_under_graph_only(
    critic_role_id: str,
) -> None:
    """A graph-only project admits no literature, so there is nothing to
    cross-check and the clause stays out of the bundle."""
    body = str(_compose_critic(critic_role_id, **{"state.knowledge_source_strictness": "graph-only"}).body)
    assert SOURCE_CROSS_CHECK not in body


def test_the_cross_check_clause_needs_the_strictness_key_to_render() -> None:
    """With the key absent every arm of the switch is unknown, and an unknown
    predicate emits nothing — the composition state the rest of this suite
    leaves unset."""
    body = str(_compose_critic("calculator-critic").body)
    assert SOURCE_CROSS_CHECK not in body
