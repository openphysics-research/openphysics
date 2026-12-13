"""Body-level `{{applies_when: {...}, content}}` conditional blocks.

The predicate rides the same language and evaluator as frontmatter
``applies_when``; a passing block emits its content verbatim (before token
substitution, so content may carry `{{token}}` placeholders), a failing or
unknown-key block emits the empty string, and a structurally malformed block
is a hard error.
"""
from __future__ import annotations

from openphysics.skills.composer import ComposeState
from openphysics.skills.compositor import (
    SubstitutionContext,
    _expand_conditional_blocks,
    _expand_substitutions,
)


_STATE = ComposeState(state={"state.knowledge_source_strictness": "graph-or-papers"})


def _expand(
    body: str,
    state: ComposeState | None = _STATE,
    roles: tuple[str, ...] = (),
):
    return _expand_conditional_blocks(
        body,
        compose_state=state,
        source_path="frag.md",
        bundle_id="b",
        bundle_roles=roles,
    )


def test_passing_block_emits_content_failing_block_emits_nothing() -> None:
    body = (
        "{{applies_when: { state.knowledge_source_strictness: graph-only },\n"
        "graph-only arm\n"
        "}}{{applies_when: { state.knowledge_source_strictness: graph-or-papers },\n"
        "papers arm\n"
        "}}"
    )
    expanded, diagnostics = _expand(body)
    assert diagnostics == []
    assert "papers arm" in expanded
    assert "graph-only arm" not in expanded
    assert "applies_when" not in expanded


def test_list_valued_predicate_matches_by_membership() -> None:
    body = (
        "{{applies_when: { state.knowledge_source_strictness: "
        "[graph-or-papers, graph-papers-or-llm] },match}}"
    )
    expanded, diagnostics = _expand(body)
    assert diagnostics == []
    assert expanded == "match"


def test_unknown_predicate_key_warns_and_drops_block() -> None:
    body = "{{applies_when: { state.not_a_real_key: x },content}}"
    expanded, diagnostics = _expand(body)
    assert expanded == ""
    assert [d.code for d in diagnostics] == ["applies_when_unknown_key"]
    assert all(d.severity == "warning" for d in diagnostics)


def test_malformed_block_is_hard_error() -> None:
    missing_comma = "{{applies_when: { state.merged_main: true } content}}"
    _, diagnostics = _expand(missing_comma)
    assert [d.code for d in diagnostics] == ["conditional_block_malformed"]
    assert diagnostics[0].severity == "error"

    unterminated = "{{applies_when: { state.merged_main: true"
    _, diagnostics = _expand(unterminated)
    assert [d.code for d in diagnostics] == ["conditional_block_malformed"]


def test_surrounding_prose_survives_untouched() -> None:
    body = "before\n{{applies_when: { state.merged_main: true },dropped}}\nafter"
    expanded, diagnostics = _expand(body)
    assert diagnostics == []
    assert expanded == "before\n\nafter"


def test_tokens_inside_passing_block_expand_and_failing_block_never_error() -> None:
    body = (
        "{{applies_when: { state.knowledge_source_strictness: graph-or-papers },"
        "caps: {{capabilities}}}}"
        "{{applies_when: { state.knowledge_source_strictness: graph-only },"
        "{{unknown_token_never_resolved}}}}"
    )
    context = SubstitutionContext(tokens={"capabilities": "Lit"}, compose_state=_STATE)
    expanded, diagnostics = _expand_substitutions(
        body, context=context, source_path=None, bundle_id="b"
    )
    assert diagnostics == []
    assert expanded == "caps: Lit"


def test_no_compose_state_drops_state_predicated_blocks() -> None:
    body = "{{applies_when: { state.merged_main: true },content}}"
    expanded, diagnostics = _expand(body, state=None)
    assert expanded == ""
    assert diagnostics == []


def test_role_list_matches_any_bundle_role() -> None:
    body = "{{applies_when: {role: [orchestrator, assistant]}, mains only}}"
    expanded, diagnostics = _expand(body, roles=("orchestrator",))
    assert (expanded, diagnostics) == (" mains only", [])
    expanded, diagnostics = _expand(body, roles=("analyst",))
    assert (expanded, diagnostics) == ("", [])


def test_role_scalar_matches_within_joint_bundle() -> None:
    body = "{{applies_when: {role: assistant},conversion band}}"
    expanded, diagnostics = _expand(body, roles=("orchestrator", "assistant"))
    assert (expanded, diagnostics) == ("conversion band", [])


def test_role_predicate_drops_in_roleless_bundles() -> None:
    # Capability and guide bundles carry no roles; role-gated blocks drop.
    body = "{{applies_when: {role: assistant},x}}"
    expanded, diagnostics = _expand(body, roles=())
    assert (expanded, diagnostics) == ("", [])


def test_role_combines_with_state_keys() -> None:
    fails_state = (
        "{{applies_when: {role: assistant, "
        "state.knowledge_source_strictness: graph-only},both}}"
    )
    expanded, diagnostics = _expand(fails_state, roles=("assistant",))
    assert (expanded, diagnostics) == ("", [])

    passes_both = (
        "{{applies_when: {role: assistant, "
        "state.knowledge_source_strictness: graph-or-papers},both}}"
    )
    expanded, diagnostics = _expand(passes_both, roles=("assistant",))
    assert (expanded, diagnostics) == ("both", [])

    # A failed role part short-circuits: the unknown state key never warns.
    role_fails_first = "{{applies_when: {role: analyst, state.not_a_key: x},y}}"
    expanded, diagnostics = _expand(role_fails_first, roles=("assistant",))
    assert (expanded, diagnostics) == ("", [])
