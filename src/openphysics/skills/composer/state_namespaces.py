"""State-namespace registry for predicate evaluation.

Four namespaces drive ``applies_when`` predicates on fragment frontmatter:

- ``state.*``        — project-state-value table (toggles, derived keys)
- ``staffing.*``     — live staffing config (``staffing.<role>.assignment``)
- ``brief.*``        — per-brief context only
- ``startup_brief_has`` — set of subscription ids carried on the startup brief

Keys outside this registry produce a non-fatal ``applies_when_unknown_key``
diagnostic and the predicate evaluates false for that key.
"""

from __future__ import annotations

from typing import Final


NAMESPACES: Final[tuple[str, ...]] = (
    "state",
    "staffing",
    "brief",
    "startup_brief_has",
)


# Shipped capability ids. Each contributes a ``state.<id>_active`` compose-state
# key (= ``enabled && (available || venv_available)``, derived at compose in
# ``service._derive_compose_state``) that fragments / capability pointers gate on.
# The set is closed and code-owned — a new capability lands its ``state.<id>_active``
# key here beside its ``DEFAULT_CONFIG`` entry, so ``validate_predicate_key`` still
# catches an author typo (``state.typo_active`` warns-and-omits).
#
# Two families, two drift-guard truth-sources:
# - ``CAPABILITY_IDS`` — parent capabilities, one runtime plugin each; guarded against
#   the live ``CapabilityRegistry``.
# - ``CHILD_CAPABILITY_IDS`` — child capabilities (composed into a parent via
#   ``composes_capabilities``), authored as ``skill-source/capabilities/<id>.md`` with
#   no runtime plugin; guarded against the source-library ``composes_capabilities``
#   union.
CAPABILITY_IDS: Final[tuple[str, ...]] = (
    "mathematica",
    "maple",
    "latex",
    "python",
    "julia",
    "git",
    "literature",
    "cartography",
)


CHILD_CAPABILITY_IDS: Final[tuple[str, ...]] = (
    "sympy",
    "mpmath",
    "symbolics",
    "diffeq",
)


_CAPABILITY_ACTIVE_KEYS: Final[frozenset[str]] = frozenset(
    f"state.{cap}_active" for cap in (*CAPABILITY_IDS, *CHILD_CAPABILITY_IDS)
)


KNOWN_STATE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "state.harness",
        "state.merged_main",
        # Bundle-shape key (the merged_main precedent): true iff the bundle
        # being composed contains the assistant role — the split assistant and
        # the joint main alike. Derived per member in the compositor, not from
        # project state; capability pointer overrides gate on it.
        "state.bundle_has_assistant",
        "state.auto_flag_clearing",
        "state.labels_locked",
        "state.digester_emit_prenodes",
        "state.digester_notes_enabled",
        "state.cartography_enabled",
        "state.knowledge_source_strictness",
        "state.allow_adhoc_dependencies",
    }
    | _CAPABILITY_ACTIVE_KEYS
)


# ``state.*`` keys derived per ``workflow.get_status`` serve — the delivery
# time of ``status_instruction`` fragments. The namespace enforces per-delivery-
# time availability: a compose-time
# fragment kind gating on a serve-only key can never fire (the compose
# evaluator never sees the key), and a ``status_instruction`` gating on a
# compose-only key is equally dead — both are errors at authoring validation,
# not silent omissions. ``state.harness`` is session-constant and meaningful
# at both delivery times, so it appears in both sets.
SERVE_STATE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "state.harness",
        "state.curator_poke_active",
        "state.cartography_poke_active",
        "state.stage_drift_active",
        "state.reopened_target_active",
        "state.blocked_or_incomplete_target_active",
        "state.dependency_cycle_active",
        "state.first_serve",
        "state.stale_user_context",
        "state.stale_surfaces",
        "state.system_refresh_due",
    }
)


COMPOSE_STATE_KEYS: Final[frozenset[str]] = KNOWN_STATE_KEYS


KNOWN_STAFFING_ATTRS: Final[frozenset[str]] = frozenset(
    {
        "assignment",
        "model",
        "effort",
    }
)


KNOWN_BRIEF_KEYS: Final[frozenset[str]] = frozenset(
    {
        "brief.target_id",
        "brief.strategy",
        "brief.skill",
        "brief.role_set",
        "brief.kind",
        "brief.critic_role_set",
    }
)


def namespace_of(key: str) -> str | None:
    """Return the namespace head for ``key`` or ``None`` if it has no match."""
    if key == "startup_brief_has":
        return "startup_brief_has"
    head = key.split(".", 1)[0]
    return head if head in NAMESPACES else None


def validate_predicate_key(key: str) -> bool:
    """Return ``True`` iff ``key`` is a recognized namespaced predicate key.

    Membership in the union of both delivery times — the shape check. Callers
    that know the predicate's delivery time use :func:`delivery_time_error`
    on top of this for the cross-delivery-time errors.

    ``staffing.<role>.<attr>`` is recognized by ``<attr>`` membership in
    :data:`KNOWN_STAFFING_ATTRS`; the role id is not validated here because
    the role registry isn't a runtime input to this module.
    """
    if key == "startup_brief_has":
        return True
    if key in KNOWN_STATE_KEYS or key in SERVE_STATE_KEYS:
        return True
    if key in KNOWN_BRIEF_KEYS:
        return True
    if key.startswith("staffing."):
        parts = key.split(".")
        if len(parts) == 3 and parts[2] in KNOWN_STAFFING_ATTRS:
            return True
    return False


def delivery_time_error(key: str, delivery: str) -> str | None:
    """The cross-delivery-time error for ``key`` under ``delivery``, or ``None``.

    ``delivery`` is ``"compose"`` (every bundle-rendered fragment kind, and
    every reference-site override — both evaluate while composing) or
    ``"serve"`` (a ``status_instruction``'s own ``applies_when``, evaluated
    per ``workflow.get_status`` call). A predicate keyed for the wrong
    delivery time evaluates against a namespace that never holds the key, so
    the fragment silently never fires — the failure class this check turns
    into a diagnostics error.
    """
    if delivery == "compose":
        if key in SERVE_STATE_KEYS and key not in COMPOSE_STATE_KEYS:
            return (
                f"'{key}' is a serve-time key; a compose-time predicate can "
                "never see it. Serve-gated behavior belongs on a "
                "status_instruction fragment."
            )
        return None
    if delivery == "serve":
        if key in SERVE_STATE_KEYS:
            return None
        # The serve evaluator holds only the derived serve keys: the other
        # namespaces (staffing.*, brief.*, startup_brief_has) and the
        # compose-only state keys are absent from it entirely.
        return (
            f"'{key}' is not a serve-time key; a status_instruction predicate "
            "may only use the derived serve keys ("
            + ", ".join(sorted(SERVE_STATE_KEYS))
            + "). Compose-time gating belongs on the role's declaration entry "
            "(its applies_when override)."
        )
    return None
