"""Declarative payload contracts for MCP write tools.

A tool's payload rules are declared once as a :data:`PayloadContract`. The same
declaration both (a) runs as an accumulate-all validator, returning every
violation in one response rather than one per round trip, and (b) renders into
the tool's description via :func:`render_rules`, so the enforced and advertised
contracts cannot drift.

A :class:`Rule` pairs a human-readable ``description`` (the advertised line)
with a ``check`` that *yields* :class:`Violation`s instead of raising, so the
runner accumulates across every rule. Rules that need outside state (an FK
lookup, the active brief) read it from the ``ctx`` passed to
:func:`enforce` / :func:`evaluate`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..errors import ValidationError


@dataclass(frozen=True)
class Violation:
    """One payload-contract failure: which field, and why."""

    field: str
    message: str


Check = Callable[[Mapping[str, Any], Any], "list[Violation]"]


@dataclass(frozen=True)
class Rule:
    """An advertised contract line paired with its accumulating check.

    ``backend_filled_field`` names the field of a backend-filled rule so
    :func:`render_rules` can collapse a run of them into one advertised line
    instead of repeating "backend-filled; do not supply it." per field.
    """

    description: str
    check: Check
    backend_filled_field: str | None = None


PayloadContract = tuple[Rule, ...]


def evaluate(
    contract: PayloadContract, payload: Mapping[str, Any], ctx: Any = None
) -> list[Violation]:
    """Run every rule, accumulating all violations (a rule never raises for one)."""
    violations: list[Violation] = []
    for rule in contract:
        violations.extend(rule.check(payload, ctx))
    return violations


def enforce(
    contract: PayloadContract, payload: Mapping[str, Any], ctx: Any = None
) -> None:
    """Run ``contract``; raise one :class:`ValidationError` listing every violation."""
    violations = evaluate(contract, payload, ctx)
    if violations:
        raise ValidationError(format_violations(violations))


def format_violations(violations: Sequence[Violation]) -> str:
    """One message for one violation; an enumerated block for several."""
    if len(violations) == 1:
        return violations[0].message
    body = "\n".join(f"  - {v.message}" for v in violations)
    return f"{len(violations)} payload problems — fix all before retrying:\n{body}"


def render_rules(contract: PayloadContract) -> str:
    """The advertised rules block appended to a tool description.

    A run of backend-filled rules collapses into one line listing the fields,
    rather than repeating "backend-filled; do not supply it." once per field.
    """
    lines: list[str] = []
    filled: list[str] = []

    def flush() -> None:
        if filled:
            fields = ", ".join(f"`{name}`" for name in filled)
            lines.append(f"- backend-filled (do not supply): {fields}.")
            filled.clear()

    for rule in contract:
        if rule.backend_filled_field is not None:
            filled.append(rule.backend_filled_field)
            continue
        flush()
        lines.append(f"- {rule.description}")
    flush()
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# General rule factories                                                      #
# --------------------------------------------------------------------------- #


def required_string_list(field: str, *, prefix: str | None = None) -> Rule:
    """``field`` is a required list of non-empty strings.

    When ``prefix`` is given, each entry must start with it (case-insensitive,
    the two-form ``DO NOT`` / ``I DID NOT`` convention).
    """
    description = f"`{field}`: required list of non-empty strings"
    if prefix is not None:
        description += f", each starting with {prefix!r}"
    description += "."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return [Violation(field, f"{field!r} is required.")]
        value = payload[field]
        if not isinstance(value, list):
            return [Violation(field, f"{field!r} must be a list.")]
        out: list[Violation] = []
        for index, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                out.append(
                    Violation(field, f"{field}[{index}] must be a non-empty string.")
                )
                continue
            if prefix is not None and not item.strip().upper().startswith(prefix.upper()):
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] must start with {prefix!r}; "
                        f"got {item.strip()[:40]!r}.",
                    )
                )
        return out

    return Rule(description, check)


def required_nonempty_string(field: str) -> Rule:
    """``field`` is a required non-empty string."""
    description = f"`{field}`: required non-empty string."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return [Violation(field, f"{field!r} is required.")]
        value = payload[field]
        if not isinstance(value, str) or not value.strip():
            return [Violation(field, f"{field!r} must be a non-empty string.")]
        return []

    return Rule(description, check)


def optional_nonempty_string(field: str, *, doc: str | None = None) -> Rule:
    """``field`` is optional, but a non-empty string when present.

    ``doc``, when given, replaces the generic advertised line — use it where
    the field's meaning is the point of use (what goes in it, not just its
    type).
    """
    description = doc or f"`{field}`: optional; a non-empty string when present."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if payload.get(field) is None:
            return []
        value = payload[field]
        if not isinstance(value, str) or not value.strip():
            return [
                Violation(field, f"{field!r} must be a non-empty string when present.")
            ]
        return []

    return Rule(description, check)


def backend_filled_field(
    field: str, *, surface: str = "brief", why: str | None = None, forbid_null: bool = False
) -> Rule:
    """``field`` is backend-filled; the caller must not supply it.

    The advertised line tells the caller to omit the field, and the check
    rejects any present (non-null) value so a caller cannot smuggle in a value
    the backend computes (the working-directory paths). Lifecycle fields set
    ``forbid_null`` to reject the presence of the key itself.

    ``surface`` names the payload in the rejection message (``brief`` /
    ``report``). ``why``, when given, is appended so the caller learns why the
    value is not theirs to supply rather than only that it is refused.
    """
    description = f"`{field}`: backend-filled; do not supply it."
    reason = f" {why}" if why else ""

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload or (payload[field] is None and not forbid_null):
            return []
        return [
            Violation(
                field,
                f"{field!r} is backend-filled; do not pass it in the {surface}.{reason}",
            )
        ]

    return Rule(description, check, backend_filled_field=field)


def optional_bool(field: str, *, doc: str | None = None) -> Rule:
    """``field`` is optional, but a boolean when present."""
    description = doc or f"`{field}`: optional; a boolean when present."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if payload.get(field) is None:
            return []
        if not isinstance(payload[field], bool):
            return [Violation(field, f"{field!r} must be a boolean when present.")]
        return []

    return Rule(description, check)


def optional_string_list(field: str, *, doc: str | None = None) -> Rule:
    """``field`` is optional, but a list of non-empty strings when present.

    ``doc``, when given, replaces the generic advertised line.
    """
    description = doc or f"`{field}`: optional; a list of non-empty strings when present."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if payload.get(field) is None:
            return []
        value = payload[field]
        if not isinstance(value, list):
            return [Violation(field, f"{field!r} must be a list when present.")]
        out: list[Violation] = []
        for index, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                out.append(
                    Violation(field, f"{field}[{index}] must be a non-empty string.")
                )
        return out

    return Rule(description, check)


def _check_guidance_entry_item(field: str, index: int, item: Any) -> list[Violation]:
    """Validate one lesson-content object: ``{content, title?, tags?, author_role?, id?}``.

    `content` is the only required field. `enabled`, `author_kind`, and `ordering`
    are deliberately NOT accepted — those are user/server authority fields, not
    lesson content the author controls — so a stray key is rejected rather than
    silently honored (the agent has no authority to set them).
    """
    out: list[Violation] = []
    if not isinstance(item, Mapping):
        return [
            Violation(
                field,
                f"{field}[{index}] must be a {{content, title?, tags?, author_role?, id?}} "
                f"object; got {type(item).__name__}.",
            )
        ]
    content = item.get("content", "")
    if not isinstance(content, str) or not content.strip():
        out.append(Violation(field, f"{field}[{index}] must carry non-empty `content`."))
    for key in ("title", "author_role", "id"):
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            out.append(Violation(field, f"{field}[{index}] `{key}` must be a string."))
    tags = item.get("tags")
    if tags is not None and (
        not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags)
    ):
        out.append(Violation(field, f"{field}[{index}] `tags` must be a list of strings."))
    authority = {"enabled", "author_kind", "ordering"} & set(item)
    if authority:
        out.append(
            Violation(
                field,
                f"{field}[{index}] may not set {sorted(authority)}: enabled / author_kind "
                f"/ ordering are user-controlled (approval, attribution, order) and are "
                f"not yours to set — submit lesson content only.",
            )
        )
    return out


def optional_guidance_entries(field: str) -> Rule:
    """``field`` is optional; a list of lesson-content objects when present.

    Each entry is ``{content (required non-empty string), title?, tags?,
    author_role?, id?}``. The shape matches what ``guidance.propose`` accepts, so
    a subagent's lesson candidate forwards to the orchestrator's
    ``guidance.propose`` call unchanged.
    """
    description = (
        f"`{field}`: optional; a list of lesson-candidate objects when present, "
        f"each {{content (required non-empty string), title?, tags?, author_role?}}. "
        f"Lesson candidates the orchestrator may record via guidance.propose."
    )

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if payload.get(field) is None:
            return []
        value = payload[field]
        if not isinstance(value, list):
            return [Violation(field, f"{field!r} must be a list when present.")]
        out: list[Violation] = []
        for index, item in enumerate(value):
            out.extend(_check_guidance_entry_item(field, index, item))
        return out

    return Rule(description, check)


def required_guidance_entries(field: str) -> Rule:
    """``field`` is a required non-empty list of lesson-content objects.

    The agent ``guidance.propose`` surface: each entry is
    ``{content (required), title?, tags?, author_role?, id?}``. `id` is supplied
    only to refine an existing lesson. The authority fields (`enabled`,
    `author_kind`, `ordering`) are not part of this shape — a lesson lands pending
    the user's approval (unless the effective ``workflow.auto_guidance`` is on),
    attributed to the author, appended; the user owns
    enable / disable / reorder / delete via the dashboard.
    """
    description = (
        f"`{field}`: required non-empty list of lesson objects, each "
        f"{{content (required non-empty string), title?, tags?, author_role?, "
        f"id? (only to refine an existing lesson)}}. A tag `only-main` or "
        f"`only-<role_id>` names the lesson's audience. A new lesson lands pending "
        f"the user's approval, unless the project's auto_guidance setting (or "
        f"workflow.full_auto) is on; "
        f"you do not set enabled / author_kind / ordering."
    )

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return [Violation(field, f"{field!r} is required.")]
        value = payload[field]
        if not isinstance(value, list):
            return [Violation(field, f"{field!r} must be a list.")]
        if not value:
            return [Violation(field, f"{field!r} must contain at least one entry.")]
        out: list[Violation] = []
        for index, item in enumerate(value):
            out.extend(_check_guidance_entry_item(field, index, item))
        return out

    return Rule(description, check)


def required_enum(field: str, values: Sequence[str]) -> Rule:
    """``field`` is required and must be one of ``values``."""
    allowed = tuple(values)
    description = f"`{field}`: required; one of {list(allowed)}."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return [Violation(field, f"{field!r} is required.")]
        value = payload[field]
        if value not in allowed:
            return [
                Violation(field, f"{field!r} must be one of {list(allowed)}; got {value!r}.")
            ]
        return []

    return Rule(description, check)


def optional_enum(field: str, values: Sequence[str], *, allow_null: bool = True) -> Rule:
    """``field`` is optional; one of ``values`` when present.

    ``allow_null`` lets the field carry an explicit ``None`` (the doc's "or null"
    enums). An absent key always passes.
    """
    allowed = tuple(values)
    null_note = " or null" if allow_null else ""
    description = f"`{field}`: optional; one of {list(allowed)}{null_note} when present."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return []
        value = payload[field]
        if value is None:
            if allow_null:
                return []
            return [Violation(field, f"{field!r} may not be null.")]
        if value not in allowed:
            return [
                Violation(
                    field,
                    f"{field!r} must be one of {list(allowed)}{null_note}; got {value!r}.",
                )
            ]
        return []

    return Rule(description, check)


def optional_int_or_null(field: str) -> Rule:
    """``field`` is optional; an integer or ``None`` when present.

    Booleans are rejected (``bool`` is an ``int`` subclass in Python, but a
    distance/count field is never a boolean).
    """
    description = f"`{field}`: optional; an integer or null when present."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return []
        value = payload[field]
        if value is None:
            return []
        if isinstance(value, bool) or not isinstance(value, int):
            return [
                Violation(field, f"{field!r} must be an integer or null; got {value!r}.")
            ]
        return []

    return Rule(description, check)


def required_checklist(
    field: str, *, prefix: str | None = None, doc: str | None = None
) -> Rule:
    """``field`` is a required, non-empty list of ``{text, checked, reason, blocked}``.

    Each item must be a mapping with non-empty ``text``. ``checked`` may be
    ``True`` (the box is honestly checked) or ``False``; an unchecked item must
    carry a non-empty ``reason`` explaining why the box could not faithfully be
    checked, so an incomplete checklist still records useful information instead
    of being rejected wholesale. An item may set ``blocked: true`` to mark that it
    is unchecked because it is stuck on its own distinct obstruction; ``blocked``
    must be a boolean, and ``blocked: true`` on a checked (``checked: true``) item
    is incoherent and rejected. When ``prefix`` is given, each ``text`` must start
    with it (case-insensitive — the two-form ``DO NOT`` / ``I DID NOT`` convention).
    ``doc``, when given, replaces the advertised line; the checks are unchanged.
    """
    if doc is not None:
        description = doc
    else:
        description = (
            f"`{field}`: required non-empty list of {{text, checked, reason, blocked}} "
            f"items. Set checked=true when honestly satisfied; an unchecked item "
            f"(checked=false) must carry a non-empty `reason` explaining why it could "
            f"not be checked, and may set blocked=true when it is stuck on its own "
            f"obstruction"
        )
        if prefix is not None:
            description += f". Each text must start with {prefix!r}"
        description += "."

    def check(payload: Mapping[str, Any], _ctx: Any) -> list[Violation]:
        if field not in payload:
            return [Violation(field, f"{field!r} is required.")]
        value = payload[field]
        if not isinstance(value, list):
            return [Violation(field, f"{field!r} must be a list.")]
        if not value:
            return [Violation(field, f"{field!r} must contain at least one item.")]
        out: list[Violation] = []
        for index, item in enumerate(value, 1):
            if not isinstance(item, Mapping):
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] must be a {{text, checked, reason}} object; "
                        f"got {type(item).__name__}.",
                    )
                )
                continue
            text = item.get("text", "")
            if not isinstance(text, str) or not text.strip():
                out.append(Violation(field, f"{field}[{index}] has empty text."))
                continue
            reason = item.get("reason")
            has_reason = isinstance(reason, str) and bool(reason.strip())
            checked = item.get("checked")
            if checked is not True and not has_reason:
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] is not checked (checked={checked!r}) "
                        f"and has no `reason`; an unchecked item must carry a non-empty "
                        f"`reason` explaining why it could not faithfully be checked.",
                    )
                )
            blocked = item.get("blocked")
            if blocked is not None and not isinstance(blocked, bool):
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] `blocked` must be a boolean when present; "
                        f"got {type(blocked).__name__}.",
                    )
                )
            elif blocked is True and checked is True:
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] is marked blocked=true but checked=true; a "
                        f"checked item cannot also be blocked.",
                    )
                )
            if prefix is not None and not text.strip().upper().startswith(prefix.upper()):
                out.append(
                    Violation(
                        field,
                        f"{field}[{index}] must start with {prefix!r}; "
                        f"got {text.strip()[:40]!r}.",
                    )
                )
        return out

    return Rule(description, check)
