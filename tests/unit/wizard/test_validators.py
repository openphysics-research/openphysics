"""Unit tests for the wizard validators."""

from __future__ import annotations

import pytest

from openphysics.wizard import (
    suggestion_hints,
    validate_for_init,
    validate_full,
    validate_step,
)


def test_validate_full_accepts_canonical_payload() -> None:
    result = validate_full(
        {
            "provider": "claude_code",
            "research_question": "Compute the leading-order RG flow.",
            "conventions": ["hbar=c=1"],
            "capabilities": {"mathematica": True},
            "assistant_orchestrator": "split",
            "make_plan_if_none_present": True,
            "knowledge_source_strictness": "graph-or-papers",
            "max_rounds": 4,
            "verdict_threshold": "WARNING",
        }
    )
    assert result.ok is True
    assert result.normalized["capabilities"] == {"mathematica": {"enabled": True}}
    assert result.normalized["verdict_threshold"] == "WARNING"
    assert result.normalized["provider"] == "claude_code"


def test_validate_full_requires_research_question() -> None:
    result = validate_full(
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
            "conventions": [],
        }
    )
    assert result.ok is False
    assert any(e.field == "research_question" for e in result.errors)


def test_validate_research_question_trims_short_value() -> None:
    result = validate_step(2, {"research_question": "  Why?  "})
    assert result.ok is True
    assert result.normalized == {"research_question": "Why?"}


@pytest.mark.parametrize("value", ["", " \t\n"])
def test_validate_research_question_rejects_blank_value(value: str) -> None:
    result = validate_step(2, {"research_question": value})
    assert result.ok is False
    assert [(e.field, e.message) for e in result.errors] == [
        ("research_question", "research_question must be non-empty.")
    ]


def test_validate_full_rejects_unknown_fields() -> None:
    result = validate_full(
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
            "research_question": "Compute the leading-order RG flow.",
            "completely_made_up_field": True,
        }
    )
    assert result.ok is False
    assert any(e.field == "completely_made_up_field" for e in result.errors)


def test_validate_step_1_only_validates_step_1_fields() -> None:
    result = validate_step(
        1,
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
        },
    )
    assert result.ok is True
    assert "research_question" not in result.normalized
    assert "max_rounds" not in result.normalized
    # Knobs now belong to Step 2; passing one to step=1 is an unknown field.
    rejected = validate_step(1, {"max_rounds": 4})
    assert rejected.ok is False
    assert any(e.field == "max_rounds" for e in rejected.errors)


def test_validate_provider_accepts_known_enums() -> None:
    for name in ("claude_code", "codex"):
        result = validate_step(1, {"provider": name})
        assert result.ok is True, result.errors
        assert result.normalized["provider"] == name
    bad = validate_step(1, {"provider": "vimagent"})
    assert bad.ok is False
    assert any(e.field == "provider" for e in bad.errors)


def test_validate_assistant_orchestrator_accepts_split_or_joint() -> None:
    for value in ("split", "joint"):
        result = validate_step(1, {"assistant_orchestrator": value})
        assert result.ok is True, result.errors
        assert result.normalized["assistant_orchestrator"] == value
    bad = validate_step(1, {"assistant_orchestrator": "split-AO"})
    assert bad.ok is False
    assert any(e.field == "assistant_orchestrator" for e in bad.errors)


def test_validate_step1_rejects_retired_opt_in_field() -> None:
    """``opt_in_to_assistant_setup`` is retired; it is now an unknown field."""
    result = validate_step(
        1, {"provider": "claude_code", "assistant_orchestrator": "split", "opt_in_to_assistant_setup": True}
    )
    assert result.ok is False
    assert any(e.field == "opt_in_to_assistant_setup" for e in result.errors)


def test_validate_for_init_accepts_step1_only() -> None:
    """Step-1-only payload doesn't need ``research_question``."""
    result = validate_for_init(
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
        }
    )
    assert result.ok is True, result.errors
    assert result.normalized["provider"] == "claude_code"
    assert "research_question" not in result.normalized


def test_validate_for_init_requires_research_question_when_step2_fields_present() -> None:
    """CLI single-shot path: presence of any Step-2 field requires RQ."""
    result = validate_for_init(
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
            "conventions": ["hbar=c=1"],
        }
    )
    assert result.ok is False
    assert any(e.field == "research_question" for e in result.errors)


def test_validate_for_init_requires_step1_bedrock_fields() -> None:
    """Per daemon-api-contract.md §Project Lifecycle, the two Step 1
    fields are marked Required: yes — the daemon cannot infer them."""
    empty = validate_for_init({})
    assert empty.ok is False
    missing = {e.field for e in empty.errors}
    assert missing >= {"provider", "assistant_orchestrator"}

    # Partial Step 1 still fails for the omitted bedrock fields.
    partial = validate_for_init({"provider": "claude_code"})
    assert partial.ok is False
    missing = {e.field for e in partial.errors}
    assert missing >= {"assistant_orchestrator"}

    # CLI single-shot with all bedrock + research_question succeeds.
    full = validate_for_init(
        {
            "provider": "claude_code",
            "assistant_orchestrator": "split",
            "research_question": "Investigate the IR fixed point.",
        }
    )
    assert full.ok is True, full.errors


def test_validate_step_rejects_invalid_step() -> None:
    with pytest.raises(ValueError):
        validate_step(3, {})


_STEP1_BASELINE: dict = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}


def test_validate_max_rounds_range() -> None:
    for value in (0, 1):
        assert validate_full(
            {**_STEP1_BASELINE, "research_question": "A real question to ask.", "max_rounds": value}
        ).ok
    too_big = validate_full(
        {**_STEP1_BASELINE, "research_question": "A real question to ask.", "max_rounds": 100}
    )
    assert too_big.ok is False
    assert any(e.field == "max_rounds" for e in too_big.errors)


@pytest.mark.parametrize("value", [0, 20])
def test_max_rounds_takes_zero_to_twenty(value: int) -> None:
    """0 is a value of the round budget: Critic review is off."""
    result = validate_step(2, {"max_rounds": value})
    assert result.ok is True, result.errors
    assert result.normalized["max_rounds"] == value


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (-1, "max_rounds must be at least 0."),
        (21, "max_rounds must be at most 20 (typical project ceiling)."),
        (True, "max_rounds must be an integer."),
        ("0", "max_rounds must be an integer."),
        (0.0, "max_rounds must be an integer."),
    ],
)
def test_max_rounds_refuses_what_is_not_an_integer_of_zero_to_twenty(
    value: object, message: str
) -> None:
    result = validate_step(2, {"max_rounds": value})
    assert result.ok is False
    assert [(e.field, e.message) for e in result.errors] == [("max_rounds", message)]


def test_validate_verdict_threshold_is_case_insensitive_input() -> None:
    result = validate_full(
        {**_STEP1_BASELINE, "research_question": "A real question to ask.", "verdict_threshold": "warning"}
    )
    assert result.normalized["verdict_threshold"] == "WARNING"


def test_conventions_strip_markdown_bullets() -> None:
    result = validate_full(
        {
            **_STEP1_BASELINE,
            "research_question": "Investigate flowing couplings.",
            "conventions": ["- hbar=c=1", "* Euclidean signature"],
        }
    )
    assert result.normalized["conventions"] == ["hbar=c=1", "Euclidean signature"]


def test_conventions_split_embedded_newlines_into_one_per_line() -> None:
    # A convention is one line, whichever input form it arrives in: PROJECT.md
    # renders one bullet per entry and the reverse-sync parser reads one
    # convention per line, so a list entry holding a newline must normalize the
    # same way the string form does — otherwise a no-op sync silently rewrites
    # the stored conventions.
    result = validate_full(
        {
            **_STEP1_BASELINE,
            "research_question": "Investigate flowing couplings.",
            "conventions": ["hbar=c=1", "mostly-plus signature\nEuclidean continuation"],
        }
    )
    assert result.normalized["conventions"] == [
        "hbar=c=1",
        "mostly-plus signature",
        "Euclidean continuation",
    ]


def test_capabilities_accept_bool_or_config() -> None:
    result = validate_full(
        {
            **_STEP1_BASELINE,
            "research_question": "Investigate flowing couplings.",
            "capabilities": {
                "mathematica": True,
                "literature": {"enabled": False, "user_agent": "test"},
            },
        }
    )
    assert result.normalized["capabilities"]["mathematica"] == {"enabled": True}
    assert result.normalized["capabilities"]["literature"]["enabled"] is False
    assert result.normalized["capabilities"]["literature"]["user_agent"] == "test"


def test_suggestion_hints_omit_present_fields() -> None:
    hints = suggestion_hints(
        {"research_question": "An actual research question.", "capabilities": {"foo": True}},
        step=2,
    )
    fields = {h.field for h in hints}
    assert "research_question" not in fields
    assert "capabilities" not in fields
    assert "conventions" in fields



