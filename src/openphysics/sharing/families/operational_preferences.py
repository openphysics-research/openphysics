"""The `operational_preferences` family: the portable operational settings.

Optional accompanying material on the `preferences` scope key. The family has
one unit per project, projected from the settings file. Staffing, workflow,
digester,
curator, summary and search-weight preferences are how *this* researcher runs the
system, so they travel to a personal origin by default and a collaborators origin
excludes them.

The install applies them through the ordinary settings write path rather than
through SQL: `config.json` is not part of the install's write transaction, so its
leaves land in the `finishing` phase (`sharing.md` §"Installing Pull and Move
Base").
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ...errors import NotFoundError
from . import SINGLETON_UNIT_ID, _rows
from .research_file import check_settings_files
from ..types import (
    CaptureContext,
    FamilyCategory,
    FamilyShape,
    ReferenceKind,
    SharedRow,
)


#: The settings roots this family carries, each whole. The coverage table assigns
#: every other leaf of the settings file to `research_context` or to `local`.
SETTINGS_KEYS: tuple[str, ...] = (
    "staff",
    "staff_seeded_preset",
    "workflow",
    "digester",
    "curator",
    "summaries",
    "search_weights",
)

#: The one root the install does not write itself. The roster carries semantic
#: validation the generic config patch cannot run and a runtime invalidation no
#: store write performs, both of which live on the service's setter, so the
#: caller supplies that setter and this module never reaches a bare roster write.
ROSTER_KEY = "staff"


#: The family's rows of the Reference Classification table.
REFERENCES: Mapping[str, ReferenceKind] = {
    "staff": "snapshot",
    "workflow": "snapshot",
    "digester": "snapshot",
    "curator": "snapshot",
    "summaries": "snapshot",
    "search_weights": "snapshot",
}


def settings_leaves(row: Mapping[str, Any]) -> dict[str, Any]:
    """The settings leaves one deserialized unit applies, by their own names.

    What an `InstallPlan.settings` mapping carries for this family.
    """
    return {key: row[key] for key in SETTINGS_KEYS if key in row}


def apply_settings(
    store: Any,
    leaves: Mapping[str, Any],
    *,
    set_roster: Callable[[Sequence[Any]], Any],
) -> None:
    """Write these settings leaves through the ordinary settings write path.

    ``set_roster`` is the roster's own write path — the install supplies
    `BackendService.update_staff_setting`, which validates the roster against
    the *receiving* workspace's main-agent roles and invalidates the daemon's
    cached staffing. The remaining roots are whole values this family owns, so
    they replace rather than merge, in one config write; the settings revision
    bump is what makes the change reach the panels.
    """
    remainder = {
        key: value
        for key, value in leaves.items()
        if key in SETTINGS_KEYS and key != ROSTER_KEY
    }
    if ROSTER_KEY in leaves:
        set_roster(list(leaves[ROSTER_KEY] or []))
    if remainder:

        def update(config: dict[str, Any]) -> dict[str, Any]:
            config.update(remainder)
            return config

        store.update_config(update)
        store.bump_settings_revision(actor="human")


#: The published object's fields and their shapes: each settings root as its
#: install default is typed.
_FIELDS: Mapping[str, _rows.Shape] = {
    "staff": _rows.LIST,
    "staff_seeded_preset": _rows.nullable(_rows.TEXT),
    "workflow": _rows.OBJECT,
    "digester": _rows.OBJECT,
    "curator": _rows.OBJECT,
    "summaries": _rows.OBJECT,
    "search_weights": _rows.OBJECT,
}


class _OperationalPreferencesFamily:
    """The portable operational preferences, as one project-wide unit."""

    name = "operational_preferences"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "unit"
    APPLY: str | None = None
    references = REFERENCES

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        return (SINGLETON_UNIT_ID,)

    @staticmethod
    def _require_singleton(unit_id: str) -> None:
        """Refuse an id that is not the singleton's own.

        The family is one unit per project, so an id naming anything else is not
        its unit and must not be answered with the local project's.
        """
        if unit_id != SINGLETON_UNIT_ID:
            raise NotFoundError(
                f"operational_preferences is published under the single unit id "
                f"{SINGLETON_UNIT_ID!r}, not {unit_id!r}."
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        self._require_singleton(unit_id)
        check_settings_files(context.paths.config_path)
        config = context.paths.load_config()
        return {key: config.get(key) for key in SETTINGS_KEYS}

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        _rows.check_shape(payload, self.name, _FIELDS)
        return {key: payload[key] for key in SETTINGS_KEYS}


FAMILY = _OperationalPreferencesFamily()

#: No store method takes rows for this family: its values are settings leaves,
#: applied through the settings write path in the install's `finishing` phase.
APPLY = FAMILY.APPLY


__all__ = [
    "APPLY",
    "FAMILY",
    "REFERENCES",
    "SINGLETON_UNIT_ID",
    "ROSTER_KEY",
    "SETTINGS_KEYS",
    "apply_settings",
    "settings_leaves",
]
