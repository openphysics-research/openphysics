"""Payload-contract mechanism: accumulate-all + description-from-contract.

Covers the single-source guarantee behind DF5-2/DF5-3: one declared contract
drives both an accumulate-all validator (every violation in one response) and
the tool description (so enforced ≡ advertised, no drift).
"""

from __future__ import annotations

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools
from openphysics.mcp._payload_contract import (
    Violation,
    enforce,
    evaluate,
    format_violations,
    optional_enum,
    optional_guidance_entries,
    optional_int_or_null,
    optional_nonempty_string,
    render_rules,
    required_checklist,
    required_enum,
    required_guidance_entries,
    required_string_list,
)


def test_required_string_list_accepts_valid() -> None:
    assert required_string_list("items").check({"items": ["a", "b"]}, None) == []


def test_required_string_list_reports_every_bad_item() -> None:
    # Accumulate within a field: both bad items reported, not just the first.
    violations = required_string_list("items").check({"items": ["ok", "  ", 3]}, None)
    assert len(violations) == 2
    assert all(v.field == "items" for v in violations)


def test_required_string_list_missing_and_non_list() -> None:
    rule = required_string_list("items")
    assert rule.check({}, None)[0].message == "'items' is required."
    assert "must be a list" in rule.check({"items": "x"}, None)[0].message


def test_required_string_list_prefix() -> None:
    rule = required_string_list("failure_modes", prefix="DO NOT ")
    violations = rule.check({"failure_modes": ["DO NOT x", "stop y"]}, None)
    assert len(violations) == 1
    assert "must start with 'DO NOT '" in violations[0].message


def test_required_checklist_accepts_checked_items() -> None:
    rule = required_checklist("success_criteria")
    payload = {"success_criteria": [{"text": "did it", "checked": True}]}
    assert rule.check(payload, None) == []


def test_required_checklist_accepts_unchecked_item_with_reason() -> None:
    # An honest unchecked item carries a reason; that is not a violation.
    rule = required_checklist("success_criteria")
    payload = {
        "success_criteria": [
            {"text": "did it", "checked": True},
            {"text": "could not finish", "checked": False, "reason": "out of budget"},
        ]
    }
    assert rule.check(payload, None) == []


def test_required_checklist_rejects_unchecked_item_without_reason() -> None:
    rule = required_checklist("success_criteria")
    payload = {"success_criteria": [{"text": "did it", "checked": False}]}
    violations = rule.check(payload, None)
    assert len(violations) == 1
    assert "reason" in violations[0].message


def test_required_checklist_rejects_unchecked_item_with_blank_reason() -> None:
    # A whitespace-only reason is not a faithful explanation.
    rule = required_checklist("success_criteria")
    payload = {"success_criteria": [{"text": "did it", "checked": False, "reason": "  "}]}
    assert len(rule.check(payload, None)) == 1


def test_required_checklist_prefix_is_independent_of_checked() -> None:
    # The prefix check still applies even when the item is unchecked-with-reason.
    rule = required_checklist("failure_modes", prefix="I DID NOT ")
    payload = {
        "failure_modes": [{"text": "skipped a step", "checked": False, "reason": "ran out"}]
    }
    violations = rule.check(payload, None)
    assert len(violations) == 1
    assert "must start with 'I DID NOT '" in violations[0].message


def test_required_checklist_missing_empty_and_non_list() -> None:
    rule = required_checklist("success_criteria")
    assert "is required" in rule.check({}, None)[0].message
    assert "at least one item" in rule.check({"success_criteria": []}, None)[0].message
    assert "must be a list" in rule.check({"success_criteria": "x"}, None)[0].message


def test_required_checklist_accepts_unchecked_blocking_item() -> None:
    # An unchecked item may declare itself blocking; with a reason it is valid.
    rule = required_checklist("success_criteria")
    payload = {
        "success_criteria": [
            {"text": "stuck", "checked": False, "reason": "diverges", "blocked": True},
        ]
    }
    assert rule.check(payload, None) == []


def test_required_checklist_rejects_non_bool_blocked() -> None:
    rule = required_checklist("success_criteria")
    payload = {
        "success_criteria": [
            {"text": "stuck", "checked": False, "reason": "diverges", "blocked": "yes"},
        ]
    }
    violations = rule.check(payload, None)
    assert any("`blocked` must be a boolean" in v.message for v in violations)


def test_required_checklist_rejects_blocked_and_checked_item() -> None:
    # A checked item cannot also be blocked — incoherent.
    rule = required_checklist("success_criteria")
    payload = {
        "success_criteria": [{"text": "did it", "checked": True, "blocked": True}]
    }
    violations = rule.check(payload, None)
    assert len(violations) == 1
    assert "cannot also be blocked" in violations[0].message


def test_optional_nonempty_string() -> None:
    rule = optional_nonempty_string("dir")
    assert rule.check({}, None) == []  # absent is fine
    assert rule.check({"dir": None}, None) == []  # explicit null is fine
    assert rule.check({"dir": "  "}, None)  # present-but-empty is a violation


def test_optional_guidance_entries_absent_or_null_is_fine() -> None:
    rule = optional_guidance_entries("proposed_guidance_entries")
    assert rule.check({}, None) == []
    assert rule.check({"proposed_guidance_entries": None}, None) == []


def test_optional_guidance_entries_accepts_valid_entries() -> None:
    rule = optional_guidance_entries("proposed_guidance_entries")
    payload = {
        "proposed_guidance_entries": [
            {"content": "Check signs before reporting.", "tags": ["computation"]},
            {"content": "State conventions up front.", "title": "Conventions"},
        ]
    }
    assert rule.check(payload, None) == []


def test_optional_guidance_entries_reports_every_bad_item() -> None:
    rule = optional_guidance_entries("proposed_guidance_entries")
    payload = {
        "proposed_guidance_entries": [
            {"content": "  "},  # empty content
            "not-an-object",  # wrong type
            {"content": "ok", "tags": ["fine", 3]},  # non-string tag
        ]
    }
    violations = rule.check(payload, None)
    assert len(violations) == 3
    assert all(v.field == "proposed_guidance_entries" for v in violations)


def test_optional_guidance_entries_non_list_is_a_violation() -> None:
    rule = optional_guidance_entries("proposed_guidance_entries")
    assert "must be a list" in rule.check({"proposed_guidance_entries": {}}, None)[0].message


def test_guidance_entries_reject_authority_fields() -> None:
    """Both guidance-entry rules are content-only: enabled / author_kind /
    ordering are user/server authority and rejected, not silently honored."""
    for rule in (
        optional_guidance_entries("f"),
        required_guidance_entries("f"),
    ):
        for bad in ("enabled", "author_kind", "ordering"):
            v = rule.check({"f": [{"content": "x", bad: 1}]}, None)
            assert v and bad in v[0].message, (rule, bad)


def test_required_guidance_entries_requires_nonempty_list() -> None:
    rule = required_guidance_entries("entries")
    assert rule.check({}, None)[0].message == "'entries' is required."
    assert "must be a list" in rule.check({"entries": "x"}, None)[0].message
    assert "at least one" in rule.check({"entries": []}, None)[0].message


def test_required_guidance_entries_accepts_content_and_refine_id() -> None:
    rule = required_guidance_entries("entries")
    payload = {
        "entries": [
            {"content": "new lesson", "tags": ["convention"], "author_role": "writer"},
            {"id": "g1", "content": "refined existing lesson"},
        ]
    }
    assert rule.check(payload, None) == []


def test_write_report_contract_carries_proposed_guidance_entries() -> None:
    """#12: the generic subagent lesson-candidate channel rides the report."""
    rendered = render_rules(comm_tools.WRITE_REPORT_CONTRACT)
    assert "proposed_guidance_entries" in rendered


def test_evaluate_accumulates_across_rules() -> None:
    contract = (required_string_list("a"), optional_nonempty_string("b"))
    violations = evaluate(contract, {"b": ""}, None)
    assert {v.field for v in violations} == {"a", "b"}


def test_enforce_raises_one_error_listing_every_violation() -> None:
    contract = (required_string_list("a"), required_string_list("c"))
    with pytest.raises(ValidationError) as exc:
        enforce(contract, {}, None)
    message = str(exc.value)
    assert "'a' is required." in message
    assert "'c' is required." in message
    assert "2 payload problems" in message


def test_format_violations_single_is_the_bare_message() -> None:
    assert format_violations([Violation("f", "boom")]) == "boom"


def test_render_rules_lists_every_rule() -> None:
    rendered = render_rules((required_string_list("a"), optional_nonempty_string("b")))
    assert "`a`" in rendered
    assert "`b`" in rendered


def test_write_brief_description_embeds_its_contract() -> None:
    """DF5-2 anti-drift guard: the advertised description is generated from the
    enforced contract, so the two cannot silently diverge."""
    description = comm_tools.write_brief.__mcp_metadata__.description
    assert render_rules(comm_tools.WRITE_BRIEF_CONTRACT) in description


def test_write_report_description_embeds_its_contract() -> None:
    description = comm_tools.write_report.__mcp_metadata__.description
    assert render_rules(comm_tools.WRITE_REPORT_CONTRACT) in description


def test_write_relay_description_embeds_its_contract() -> None:
    description = comm_tools.write_relay.__mcp_metadata__.description
    assert render_rules(comm_tools.WRITE_RELAY_CONTRACT) in description


def test_write_relay_contract_is_intent_only() -> None:
    """A relay carries intent (summary required; next_actions / unresolved_blockers
    optional). It does NOT carry target/dispatch state — workflow.get_status owns
    that. summary alone is a valid relay."""
    enforce(comm_tools.WRITE_RELAY_CONTRACT, {"summary": "held T4 pending T2"}, None)
    enforce(
        comm_tools.WRITE_RELAY_CONTRACT,
        {"summary": "s", "next_actions": ["dispatch Critic on T2"],
         "unresolved_blockers": ["metric convention unfixed"]},
        None,
    )
    # summary is required and must be non-empty.
    with pytest.raises(ValidationError):
        enforce(comm_tools.WRITE_RELAY_CONTRACT, {"next_actions": ["x"]}, None)
    with pytest.raises(ValidationError):
        enforce(comm_tools.WRITE_RELAY_CONTRACT, {"summary": "  "}, None)


# --------------------------------------------------------------------------- #
# Enum / int-or-null factories                                                #
# --------------------------------------------------------------------------- #


def test_required_enum() -> None:
    rule = required_enum("sufficiency", ("sufficient", "partial", "insufficient"))
    assert rule.check({"sufficiency": "partial"}, None) == []
    assert len(rule.check({}, None)) == 1  # missing
    assert len(rule.check({"sufficiency": "maybe"}, None)) == 1  # out of domain


def test_optional_enum_allows_absent_and_null() -> None:
    rule = optional_enum("feasibility", ("high", "low"), allow_null=True)
    assert rule.check({}, None) == []  # absent
    assert rule.check({"feasibility": None}, None) == []  # explicit null
    assert rule.check({"feasibility": "high"}, None) == []
    assert len(rule.check({"feasibility": "maybe"}, None)) == 1


def test_optional_enum_null_rejected_when_disallowed() -> None:
    rule = optional_enum("k", ("a", "b"), allow_null=False)
    assert len(rule.check({"k": None}, None)) == 1


def test_optional_int_or_null() -> None:
    rule = optional_int_or_null("distance")
    assert rule.check({}, None) == []
    assert rule.check({"distance": None}, None) == []
    assert rule.check({"distance": 3}, None) == []
    assert len(rule.check({"distance": "3"}, None)) == 1
    # bool is an int subclass but never a valid distance.
    assert len(rule.check({"distance": True}, None)) == 1
