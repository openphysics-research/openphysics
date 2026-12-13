"""How a staffing preset meets a roster.

The preset tables live in the catalog (``model_catalog.CATALOGS[harness]
["presets"]``): a named layout of the subagent roles over (model, effort).
This module is the one implementation of applying one — which assignment a
member with several roles takes, the staff patch a preset produces for the
roster as it stands, and which preset (if any) the roster currently matches.
The service applies the patch through the same member-patch path the Settings
panel and the agent's staged writes use; the panel and the config guide read
the match and the tables, never the rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from openphysics.common import staff_member_roles


def _rank(assignment: Mapping[str, Any], catalog: Mapping[str, Any]) -> tuple[int, int]:
    """Sort key placing the strongest assignment first: the catalog's model
    order (strongest first), then the model's effort order (highest first).
    An off-catalog model or effort sorts last."""
    candidates = list(catalog.get("candidates") or ())
    by_model = catalog.get("efforts_by_model") or {}
    model = str(assignment.get("model") or "")
    effort = str(assignment.get("effort") or "")
    model_rank = candidates.index(model) if model in candidates else len(candidates)
    levels = list(by_model.get(model) or catalog.get("efforts") or ())
    effort_rank = -levels.index(effort) if effort in levels else 1
    return (model_rank, effort_rank)


def preset_assignment(
    preset: Mapping[str, Any], roles: Sequence[str], catalog: Mapping[str, Any]
) -> dict[str, str] | None:
    """The model and effort a member with ``roles`` takes under ``preset``: the
    strongest of its roles' assignments. None when none of its roles is
    assigned."""
    assignments = preset.get("assignments") or {}
    picks = [assignments[role] for role in roles if role in assignments]
    if not picks:
        return None
    best = min(picks, key=lambda a: _rank(a, catalog))
    return {"model": str(best["model"]), "effort": str(best["effort"])}


def roster_is_untouched(staff: Sequence[Any]) -> bool:
    """Whether every subagent member still inherits both model and effort —
    the seeded state, before anyone has chosen for any member."""
    return all(
        member.get("model") is None and member.get("effort") is None
        for member in staff
        if isinstance(member, Mapping) and member.get("slot") == "subagent"
    )


def _role_set_key(roles: Sequence[str]) -> str:
    return "--".join(roles)


def preset_patch(
    preset: Mapping[str, Any], staff: Sequence[Any], catalog: Mapping[str, Any]
) -> dict[str, dict[str, str]]:
    """The staff patch applying ``preset`` to ``staff``: one entry per subagent
    member whose roles the preset assigns, keyed by the member's role-set key.
    Main members are never touched; a member none of whose roles is assigned
    is left as it stands."""
    patch: dict[str, dict[str, str]] = {}
    for member in staff:
        if not isinstance(member, Mapping) or member.get("slot") != "subagent":
            continue
        roles = staff_member_roles(member)
        assignment = preset_assignment(preset, roles, catalog)
        if assignment is None:
            continue
        patch[_role_set_key(roles)] = assignment
    return patch


def matching_preset(
    presets: Sequence[Mapping[str, Any]], staff: Sequence[Any], catalog: Mapping[str, Any]
) -> str | None:
    """The id of the preset ``staff`` currently carries — every subagent member
    the preset assigns holds exactly its assignment — or None for a layout no
    preset produces (a hand edit, or the seeded inherit-everything roster)."""
    members = {
        frozenset(staff_member_roles(member)): member
        for member in staff
        if isinstance(member, Mapping) and member.get("slot") == "subagent"
    }
    for preset in presets:
        patch = preset_patch(preset, staff, catalog)
        if not patch:
            continue
        if all(
            members[frozenset(key.split("--"))].get("model") == fields["model"]
            and members[frozenset(key.split("--"))].get("effort") == fields["effort"]
            for key, fields in patch.items()
        ):
            return str(preset.get("id"))
    return None
