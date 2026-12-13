"""Build a :class:`ComposeState` from project settings + live project state.

The compositor's predicate evaluator is fed a
:class:`ComposeState` snapshot of the four state namespaces. In production
that snapshot comes from two sources:

- project config (``config.json`` workflow toggles, top-level ``state``
  key, ``staff`` list) — the durable settings source.
- ``project_state_values`` rows — the live operational view used by
  predicates, dashboards, and startup/state-update payloads.

This module assembles both sources into a single :class:`ComposeState`
without disturbing either source's contract: config remains durable;
``project_state_values`` overrides matching keys at compose time so a
turn-boundary update sees fresh state.

The brief-level namespaces (``brief.*``, ``startup_brief_has``) are not
filled here; they live in the per-brief composition path.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from openphysics.common import cartography_config, cartography_enabled, staff_member_roles

from .predicate_evaluator import ComposeState


# ``flag_repair_mode`` and ``auto_node_edits`` are deliberately not compose
# inputs: agents learn both at serve time (get_status), and the bundled text
# states the permission conditionally ("unless the project allows agent node
# edits"), so it is true whichever way either leaf is set. Adding one would buy
# nothing and cost a stale bundle — every live thread would keep the old
# permission text until something else forced a recompose.
_WORKFLOW_TOGGLE_KEYS: tuple[tuple[str, str], ...] = (
    ("auto_flag_clearing", "state.auto_flag_clearing"),
    ("labels_locked", "state.labels_locked"),
    ("knowledge_source_strictness", "state.knowledge_source_strictness"),
)

# Three top-level config sub-trees feed predicate state.
# `(section, key, state_key)` mirrors the `_WORKFLOW_TOGGLE_KEYS` pattern,
# extended for sections outside `workflow.*`.
_CONFIG_SECTION_STATE_KEYS: tuple[tuple[str, str, str], ...] = (
    ("digester", "notes_enabled", "state.digester_notes_enabled"),
    ("digester", "emit_prenodes", "state.digester_emit_prenodes"),
    ("integration", "allow_adhoc_dependencies", "state.allow_adhoc_dependencies"),
)
# ``state.cartography_enabled`` is not a plain section projection. The feature
# flag is the single source of truth; the effective
# roster applies the same helper, so staffing cannot diverge from the capability.


def build_compose_state(
    settings: Mapping[str, Any] | None,
    project_state_values: Mapping[str, Any] | None = None,
    known_roles: Mapping[str, Any] | None = None,
) -> ComposeState:
    """Return the :class:`ComposeState` for compose-time predicate evaluation.

    ``settings`` is the project config (typically the merged
    ``config.json``). ``project_state_values`` is the
    ``{key: value}`` view of the ``project_state_values`` table; entries
    whose key starts with ``state.`` override anything derived from
    config for the same key.

    ``known_roles`` is the role-metadata map (``role_id -> RoleMetadata``)
    used to run critic induction so the ``staffing.*`` keys cover the induced
    Critic staff members, not only the user-staffed authors. The caller passes
    its already-built map to spare rebuilding it; when omitted, the
    (signature-cached) library is loaded and the map built here.
    """
    settings = settings or {}

    state_values: dict[str, Any] = {}

    workflow = _as_mapping(settings.get("workflow"))
    for source_key, target_key in _WORKFLOW_TOGGLE_KEYS:
        if source_key in workflow:
            state_values[target_key] = workflow[source_key]

    for section, source_key, target_key in _CONFIG_SECTION_STATE_KEYS:
        section_map = _as_mapping(settings.get(section))
        if source_key in section_map:
            state_values[target_key] = section_map[source_key]

    # Project only when the cartography flag is present, preserving the
    # "no config → no state" invariant; the value is the flag itself — the
    # single source of truth the Cartographer role and the capability share.
    if "enabled" in cartography_config(settings):
        state_values["state.cartography_enabled"] = cartography_enabled(settings)

    config_state = _as_mapping(settings.get("state"))
    for key, value in config_state.items():
        state_values[f"state.{key}"] = value

    if project_state_values:
        for key, value in project_state_values.items():
            if not isinstance(key, str):
                continue
            if key.startswith("state."):
                state_values[key] = _unwrap_state_value(value)

    staff_entries = settings.get("staff")
    staffing_values = _build_staffing(staff_entries, known_roles)

    return ComposeState(
        state=state_values,
        staffing=staffing_values,
    )


def _induced_staff_members(
    staff: Any, known_roles: Mapping[str, Any] | None
) -> list[Any] | None:
    """Run critic induction over ``staff`` and return the full member list.

    Returns the post-induction ``StaffMember`` list (authors + induced
    Critics) so the derived ``staffing.<critic>.*`` keys exist. Returns
    ``None`` to signal "fall back to the raw config list" — when ``staff`` is
    not a list, the role library cannot load, or the staff plan has a blocking
    error (``build_staff_plan`` returns ``None``). The fallback yields exactly
    the pre-induction author keys, so a broken staff list is no regression.
    """
    if not isinstance(staff, (list, tuple)):
        return None
    try:
        from ...skills import build_staff_plan, load_builtin_source_library

        known = known_roles
        if known is None:
            known = {
                r.role_id: r
                for r in load_builtin_source_library().list_role_metadata()
            }
        plan, _diagnostics = build_staff_plan(list(staff), known)
    except Exception:
        return None
    if plan is None:
        return None
    return list(plan.members)


def _build_staffing(
    staff: Any, known_roles: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Derive ``staffing.<role>.{assignment,model,effort}`` keys.

    Keys are derived from the **post-induction** staff plan when it can be
    built, so induced Critic staff members get their ``staffing.<critic>.*``
    keys; otherwise from the raw config ``staff`` list (authors only).
    """
    out: dict[str, Any] = {}

    members = _induced_staff_members(staff, known_roles)
    if members is not None:
        entries: list[tuple[str, str | None, str | None, tuple[str, ...]]] = [
            (m.slot, m.model, m.effort, tuple(m.roles))
            for m in members
            if m.enabled and m.slot in ("main", "subagent")
        ]
    else:
        if not isinstance(staff, (list, tuple)):
            return out
        entries = []
        for entry in staff:
            if not isinstance(entry, Mapping):
                continue
            if not entry.get("enabled", True):
                continue
            slot = entry.get("slot")
            if slot not in ("main", "subagent"):
                continue
            # A `roles` that is no list of text carries no role: the
            # composer's staff plan refuses it in its own diagnostic.
            roles = tuple(staff_member_roles(entry))
            # Match the induced path, which reads model/effort already normalized
            # by build_staff_plan (empty string -> None).
            model = entry.get("model") or None
            effort = entry.get("effort") or None
            entries.append((slot, model, effort, roles))

    for slot, model, effort, roles in entries:
        for role in roles:
            if not isinstance(role, str) or not role:
                continue
            assignment_key = f"staffing.{role}.assignment"
            # `main` always wins over a stray `subagent` row for the same role;
            # validators already forbid duplicate role sets across enabled
            # entries, so this just makes the resolution deterministic.
            if out.get(assignment_key) == "main":
                if model is not None and slot != "main":
                    out.setdefault(f"staffing.{role}.model", model)
                if effort is not None and slot != "main":
                    out.setdefault(f"staffing.{role}.effort", effort)
                continue
            out[assignment_key] = slot
            if model is not None:
                out[f"staffing.{role}.model"] = model
            if effort is not None:
                out[f"staffing.{role}.effort"] = effort
    return out


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _unwrap_state_value(value: Any) -> Any:
    """``list_state_values`` returns ``{"value", "source", "updated_at"}``
    triples; ``get_state_value`` returns the bare JSON value. Accept both.
    """
    if isinstance(value, Mapping) and "value" in value and "source" in value:
        return value["value"]
    return value
