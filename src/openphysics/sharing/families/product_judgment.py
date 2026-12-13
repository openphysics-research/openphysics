"""The `product_judgment` family: one unit per Critic verdict on a product.

Every product kind travels: a prenode, a file, a directory and a target
completion. Where the product has a travel identity the published `product_ref`
is that identity while the product is here and null once it is gone: a
prenode's Stage by the `uid` the verdict recorded when it was cast
(`product_judgments.stage_uid`), a target completion's Goal by its id. Neither
column is a foreign key, so the row outlives the product it names — the target
delete removes an abandoned husk and its Stage and leaves the verdicts that
judged it — and a Stage that later takes a gone Stage's handle is not its
verdicts' product. A file or a directory has no travel identity, so its path is
published as it stands. `product_ref_snapshot` is the `product_ref` column as
the row holds it: the handle, the Goal id or the path. `judged_hash` is a
snapshot: capture copies the stored hash and never recomputes one (`sharing.md`
§"Product hashes").
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from ...errors import NotFoundError
from ...store.product_judgments import product_location
from ..canonical import file_unit_id
from ..types import CaptureContext, FamilyCategory, FamilyShape, FileAnchor, ReferenceKind, SharedRow
from . import _rows


_REFERENCES: Mapping[str, ReferenceKind] = MappingProxyType(
    {
        "node": "live",
        "target": "live",
        "brief": "live",
        "report": "live",
        "product_ref": "live",
        "product_ref_snapshot": "snapshot",
        "judged_hash": "snapshot",
        "node_label_snapshot": "snapshot",
        "critic_role_set": "snapshot",
        "suggested_diff": "prose",
        "feedback": "prose",
    }
)


#: The published object's fields and their shapes.
_FIELDS: Mapping[str, _rows.Shape] = MappingProxyType(
    {
        "judgment_id": _rows.TEXT,
        "product_kind": _rows.TEXT,
        "product_ref": _rows.nullable(_rows.TEXT),
        "product_ref_snapshot": _rows.TEXT,
        "node": _rows.nullable(_rows.TEXT),
        "node_label_snapshot": _rows.TEXT,
        "judged_hash": _rows.nullable(_rows.TEXT),
        "round": _rows.nullable(_rows.INTEGER),
        "target": _rows.nullable(_rows.TEXT),
        "revision": _rows.nullable(_rows.INTEGER),
        "brief": _rows.nullable(_rows.TEXT),
        "report": _rows.nullable(_rows.TEXT),
        "critic_role_set": _rows.TEXT,
        "author_user": _rows.TEXT,
        "verdict": _rows.TEXT,
        "suggested_diff": _rows.nullable(_rows.TEXT),
        "feedback": _rows.TEXT,
        "created_at": _rows.TEXT,
    }
)


class _ProductJudgmentFamily:
    """Serializer for the Critic verdicts cast on a produced artifact."""

    name = "product_judgment"
    category: FamilyCategory = "research_state"
    shape: FamilyShape = "unit"
    references = _REFERENCES
    APPLY: str | None = "apply_shared_product_judgments"

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        with _rows.read_connection(context) as conn:
            return tuple(
                str(row["judgment_id"])
                for row in conn.execute(
                    "SELECT judgment_id FROM product_judgments ORDER BY judgment_id"
                ).fetchall()
            )

    def serialize(self, context: CaptureContext, unit_id: str) -> Mapping[str, Any]:
        with _rows.read_connection(context) as conn:
            row = conn.execute(
                "SELECT * FROM product_judgments WHERE judgment_id = ?", (str(unit_id),)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"product_judgment unit not found: {unit_id}")
            return {
                "judgment_id": str(row["judgment_id"]),
                "product_kind": row["product_kind"],
                "product_ref": _product_identity(
                    conn, row["product_kind"], row["product_ref"], row["stage_uid"]
                ),
                "product_ref_snapshot": row["product_ref"],
                "node": _rows.node_uid(conn, row["node_id"]),
                "node_label_snapshot": row["node_label_snapshot"],
                "judged_hash": row["judged_hash"],
                "round": _rows.int_or_none(row["round"]),
                "target": row["target_id"],
                "revision": _rows.int_or_none(row["revision"]),
                "brief": row["brief_id"],
                "report": row["report_id"],
                "critic_role_set": row["critic_role_set"],
                "author_user": row["author_user"],
                "verdict": row["verdict"],
                "suggested_diff": row["suggested_diff"],
                "feedback": row["feedback"],
                "created_at": row["created_at"],
            }

    def deserialize(self, payload: Mapping[str, Any]) -> SharedRow:
        """The judgment columns, plus the snapshot of the product reference.

        A prenode's `product_ref` is its Stage's `uid`, the row's `stage_uid`;
        the helper writes the handle that Stage carries here into the
        `product_ref` column. Any other kind's is the column's value, the Goal's
        id or the path. The helper falls back to `product_ref_snapshot` where
        the identity resolves to nothing here.
        """
        _rows.check_shape(payload, self.name, _FIELDS)
        prenode = payload.get("product_kind") == "prenode"
        return {
            "judgment_id": _rows.require(payload, "judgment_id", self.name),
            "product_kind": payload.get("product_kind"),
            "product_ref": None if prenode else payload.get("product_ref"),
            "stage_uid": payload.get("product_ref") if prenode else None,
            "product_ref_snapshot": payload.get("product_ref_snapshot"),
            "node_id": payload.get("node"),
            "node_label_snapshot": payload.get("node_label_snapshot"),
            "judged_hash": payload.get("judged_hash"),
            "round": payload["round"],
            "target_id": payload.get("target"),
            "revision": payload["revision"],
            "brief_id": payload.get("brief"),
            "report_id": payload.get("report"),
            "critic_role_set": payload.get("critic_role_set"),
            "author_user": payload.get("author_user"),
            "verdict": payload.get("verdict"),
            "suggested_diff": payload.get("suggested_diff"),
            "feedback": payload.get("feedback"),
            "created_at": payload.get("created_at"),
        }


def product_subject(kind: Any, ref: Any) -> tuple[str, str] | None:
    """What a verdict's product follows into a contribution (`sharing.md`
    §"Complete-Goal closure"), by its kind and its `product_ref`.

    ``("stage", ref)`` for a prenode — the `uid` of the Stage the verdict was
    cast on — whose Stage carries the Goal; ``("goal", ref)`` for a
    target completion; ``("research_file", <file unit id>)`` for a write-up
    file, its own `project`-anchored unit; ``("paper_folder", folder)`` for a
    literature note, which the literature entry whose projection folder holds
    it covers. ``None`` for a code directory, whose Goal is the verdict's
    round's, and for a reference that names no product here: the verdict then
    follows the Goal of its round.
    """
    if not isinstance(ref, str):
        return None
    if kind == "prenode":
        return ("stage", ref)
    if kind == "target_completion":
        return ("goal", ref)
    location = product_location(ref)
    if location is None or location.kind != kind:
        return None
    if location.area == "write-up":
        return ("research_file", file_unit_id(FileAnchor(kind="project"), location.ref))
    if location.area == "literature" and location.folder is not None:
        return ("paper_folder", location.folder)
    return None


def _product_identity(conn, kind: str, ref: str, stage_uid: str | None) -> str | None:
    """The published `product_ref`: the product's travel identity while it is
    here, or its path where it has no travel identity.

    A prenode verdict holds the Stage it was cast on by `uid`; a target
    completion names its Goal by id. Either is null once its product is gone,
    whichever Stage carries the handle now. A file or a directory is published
    by its project-relative path.
    """
    if kind == "prenode":
        if stage_uid is None:
            return None
        stage = conn.execute(
            "SELECT uid FROM draft_handles WHERE uid = ?", (stage_uid,)
        ).fetchone()
        return None if stage is None else str(stage["uid"])
    if kind == "target_completion":
        goal = conn.execute("SELECT id FROM targets WHERE id = ?", (ref,)).fetchone()
        return None if goal is None else str(goal["id"])
    return str(ref)


FAMILY = _ProductJudgmentFamily()

#: The owner's bulk helper that takes this family's ``SharedRow``s.
APPLY = FAMILY.APPLY
