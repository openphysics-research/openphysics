"""Unit tests for the AND-of-key-membership predicate evaluator."""

from __future__ import annotations

from openphysics.skills import ComposeState
from openphysics.skills.composer import (
    evaluate,
    evaluate_with_diagnostics,
    namespace_of,
    validate_predicate_key,
)


def test_empty_predicate_evaluates_true() -> None:
    state = ComposeState()
    assert evaluate(None, state) is True
    assert evaluate({}, state) is True


def test_single_key_state_match() -> None:
    state = ComposeState(state={"state.labels_locked": True})
    assert evaluate({"state.labels_locked": True}, state) is True
    assert evaluate({"state.labels_locked": False}, state) is False


def test_and_of_key_equality_requires_every_key_match() -> None:
    state = ComposeState(
        state={"state.labels_locked": True, "state.merged_main": False},
    )
    assert evaluate(
        {"state.labels_locked": True, "state.merged_main": False}, state
    ) is True
    # Mismatch on any single key → false.
    assert evaluate(
        {"state.labels_locked": True, "state.merged_main": True}, state
    ) is False


def test_missing_key_evaluates_false() -> None:
    state = ComposeState()
    assert evaluate({"state.labels_locked": True}, state) is False


def test_staffing_namespace_lookup() -> None:
    state = ComposeState(
        staffing={"staffing.calculator.assignment": "subagent"},
    )
    assert evaluate({"staffing.calculator.assignment": "subagent"}, state) is True
    assert evaluate({"staffing.calculator.assignment": "off"}, state) is False


def test_brief_namespace_lookup() -> None:
    state = ComposeState(brief={"brief.strategy": "direct-analytics"})
    assert evaluate({"brief.strategy": "direct-analytics"}, state) is True
    assert evaluate({"brief.strategy": "direct-cas"}, state) is False


def test_list_expected_value_matches_by_membership() -> None:
    """A list ``expected`` matches if the runtime value is one of the
    listed options. This is the v1 way to express "applies on any of
    these harnesses" without OR-ing fragments together."""
    state = ComposeState(state={"state.harness": "codex"})
    assert evaluate(
        {"state.harness": ["codex", "claude_code"]},
        state,
    ) is True
    state_other = ComposeState(state={"state.harness": "opencode"})
    assert evaluate(
        {"state.harness": ["codex", "claude_code"]},
        state_other,
    ) is False


def test_startup_brief_has_membership_check() -> None:
    state = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    assert evaluate({"startup_brief_has": "project_guidance"}, state) is True
    assert evaluate({"startup_brief_has": "verification_frontier"}, state) is False


def test_startup_brief_has_list_any_member() -> None:
    """A list-valued ``startup_brief_has`` matches if the runtime set holds
    any listed id (any-member semantics), and must never raise (regression
    ``frozenset.__contains__(list)`` TypeError reproducer)."""
    state = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    # Reproducer from the finding: a list value used to raise TypeError.
    assert evaluate({"startup_brief_has": ["project_guidance", "other"]}, state) is True
    assert evaluate({"startup_brief_has": ["a", "b"]}, state) is False
    # Empty list → no member present → false, no crash.
    assert evaluate({"startup_brief_has": []}, state) is False


def test_evaluate_never_raises_on_invalid_value() -> None:
    """An unhashable / structurally-invalid authored value must not raise out
    of compose. A wholly invalid value evaluates false; a partially valid list
    still matches on its valid members (lenient inclusion)."""
    state = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    # Nested unhashable inside a set-membership site — must not raise; the
    # valid member matches.
    assert evaluate({"startup_brief_has": [["nested"], "project_guidance"]}, state) is True
    # A mapping value at a scalar site — never matches, never raises.
    assert evaluate({"state.labels_locked": {"x": 1}}, state) is False


def test_diagnostics_warn_on_invalid_value_type() -> None:
    state = ComposeState(state={"state.labels_locked": True})
    ok, diagnostics = evaluate_with_diagnostics(
        {"state.labels_locked": {"bad": "mapping"}},
        state,
        fragment_id="behavior_rule.test",
    )
    assert ok is False
    codes = {d.code for d in diagnostics}
    assert "applies_when_invalid_value" in codes
    assert all(d.severity == "warning" for d in diagnostics)


def test_diagnostics_tell_the_truth_on_a_partially_valid_list() -> None:
    """A list mixing invalid and valid members still matches on the valid ones
    (the fragment is included) and the diagnostic says so; a wholly invalid
    value keeps the evaluates-false message and the exclusion."""
    state = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    ok, diagnostics = evaluate_with_diagnostics(
        {"startup_brief_has": [["nested"], "project_guidance"]},
        state,
        fragment_id="behavior_rule.test",
    )
    assert ok is True
    assert [d.code for d in diagnostics] == ["applies_when_invalid_value"]
    assert "matching proceeds on the valid members" in diagnostics[0].message
    assert "evaluates false" not in diagnostics[0].message

    ok_invalid, diagnostics_invalid = evaluate_with_diagnostics(
        {"state.labels_locked": {"bad": "mapping"}},
        ComposeState(state={"state.labels_locked": True}),
        fragment_id="behavior_rule.test",
    )
    assert ok_invalid is False
    assert "evaluates false" in diagnostics_invalid[0].message


def test_list_of_scalars_is_a_valid_value_no_diagnostic() -> None:
    state = ComposeState(startup_brief_has=frozenset({"project_guidance"}))
    ok, diagnostics = evaluate_with_diagnostics(
        {"startup_brief_has": ["project_guidance", "verification_frontier"]},
        state,
        fragment_id="behavior_rule.test",
    )
    assert ok is True
    assert diagnostics == []


def test_unknown_namespace_evaluates_false() -> None:
    state = ComposeState(state={"made_up.foo": "bar"})
    # 'made_up' isn't a registered namespace head, so lookup misses.
    assert evaluate({"made_up.foo": "bar"}, state) is False


def test_namespace_of_recognizes_canonical_heads() -> None:
    assert namespace_of("state.labels_locked") == "state"
    assert namespace_of("staffing.calculator.assignment") == "staffing"
    assert namespace_of("brief.target_id") == "brief"
    assert namespace_of("startup_brief_has") == "startup_brief_has"
    assert namespace_of("unknown.key") is None


def test_validate_predicate_key() -> None:
    assert validate_predicate_key("state.labels_locked") is True
    assert validate_predicate_key("startup_brief_has") is True
    assert validate_predicate_key("staffing.calculator.assignment") is True
    assert validate_predicate_key("brief.strategy") is True
    # Unknown keys.
    assert validate_predicate_key("state.bogus_key") is False
    assert validate_predicate_key("staffing.calculator.bogus_attr") is False
    assert validate_predicate_key("ghost.foo") is False


def test_diagnostics_warn_on_unknown_keys() -> None:
    state = ComposeState(state={"state.labels_locked": True})
    ok, diagnostics = evaluate_with_diagnostics(
        {"state.bogus": True},
        state,
        fragment_id="behavior_rule.test",
    )
    assert ok is False
    codes = {d.code for d in diagnostics}
    assert "applies_when_unknown_key" in codes
    assert all(d.severity == "warning" for d in diagnostics)


def test_diagnostics_error_when_predicate_not_mapping() -> None:
    state = ComposeState()
    ok, diagnostics = evaluate_with_diagnostics(
        ["state.labels_locked"],  # type: ignore[arg-type]
        state,
        fragment_id="behavior_rule.test",
    )
    assert ok is False
    codes = {d.code for d in diagnostics}
    assert "applies_when_not_mapping" in codes


def test_no_diagnostics_for_known_keys() -> None:
    state = ComposeState(
        state={"state.labels_locked": True},
        staffing={"staffing.calculator.assignment": "subagent"},
    )
    ok, diagnostics = evaluate_with_diagnostics(
        {
            "state.labels_locked": True,
            "staffing.calculator.assignment": "subagent",
            "startup_brief_has": "project_guidance",
        },
        state,
        fragment_id="behavior_rule.combo",
    )
    # startup_brief_has predicate is false (not in set), but no diagnostic.
    assert ok is False
    assert diagnostics == []
