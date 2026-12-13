"""Wizard field validation — the single validator surface for project fields.

Shared by ``POST /project/wizard`` (validate-only), ``POST /project/initialize``
(the CLI single-shot payload), ``POST /project/wizard-step2/commit``, and the
scoped config patch, so a field validates identically whoever writes it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..vocab import KNOWLEDGE_SOURCE_STRICTNESS, PROVIDER, VERDICT

PROVIDERS: tuple[str, ...] = PROVIDER.members
ASSISTANT_ORCHESTRATOR_VALUES: tuple[str, ...] = ("split", "joint")
VERDICT_THRESHOLDS: tuple[str, ...] = VERDICT.members
KNOWLEDGE_SOURCE_STRICTNESS_VALUES: tuple[str, ...] = KNOWLEDGE_SOURCE_STRICTNESS.members

_STEP1_FIELDS: frozenset[str] = frozenset(
    {
        "provider",
        "assistant_orchestrator",
    }
)
_STEP2_FIELDS: frozenset[str] = frozenset(
    {
        "research_question",
        "conventions",
        "capabilities",
        "make_plan_if_none_present",
        "knowledge_source_strictness",
        "max_rounds",
        "verdict_threshold",
    }
)
_ALL_FIELDS: frozenset[str] = _STEP1_FIELDS | _STEP2_FIELDS

# Excludes ``provider`` and ``assistant_orchestrator`` — wizard preferences that
# shape the project's harness/staffing, not project-document content.


class ValidationIssue(Exception):
    """A single wizard-field validation error or fill-helper suggestion."""

    __slots__ = ("field", "message")

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ValidationIssue):
            return NotImplemented
        return self.field == other.field and self.message == other.message

    def __hash__(self) -> int:
        return hash((self.field, self.message))


@dataclass(slots=True)
class WizardValidationResult:
    ok: bool = True
    normalized: dict[str, Any] = field(default_factory=dict)
    errors: list[ValidationIssue] = field(default_factory=list)
    suggestions: list[ValidationIssue] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "normalized": self.normalized,
            "errors": [{"field": e.field, "message": e.message} for e in self.errors],
            "suggestions": [
                {"field": s.field, "message": s.message} for s in self.suggestions
            ],
        }


def validate_step(
    step: int, draft: dict[str, Any] | None
) -> WizardValidationResult:
    """Validate the fields owned by ``step`` (1 or 2)."""
    if step not in (1, 2):
        raise ValueError(f"step must be 1 or 2, got {step!r}")
    fields = _STEP1_FIELDS if step == 1 else _STEP2_FIELDS
    return _validate(draft or {}, allowed=fields, require_all=False)


def validate_full(draft: dict[str, Any] | None) -> WizardValidationResult:
    """Validate a full wizard payload; every required field must be present."""
    return _validate(draft or {}, allowed=_ALL_FIELDS, require_all=True)



def validate_for_init(
    draft: dict[str, Any] | None,
) -> WizardValidationResult:
    """Validate an init payload.

    Step 1 fields (``provider``, ``assistant_orchestrator``) are always
    required — these are the user-declared bedrock the daemon cannot infer.
    ``research_question`` is additionally required when any Step 2 field
    is present (the CLI single-shot path). Without Step 2 fields, the
    wizard's Step-1-only submit lands here; Step 2 defaults are written
    later by ``POST /project/wizard-step2/commit``.
    """
    draft = draft or {}
    has_step2_field = any(field in _STEP2_FIELDS for field in draft)
    allowed = _ALL_FIELDS if has_step2_field else _STEP1_FIELDS
    return _validate(draft, allowed=allowed, require_all=True)


def suggestion_hints(
    draft: dict[str, Any] | None, *, step: int | None = None
) -> list[ValidationIssue]:
    """Fill-helper diagnostic hints for the Assistant role.

    Reports missing or empty fields the Assistant could suggest defaults
    for. Pure read of ``draft``; no LLM call from this module.
    """
    draft = draft or {}
    if step == 1:
        fields = _STEP1_FIELDS
    elif step == 2:
        fields = _STEP2_FIELDS
    else:
        fields = _ALL_FIELDS
    hints: list[ValidationIssue] = []
    for name in sorted(fields):
        value = draft.get(name)
        if _looks_missing(name, value):
            hints.append(
                ValidationIssue(field=name, message=_suggestion_message(name))
            )
    return hints


def _validate(
    draft: dict[str, Any],
    *,
    allowed: frozenset[str],
    require_all: bool,
) -> WizardValidationResult:
    result = WizardValidationResult()

    unknown = sorted(set(draft) - allowed - {"project_root", "name"})
    for key in unknown:
        result.errors.append(
            ValidationIssue(field=key, message=f"Unknown wizard field: {key!r}.")
        )

    for name in sorted(allowed):
        present = name in draft
        if not present:
            if require_all and _required(name):
                result.errors.append(
                    ValidationIssue(field=name, message=f"{name} is required.")
                )
            continue
        validator = _VALIDATORS[name]
        try:
            result.normalized[name] = validator(draft[name])
        except ValidationIssue as issue:
            result.errors.append(issue)

    if not result.errors:
        result.suggestions = suggestion_hints(
            {**draft, **result.normalized},
            step=1 if allowed is _STEP1_FIELDS else (2 if allowed is _STEP2_FIELDS else None),
        )
    result.ok = not result.errors
    return result


# ---- per-field validators ------------------------------------------------


def _v_provider(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue("provider", "provider must be a string.")
    text = value.strip()
    if text not in PROVIDERS:
        raise ValidationIssue(
            "provider",
            f"provider must be one of {list(PROVIDERS)}; got {value!r}.",
        )
    return text


def _v_assistant_orchestrator(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue(
            "assistant_orchestrator", "assistant_orchestrator must be a string."
        )
    text = value.strip()
    if text not in ASSISTANT_ORCHESTRATOR_VALUES:
        raise ValidationIssue(
            "assistant_orchestrator",
            f"assistant_orchestrator must be one of "
            f"{list(ASSISTANT_ORCHESTRATOR_VALUES)}; got {value!r}.",
        )
    return text


def _v_make_plan(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise ValidationIssue(
        "make_plan_if_none_present",
        "make_plan_if_none_present must be a boolean.",
    )


def _v_strictness(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue(
            "knowledge_source_strictness",
            "knowledge_source_strictness must be a string.",
        )
    text = value.strip()
    if text not in KNOWLEDGE_SOURCE_STRICTNESS_VALUES:
        raise ValidationIssue(
            "knowledge_source_strictness",
            f"knowledge_source_strictness must be one of "
            f"{list(KNOWLEDGE_SOURCE_STRICTNESS_VALUES)}; got {value!r}.",
        )
    return text


def _v_max_rounds(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationIssue(
            "max_rounds", "max_rounds must be an integer."
        )
    if value < 0:
        raise ValidationIssue(
            # The validator's message for a value below 0
            "max_rounds", "max_rounds must be at least 0."
        )
    if value > 20:
        raise ValidationIssue(
            "max_rounds",
            "max_rounds must be at most 20 (typical project ceiling).",
        )
    return value


def _v_verdict_threshold(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue(
            "verdict_threshold", "verdict_threshold must be a string."
        )
    text = value.strip().upper()
    if text not in VERDICT_THRESHOLDS:
        raise ValidationIssue(
            "verdict_threshold",
            f"verdict_threshold must be one of {list(VERDICT_THRESHOLDS)}; "
            f"got {value!r}.",
        )
    return text


def _v_review_threshold(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue(
            "review_threshold", "review_threshold must be a string."
        )
    text = value.strip().upper()
    if text not in VERDICT_THRESHOLDS:
        raise ValidationIssue(
            "review_threshold",
            f"review_threshold must be one of {list(VERDICT_THRESHOLDS)}; "
            f"got {value!r}.",
        )
    return text


def _v_research_question(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationIssue(
            "research_question", "research_question must be a string."
        )
    text = value.strip()
    if not text:
        raise ValidationIssue(
            "research_question", "research_question must be non-empty."
        )
    return text


def _v_conventions(value: Any) -> list[str]:
    # A convention is one line. Both input forms normalize to that: a string
    # splits on newlines, and a list entry carrying embedded newlines splits the
    # same way, so the wizard textarea and an agent's list write converge on one
    # stored shape (the contract type is a list of strings, one per convention).
    if isinstance(value, str):
        raw_items = [line for line in value.splitlines() if line.strip()]
    elif isinstance(value, list):
        raw_items = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValidationIssue(
                    "conventions", "conventions entries must be strings."
                )
            raw_items.extend(line for line in entry.splitlines() if line.strip())
    else:
        raise ValidationIssue(
            "conventions",
            "conventions must be a string (one per line) or list of strings.",
        )
    items: list[str] = []
    for raw in raw_items:
        text = raw.strip()
        if text.startswith(("- ", "* ", "• ")):
            text = text[2:].strip()
        if text:
            items.append(text)
    return items


def _v_capabilities(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValidationIssue(
            "capabilities", "capabilities must be a mapping of toggles."
        )
    normalized: dict[str, Any] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ValidationIssue(
                "capabilities", "capability identifiers must be non-empty strings."
            )
        cap_id = key.strip()
        if isinstance(raw, bool):
            normalized[cap_id] = {"enabled": raw}
        elif isinstance(raw, dict):
            if "enabled" in raw and not isinstance(raw["enabled"], bool):
                raise ValidationIssue(
                    "capabilities",
                    f"{cap_id}.enabled must be a boolean.",
                )
            normalized[cap_id] = dict(raw)
        else:
            raise ValidationIssue(
                "capabilities",
                f"{cap_id} must be a boolean toggle or a config dict with 'enabled'.",
            )
    return normalized


_VALIDATORS: dict[str, Any] = {
    "provider": _v_provider,
    "assistant_orchestrator": _v_assistant_orchestrator,
    "make_plan_if_none_present": _v_make_plan,
    "knowledge_source_strictness": _v_strictness,
    "max_rounds": _v_max_rounds,
    "verdict_threshold": _v_verdict_threshold,
    "review_threshold": _v_review_threshold,
    "research_question": _v_research_question,
    "conventions": _v_conventions,
    "capabilities": _v_capabilities,
}


_REQUIRED_FIELDS: frozenset[str] = frozenset(
    {
        "provider",
        "assistant_orchestrator",
        "research_question",
    }
)


def _required(field: str) -> bool:
    # The two Step 1 fields are user-declared bedrock — the Assistant
    # cannot infer them, so the daemon must be told. ``research_question``
    # is the one Step 2 field without a factory default; every other
    # Step 2 field has a default in ``config.json``.
    return field in _REQUIRED_FIELDS


def _looks_missing(name: str, value: Any) -> bool:
    if value is None:
        return True
    if name == "research_question" and isinstance(value, str) and not value.strip():
        return True
    if name == "conventions":
        if isinstance(value, str) and not value.strip():
            return True
        if isinstance(value, list) and not value:
            return True
    if name == "capabilities" and isinstance(value, dict) and not value:
        return True
    return False


def _suggestion_message(name: str) -> str:
    hints = {
        "provider": (
            "Required: name the agent harness the user runs — 'claude_code', "
            "'codex', or 'opencode'."
        ),
        "assistant_orchestrator": "Default 'joint' (one merged thread); choose 'split' for separate Assistant and Orchestrator threads (more token-efficient, two threads to manage).",
        "make_plan_if_none_present": "Default true; flip to false if the user prefers explicit plan creation.",
        "knowledge_source_strictness": (
            "Default 'graph-or-papers'; tighten to 'graph-only' for "
            "rigorous projects or relax to 'graph-papers-or-llm' for "
            "exploratory ones."
        ),
        "max_rounds": (
            "Default 4 (medium); shorter for QoL projects, longer for "
            "high-stakes review."
        ),
        "verdict_threshold": (
            "Default 'WARNING'; tighten to 'MINOR' for production work, "
            "relax to 'SERIOUS'/'FATAL' for exploratory work."
        ),
        "research_question": (
            "Ask the user for 2–5 sentences: the core problem, what is "
            "known, what this project aims to resolve."
        ),
        "conventions": (
            "Ask the user for required conventions (units, gauge, "
            "notation). Format one per line."
        ),
        "capabilities": (
            "Default capability toggles: mathematica=true, latex=true, "
            "literature=false. Flip literature on if the project includes "
            "a literature review."
        ),
    }
    return hints.get(name, f"{name} is missing.")


