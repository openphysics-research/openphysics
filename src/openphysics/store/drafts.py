"""Draft handles.

Owns the `draft_handles` and `draft_resolution_targets` tables and the
`store_prenode` / `mark_draft_resolved` public methods. Prenodes are nodes with
status 'prenode' and a `draft:` label; this module owns the draft-handle
lifecycle while the row-write itself delegates to nodes (via
self._store_node_internal). The prenode queue is derived over `list_drafts` in
`navigation.py`, which is the one implementation.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..common import (
    Actor,
    DraftHandleRecord,
    DraftResolutionState,
    NodeRecord,
    normalize_label,
    review_is_off,
    utc_now,
)
from ..errors import ConflictError, NotFoundError, ValidationError
from ._internal import WriteResult, new_uid
from .changelog import CascadeMark
from .node_deletion import _label_list, deleted_dependency_label
from .product_judgments import node_judged_hash, node_unchained_hash


@dataclass(slots=True)
class DraftWriteResult(WriteResult):
    draft: DraftHandleRecord | None = None
    node: NodeRecord | None = None


class _DraftsMixin:
    """Draft-handle lifecycle + prenode-queue + store_prenode/mark_resolved."""

    def list_drafts(self, include_resolved: bool = False) -> list[DraftHandleRecord]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM draft_handles
                WHERE ? = 1 OR resolution_state = 'open'
                ORDER BY draft_handle ASC
                """,
                (1 if include_resolved else 0,),
            ).fetchall()
            return [self._draft_record(conn, row) for row in rows]

    def get_prenode(self, label: str) -> DraftHandleRecord:
        """One draft handle's record, addressed by handle (``draft:`` optional).

        The draft-handle half of the node-read surface: ``get_node`` serves the
        stable graph, this serves the curation queue.
        """
        self._require_initialized()
        draft_handle = self._normalize_draft_handle(
            self._require_text("label", label)
        )
        with self._connect() as conn:
            draft_row = self._get_draft_row(conn, draft_handle)
            if draft_row is None:
                raise NotFoundError(f"Draft handle not found: {draft_handle}")
            return self._draft_record(conn, draft_row)

    def draft_resolution_labels(self, draft_handle: str) -> list[str]:
        """Current labels of the stable nodes ``draft_handle`` resolved into.

        The forward direction of ``draft_origins_for_nodes``, for one handle and
        keyed by label rather than ``node_id`` — the address the node-listing
        surfaces speak. A recorded target whose node is gone keeps its snapshot
        label, so a deleted promotion still names what it was. Raises when the
        handle itself is unknown, so a mistyped filter is a refusal rather than
        an empty list.
        """
        self._require_initialized()
        handle = self._normalize_draft_handle(
            self._require_text("draft_handle", draft_handle)
        )
        with self._connect() as conn:
            if self._get_draft_row(conn, handle) is None:
                raise NotFoundError(f"Draft handle not found: {handle}")
            return self._load_draft_target_labels(conn, handle)

    def draft_origins_for_nodes(self, node_ids: Iterable[int]) -> dict[int, str]:
        """Map produced ``node_id → originating draft_handle`` for nodes that
        resolved a prenode (via ``draft_resolution_targets``); nodes with no
        prenode origin are absent. Batched so a prenode's 1:N node production can
        be collapsed in the change-log read."""
        ids = sorted({int(n) for n in node_ids})
        if not ids:
            return {}
        self._require_initialized()
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT resolved_node_id, draft_handle
                FROM draft_resolution_targets
                WHERE resolved_node_id IN ({placeholders})
                """,
                tuple(ids),
            ).fetchall()
        return {int(r["resolved_node_id"]): r["draft_handle"] for r in rows}

    def _load_stage_staleness(
        self, conn: sqlite3.Connection
    ) -> dict[str, dict[str, object]]:
        """Per-resolved-draft ``{stale, stale_products}``, derived in one pass.

        A Stage is the husk prenode's narrative; each resolution link records
        whether, after curation or the last actual narrative content edit, its
        product's content changed, the product was deleted, or the product was
        recorded on the resolved Stage. The Stage is stale iff any link is
        dirty. These are edit events: changing content back does not undo an
        earlier edit, and description, metadata and dependency changes leave
        the flag alone.

        Each dirty link is one ``{uid, label, label_snapshot, reason}`` entry:
        the product's ``uid`` from the link, its current ``label`` (``None``
        once the product is deleted) and the label it was recorded under.
        Dirty links whose node still exists report ``moved``; dirty links whose
        FK was nulled report ``vanished``. Neither a missing node nor a missing
        or differing ``resolved_hash`` independently makes a link dirty. Hashes
        remain available to their existing review and sharing consumers.

        Open and abandoned drafts have no narrative-to-graph contract and are
        absent from the map. Products are ordered as the resolution recorded
        them.
        """
        rows = conn.execute(
            """
            SELECT
                handle.draft_handle AS draft_handle,
                resolution.resolved_node_id AS resolved_node_id,
                resolution.resolved_node_uid AS uid,
                product.label AS label,
                resolution.resolved_label_snapshot AS label_snapshot,
                resolution.content_dirty AS content_dirty
            FROM draft_handles AS handle
            JOIN draft_resolution_targets AS resolution
                ON resolution.draft_handle = handle.draft_handle
            LEFT JOIN nodes AS product
                ON product.node_id = resolution.resolved_node_id
            WHERE handle.resolution_state = 'resolved'
            ORDER BY
                handle.draft_handle ASC,
                resolution.sort_order ASC,
                resolution.resolved_label_snapshot ASC
            """
        ).fetchall()
        staleness: dict[str, dict[str, object]] = {}
        for row in rows:
            entry = staleness.setdefault(
                row["draft_handle"], {"stale": False, "stale_products": []}
            )
            if not row["content_dirty"]:
                continue
            reason = "vanished" if row["resolved_node_id"] is None else "moved"
            entry["stale"] = True
            entry["stale_products"].append(  # type: ignore[union-attr]
                {
                    "uid": row["uid"],
                    "label": row["label"],
                    "label_snapshot": row["label_snapshot"],
                    "reason": reason,
                }
            )
        return staleness

    @staticmethod
    def _record_node_content_change(
        conn: sqlite3.Connection, node_id: int, *, is_prenode: bool
    ) -> None:
        """Apply a content edit or product deletion to resolved Stage-product links.

        A stable product edit or deletion dirties every resolved narrative of
        that node.
        Rewriting a prenode's narrative clears only that narrative's links,
        including products whose FK is already null. The caller holds the
        content write's transaction, so failure rolls both effects back.
        """
        if is_prenode:
            conn.execute(
                "UPDATE draft_resolution_targets SET content_dirty = 0 "
                "WHERE draft_handle IN ("
                "SELECT draft_handle FROM draft_handles "
                "WHERE origin_node_id = ? AND resolution_state = 'resolved')",
                (node_id,),
            )
        else:
            conn.execute(
                "UPDATE draft_resolution_targets SET content_dirty = 1 "
                "WHERE resolved_node_id = ? AND draft_handle IN ("
                "SELECT draft_handle FROM draft_handles "
                "WHERE resolution_state = 'resolved')",
                (node_id,),
            )

    def stage_staleness(self) -> dict[str, dict[str, object]]:
        """:meth:`_load_stage_staleness` over its own read connection."""
        self._require_initialized()
        with self._read_transaction() as conn:
            return self._load_stage_staleness(conn)

    def drifted_stage_handles(self) -> list[str]:
        """The handles of the resolved Stages that have drifted from their
        products and still have a narrative to update, in handle order.

        The ``stage_drift`` poke's handles and :meth:`count_stale_stages`'s
        count: the same pass the graph payload carries
        (:meth:`_load_stage_staleness`), less the Stages whose prenode has been
        deleted. Such a Stage still reads stale in the graph, and nothing an
        agent can do updates a narrative that is gone.
        """
        self._require_initialized()
        with self._read_transaction() as conn:
            staleness = self._load_stage_staleness(conn)
            narrated = {
                row["draft_handle"]
                for row in conn.execute(
                    "SELECT draft_handle FROM draft_handles "
                    "WHERE resolution_state = 'resolved' AND origin_node_id IS NOT NULL"
                ).fetchall()
            }
        return sorted(
            handle
            for handle, entry in staleness.items()
            if entry["stale"] and handle in narrated
        )

    def count_stale_stages(self) -> int:
        """How many resolved Stages with a narrative have drifted from their
        products (:meth:`drifted_stage_handles`).

        The attention-surface scalar beside ``count_approved_pending_curation``:
        one number, derived from the same pass the graph payload carries, so the
        status line and the poke cannot disagree about which Stages drifted.
        """
        return len(self.drifted_stage_handles())

    def _refuse_reemission_onto_closed_draft(
        self,
        conn: sqlite3.Connection,
        draft_handle: str,
        draft_row: sqlite3.Row | None = None,
    ) -> None:
        """Refuse a ``store_prenode`` onto a handle that has already resolved or
        been abandoned. A no-op for an open handle or one that does not exist.

        Both of ``store_prenode``'s branches reach here, because a closed handle
        is refused whether or not its prenode row is still present: the handle,
        not the node, is what is never reused.
        """
        if draft_row is None:
            draft_row = self._get_draft_row(conn, draft_handle)
        if draft_row is None or draft_row["resolution_state"] == "open":
            return
        if draft_row["resolution_state"] == "resolved":
            promoted = self._load_draft_target_labels(conn, draft_handle)
            into = f" into {', '.join(promoted)}" if promoted else ""
            raise ConflictError(
                f"Draft {draft_handle} is already resolved{into}. A content "
                "fix to a promoted node goes through the Curator repair path "
                "(store_node on the promoted node), not a prenode re-emit."
            )
        raise ConflictError(
            f"Draft {draft_handle} is already abandoned; emit under a new "
            "draft handle rather than re-opening it."
        )

    def _may_rework_prenode(self, conn, node, brief, carries_loop):
        if node["target_id"] != brief["target_id"]:
            return False
        if node["origin_role_set"] is None or node["origin_role_set"] == brief["role_set"]:
            return True
        origins = conn.execute(
            "SELECT new_value FROM change_log WHERE node_id = ? AND field = 'origin_brief'",
            (node["node_id"],),
        ).fetchall()
        ownerships = [json.loads(row[0]) for row in origins] or [{}]
        return all(carries_loop(conn, brief, owner, node["revision"]) for owner in ownerships)

    def store_prenode(
        self,
        *,
        label_stem: str,
        description: str,
        content: str,
        dependencies: Sequence[str] | None = None,
        paper_references: Sequence[str] | None = None,
        provenance_report_id: str | None = None,
        target: str | None = None,
        revision: int | None = None,
        role_set: str | None = None,
        brief: Mapping[str, Any] | None = None,
        carries_loop=None,
        actor: Actor = "agent",
        session_id: str | None = None,
    ) -> DraftWriteResult:
        """Emit or revise a prenode under ``target`` (a target id or label).

        Every prenode belongs to a target, so ``target`` is required: the agent
        surface fills it from the brief in hand, the human route takes it from the
        payload. ``revision`` is the brief's target-revision where a brief
        supplies one and the target's current revision otherwise.
        """
        self._require_initialized()
        description = self._require_text("description", description)
        content = self._require_text("content", content)
        if target is None:
            raise ValidationError(
                "Every prenode belongs to a target, so store_prenode needs one. "
                "An agent emits under the brief it holds, which supplies the "
                "target; the human route takes a target id or label."
            )
        draft_handle = self._normalize_draft_handle(label_stem)
        warnings: list[str] = []
        with self._write_transaction() as conn:
            if brief is not None:
                self.require_live_brief(brief["id"], conn=conn)
            target_id, current_revision = self._resolve_target_ref_in_conn(conn, target)
            if revision is None:
                revision = current_revision
            stable_collision = conn.execute(
                "SELECT 1 FROM nodes WHERE label = ? AND status != 'prenode'",
                (normalize_label(label_stem),),
            ).fetchone()
            if stable_collision is not None:
                warnings.append(
                    f"Stable label {normalize_label(label_stem)} already exists; OpenPhysics kept the explicit draft handle."
                )

            node_row = conn.execute("SELECT * FROM nodes WHERE label = ?", (draft_handle,)).fetchone()
            now = utc_now()
            dep_ids, dep_warnings = self._resolve_dependencies(
                conn,
                dependencies or [],
                allow_drafts=True,
                surface="prenode",
            )
            warnings.extend(dep_warnings)
            paper_refs, paper_ref_warnings = self._normalize_paper_references(
                paper_references, label=draft_handle
            )
            warnings.extend(paper_ref_warnings)

            declared_dependency_labels = self._normalize_ordered_text_list(dependencies)
            if node_row is None:
                # A handle outlives its prenode: `draft_handles.origin_node_id`
                # is ON DELETE SET NULL, so deleting a husk's node row leaves the
                # handle behind. Without this the insert below would collide on
                # the `draft_handle` primary key and surface a raw
                # sqlite3.IntegrityError. Handles are never reused, which is the
                # same rule the revise branch enforces — so it is the same
                # refusal, not a second one.
                self._refuse_reemission_onto_closed_draft(conn, draft_handle)
                node_id = self._insert_node_row(
                    conn,
                    label=draft_handle,
                    description=description,
                    content=content,
                    status="prenode",
                    review_state="unreviewed",
                    reviewed_at=None,
                    reviewed_by=None,
                    flagged=0,
                    flag_reason=None,
                    created_at=now,
                    created_by=actor,
                    updated_at=now,
                    status_changed_at=now,
                    status_changed_by=actor,
                    notes="",
                    paper_references=json.dumps(paper_refs),
                    provenance_report_id=provenance_report_id,
                    target_id=target_id,
                    revision=revision,
                    origin_role_set=role_set,
                )
                conn.execute(
                    """
                    INSERT INTO draft_handles (
                        draft_handle, uid, origin_node_id, target_id, revision,
                        resolution_state,
                        description, declared_dependencies, resolution_note,
                        created_at, updated_at, resolved_at, resolved_by
                    )
                    VALUES (?, ?, ?, ?, ?, 'open', ?, ?, NULL, ?, ?, NULL, NULL)
                    """,
                    (
                        draft_handle,
                        new_uid("stage"),
                        node_id,
                        target_id,
                        int(revision),
                        description,
                        json.dumps(declared_dependency_labels),
                        now,
                        now,
                    ),
                )
                self._replace_dependencies(conn, node_id, dep_ids, label=draft_handle)
                self._log_change(
                    conn,
                    node_id,
                    draft_handle,
                    "create",
                    actor,
                    created_at=now,
                    session_id=session_id,
                )
            else:
                node_id = node_row["node_id"]
                draft_row = self._get_draft_row(conn, draft_handle)
                if draft_row is None:
                    raise ConflictError(f"Draft bookkeeping missing for {draft_handle}")
                self._refuse_reemission_onto_closed_draft(conn, draft_handle, draft_row)

                # Prenode-loop ownership: a prenode is the durable product of one
                # author↔critic loop and may be revised in place only by a later
                # round of that originating loop. The loop is identified by the
                # emitting author's (target_id, origin_role_set).
                # A re-emission from a different author, or the same author working a
                # different target, must not mutate it. Revision is deliberately
                # excluded: a later target-revision by the same author
                # keeps the same node (the revision-scoped judgment reads re-earn
                # APPROVED per revision).
                #
                # The target half is unconditional: every emission names one, and
                # the prenode's is the target it belongs to for the row's life —
                # which is also what keeps the Stage's stored `(target_id,
                # revision)` equal to its prenode's. The role-set half is checked
                # when both sides are loop-attributed; a human emission carries no
                # role-set, and the backfill below adopts the loop on the first
                # brief-bound re-emission of a still-unowned prenode.
                existing_target = node_row["target_id"]
                existing_owner = node_row["origin_role_set"]
                if target_id != existing_target:
                    raise ConflictError(
                        f"Prenode {draft_handle} was emitted for target "
                        f"{existing_target!r}; an emission for {target_id!r} may "
                        "not alter it. Emit under a different draft handle."
                    )
                if (
                    existing_owner is not None
                    and role_set is not None
                    and existing_owner != role_set
                    and not (brief and self._may_rework_prenode(conn, node_row, brief, carries_loop))
                ):
                    raise ConflictError(
                        f"Prenode {draft_handle} belongs to loop "
                        f"(target={existing_target!r}, role_set={existing_owner!r}); "
                        f"emission from role_set={role_set!r} "
                        "may not alter it. Emit under a different draft handle."
                    )

                changed_fields: dict[str, tuple[str | None, str | None]] = {}
                substantive = False
                if node_row["description"] != description:
                    changed_fields["description"] = (node_row["description"], description)
                if node_row["content"] != content:
                    changed_fields["content"] = (node_row["content"], content)
                    substantive = True
                old_dependencies = self._load_dependency_labels(conn, node_id)
                new_dependencies = self._labels_for_ids(conn, dep_ids)
                if old_dependencies != new_dependencies:
                    changed_fields["dependencies"] = (
                        self._dump_list(old_dependencies),
                        self._dump_list(new_dependencies),
                    )
                    substantive = True

                current_paper_refs = self._load_json_string_list(
                    node_row["paper_references"]
                )
                new_paper_refs = current_paper_refs
                paper_refs_changed = False
                if paper_references is not None and paper_refs != current_paper_refs:
                    new_paper_refs = paper_refs
                    changed_fields["paper_references"] = (
                        json.dumps(current_paper_refs),
                        json.dumps(new_paper_refs),
                    )
                    paper_refs_changed = True

                if paper_refs_changed:
                    self._update_node_columns(
                        conn,
                        node_id,
                        description=description,
                        content=content,
                        paper_references=json.dumps(new_paper_refs),
                        updated_at=now,
                    )
                else:
                    self._update_node_columns(
                        conn,
                        node_id,
                        description=description,
                        content=content,
                        updated_at=now,
                    )
                # Backfill the loop owner on re-emission only when the prenode is
                # still unowned (first emitted by the human via the HTTP path,
                # then re-emitted by an agent under a brief). The emission-time
                # owner is authoritative — never overwritten — so a later round's
                # re-emission keeps the prenode on the loop that first owned it.
                # The revision rides along: the adopting loop is the one that
                # produced the content now on the row.
                if role_set is not None and node_row["origin_role_set"] is None:
                    self._update_node_columns(
                        conn,
                        node_id,
                        revision=revision,
                        origin_role_set=role_set,
                    )
                    self._advance_stage_revision(conn, draft_handle, revision)
                    self._log_change(
                        conn,
                        node_id,
                        draft_handle,
                        "adopt_ownership",
                        "system",
                        field="origin_role_set",
                        new_value=role_set,
                        created_at=now,
                        session_id=session_id,
                    )
                # Track the current loop's revision. A later target-revision by the
                # same owner (a re-emission after a bump) keeps the same prenode but must
                # advance `revision` to the re-emitting loop's, so the completion
                # gate (`unapproved_products_for_target`, revision-scoped) sees
                # it in the current revision and its round report can back-link it
                # (the revision guard tests the current revision, not the emission
                # one). The freeze markers are `origin_role_set` and `target_id`,
                # checked above — `revision` is not frozen; it names the current
                # loop. The Stage's stored revision moves with the prenode's, so a
                # Stage still names the loop its narrative describes once the
                # prenode row is gone.
                #
                # Only a loop-attributed emitter advances it. A human re-emission
                # through `POST /prenode-node` carries no role-set, so it is not
                # the owning loop re-producing the content: it revises the text in
                # place and leaves the prenode where the loop put it, rather than
                # dragging a prior revision's prenode into the current revision's
                # completion gate as unapproved.
                elif role_set is not None and node_row["revision"] != revision:
                    old_revision = node_row["revision"]
                    self._update_node_columns(
                        conn,
                        node_id,
                        revision=revision,
                    )
                    self._advance_stage_revision(conn, draft_handle, revision)
                    self._log_change(
                        conn,
                        node_id,
                        draft_handle,
                        "readvance_revision",
                        "system",
                        field="revision",
                        old_value=str(old_revision) if old_revision is not None else None,
                        new_value=str(revision),
                        created_at=now,
                        session_id=session_id,
                    )
                conn.execute(
                    """
                    UPDATE draft_handles
                    SET description = ?, declared_dependencies = ?, updated_at = ?
                    WHERE draft_handle = ?
                    """,
                    (
                        description,
                        json.dumps(declared_dependency_labels),
                        now,
                        draft_handle,
                    ),
                )
                self._replace_dependencies(conn, node_id, dep_ids, label=draft_handle)
                if substantive:
                    # No ``reason``: the subject is a prenode, so the ``unverify``
                    # arm this would record against cannot fire — a prenode's status
                    # is never ``verified``.
                    self._invalidate_self_review(conn, node_id, actor="system", now=now)
                    # A prenode is never a flag tip and nothing downstream of one
                    # can be verified, so the walk only resets stale reviews, and
                    # only on the direct dependents.
                    self._invalidate_downstream(
                        conn, node_id, actor="system",
                        reason=f"upstream modified: {draft_handle}",
                        cascade=self._new_cascade_mark(draft_handle),
                    )
                for field, (old_value, new_value) in changed_fields.items():
                    self._log_change(
                        conn,
                        node_id,
                        draft_handle,
                        "update",
                        actor,
                        field=field,
                        old_value=old_value,
                        new_value=new_value,
                        created_at=now,
                        session_id=session_id,
                    )

            if brief and (node_row is None or node_row["origin_role_set"] is None):
                self._log_change(
                    conn, node_id, draft_handle, "adopt_ownership", "system", field="origin_brief",
                    new_value=json.dumps({"id": brief["id"], "revision": brief["revision"]}),
                    created_at=now, session_id=session_id,
                )
            node = self._load_node(conn, node_id)
            draft = self._draft_record(conn, self._get_draft_row(conn, draft_handle))
        return DraftWriteResult(draft=draft, node=node, warnings=warnings)

    def update_prenode_text(
        self,
        *,
        draft_handle: str,
        field: str | None = None,
        value: str | None = None,
        expected_value: str | None = None,
    ) -> dict[str, Any]:
        """Apply one human text edit without re-emitting the author's product.

        The draft's lifecycle, loop ownership, dependencies and target revision
        stay where the author put them. A resolved husk remains an editable
        narrative of its products; a still-open prenode retains the ordinary
        substantive-edit review invalidation.
        """
        self._require_initialized()
        if not isinstance(field, str) or field not in {"description", "content"}:
            raise ValidationError("Prenode text field must be description or content.")
        if not isinstance(value, str):
            raise ValidationError("value must be a string.")
        if expected_value is not None and not isinstance(expected_value, str):
            raise ValidationError("expected_value must be a string.")
        text = self._require_text(field, value)
        handle = self._normalize_draft_handle(
            self._require_text("draft_handle", draft_handle)
        )
        with self._write_transaction(expected=(ConflictError, NotFoundError)) as conn:
            draft_row = self._get_draft_row(conn, handle)
            if draft_row is None:
                raise NotFoundError(f"Draft handle not found: {handle}")
            if draft_row["origin_node_id"] is None:
                raise ValidationError(f"Prenode {handle} has no remaining text to edit.")
            subject = self._get_node_row(conn, int(draft_row["origin_node_id"]))
            if expected_value is not None and subject[field] != expected_value:
                raise ConflictError(
                    f"Prenode {handle} {field} changed elsewhere; reload before saving."
                )
            self._edit_prenode_text_in_conn(conn, subject, {field: text}, now=utc_now())
            # Return the same shape as get_node_full, from this write snapshot:
            # a second writer cannot race a separate read after the save.
            draft_row = self._get_draft_row(conn, handle)
            target_labels = self._load_draft_target_labels(conn, handle)
            detail = (
                self._draft_record(conn, draft_row)
                if draft_row["resolution_state"] == "resolved" and len(target_labels) > 1
                else self._load_human_node_detail(conn, subject["node_id"], draft_row=draft_row)
            )
            return {"field": field, "value": text, "detail": detail}

    def _edit_prenode_text_in_conn(
        self,
        conn: sqlite3.Connection,
        subject: sqlite3.Row,
        proposed: Mapping[str, str],
        *,
        now: str,
    ) -> None:
        """Shared human amendment path for direct edits and accepted proposals."""
        if subject["status"] != "prenode" or set(proposed) - {"description", "content"}:
            raise ValidationError("Only prenode description and content can be amended.")
        changed = {name: value for name, value in proposed.items() if value != subject[name]}
        if not changed:
            return
        node_id = int(subject["node_id"])
        draft_row = conn.execute(
            "SELECT * FROM draft_handles WHERE origin_node_id = ?", (node_id,)
        ).fetchone()
        if draft_row is None:
            raise ValidationError(f"Draft bookkeeping missing for {subject['label']}")
        self._update_node_columns(conn, node_id, updated_at=now, **changed)
        conn.execute(
            "UPDATE draft_handles SET description = ?, updated_at = ? WHERE draft_handle = ?",
            (changed.get("description", subject["description"]), now, draft_row["draft_handle"]),
        )
        if draft_row["resolution_state"] == "open" and "content" in changed:
            self._invalidate_self_review(conn, node_id, actor="system", now=now)
            self._invalidate_downstream(
                conn, node_id, actor="system",
                reason=f"upstream modified: {draft_row['draft_handle']}",
                cascade=self._new_cascade_mark(draft_row["draft_handle"]),
            )
        elif draft_row["resolution_state"] == "resolved":
            # Preserve hash bookkeeping for both text fields. Only an actual
            # content edit clears dirtiness, at _update_node_columns above.
            self._stamp_resolution_hashes_for_handle(conn, draft_row["draft_handle"])
        for name, value in changed.items():
            self._log_change(
                conn, node_id, subject["label"], "update", "human",
                field=name, old_value=subject[name], new_value=value, created_at=now,
            )

    def mark_draft_resolved(
        self,
        *,
        draft_handle: str,
        resolution_state: DraftResolutionState,
        note: str | None = None,
        actor: Actor = "agent",
    ) -> DraftWriteResult:
        """Finalize a draft's lifecycle.

        The resolution targets are recorded *eagerly* by ``store_node(draft_handle=...)``
        as the curator creates each stable node, so this method no longer builds that
        list. For ``resolved`` it validates the accumulated ``draft_resolution_targets``
        rows (≥1, all stable non-prenode) and flips ``open → resolved``; for
        ``abandoned`` it records the note and flips ``open → abandoned``, and
        refuses a Stage that lists a product that still exists
        (:meth:`_listed_products`): an abandoned Stage takes no product, so a
        listed one could never be replaced.
        """
        return self._mark_draft_resolved(
            draft_handle=draft_handle,
            resolution_state=resolution_state,
            note=note,
            actor=actor,
        )

    def _mark_draft_resolved(
        self,
        *,
        draft_handle: str,
        resolution_state: DraftResolutionState,
        note: str | None,
        actor: Actor,
        deleting: bool = False,
    ) -> DraftWriteResult:
        """:meth:`mark_draft_resolved`, its refusal of an abandon over listed
        products told as the author's deletion where ``deleting`` is set
        (:meth:`delete_prenode`): the author has no tool that resolves."""
        self._require_initialized()
        if resolution_state not in {"resolved", "abandoned"}:
            raise ValidationError("Drafts may only be marked resolved or abandoned.")
        # Every refusal below is re-checked inside the transaction and is an
        # ordinary outcome, not a storage failure.
        with self._write_transaction(
            expected=(ConflictError, NotFoundError, ValidationError)
        ) as conn:
            draft_handle = self._normalize_draft_handle(draft_handle)
            draft_row = self._get_draft_row(conn, draft_handle)
            if draft_row is None:
                raise NotFoundError(f"Draft handle not found: {draft_handle}")
            if draft_row["resolution_state"] != "open":
                raise ConflictError(f"Draft {draft_handle} is already {draft_row['resolution_state']}")
            now = utc_now()
            if resolution_state == "resolved":
                target_rows = conn.execute(
                    """
                    SELECT drt.resolved_node_id, n.label, n.status
                    FROM draft_resolution_targets drt
                    JOIN nodes n ON n.node_id = drt.resolved_node_id
                    WHERE drt.draft_handle = ?
                    ORDER BY drt.sort_order
                    """,
                    (draft_handle,),
                ).fetchall()
                if not target_rows:
                    raise ValidationError(
                        f"Cannot resolve {draft_handle}: no stable nodes recorded. "
                        "Create the node(s) via store_node(draft_handle=...) first."
                    )
                for row in target_rows:
                    if row["status"] == "prenode":
                        raise ValidationError("Draft resolution targets must be stable nodes.")
                conn.execute(
                    """
                    UPDATE draft_handles
                    SET resolution_state = 'resolved', resolution_note = ?, resolved_at = ?, resolved_by = ?
                    WHERE draft_handle = ?
                    """,
                    (note, now, actor, draft_handle),
                )
                self._carry_origin_report_to_targets(
                    conn,
                    origin_node_id=draft_row["origin_node_id"],
                    target_node_ids=[row["resolved_node_id"] for row in target_rows],
                    now=now,
                )
            else:
                note_value = self._require_text("note", note or "")
                listed = self._listed_products(conn, draft_handle)
                if listed:
                    labels = _label_list([product["label"] for product in listed])
                    if deleting:
                        # The refusal of the author's deletion of a prenode whose Stage lists products.
                        raise ConflictError(
                            f"{draft_handle} already has nodes created from it "
                            f"({labels}), so it cannot be deleted."
                        )
                    # The refusal to abandon a Stage that lists products.
                    raise ConflictError(
                        f"{draft_handle} already has nodes created from it "
                        f"({labels}), so it cannot be abandoned. Mark it resolved "
                        "instead."
                    )
                conn.execute(
                    """
                    UPDATE draft_handles
                    SET resolution_state = 'abandoned', resolution_note = ?, resolved_at = ?, resolved_by = ?
                    WHERE draft_handle = ?
                    """,
                    (note_value, now, actor, draft_handle),
                )
            self._log_change(
                conn,
                draft_row["origin_node_id"],
                draft_handle,
                "resolve_draft",
                actor,
                field="draft_handles.resolution_state",
                old_value="open",
                new_value=resolution_state,
                created_at=now,
            )
            draft = self._draft_record(conn, self._get_draft_row(conn, draft_handle))
            node = self._load_node(conn, draft_row["origin_node_id"]) if draft_row["origin_node_id"] else None
        return DraftWriteResult(draft=draft, node=node)

    def delete_prenode(
        self,
        *,
        draft_handle: str,
        session_key: str | None,
        target_id: str | None = None,
        brief: Mapping[str, Any] | None = None,
        carries_loop=None,
        note: str | None = None,
        actor: Actor = "agent",
    ) -> DraftWriteResult:
        """Author-facing prenode deletion, gated to the caller's own set.

        The row survives: deletion is the ``open → abandoned`` lifecycle flip
        (via :meth:`mark_draft_resolved`, whose refusal of a Stage that lists a
        product is told here as a deletion's), so the queue, the open-draft listings
        and the completion gate all drop the prenode while its history — the
        ``product_judgments`` rows included — stays readable. A targeted
        dispatch may delete an open prenode it can revise. A dispatch with no
        target falls back to the emission artifact record — only the dispatch whose ``session_key``
        recorded the ``prenode`` artifact for this handle may delete it.
        ``note`` records the author's reason in place of the bare default. The
        agent-facing confirm renders this as a deletion; the lifecycle detail
        is a backend concern.
        """
        self._require_initialized()
        handle = self._normalize_draft_handle(draft_handle)
        with self.atomic_write_batch(expected=(ConflictError, ValidationError, NotFoundError)) as conn:
            if brief:
                self.require_live_brief(brief["id"], conn=conn)
            node = conn.execute(
                "SELECT n.* FROM nodes n JOIN draft_handles dh ON dh.origin_node_id = n.node_id "
                "WHERE dh.draft_handle = ? AND dh.resolution_state = 'open'", (handle,)
            ).fetchone()
            if target_id is not None:
                owned = node is not None and node["target_id"] == target_id and (
                    brief is None or self._may_rework_prenode(conn, node, brief, carries_loop)
                )
            else:
                owned = session_key is not None and any(
                    entry["kind"] == "prenode" and entry["ref"] == handle
                    for entry in self.list_session_artifacts(session_key)
                )
            if not owned:
                raise ConflictError(f"Only the agent that emitted {handle} may delete it.")
            return self._mark_draft_resolved(
                draft_handle=handle, resolution_state="abandoned",
                note=note or "Deleted by its author.", actor=actor, deleting=True,
            )

    def list_my_prenodes(
        self, *, session_key: str | None, target_id: str | None = None
    ) -> list[DraftHandleRecord]:
        """The author's open prenodes, in emission order.

        The worklist includes the dispatch's target's open prenodes, whichever
        round emitted them, and for a dispatch with no
        target the ``prenode`` artifact records of that dispatch alone (the same
        bucket ``comm.write_report`` drains), keeping the handles still open —
        a deleted or curated prenode drops out either way. Re-emissions dedupe
        to their first position. Empty when a targetless dispatch has no session
        key or has already reported.
        """
        self._require_initialized()
        handles: list[str] = (
            list(self._open_prenode_handles_for_target(target_id))
            if target_id is not None
            else []
        )
        if session_key:
            # The dispatch's own emissions, for a targetless dispatch and for
            # a prenode that no longer carries the target.
            for entry in self.list_session_artifacts(session_key):
                if entry["kind"] == "prenode" and entry["ref"] not in handles:
                    handles.append(entry["ref"])
        if not handles:
            return []
        open_drafts = {
            record.draft_handle: record for record in self.list_drafts()
        }
        return [open_drafts[h] for h in handles if h in open_drafts]

    def _open_prenode_handles_for_target(self, target_id: str) -> list[str]:
        """Handles of ``target_id``'s open prenodes, in emission order.

        The membership half of
        :meth:`open_prenode_approval_rows_for_target` — the set the completion
        gate counts — without its revision scope, so a bumped target's earlier
        rounds stay in the author's hands.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT dh.draft_handle
                FROM nodes n
                JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                WHERE n.status = 'prenode'
                  AND dh.resolution_state = 'open'
                  AND n.target_id = ?
                ORDER BY n.node_id ASC
                """,
                (target_id,),
            ).fetchall()
        return [row["draft_handle"] for row in rows]

    def _draft_record(self, conn: sqlite3.Connection, row: sqlite3.Row | None) -> DraftHandleRecord:
        if row is None:
            raise NotFoundError("Draft handle not found.")
        origin_label = None
        description = row["description"]
        content = None
        dependencies: list[str] = []
        repair_deleted_dependencies: list[str] = []
        paper_references: list[str] = []
        origin_target_id = None
        origin_target_state = None
        if row["origin_node_id"] is not None:
            origin_row = self._get_node_row(conn, row["origin_node_id"])
            origin_label = origin_row["label"]
            # The editable body is authoritative while the origin survives.
            # Older accepted proposals updated only that row's description.
            description = origin_row["description"]
            content = origin_row["content"]
            dependencies = self._load_dependency_labels(conn, row["origin_node_id"])
            if row["resolution_state"] == "open":
                repair_deleted_dependencies = self._repair_deleted_dependencies(conn, row["origin_node_id"])
            paper_references = self._load_json_string_list(origin_row["paper_references"])
            origin_target_id = origin_row["target_id"]
            if origin_target_id is not None:
                target_row = conn.execute(
                    "SELECT state FROM targets WHERE id = ?", (origin_target_id,)
                ).fetchone()
                origin_target_state = (
                    target_row["state"] if target_row is not None else None
                )
        return DraftHandleRecord(
            draft_handle=row["draft_handle"],
            resolution_state=row["resolution_state"],
            resolution_note=row["resolution_note"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
            resolved_by=row["resolved_by"],
            origin_label=origin_label,
            dependencies=dependencies,
            repair_deleted_dependencies=repair_deleted_dependencies,
            target_labels=self._load_draft_target_labels(conn, row["draft_handle"]),
            paper_references=paper_references,
            do_not_build_references=self._match_do_not_build_refs(conn, paper_references),
            description=description,
            content=content,
            origin_target_id=origin_target_id,
            origin_target_state=origin_target_state,
            hash=(
                node_judged_hash(conn, int(row["origin_node_id"]))
                if row["origin_node_id"] is not None
                else None
            ),
        )

    def _sync_draft_dependencies(
        self, conn: sqlite3.Connection, handle: str, dependencies: Sequence[str], *, now: str
    ) -> None:
        conn.execute(
            "UPDATE draft_handles SET declared_dependencies = ?, updated_at = ? WHERE draft_handle = ?",
            (json.dumps(list(dependencies)), now, handle),
        )

    def _repair_deleted_dependencies(self, conn: sqlite3.Connection, node_id: int) -> list[str]:
        rows = conn.execute(
            """
            SELECT operation, field, cascade_id, cascade_anchor_label, old_value, new_value, reason
            FROM change_log
            WHERE node_id = ? AND operation = 'update' AND field = 'dependencies'
              AND cascade_id IS NOT NULL AND cascade_anchor_label IS NOT NULL
            ORDER BY id
            """,
            (node_id,),
        )
        removed: dict[str, None] = {}
        for row in rows:
            label = deleted_dependency_label(dict(row))
            if label is not None:
                removed[label] = None
        return list(removed)

    def shared_draft_dependencies_before_removal(
        self, conn: sqlite3.Connection, input_uids: set[str]
    ) -> dict[str, dict[str, str]]:
        """Snapshot the edges of prenodes on inputs a sharing install can remove."""
        if not input_uids:
            return {}
        rows = conn.execute(
            """
            WITH affected(node_id) AS (
                SELECT DISTINCT edge.node_id
                FROM nodes AS upstream
                JOIN dependencies AS edge ON edge.depends_on_node_id = upstream.node_id
                JOIN nodes AS draft ON draft.node_id = edge.node_id
                WHERE upstream.uid IN (SELECT value FROM json_each(?))
                  AND draft.status = 'prenode'
            )
            SELECT draft.uid, upstream.uid AS input_uid, upstream.label
            FROM affected
            JOIN nodes AS draft ON draft.node_id = affected.node_id
            JOIN dependencies AS edge ON edge.node_id = draft.node_id
            JOIN nodes AS upstream ON upstream.node_id = edge.depends_on_node_id
            ORDER BY draft.uid, upstream.label
            """,
            (json.dumps(sorted(input_uids)),),
        )
        before: dict[str, dict[str, str]] = {}
        for row in rows:
            before.setdefault(row["uid"], {})[row["input_uid"]] = row["label"]
        return before

    def finish_shared_draft_dependency_repairs(
        self,
        conn: sqlite3.Connection,
        before: Mapping[str, Mapping[str, str]],
        *,
        input_uids: set[str],
        deletion_cascades: Mapping[str, CascadeMark],
        written_nodes: set[str],
        written_stages: set[str],
    ) -> bool:
        """Repair surviving open declarations after the install's graph writes."""
        now = utc_now()
        cascades = dict(deletion_cascades)
        changed = False
        for uid, old_inputs in before.items():
            drafts = conn.execute(
                """
                SELECT n.node_id, n.label, dh.draft_handle, dh.uid, dh.declared_dependencies
                FROM nodes n JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                WHERE n.uid = ? AND n.status = 'prenode' AND dh.resolution_state = 'open'
                """,
                (uid,),
            ).fetchall()
            if not drafts:
                continue
            node_id = drafts[0]["node_id"]
            final_inputs = {
                row["uid"]: row["label"]
                for row in conn.execute(
                    """
                    SELECT n.uid, n.label
                    FROM dependencies d JOIN nodes n ON n.node_id = d.depends_on_node_id
                    WHERE d.node_id = ? ORDER BY n.label
                    """,
                    (node_id,),
                )
            }
            lost = [key for key in old_inputs if key in input_uids and key not in final_inputs]
            final_labels = list(final_inputs.values())
            for draft in drafts:
                if lost or draft["uid"] in written_stages:
                    if self._load_json_string_list(draft["declared_dependencies"]) != final_labels:
                        self._sync_draft_dependencies(conn, draft["draft_handle"], final_labels, now=now)
                        changed = True
            for input_uid in lost:
                # The deletion helper audited unwritten nodes when it cut the edge.
                if input_uid in deletion_cascades and uid not in written_nodes:
                    continue
                label = old_inputs[input_uid]
                if input_uid not in cascades:
                    cascades[input_uid] = self._new_cascade_mark(label)
                self._log_change(
                    conn, node_id, drafts[0]["label"], "update", "human",
                    field="dependencies",
                    old_value=self._dump_list(list(old_inputs.values())),
                    new_value=self._dump_list(final_labels),
                    created_at=now, cascade=cascades[input_uid],
                    reason=f"upstream deleted: {label}",
                )
        return changed

    def _load_draft_target_labels(self, conn: sqlite3.Connection, draft_handle: str) -> list[str]:
        labels: list[str] = []
        for row in conn.execute(
            """
            SELECT resolved_label_snapshot, resolved_node_id
            FROM draft_resolution_targets
            WHERE draft_handle = ?
            ORDER BY sort_order ASC, resolved_label_snapshot ASC
            """,
            (draft_handle,),
        ).fetchall():
            if row["resolved_node_id"] is None:
                labels.append(row["resolved_label_snapshot"])
            else:
                labels.append(self._get_node_row(conn, row["resolved_node_id"])["label"])
        return labels

    def _draft_origin_node_id(
        self, conn: sqlite3.Connection, draft_handle: str | None
    ) -> int | None:
        """The origin prenode's ``node_id`` for ``draft_handle``, or ``None``.

        ``None`` covers both a handle that does not exist and one whose prenode
        row was deleted (``origin_node_id`` is ON DELETE SET NULL)."""
        if draft_handle is None:
            return None
        draft_row = self._get_draft_row(conn, self._normalize_draft_handle(draft_handle))
        return draft_row["origin_node_id"] if draft_row is not None else None

    def _resolve_draft_target(
        self, conn: sqlite3.Connection, draft_handle: str
    ) -> tuple[str, int]:
        """Return the Stage's stored ``(target_id, revision)`` for ``draft_handle``.

        Used by ``store_node(draft_handle=...)`` to inherit the workflow target a
        curated stable node serves — and the loop (target-revision) it was produced
        under — from the Stage it resolves. Read off ``draft_handles`` rather than
        the prenode row, which is the stored hierarchy: the pair is there whether
        or not the prenode still is.
        """
        draft_handle = self._normalize_draft_handle(draft_handle)
        draft_row = self._get_draft_row(conn, draft_handle)
        if draft_row is None:
            raise NotFoundError(f"Draft handle not found: {draft_handle}")
        return draft_row["target_id"], int(draft_row["revision"])

    def _require_curatable(
        self,
        conn: sqlite3.Connection,
        draft_handle: str,
        *,
        actor: Actor = "agent",
        override_review: bool = False,
    ) -> str | None:
        """Refuse promotion of a prenode the Curator may not yet curate.

        Two conditions, both enforced here rather than at the MCP tool because
        promotion arrives through four paths — ``graph.store_node``,
        ``graph.store_nodes_batch``, and the daemon's ``POST /node`` and
        ``POST /nodes/batch`` — which all funnel through ``_store_node_internal``.

        The conditions bind an ``open`` Stage. A ``resolved`` Stage is past
        curation: a product recorded on it joins the Stage
        (:meth:`_record_draft_resolution_target`), with no prenode to approve
        and no loop to wait on. An ``abandoned`` Stage takes no product and is
        refused here in the recording's own words. An agent's
        ``override_review`` is refused first, whatever the Stage's state.

        **A curation basis.** The prenode has one in
        :meth:`_curation_bases_in_conn`, the derivation the curator poke, the
        counters and the queue's tag read, so none of them can disagree with this
        gate about a prenode: ``approved``, its standing judgment (the latest in
        a closed round of the target's current revision, whichever Critic cast
        it) counting and clearing the threshold, or, while Critic review is off,
        ``review_off``, a prenode of its target's current revision with no
        counting judgment. A prenode with neither is refused as not
        Critic-APPROVED.

        **Target ``completed``.** Approval is revoked by a target-revision bump,
        so curating mid-loop could mint stable nodes from prenodes a later bump
        would un-approve. Waiting until the loop concludes makes the prenode set
        final before anything is promoted.

        ``override_review`` is the user's escape hatch — the PI arbitrating over
        a Critic's objection — and is refused for ``actor='agent'``: an agent
        that could wave the gate away has no gate. The refusal text names the
        override only when the caller is the human, so the option never reaches
        an agent's context as something it might try.

        Returns the prenode's basis, or ``None`` where it has none: a resolved
        Stage, a Stage whose prenode is gone, or a prenode the override carries
        past the gate without one. The write records a promotion on
        ``review_off``.
        """
        if override_review and actor != "human":
            raise ValidationError(
                "override_review is the user's decision to record; an agent "
                "cannot set it. Escalate to the user instead."
            )
        handle = self._normalize_draft_handle(draft_handle)
        draft_row = self._get_draft_row(conn, handle)
        if draft_row is None:
            raise NotFoundError(f"Draft handle not found: {handle}")
        if draft_row["resolution_state"] == "resolved":
            return None
        if draft_row["resolution_state"] == "abandoned":
            raise self._closed_stage_refusal(handle, draft_row["resolution_state"])
        origin_node_id = draft_row["origin_node_id"]
        if origin_node_id is None:
            return None
        origin = conn.execute(
            "SELECT node_id, target_id, status FROM nodes WHERE node_id = ?",
            (origin_node_id,),
        ).fetchone()
        if origin is None or origin["status"] != "prenode":
            return None

        config = self.load_config()
        threshold = (config.get("workflow") or {}).get("verdict_threshold") or "WARNING"
        basis = self._curation_bases_in_conn(
            conn,
            draft_handles=[handle],
            verdict_threshold=threshold,
            review_off=review_is_off(config),
        ).get(handle)
        if basis is None and not override_review:
            # The curation refusal's sentence on what a prenode needs.
            raise ConflictError(
                f"Prenode {handle} is not Critic-APPROVED, so it cannot be curated "
                f"into a graph node. It needs a latest closed-round verdict in the "
                f"target's current revision that is at its current content and "
                f"clears {threshold}."
                + self._override_hint(actor)
            )

        target_id = origin["target_id"]
        target = conn.execute(
            "SELECT state FROM targets WHERE id = ?", (target_id,)
        ).fetchone()
        if target is not None and target["state"] != "completed" and not override_review:
            raise ConflictError(
                f"Prenode {handle} belongs to target {target_id!r}, which is "
                f"{target['state']!r}. Curation runs once the target is completed: "
                f"until then a later revision can still withdraw its approval."
                + self._override_hint(actor)
            )
        return basis

    @staticmethod
    def _override_hint(actor: Actor) -> str:
        """The override's discovery path, for the human only.

        A user who hits the gate should learn the escape hatch exists; an agent
        should not, since it may not use it and a named option in its context is
        an invitation to try.
        """
        if actor != "human":
            return ""
        return (
            " Pass override_review=true to promote it anyway on your own "
            "judgement; the override is recorded against the node."
        )

    @staticmethod
    def _closed_stage_refusal(draft_handle: str, resolution_state: str) -> ConflictError:
        """The refusal of a product on a Stage that takes none.

        The curation gate and the recording both raise it, in these words.
        """
        return ConflictError(
            f"Draft {draft_handle} is already {resolution_state}; "
            "cannot record a new resolution target."
        )

    @staticmethod
    def _label_held_refusal(draft_handle: str, label: str) -> ConflictError:
        """The refusal of a product under a label another existing product of
        the Stage is recorded under, on an open Stage and on a resolved one.

        Renaming *this* node is the remedy: the other product's recorded label
        is a snapshot and does not follow a rename, so renaming it frees
        nothing.
        """
        return ConflictError(
            f"Draft {draft_handle} already records another product under "
            f"the label {label}. Recording this node under it would take "
            f"that product off the Stage; rename this node first."
        )

    def _record_draft_resolution_target(
        self,
        conn: sqlite3.Connection,
        draft_handle: str,
        node_id: int,
        label: str,
        *,
        actor: Actor,
    ) -> None:
        """Eagerly record that ``draft_handle`` resolved into stable node ``node_id``.

        Called from ``store_node(draft_handle=...)`` at node-creation time so each
        resolution product is linked the moment it exists (no orphan window).
        A ``resolved`` Stage takes the product by :meth:`_join_resolved_stage`;
        an ``abandoned`` one refuses it. What follows is the ``open`` Stage's
        recording.
        Idempotent on the ``(draft_handle, resolved_label_snapshot)`` PK so a
        re-run for the same node does not raise. ``sort_order`` is
        ``MAX(sort_order) + 1`` over the handle's existing rows, so an insert
        always lands strictly after every recorded product and a re-run — which
        takes the ``DO UPDATE`` arm and leaves ``sort_order`` untouched — keeps
        its original position.

        The row also carries the product's ``uid``, unique per handle, which is
        what the row keeps once the node is deleted. A product recorded here and
        then renamed before the draft resolves reaches the update branch by that
        uid instead of the PK, so the handle keeps one row per product whichever
        label the curation names it by. Every arm stamps ``resolved_hash`` with
        the product's hash as this curation finds it and starts the link clean.
        Open drafts do not accumulate content dirtiness before resolution.

        The handle's two unique keys — the primary key on the label snapshot and
        ``UNIQUE(draft_handle, resolved_node_uid)`` — can disagree about which row
        a write belongs to, so the one case where they do is refused before either
        write: the label this curation names is already the recorded snapshot of a
        *different* product of the same handle that still exists. Writing it
        would take that product off the Stage, and the primary key cannot hold
        the label twice. A row whose product was deleted holds no product, so it
        yields the label: this node takes the row and its place in the order, or,
        where this node already has a row under another label, that row takes the
        label and the deleted product's row goes.
        """
        draft_handle = self._normalize_draft_handle(draft_handle)
        draft_row = self._get_draft_row(conn, draft_handle)
        if draft_row is None:
            raise NotFoundError(f"Draft handle not found: {draft_handle}")
        if draft_row["resolution_state"] == "resolved":
            self._join_resolved_stage(conn, draft_row, node_id, label, actor=actor)
            return
        if draft_row["resolution_state"] != "open":
            raise self._closed_stage_refusal(
                draft_handle, draft_row["resolution_state"]
            )
        node_uid = self._node_uid(conn, node_id)
        holder = conn.execute(
            "SELECT resolved_node_id, resolved_node_uid FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_label_snapshot = ?",
            (draft_handle, label),
        ).fetchone()
        deleted_holder = False
        if holder is not None and holder["resolved_node_uid"] != node_uid:
            if holder["resolved_node_id"] is not None:
                raise self._label_held_refusal(draft_handle, label)
            deleted_holder = True
        renamed = conn.execute(
            "SELECT 1 FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_node_uid = ? "
            "AND resolved_label_snapshot != ?",
            (draft_handle, node_uid, label),
        ).fetchone()
        if renamed is not None:
            if deleted_holder:
                # This node keeps its own row and place; the deleted product's
                # row gives up the label it held.
                conn.execute(
                    "DELETE FROM draft_resolution_targets "
                    "WHERE draft_handle = ? AND resolved_label_snapshot = ?",
                    (draft_handle, label),
                )
            conn.execute(
                "UPDATE draft_resolution_targets "
                "SET resolved_node_id = ?, resolved_label_snapshot = ?, "
                "resolved_hash = ?, content_dirty = 0 "
                "WHERE draft_handle = ? AND resolved_node_uid = ?",
                (
                    node_id,
                    label,
                    node_unchained_hash(conn, node_id),
                    draft_handle,
                    node_uid,
                ),
            )
            return
        # A deleted product's row under this label takes the conflict arm below:
        # this node's uid and hash replace its own, and its place is kept.
        sort_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM draft_resolution_targets "
            "WHERE draft_handle = ?",
            (draft_handle,),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO draft_resolution_targets (
                draft_handle, resolved_node_id, resolved_node_uid,
                resolved_label_snapshot, sort_order, resolved_hash, content_dirty
            ) VALUES (?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(draft_handle, resolved_label_snapshot)
            DO UPDATE SET resolved_node_id = excluded.resolved_node_id,
                          resolved_node_uid = excluded.resolved_node_uid,
                          resolved_hash = excluded.resolved_hash,
                          content_dirty = 0
            """,
            (
                draft_handle,
                node_id,
                node_uid,
                label,
                sort_order,
                node_unchained_hash(conn, node_id),
            ),
        )

    def _join_resolved_stage(
        self,
        conn: sqlite3.Connection,
        draft_row: sqlite3.Row,
        node_id: int,
        label: str,
        *,
        actor: Actor,
    ) -> None:
        """Record ``node_id`` as one more product of a ``resolved`` Stage.

        The product's row is found by its ``uid`` first. A product the Stage
        already lists is not recorded again, whatever ``label`` names it: its
        row keeps its marker, label snapshot and place, and only a node id the
        row lost (``resolved_node_id`` null while the node exists) is set back.
        An update that names the handle and changes the node then re-stamps
        the row's ``resolved_hash`` with the product's hash once the write has
        landed (:meth:`_stamp_resolution_hash`), on a resolved Stage as on an
        open one; a content change in that update marks the link as any
        content edit does.

        A product the Stage does not list meets the label rules. A label the
        recorded snapshot of another existing product holds is refused, as on an
        open Stage. A deleted product's row under the label yields it: the
        product takes that row and its place, the row's ``uid``, node id and
        hash becoming the product's. A free label gets a new row after every
        recorded one.

        Either way the narrative has not seen the product, so its link starts
        ``content_dirty``. The join writes one ``join_stage`` change-log row on
        the product with the write's actor, and the product takes the Stage's
        origin report the way a resolution's products do
        (:meth:`_carry_origin_report_to_targets`: write-once, and nothing where
        the prenode is gone or has no report).
        """
        draft_handle = draft_row["draft_handle"]
        node_uid = self._node_uid(conn, node_id)
        listed = conn.execute(
            "SELECT resolved_node_id FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_node_uid = ?",
            (draft_handle, node_uid),
        ).fetchone()
        if listed is not None:
            if listed["resolved_node_id"] is None:
                conn.execute(
                    "UPDATE draft_resolution_targets SET resolved_node_id = ? "
                    "WHERE draft_handle = ? AND resolved_node_uid = ?",
                    (node_id, draft_handle, node_uid),
                )
            return
        holder = conn.execute(
            "SELECT resolved_node_id FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_label_snapshot = ?",
            (draft_handle, label),
        ).fetchone()
        if holder is not None and holder["resolved_node_id"] is not None:
            raise self._label_held_refusal(draft_handle, label)
        if holder is not None:
            conn.execute(
                "UPDATE draft_resolution_targets "
                "SET resolved_node_id = ?, resolved_node_uid = ?, "
                "resolved_hash = ?, content_dirty = 1 "
                "WHERE draft_handle = ? AND resolved_label_snapshot = ?",
                (
                    node_id,
                    node_uid,
                    node_unchained_hash(conn, node_id),
                    draft_handle,
                    label,
                ),
            )
        else:
            sort_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM draft_resolution_targets "
                "WHERE draft_handle = ?",
                (draft_handle,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO draft_resolution_targets (
                    draft_handle, resolved_node_id, resolved_node_uid,
                    resolved_label_snapshot, sort_order, resolved_hash, content_dirty
                ) VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    draft_handle,
                    node_id,
                    node_uid,
                    label,
                    sort_order,
                    node_unchained_hash(conn, node_id),
                ),
            )
        now = utc_now()
        self._log_change(
            conn,
            node_id,
            label,
            "join_stage",
            actor,
            field="draft_handle",
            new_value=draft_handle,
            created_at=now,
        )
        self._carry_origin_report_to_targets(
            conn,
            origin_node_id=draft_row["origin_node_id"],
            target_node_ids=[node_id],
            now=now,
        )

    def _advance_stage_revision(
        self, conn: sqlite3.Connection, draft_handle: str, revision: int
    ) -> None:
        """Move the Stage's stored revision with its prenode's.

        The Stage records the loop its narrative was produced under, and a
        re-emission produces the narrative again. The target never moves (the
        re-emission guard refuses that), so this is the whole of keeping the
        stored pair equal to the prenode's.
        """
        conn.execute(
            "UPDATE draft_handles SET revision = ? WHERE draft_handle = ?",
            (int(revision), draft_handle),
        )

    def _stamp_resolution_hash(
        self, conn: sqlite3.Connection, draft_handle: str, node_id: int
    ) -> None:
        """Re-stamp the recorded hash on ``draft_handle``'s row for ``node_id``.

        The create branch records the resolution after the node row is written, so
        the stamp :meth:`_record_draft_resolution_target` takes is already final.
        The update branch records it *before* the new content lands, so the write
        path calls this once the columns and the dependency set are settled — the
        hash a curation stamps is the content it curated.

        Scoped to the one handle being curated. This hash bookkeeping does not
        change content dirtiness, which follows actual content edit events.
        """
        conn.execute(
            "UPDATE draft_resolution_targets SET resolved_hash = ? "
            "WHERE draft_handle = ? AND resolved_node_id = ?",
            (
                node_unchained_hash(conn, int(node_id)),
                self._normalize_draft_handle(draft_handle),
                int(node_id),
            ),
        )

    def _stamp_resolution_hashes_for_handle(
        self, conn: sqlite3.Connection, draft_handle: str
    ) -> None:
        """Re-stamp every product of ``draft_handle``.

        Preserve the recorded hashes' existing behavior on narrative text edits.
        Content dirtiness is handled separately at the node content-write seam.
        """
        handle = self._normalize_draft_handle(draft_handle)
        rows = conn.execute(
            "SELECT resolved_node_id FROM draft_resolution_targets "
            "WHERE draft_handle = ? AND resolved_node_id IS NOT NULL",
            (handle,),
        ).fetchall()
        for row in rows:
            self._stamp_resolution_hash(conn, handle, int(row["resolved_node_id"]))

    def _get_draft_row(self, conn: sqlite3.Connection, draft_handle: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM draft_handles WHERE draft_handle = ?",
            (draft_handle,),
        ).fetchone()

    def stages_for_target_in_conn(
        self, conn: sqlite3.Connection, target_id: str
    ) -> list[dict[str, Any]]:
        """Every Stage stored under ``target_id``, with the products it recorded.

        Keyed on the Stage's own ``target_id`` rather than on its prenode's: a
        Stage outlives the prenode row it was minted for, so the target's Stage
        set is not readable off the prenodes. Each entry carries the handle, the
        Stage's travel identity, its ``resolution_state`` and one product entry
        per ``draft_resolution_targets`` row in recorded order.

        The inventory a target delete previews and then removes
        (``targets.py`` ``target_delete``), and the read half of
        :meth:`delete_stage_in_conn`.
        """
        rows = conn.execute(
            """
            SELECT draft_handle, uid, resolution_state
            FROM draft_handles
            WHERE target_id = ?
            ORDER BY draft_handle ASC
            """,
            (target_id,),
        ).fetchall()
        if not rows:
            return []
        products: dict[str, list[dict[str, str]]] = {}
        for product in conn.execute(
            """
            SELECT drt.draft_handle, drt.resolved_node_uid, drt.resolved_label_snapshot
            FROM draft_resolution_targets drt
            JOIN draft_handles dh ON dh.draft_handle = drt.draft_handle
            WHERE dh.target_id = ?
            ORDER BY drt.draft_handle ASC, drt.sort_order ASC
            """,
            (target_id,),
        ).fetchall():
            products.setdefault(product["draft_handle"], []).append(
                {
                    "uid": product["resolved_node_uid"],
                    "label": product["resolved_label_snapshot"],
                }
            )
        return [
            {
                "draft_handle": row["draft_handle"],
                "uid": row["uid"],
                "resolution_state": row["resolution_state"],
                "products": products.get(row["draft_handle"], []),
            }
            for row in rows
        ]

    def delete_stage_in_conn(
        self,
        conn: sqlite3.Connection,
        stage: Mapping[str, Any],
        *,
        actor: Actor,
        now: str,
    ) -> None:
        """Remove one Stage and its resolution rows, logging both removals.

        ``stage`` is an entry from :meth:`stages_for_target_in_conn`. The only
        caller is the target delete, which has already established that the
        target holds no open prenode and no stable node, so every Stage it hands
        here is closed and every product its resolution rows name is a node
        already gone.

        Two rows rather than one: the ``draft_handles`` row records the Stage
        that went and the state it was in, and the companion
        ``draft_resolution_targets`` row carries the products it recorded, which
        nothing else in the database will name once these rows are gone. The
        handle is the label snapshot on both, as it is on the Stage's
        ``resolve_draft`` row.
        """
        draft_handle = str(stage["draft_handle"])
        products = list(stage["products"])
        if products:
            conn.execute(
                "DELETE FROM draft_resolution_targets WHERE draft_handle = ?",
                (draft_handle,),
            )
            self._log_change(
                conn,
                None,
                draft_handle,
                "delete_stage",
                actor,
                field="draft_resolution_targets",
                old_value=json.dumps(products, sort_keys=True),
                new_value=None,
                created_at=now,
            )
        conn.execute(
            "DELETE FROM draft_handles WHERE draft_handle = ?", (draft_handle,)
        )
        self._log_change(
            conn,
            None,
            draft_handle,
            "delete_stage",
            actor,
            field="draft_handles",
            old_value=str(stage["resolution_state"]),
            new_value=None,
            created_at=now,
        )

    def husk_prenode_labels(self) -> set[str]:
        """Labels of prenodes whose draft is resolved or abandoned — superseded
        husks left behind by the store_node + mark_draft_resolved promotion path.
        Filtered out of prenode listings."""
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT n.label
                FROM nodes n
                JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                WHERE n.status = 'prenode' AND dh.resolution_state != 'open'
                """
            ).fetchall()
        return {row["label"] for row in rows}

    def _listed_products(
        self, conn: sqlite3.Connection, draft_handle: str
    ) -> list[sqlite3.Row]:
        """The products the Stage lists: its resolution rows whose node still
        exists, as ``(node_id, label)`` in recorded order.

        A row whose product was deleted names no product here, so a Stage whose
        every product has gone, by a delete or a Pull, lists none.
        """
        return conn.execute(
            """
            SELECT n.node_id, n.label
            FROM draft_resolution_targets drt
            JOIN nodes n ON n.node_id = drt.resolved_node_id
            WHERE drt.draft_handle = ?
            ORDER BY drt.sort_order ASC, drt.resolved_label_snapshot ASC
            """,
            (draft_handle,),
        ).fetchall()

    def _resolve_draft_at_prenode_deletion(
        self,
        conn: sqlite3.Connection,
        draft_row: sqlite3.Row,
        products: Sequence[sqlite3.Row],
        *,
        resolved_at: str,
        resolved_by: str,
    ) -> None:
        """Resolve an open Stage whose prenode is being deleted while it lists
        ``products`` (:meth:`_listed_products`), in place of abandoning it.

        An abandoned Stage takes no product, so the products it lists would be
        left with no way to a replacement; resolved, the Stage keeps them and
        takes one as any resolved Stage does. Its products are stable nodes by
        construction. Called inside the delete's transaction before the
        prenode's row goes, so the prenode's report reaches the products as it
        does at a resolution (:meth:`_carry_origin_report_to_targets`); the
        caller logs the change.
        """
        self._carry_origin_report_to_targets(
            conn,
            origin_node_id=draft_row["origin_node_id"],
            target_node_ids=[int(product["node_id"]) for product in products],
            now=resolved_at,
        )
        # The resolution note of a Stage resolved by the deletion of its prenode.
        note = "Resolved when its prenode was deleted."
        conn.execute(
            """
            UPDATE draft_handles
            SET resolution_state = 'resolved', resolution_note = ?,
                resolved_at = ?, resolved_by = ?
            WHERE draft_handle = ?
            """,
            (note, resolved_at, resolved_by, draft_row["draft_handle"]),
        )

    def _abandon_draft(
        self,
        conn: sqlite3.Connection,
        *,
        draft_handle: str,
        resolved_at: str,
        resolved_by: str,
    ) -> None:
        """Mark a draft handle abandoned (origin node deleted before resolution)."""
        conn.execute(
            """
            UPDATE draft_handles
            SET origin_node_id = NULL, resolution_state = 'abandoned',
                resolution_note = COALESCE(resolution_note, 'Deleted before resolution'),
                resolved_at = ?, resolved_by = ?
            WHERE draft_handle = ?
            """,
            (resolved_at, resolved_by, draft_handle),
        )

    # --- shared-material install ------------------------------------------

    def apply_shared_stages(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `draft_handles` row per `stage` unit, then its products.

        `uid` is the Stage's portable identity, so the write is an upsert;
        `draft_handle` is a local name a colliding install disambiguates before
        the row reaches here, and it is what the Stage's own product rows key on.
        A product row is keyed on `(draft_handle, resolved_node_uid)` — the product node's own travel identity — and its
        `resolved_node_id` is the local row id where the node is here, so the row
        survives a product this workspace does not hold. `resolved_hash` is the
        recorded hash as the sending side stored it, written as it arrived.
        `content_dirty` travels with each product link; the install applies its
        final freshness decisions after assembling all nodes and Stages.

        A Stage belongs to a Goal, so a `target` this workspace does not hold
        refuses the write rather than reaching SQLite as a constraint failure.
        The written unit is the Stage's whole result, so its products replace
        those the row held.

        The result may give a held Stage another handle, and its old one to
        another written Stage. Every held Stage the batch renames first leaves
        its handle for a placeholder, taking its product rows off it (the
        written products replace them); the upsert then writes the unit's
        handle. A verdict holds its Stage by `uid`, so it follows the Stage
        through the move, and then names it by the handle it was written under;
        the handle is a published field of the verdict, so a verdict whose
        handle changed moves `briefs`.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            self._move_renamed_stages_aside(conn, rows)
            for row in rows:
                uid = str(row["uid"])
                target_id = row.get("target_id")
                if not self._shared_target_exists(conn, target_id):
                    raise ValidationError(
                        f"stage {uid} names a Goal that is not in this workspace: "
                        f"{target_id}"
                    )
                prenode_uid = row.get("origin_node_id")
                conn.execute(
                    """
                    INSERT INTO draft_handles (
                        draft_handle, uid, origin_node_id, target_id, revision,
                        resolution_state, description, declared_dependencies,
                        resolution_note, created_at, updated_at, resolved_at,
                        resolved_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        draft_handle = excluded.draft_handle,
                        origin_node_id = excluded.origin_node_id,
                        target_id = excluded.target_id,
                        revision = excluded.revision,
                        resolution_state = excluded.resolution_state,
                        description = excluded.description,
                        declared_dependencies = excluded.declared_dependencies,
                        resolution_note = excluded.resolution_note,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at,
                        resolved_at = excluded.resolved_at,
                        resolved_by = excluded.resolved_by
                    """,
                    (
                        row.get("draft_handle"),
                        uid,
                        None if prenode_uid is None else index.get(str(prenode_uid)),
                        target_id,
                        row.get("revision"),
                        row.get("resolution_state"),
                        row.get("description"),
                        json.dumps(list(row.get("declared_dependencies") or [])),
                        row.get("resolution_note"),
                        row.get("created_at"),
                        row.get("updated_at"),
                        row.get("resolved_at"),
                        row.get("resolved_by"),
                    ),
                )
                handle = row.get("draft_handle")
                # The written unit is the Stage's whole result, so its products
                # replace the ones the row held.
                conn.execute(
                    "DELETE FROM draft_resolution_targets WHERE draft_handle = ?",
                    (handle,),
                )
                for product in row.get("products") or ():
                    product_uid = product.get("resolved_node_uid")
                    conn.execute(
                        """
                        INSERT INTO draft_resolution_targets (
                            draft_handle, resolved_node_id, resolved_node_uid,
                            resolved_label_snapshot, sort_order, resolved_hash,
                            content_dirty
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(draft_handle, resolved_node_uid) DO UPDATE SET
                            resolved_node_id = excluded.resolved_node_id,
                            resolved_label_snapshot = excluded.resolved_label_snapshot,
                            sort_order = excluded.sort_order,
                            resolved_hash = excluded.resolved_hash,
                            content_dirty = excluded.content_dirty
                        """,
                        (
                            handle,
                            None if product_uid is None else index.get(str(product_uid)),
                            product_uid,
                            product.get("resolved_label_snapshot"),
                            product.get("sort_order"),
                            product.get("resolved_hash"),
                            int(bool(product.get("content_dirty", False))),
                        ),
                    )
            if self._name_stage_verdicts_in_conn(conn):
                self._bump_revision_in_conn(conn, "briefs", actor="system")

    def apply_shared_stage_freshness(
        self, flags: Mapping[str, Mapping[str, bool]]
    ) -> None:
        """Apply an install's final per-link flags after all content writes.

        Stages and products are addressed by portable uid, including products
        missing locally. The install owns source/content reconciliation; this
        helper only persists those decisions inside its transaction.
        """
        if not flags:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "UPDATE draft_resolution_targets SET content_dirty = ? "
                "WHERE resolved_node_uid = ? AND draft_handle IN ("
                "SELECT draft_handle FROM draft_handles "
                "WHERE uid = ? AND resolution_state = 'resolved')",
                [
                    (int(dirty), product_uid, stage_uid)
                    for stage_uid, products in flags.items()
                    for product_uid, dirty in products.items()
                ],
            )

    def _move_renamed_stages_aside(
        self, conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Move every held Stage the batch writes under another handle onto a
        placeholder handle, so each written handle is free before any row takes
        it.

        The Stage's product rows key on its handle and are replaced by the
        written ones, so they go first.
        """
        written = {str(row["uid"]): str(row.get("draft_handle")) for row in rows}
        for held in conn.execute("SELECT uid, draft_handle FROM draft_handles").fetchall():
            uid, handle = str(held["uid"]), str(held["draft_handle"])
            if uid not in written or written[uid] == handle:
                continue
            conn.execute(
                "DELETE FROM draft_resolution_targets WHERE draft_handle = ?", (handle,)
            )
            conn.execute(
                "UPDATE draft_handles SET draft_handle = ? WHERE uid = ?",
                (f"draft:~{uid}", uid),
            )

    def delete_shared_stages(self, uids: Sequence[str]) -> None:
        """Delete the `draft_handles` rows a sharing install's result drops.

        A Stage's product rows go with it (sharing.md §"Bulk helpers and their
        order").
        """
        ids = sorted({str(uid) for uid in uids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM draft_handles WHERE uid = ?", [(uid,) for uid in ids]
            )
