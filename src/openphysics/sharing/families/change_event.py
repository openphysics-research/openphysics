"""The `change_event` family: one unit per `change_log` row.

The one row-level scope rule in the model lives here: a row travels only while
the family carrying its subject is in scope. A `config` row therefore belongs to
the category of the setting it changed, and a `paper` row to the category of the
paper's build policy. The `id` and `turn_id` columns are local and no field
names them.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind, SharedRow
from . import SCOPE_KEY_BY_FAMILY, _rows
from .literature_entry import FAMILY_BY_POLICY, citation_identity
from .operational_preferences import SETTINGS_KEYS as PREFERENCE_LEAVES
from .research_context import LEAVES as RESEARCH_CONTEXT_LEAVES


_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "node": "live",
        "session": "live",
        "target": "live",
        "target_label_snapshot": "snapshot",
        "node_label_snapshot": "snapshot",
        "cascade_anchor_label": "snapshot",
        "cascade_id": "snapshot",
        "old_value": "snapshot",
        "new_value": "snapshot",
        "reason": "prose",
    }
)

#: The change-log subjects whose family is in scope for every origin: the
#: research graph and the Goals travel whatever a checkpoint's scope holds. The
#: other two `target_kind`s follow the family carrying their subject, below.
ALWAYS_IN_SCOPE: tuple[str, ...] = ("node", "target")


class _ChangeEventFamily:
    """Serializer for the research change history."""

    name = "change_event"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_change_events"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            rows = conn.execute(
                """
                SELECT c.uid AS uid, c.target_kind AS target_kind,
                       c.target_id AS target_id, p.build_policy AS build_policy
                FROM change_log c
                LEFT JOIN papers p
                       ON c.target_kind = 'paper' AND p.paper_id = c.target_id
                ORDER BY c.uid
                """
            ).fetchall()
        return tuple(
            str(row["uid"])
            for row in rows
            if _in_scope(
                row["target_kind"], row["target_id"], row["build_policy"], context.scope
            )
        )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM change_log WHERE uid = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"change_event unit not found: {unit_id}")
            return {
                "uid": str(row["uid"]),
                "target_kind": row["target_kind"],
                "target": _subject(conn, row["target_kind"], row["target_id"]),
                "target_label_snapshot": row["target_label_snapshot"],
                "node": _rows.node_uid(conn, row["node_id"]),
                "node_label_snapshot": row["node_label_snapshot"],
                "cascade_id": row["cascade_id"],
                "cascade_anchor_label": row["cascade_anchor_label"],
                "operation": row["operation"],
                "field": row["field"],
                "old_value": row["old_value"],
                "new_value": row["new_value"],
                "reason": row["reason"],
                "actor": row["actor"],
                "author_user": row["author_user"],
                "session": row["session_id"],
                "attribution_status": row["attribution_status"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """`change_log` columns; `node_id` and `target_id` carry the identities.

        `target_id` holds the subject's portable identity — a node uid, a Goal
        id, a citation identity or a dotted settings path — which the helper
        resolves to whatever the local column keys on for that kind.
        """
        _rows.check_shape(
            payload,
            self.name,
            {
                "uid": _rows.TEXT,
                "target_kind": _rows.TEXT,
                "target": _rows.nullable(_rows.TEXT),
                "target_label_snapshot": _rows.nullable(_rows.TEXT),
                "node": _rows.nullable(_rows.TEXT),
                "node_label_snapshot": _rows.nullable(_rows.TEXT),
                "cascade_id": _rows.nullable(_rows.TEXT),
                "cascade_anchor_label": _rows.nullable(_rows.TEXT),
                "operation": _rows.TEXT,
                "field": _rows.nullable(_rows.TEXT),
                "old_value": _rows.nullable(_rows.TEXT),
                "new_value": _rows.nullable(_rows.TEXT),
                "reason": _rows.nullable(_rows.TEXT),
                "actor": _rows.TEXT,
                "author_user": _rows.TEXT,
                "session": _rows.nullable(_rows.TEXT),
                "attribution_status": _rows.TEXT,
                "created_at": _rows.TEXT,
            },
        )
        return {
            "uid": _rows.require(payload, "uid", self.name),
            "target_kind": payload.get("target_kind"),
            "target_id": payload.get("target"),
            "target_label_snapshot": payload.get("target_label_snapshot"),
            "node_id": payload.get("node"),
            "node_label_snapshot": payload.get("node_label_snapshot"),
            "cascade_id": payload.get("cascade_id"),
            "cascade_anchor_label": payload.get("cascade_anchor_label"),
            "operation": payload.get("operation"),
            "field": payload.get("field"),
            "old_value": payload.get("old_value"),
            "new_value": payload.get("new_value"),
            "reason": payload.get("reason"),
            "actor": payload.get("actor"),
            "author_user": payload.get("author_user"),
            "session_id": payload.get("session"),
            "attribution_status": payload.get("attribution_status"),
            "created_at": payload.get("created_at"),
        }


def _settings_leaf(path: Any) -> str:
    """The settings leaf a dotted `config` subject names."""
    return str(path or "").split(".", 1)[0]


def subject_family(
    target_kind: Any, target: Any, paper_family: str | None
) -> str | None:
    """The family carrying a row's subject, whose category the row travels in.

    The graph and the Goals travel for every origin; a `paper` row travels with
    the literature family its paper sits in (``paper_family``, `None` where the
    paper is not held); a `config` row with the settings family of its leaf. A
    row of any other subject carries none and does not travel.
    """
    if target_kind in ALWAYS_IN_SCOPE:
        return "node" if target_kind == "node" else "goal"
    if target_kind == "paper":
        return paper_family
    if target_kind == "config":
        leaf = _settings_leaf(target)
        if leaf in RESEARCH_CONTEXT_LEAVES:
            return "research_context"
        if leaf in PREFERENCE_LEAVES:
            return "operational_preferences"
    return None


def _in_scope(
    target_kind: Any, target_id: Any, build_policy: Any, scope: tuple[str, ...]
) -> bool:
    """Whether the family carrying this row's subject is in the captured scope.

    A `paper` row whose `papers` row is gone — the duplicate merge deletes the
    absorbed row — names no subject whose family could be in scope, so it does
    not travel.
    """
    family = subject_family(target_kind, target_id, FAMILY_BY_POLICY.get(build_policy))
    if family is None:
        return False
    key = SCOPE_KEY_BY_FAMILY.get(family)
    return key is None or key in scope


def _subject(conn, target_kind: Any, target_id: Any) -> str | None:
    """The subject's portable identity, resolved from the stored column.

    A node subject the log outlived resolves to nothing: its integer row id is
    replica-local plumbing and never travels, and `target_label_snapshot` is
    what the row still says about it.
    """
    if target_id is None:
        return None
    if target_kind == "node":
        return _rows.node_uid(conn, target_id)
    if target_kind == "paper":
        return _citation_identity(conn, target_id)
    return str(target_id)


def _citation_identity(conn, paper_id: Any) -> str | None:
    """The paper's citation identity, or `None` where its row is gone."""
    row = conn.execute(
        "SELECT inspire_texkey, arxiv_id, doi FROM papers WHERE paper_id = ?",
        (paper_id,),
    ).fetchone()
    return None if row is None else citation_identity(dict(row))


FAMILY = _ChangeEventFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
